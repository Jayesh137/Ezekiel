#!/usr/bin/env python3
"""Offline behavioural triage replay. Score later rulings only after ranking every snapshot.

The preserved roster and scanner inputs are from each local commit. The caps
and matching algorithm are today's code. No inference about a wallet without
a later ruling, and no simulation of provider responses or live throughput.
"""

import argparse
import json
import os
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import behaviour_review, roster, thresholds  # noqa: E402
from src.not_wallets import ADDRESS  # noqa: E402

CUTS = (
    "4ed3f5003e27d90eab6a6e555843c008fa0b757e",
    "3c54b1416b47bc54119eba4106a231c5d1202f5b",
    "03b392bbb3d15ab98f8cb13e2a142d7c3c62871b",
    "aaa6f98ae4512a517859cb421689ace85797c47a",
    "4452a881c84f23387b5b80e43cdc182a71d73163",
    "0dde39904dfeae0c1bb09912aee119df050796ec",
)
PRIMARY = CUTS[4]
LIMIT = 25  # Scanner's MAX_ROSTER_PRIORITY. Tape is not part of that call.


def _compact(c):
    evidence = c.get("latest_evidence") or {}
    return {**{k: c.get(k) for k in ("wallet", "latest_score", "latest_scoring_schema", "last_seen",
                                      "last_scored", "last_checked", "last_read_status")},
            "score_history": (c.get("score_history") or [])[-1:],
            "latest_evidence": {k: evidence.get(k) for k in ("market_rarity", "vetoes")}}


def snapshot(revision):
    """Stream only JSON data out of Git. Never check out or import old code."""
    if revision not in CUTS:
        raise ValueError("select a pinned revision")
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    stamp = subprocess.check_output(["git", "show", "-s", "--format=%ct", revision],
                                    cwd=ROOT, env=env, text=True)
    cutoff = datetime.fromtimestamp(int(stamp), UTC)
    files = ["data/roster/latest.json", "config.json", "profile/backtest.json",
             "data/calibration/population.json", "data/candidates"]
    if revision != CUTS[0]:  # predates the first casebook
        files.append("data/casebook/latest.json")
    docs, candidates = {}, {}
    with subprocess.Popen(["git", "archive", "--format=tar", revision, "--", *files],
                          stdout=subprocess.PIPE, cwd=ROOT, env=env) as git:
        # The streaming reader slices the unused tail on small reads.
        # Keep it small across thousands of separate JSON files.
        with tarfile.open(fileobj=git.stdout, mode="r|", bufsize=64 * 1024) as tar:
            for entry in tar:
                if not entry.isfile() or not entry.name.endswith(".json"):
                    continue
                data = json.load(tar.extractfile(entry))
                if entry.name.startswith("data/candidates/0x"):
                    wallet = Path(entry.name).stem.lower()
                    if not ADDRESS.fullmatch(wallet) or wallet != str(data["wallet"]).lower():
                        raise ValueError("inconsistent archived candidate identity")
                    candidates[wallet] = _compact(data)
                else:
                    docs[entry.name] = data
        if git.wait():
            raise RuntimeError("local candidate snapshot unavailable")
    for row in docs.get("data/candidates/latest.json", {}).get("candidates", []):
        candidates.setdefault(row["wallet"].lower(), _compact(row))
    backtest = docs["profile/backtest.json"]
    if not candidates or datetime.fromisoformat(backtest["run_at"]) > cutoff:
        raise ValueError("missing candidates or future backtest")
    report = evaluate(list(candidates.values()), docs["data/roster/latest.json"], docs["config.json"],
                      backtest["heldout_cohort"], docs.get("data/casebook/latest.json", {}),
                      docs["data/calibration/population.json"], cutoff)
    return {**report, "commit": revision}


