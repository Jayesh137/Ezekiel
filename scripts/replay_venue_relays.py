#!/usr/bin/env python3
"""Rebuild unanchored payer nominations from three local commits, then test later witnesses."""

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import bridge_history, not_wallets, rotation, settlement, venue_relays  # noqa: E402
from src.chain import labels  # noqa: E402
from src.trace import engine, hl_ledger  # noqa: E402

CUTS = (
    "f8df3ba4900c2482363d1f37b467b97451f1639c",
    "4452a881c84f23387b5b80e43cdc182a71d73163",
    "0dde39904dfeae0c1bb09912aee119df050796ec",
)
FILES = ("newborn/seen.json", "labels/inferred_deposits.json", "labels/address_activity.json",
         "labels/code_cache.json", "labels/entities.json", "labels/token_contracts.json",
         "deposit_sentinels/latest.json", "roster/latest.json", "provenance/accounts", "trace/registry")
WITNESSES = ROOT / "tests/fixtures/rotation/venue_windows.json"


def replay(commit):
    if commit not in CUTS:
        raise ValueError("select a pinned snapshot")
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    cutoff = int(subprocess.check_output(["git", "show", "-s", "--format=%ct", commit],
                                         cwd=ROOT, env=env, text=True))
    blob = subprocess.check_output(["git", "archive", "--format=tar", commit, "--", "config.json",
                                    *("data/" + path for path in FILES)], cwd=ROOT, env=env)
    docs, accounts, registry = {}, {}, {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as tar:
        for entry in tar:
            if not entry.isfile() or not entry.name.endswith(".json"):
                continue
            doc = json.load(tar.extractfile(entry))
            name = entry.name.removeprefix("data/")
            if name.startswith("provenance/accounts/"):
                accounts.update(doc)
            elif name.startswith("trace/registry/"):
                registry.update(doc)
            else:
                docs[name] = doc
    cfg = docs["config.json"]
    anchors = {cfg["target_wallet"].lower(), *(w.lower() for w in cfg.get("known_self_wallets", []))}
    services = labels.service_addresses(labels.load_registry_data(docs["labels/entities.json"]))
    services |= venue_relays.infrastructure(docs.__getitem__)
    services |= {w.lower() for w, r in cfg.get("casebook_rulings", {}).items() if r.get("verdict") == "not_him"}
    tokens = {t["contract"].lower() for t in docs["labels/token_contracts.json"]["tokens"] if t.get("contract")}
    roster = {w["wallet"] for w in docs["roster/latest.json"]["wallets"]}

    def blocked(address):
        r = registry.get(address) or {}
        hl = r.get("hl") or {}
        return (address in anchors or address in services or engine.is_system(address)
                or not_wallets.classify(address, config=cfg, token_contracts=tokens)
                or r.get("class") in engine.BOUNDARY_CLASSES or hl.get("hub") or hl.get("deposit_hub")
                or (r.get("l1") or {}).get("busy_history"))

    start = time.perf_counter()
    scan = dict(now=cutoff, anchors=anchors, blocked=blocked)
    leads, coverage = venue_relays.nominate(accounts, docs["newborn/seen.json"], **scan)
    elapsed = time.perf_counter() - start
    all_rows, all_counts = venue_relays.nominate(accounts, docs["newborn/seen.json"], **scan, include_single=True)
    if all_counts["truncated"]:
        raise ValueError("the comparison group should fit before truncation")
    for r in leads:
        r.update(payer_in_registry=r["payer"] in registry, payer_in_roster=r["payer"] in roster,
                 recipient_in_registry=r["wallet"] in registry, recipient_in_roster=r["wallet"] in roster)
    return {"commit": commit, "cutoff": datetime.fromtimestamp(cutoff, UTC).isoformat(),
            "scan_seconds": round(elapsed, 4), "anchors": sorted(anchors),
            "seen": len(docs["newborn/seen.json"]), "coverage": coverage, "leads": leads,
            "single_controls": [r for r in all_rows if r["payment_count"] == 1]}


def challenge(rows, observations):
    """Control for the prevalence of a near-value exit. These later observations never rank."""
    counts = Counter(matched=0, no_match=0, contested=0, unread=0, within_two_dollars=0)
    for r in rows:
        witness = observations.get(r["credit_ref"]) or {}
        end = r["credit_ts"] * 1000
        expected = {"type": "userNonFundingLedgerUpdates", "user": r["payer"],
                    "startTime": end - 3600000, "endTime": end}
        if witness.get("request") != expected or not 0 <= witness.get("rows", -1) < 2000:
            counts["unread"] += 1
            continue
        exits = witness["exits"]
        if any(not expected["startTime"] <= e["time_ms"] <= end or e["time_ms"] // 1000 != e["ts"]
               for e in exits):
            raise ValueError("uncertain witness window")
        events = rotation._events((dict(d, wallet=r["payer"]) for d in exits),
                                  rotation.EXIT_ROUTES, r["credit_ts"], Counter())
        matches = venue_relays.matching_exits(r, events.get(r["payer"], []))
        if len(matches) == 1:
            counts["matched"] += 1
            counts["within_two_dollars"] += int(abs(matches[0]["amount"] - r["credit_usd"]) <= 2)
        else:
            counts["contested" if matches else "no_match"] += 1
    return dict(counts)


def _credit_window(lead, read):
    """The compact observations omit other rows only outside the matching interval."""
    end = lead["credit_ts"] * 1000
    expected = dict(type="userNonFundingLedgerUpdates", user=lead["wallet"],
                    startTime=end-120000, endTime=end+120000)
    other = read.get("other_times_ms", [])
    return (read.get("request") == expected and 1 + len(other) == read.get("rows", -1) < 2000
            and all(11_000 < abs(t - end) <= 120_000 for t in other))


def _payment(lead, witness, read):
    from scripts.replay_wallet_discovery import _bridge

    fixture = read["fixture"]
    if fixture not in {"bridge2", "direct_burn", "forwarded_mint", "two_payments", "mixed_bridge"}:
        raise ValueError("unknown receipt fixture")
    doc = json.loads(WITNESSES.with_name(fixture + ".json").read_text(encoding="utf-8"))
    observed = read["observed_at"]
    if fixture == "bridge2":
        raw = doc["ledger"][1:]
        credit = hl_ledger.bridge_deposits(raw)
        if lead["via"] != "bridge2":
            return None
    else:
        raw = [doc["credit"]]
        credit = list(hl_ledger.circle_deposits(raw, lead["wallet"]))
        if lead["via"] != "circle" or doc["payer"] != lead["payer"] or doc["wallet"] != lead["wallet"]:
            return None
    if len(credit) != 1 or credit[0]["hash"] != lead["credit_ref"] or credit[0]["ts"] != lead["credit_ts"]:
        return None
    if round(credit[0]["amount"], 2) != round(lead["credit_usd"], 2):
        return None
    exits = rotation._events((dict(r, wallet=lead["payer"]) for r in witness["exits"]),
                              rotation.EXIT_ROUTES, lead["credit_ts"], Counter())
    debit, = venue_relays.matching_exits(lead, exits[lead["payer"]])
    if fixture == "bridge2":
        found = _bridge(doc, observed, True)
        route = {**found["events"], "credit_status": found["credit_status"]}
    else:
        # The rotation index normalizes time to seconds. Compare the raw
        # witness first to preserve the original millisecond observation.
        if doc["debit"] not in witness["exits"] or doc["debit"]["hash"] != debit["hash"]:
            return None

        def messages(domain, tx):
            return next((p for p in doc["iris"] if p["sourceTxHash"] == tx), None)

        result = bridge_history.trace(
            debit, doc["arbitrum"], lambda _: doc["arbitrum"],
            core_events=lambda: settlement.core_events(doc["hyperevm"]), issuer=messages)
        if result["status"] != "complete" or len(result["routes"]) != 1:
            return None
        route, = result["routes"]
        route["credit_status"] = bridge_history.credit_status(route, {
            "read_at": observed, "read_ok": True, "deposits_indexed": True,
            "circle_indexed": True, "circle_deposits": credit})
    copy = {**lead, "exit": debit, "status": "route_pending"}
    venue_relays.attach_paths([copy], [route])
    return copy.get("path")


def check_payments(rows, doc):
    """Audit only after ranking. All five positive windows were looked up later."""
    results = []
    for lead in rows:
        ref = lead["credit_ref"]
        outcome = challenge([lead], doc["observations"])
        item = dict(credit_ref=ref, ownership="unverified", payer=lead["payer"], wallet=lead["wallet"])
        results.append(item)
        if not outcome["matched"]:
            item["status"] = next(k for k in ("unread", "no_match", "contested") if outcome[k])
            continue
        read = doc["credit_reads"].get(ref, {})
        if not _credit_window(lead, read):
            item["status"] = "credit_window_unavailable"
            continue
        path = _payment(lead, doc["observations"][ref], read)
        if not path:
            item["status"] = "unverified"
            continue
        item.update(status="payment_verified", fixture=read["fixture"],
                    ingress=path["deposit"].get("ingress", "bridge2"),
                    ledger_credit=path["deposit"].get("core_amount", path["deposit"]["amount"]),
                    payment_refs=[p["hash"] for p in path["payments"]],
                    paid_usd=path["paid_usd"], ordered_capacity_usd=path["ordered_capacity_usd"],
                    shortfall_usd=path["payment_shortfall_usd"])
    return {"payment_verified": sum(r["status"] == "payment_verified" for r in results),
            "results": results}


def combined(snapshot, graph, style, later):
    """Incremental retrieval at a common cutoff. No score or ownership combination."""
    for other in (graph, style):
        if (other["commit"] != snapshot["commit"] or other["cutoff"] != snapshot["cutoff"]
                or set(other["anchors"]) != set(snapshot["anchors"])):
            raise ValueError("incompatible replay snapshot")
    groups = [("direct", set(graph["direct"])),
              ("recurring", {r["wallet"] for r in graph["review"]["findings"]}),
              ("order_comparisons", {r["wallet"] for r in style["review"]["leads"]}),
              ("unlinked_payments", {r[k] for r in snapshot["leads"] if not r["payer_enrolled"]
                                     for k in ("payer", "wallet")})]
    if "inquiries" in graph["review"]:
        # Keep the original four budgets visible. Later receipt checks and
        # activity vetoes must never influence retrospective retrieval.
        groups.append(("payment_inquiries", {r["wallet"] for r in graph["review"]["inquiries"]}))
    known, rows = set(), []
    for name, addresses in groups:
        extra = addresses - known
        known.update(extra)
        rows.append(dict(method=name, unique_wallets=len(known), added_wallets=len(extra),
                         later_hits=len(known & later), additional=sorted(extra & later)))
    return rows


def _later(snapshot, current):
    cutoff = datetime.fromisoformat(snapshot["cutoff"])
    return {w.lower() for w in current["known_self_wallets"]
            if (r := current["casebook_rulings"].get(w.lower(), {})).get("verdict") == "him"
            and datetime.fromisoformat(r["at"]) > cutoff} - set(snapshot["anchors"])


def evaluate(snapshot, observations, current):
    later = _later(snapshot, current)
    leads = [r for r in snapshot["leads"] if not r["payer_enrolled"]]
    nominated = {r[k] for r in leads for k in ("payer", "wallet")}
    new = {r[k] for r in leads for k, role in (("payer", "payer"), ("wallet", "recipient"))
           if not r[role + "_in_registry"] and not r[role + "_in_roster"]}
    return {"unlinked_pairs": len(leads), "distinct_endpoints": len(nominated),
            "later_enrollments": len(later), "also_later_enrolled": sorted(later & nominated),
            "absent_from_roster_and_registry": len(new), "later_enrolled_among_absent": sorted(new & later),
            "later_exit_checks": challenge(leads, observations),
            "single_payment_comparison": challenge(snapshot["single_controls"], observations)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counterparties", type=Path, help="optional replay_counterparties JSON, requires --behaviour")
    parser.add_argument("--behaviour", type=Path, help="optional replay_behaviour_review JSON, requires --counterparties")
    args = parser.parse_args()
    if bool(args.behaviour) != bool(args.counterparties):
        parser.error("supply both comparison replays or neither")
    start = time.monotonic()
    snapshots = [replay(c) for c in CUTS]
    current = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    doc = json.loads(WITNESSES.read_text(encoding="utf-8"))
    observations = doc["observations"]
    primary = snapshots[1]
    primary["later_payments"] = check_payments(primary["leads"], doc)
    if args.counterparties:
        graph = json.loads(args.counterparties.read_text(encoding="utf-8-sig"))
        styles = json.loads(args.behaviour.read_text(encoding="utf-8-sig"))["snapshots"]
        style, = [s for s in styles if s["commit"] == primary["commit"]]
        primary["retrieval"] = combined(primary, graph, style, _later(primary, current))
    for snap in snapshots:
        snap["assessment"] = evaluate(snap, observations, current)
        del snap["single_controls"]
    print(json.dumps({"validated_ownership": False, "network_calls": 0,
                      "recipient_requests": len(doc["credit_reads"]),
                      "recipient_bytes": sum(x["bytes"] for x in doc["credit_reads"].values()),
                      "witness_requests": len(observations), "witness_bytes": sum(
                          x["bytes"] for x in observations.values()),
                      "seconds": round(time.monotonic() - start, 2), "snapshots": snapshots}, indent=2))


if __name__ == "__main__":
    main()
