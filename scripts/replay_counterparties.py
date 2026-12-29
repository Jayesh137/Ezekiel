"""Run the two-step search against a local Git snapshot, offline.

Only after the frozen search returns do we load present-day decisions.
A first-match timestamp is the earliest supporting event prefix for that
explanation. It does not establish when the provider made it available.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_trace_engine import SubstrateIndex, evidence_context
from src.chain.activity import ActivityCache
from src.chain.assets import load_canonical_contracts
from src.chain.collect import records_by_wallet_capped
from src.trace import counterparties, engine, store
from src.trace.substrate import AddressFiles

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = "4452a881c84f23387b5b80e43cdc182a71d73163"
PATHS = ("config.json", "data/transfers", "data/state/transfer_cursors.json", "data/trace/registry",
         "data/labels/entities.json", "data/labels/token_contracts.json", "data/labels/code_cache.json",
         "data/labels/address_activity.json", "data/labels/inferred_deposits.json",
         "data/roster/latest.json", "data/deposit_sentinels/latest.json", "data/transfer_graph/latest.json",
         "data/correlations/cctp_pool.json")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def snapshot(revision, directory):
    """Read selected data files. Never check out code, follow links or fetch missing objects."""
    if not re.fullmatch(r"[a-f0-9]{7,40}", revision):
        raise ValueError("pass a local commit hash")
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    commit, stamp = subprocess.check_output(
        ["git", "show", "-s", "--format=%H %ct", revision], cwd=ROOT, env=env, text=True).split()
    with subprocess.Popen(["git", "archive", "--format=tar", commit, *PATHS],
                          stdout=subprocess.PIPE, cwd=ROOT, env=env) as git:
        with tarfile.open(fileobj=git.stdout, mode="r|", bufsize=1024 * 1024) as archive:
            for item in archive:
                if item.isdir():
                    continue
                path = (directory / item.name).resolve()
                if (not item.isfile() or not path.is_relative_to(directory.resolve())
                        or not re.fullmatch(r"[A-Za-z0-9_./-]+", item.name)):
                    raise ValueError("invalid archive entry")
                path.parent.mkdir(exist_ok=True, parents=True)
                with archive.extractfile(item) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target)
        if git.wait():
            raise RuntimeError("the selected Git snapshot could not be read")
    return commit, int(stamp)


def evaluate(root, cutoff, *, compare_tokens=None):
    data = root / "data"
    config = _load(root / "config.json")
    anchors = {config["target_wallet"].lower(), *(w.lower() for w in config["known_self_wallets"])}
    context = evidence_context(config, anchors, data)
    activity = ActivityCache(data / "labels/address_activity.json", max_lookups=0)
    cursors = _load(data / "state/transfer_cursors.json")
    swept = {k.split(":")[1].lower() for k in cursors if ":" in k}
    registry = data / "trace/registry"
    swept.update(a for a, r in store.load(registry).items() if (r.get("l1") or {}).get("swept_at"))
    files = AddressFiles()

    def read(path, wanted):
        return (r for r in files(path, wanted) if 0 < (r.get("ts") or 0) <= cutoff)

    def batch(wallets, cap, **kwargs):
        rows = records_by_wallet_capped(wallets, cap, read_file=read, root=data / "transfers", **kwargs)
        if files.report()["unreadable"]:
            raise ValueError("unreadable substrate during snapshot replay")
        return rows

    index = SubstrateIndex(anchors, engine.DEFAULTS["max_wallet_records"], read=batch)
    direct = Counter()
    blocked = context["services"] | context["inferred"] | context["review_excluded"]
    for anchor, rows in index(anchors).items():
        for e in rows:
            peer = e["dst"] if e["src"] == anchor else e["src"]
            if peer not in anchors and peer not in blocked and not engine.is_system(peer):
                direct[peer] += float(e.get("amount_usd") or 0)
    contacts = sorted(a for a, total in direct.items() if total >= engine.DEFAULTS["min_keep_usd"])
    # A direct wallet's cached history is enough for the second hop. Refuse
    # to use later discovery to request a third or select the test wallets.
    index.load(swept.intersection(contacts))

    def search(settings, table, native):
        return engine.run(
            cluster=anchors, registry=table, hl_store={}, previous=None, review_native=native,
            l1_records_for=lambda ws: index(set(ws).intersection(index.rows)),
            hl_post=None, activity=activity, sweep=None, already_swept=set(index.rows),
            budgets={"hl_reads": 0, "classify_reads": 0, "l1_sweeps": 0},
            now_ts=cutoff, **settings)

    table = store.load(registry)
    report = search(context, table, True)
    stable = search(context, store.load(registry), False)
    # The live engine clears old his_money values before storing current ones.
    # Compare with its material downstream nominations on this very same graph.
    ordered = sorted(w for w, r in table.items()
                     if w not in anchors and w not in blocked and not engine.is_system(w)
                     and r.get("class") not in engine.BOUNDARY_CLASSES
                     and (r.get("his_money") or {}).get("in_usd", 0) >= engine.DEFAULTS["min_keep_usd"])
    result = {"anchors": sorted(anchors), "direct": contacts, "histories": len(index.rows),
              "edges": report["edges"], "queries": report["units"], "files": files.report(),
              "ordered_downstream": ordered, "stable_only": stable["counterparty_review"],
              "review": report["counterparty_review"]}
    if compare_tokens is not None:
        updated = load_canonical_contracts(config, compare_tokens)
        settings = dict(context, review_tokens=updated)
        changed = search(settings, store.load(registry), True)
        result["updated_token_registry_only"] = changed["counterparty_review"]
        result["stable_only_updated_tokens"] = search(
            settings, store.load(registry), False)["counterparty_review"]
    return result


def check_receipts(report, observations):
    """Attach later receipt evidence without influencing retrieval or ranking."""
    from src.trace import direct_payments

    for row in counterparties.review_rows(report):
        if row["chain"] != "ethereum":
            row["payment_check"] = "unsupported"
            continue
        row["receipts"] = [
            {**direct_payments.verify(e, observations.get(e["tx_hash"])), "tx_hash": e["tx_hash"]}
            for e in row["evidence"]
        ]
        row["payment_check"] = direct_payments.status(row["receipts"])
    direct_payments.flag_activity_conflicts(report)


def _later(report, current, cutoff):
    decisions = current["casebook_rulings"]
    return {w.lower() for w in current["known_self_wallets"]
            if (r := decisions.get(w.lower(), {})).get("verdict") == "him"
            and datetime.fromisoformat(r["at"]).timestamp() > cutoff} - set(report["anchors"])


def visibility(root, report, current, cutoff):
    """Distinguish re-ranking a known wallet from first observation."""
    roster_file = root / "data/roster/latest.json"
    registry = root / "data/trace/registry"
    if not roster_file.exists() or not registry.is_dir():
        return {"available": False}
    prior = {w["wallet"].lower(): w.get("tier") for w in _load(roster_file)["wallets"]}
    traced = set(store.load(registry))
    later = _later(report, current, cutoff)
    review = {r["wallet"] for r in report["review"]["findings"]}
    inquiries = {r["wallet"] for r in report["review"].get("inquiries", [])}
    ordered = set(report["ordered_downstream"])
    retrieved = (review | set(report["direct"])) & later
    return {"available": True, "in_roster": len(later & prior.keys()), "in_trace": len(later & traced),
            "in_either": len(later & (prior.keys() | traced)), "ordered_downstream": len(later & ordered),
            "retrieved_absent_from_both": len(retrieved - prior.keys() - traced),
            "review": {w: {"tier": prior.get(w), "in_trace": w in traced, "ordered_downstream": w in ordered}
                       for w in sorted(review | inquiries)}}


def inquiry_score(report, current, cutoff):
    """Keep the wider worklist and its costs separate from the measured findings."""
    later = _later(report, current, cutoff)
    inquiries = report["review"]["inquiries"]
    baseline = set(report["direct"]) | {r["wallet"] for r in report["review"]["findings"]}
    extra = list(dict.fromkeys(r["wallet"] for r in inquiries if r["wallet"] not in baseline))
    return {"new_addresses": len(extra), "previous_addresses": len(baseline),
            "previous_hits": len(baseline & later), "combined_hits": len((baseline | set(extra)) & later),
            "incremental_ranks": [i for i, w in enumerate(extra, 1) if w in later],
            "unique_transactions": len({e["tx_hash"] for r in inquiries for e in r["evidence"]})}


def score(report, current, cutoff):
    """Comparison with dated additions only. Silence is never a negative label."""
    later = _later(report, current, cutoff)
    direct = set(report["direct"])
    additional = {f["wallet"] for f in report["review"]["findings"]} - direct
    found = later.intersection(direct | additional)
    return dict(later_enrollments=len(later), material_direct=len(later & direct),
                additional_review=len(later & additional), combined=len(found),
                unrecovered=len(later - found))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default=SNAPSHOT)
    parser.add_argument("--receipts", type=Path, help="optional offline payment witnesses for an after-the-fact check")
    parser.add_argument("--compare-current-tokens", action="store_true",
                        help="also rerun with only the current token registry substituted")
    args = parser.parse_args()
    started = time.monotonic()
    temp = ROOT / "data/.local"
    temp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp, prefix="counterparty-snapshot-") as name:
        directory = Path(name)
        commit, cutoff = snapshot(args.revision, directory)
        compare = ROOT / "data/labels/token_contracts.json" if args.compare_current_tokens else None
        result = evaluate(directory, cutoff, compare_tokens=compare)
        current = _load(ROOT / "config.json")
        result["prior_visibility"] = visibility(directory, result, current, cutoff)
    result.update(commit=commit, cutoff=datetime.fromtimestamp(cutoff, UTC).isoformat(),
                  elapsed_seconds=round(time.monotonic() - started, 2), validated_ownership=False)
    result["later_decisions"] = score(result, current, cutoff)
    result["inquiry_retrieval"] = inquiry_score(result, current, cutoff)
    result["stable_only_decisions"] = score(dict(result, review=result["stable_only"]), current, cutoff)
    if compare:
        revised = dict(result, review=result["updated_token_registry_only"])
        result["later_decisions_updated_tokens"] = score(revised, current, cutoff)
        result["stable_only_decisions_updated_tokens"] = score(
            dict(result, review=result["stable_only_updated_tokens"]), current, cutoff)
    if args.receipts:
        observations = _load(args.receipts)
        result["receipt_provenance"] = observations.get("provenance")
        for key in ("review", "updated_token_registry_only", "stable_only", "stable_only_updated_tokens"):
            if key in result:
                check_receipts(result[key], observations["payments"])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