def evaluate(candidates, doc, config, cohort, cases, population, cutoff):
    """The decision boundary. No current configuration or filesystem lookups."""
    for stamp in (doc["computed_at"], cases.get("computed_at"), population.get("updated_at")):
        if stamp and datetime.fromisoformat(stamp) > cutoff:
            raise ValueError("future report supplied to replay")
    rows = doc["wallets"]
    baseline = {k: doc[k] for k in ("computed_at", "wallets")}
    before = roster.detector_candidates(config, baseline, LIMIT, casebook=cases, as_of=cutoff)
    start = time.perf_counter()
    review = behaviour_review.build_review(candidates, rows, config, as_of=cutoff,
                                           cohort=cohort, casebook=cases)
    elapsed = time.perf_counter() - start
    after = roster.detector_candidates(config, {**baseline, "behaviour_review": review},
                                       LIMIT, casebook=cases, as_of=cutoff)
    prior = {row["wallet"]: n for n, row in enumerate(rows, 1)}
    windows = {}
    for days in (7, 14, 21, 30):
        changed = {**config, "scanner": {**config["scanner"], "fills_lookback_days": days}}
        result = behaviour_review.build_review(candidates, rows, changed, as_of=cutoff,
                                               cohort=cohort, casebook=cases)
        windows[str(days)] = [r["wallet"] for r in result["leads"]]
    samples = [r for r in population["samples"] if r.get("wallet") and r.get("feature_mask")
               and r.get("scoring_schema") == thresholds.SCORING_SCHEMA
               and datetime.fromisoformat(r["recorded_at"]) <= cutoff]
    for lead in review["leads"]:
        wallet = lead["wallet"]
        mask = lead["measured"]
        lead["prior_roster_rank"] = prior[wallet]
        lead["leaderboard_peers"] = len({r["wallet"].lower() for r in samples
                                         if sorted(r["feature_mask"]) == mask}
                                        - set(cohort["wallets"]) - {wallet})
    return {"cutoff": cutoff.isoformat(), "roster_count": len(rows), "review_seconds": round(elapsed, 4),
            "anchors": sorted({config["target_wallet"].lower(),
                               *(a.lower() for a in config.get("known_self_wallets") or [])}),
            "leaderboard": {"distinct": len({r["wallet"].lower() for r in samples}),
                            "with_order_profile": len({r["wallet"].lower() for r in samples
                                                       if "order_profile" in r["feature_mask"]})},
            "review": review, "windows": windows, "baseline": before, "with_review": after,
            "added": sorted(set(after) - set(before)), "displaced": sorted(set(before) - set(after))}


def assess(report, current, counterparty=None):
    """Intersect a fixed list with dated operator decisions. Silence is unlabelled."""
    cutoff = datetime.fromisoformat(report["cutoff"])
    later = {a.lower() for a in current["known_self_wallets"]
             if (r := current["casebook_rulings"].get(a.lower(), {})).get("verdict") == "him"
             and datetime.fromisoformat(r["at"]) > cutoff} - set(report["anchors"])
    leads = {r["wallet"] for r in report["review"]["leads"]}
    metrics = {"later_enrollments": len(later), "reviewed_later": sorted(leads & later),
               "baseline_in_budget": len(later.intersection(report["baseline"])),
               "review_in_budget": len(later.intersection(report["with_review"])),
               "window_hits": {d: len(later.intersection(group)) for d, group in report["windows"].items()}}
    if counterparty:
        if (counterparty["commit"] != report["commit"] or counterparty["cutoff"] != report["cutoff"]
                or set(counterparty["anchors"]) != set(report["anchors"])):
            raise ValueError("incompatible counterparty snapshot")
        graph = set(counterparty["direct"]) | {r["wallet"] for r in counterparty["review"]["findings"]}
        metrics["combined"] = {"candidates": len(graph | leads), "graph_hits": len(graph & later),
                               "combined_hits": len((graph | leads) & later),
                               "incremental": sorted((leads - graph) & later)}
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-cuts", action="store_true", help="also replay five other local checkpoints")
    parser.add_argument("--counterparties", type=Path, help="optional matching replay_counterparties JSON")
    args = parser.parse_args()
    start = time.monotonic()
    reports = [snapshot(rev) for rev in (CUTS if args.all_cuts else (PRIMARY,))]
    current = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    other = json.loads(args.counterparties.read_text(encoding="utf-8-sig")) if args.counterparties else None
    for report in reports:
        report["decisions"] = assess(report, current, other if report["commit"] == PRIMARY else None)
    print(json.dumps({"validated_ownership": False, "limit": LIMIT, "provider_calls": 0,
                      "distinct_reviewed": len({r["wallet"] for s in reports for r in s["review"]["leads"]}),
                      "elapsed_seconds": round(time.monotonic() - start, 2), "snapshots": reports}, indent=2))


if __name__ == "__main__":
    main()
