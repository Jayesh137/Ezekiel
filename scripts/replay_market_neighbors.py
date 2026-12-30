#!/usr/bin/env python3
"""Read-only reverse search using locally archived scanner and client profiles."""

import argparse
import json
import os
import subprocess
import sys
import tarfile
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.market_neighbors import MAX_MARKETS, MIN_SHARED, MarketIndex, profile  # noqa: E402

CUTS = {
    "oct27": "34056d639c34245a4ffbe03f5c03a5c9f63e5211",
    "nov15": "03b392bbb3d15ab98f8cb13e2a142d7c3c62871b",
    "dec09": "4452a881c84f23387b5b80e43cdc182a71d73163",
}
CLIENTS = "data/client_census/profiles.json"
# A retrospective query from the later handover investigation. Never used by scoring.
PAIR = (
    "0x64b766b07362405a9cc19c2226490f3015929da9",
    "0x091159a8106b077c13e89bc09701117e8b5f129a",
)


def _archived(revision):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    ts = subprocess.check_output(["git", "show", "-s", "--format=%ct", revision],
                                 cwd=ROOT, env=env, text=True)
    cutoff = datetime.fromtimestamp(int(ts), UTC)
    clients = json.loads(subprocess.check_output(["git", "show", revision + ":" + CLIENTS],
                                                 cwd=ROOT, env=env))

    def records():
        with subprocess.Popen(
            ["git", "archive", "--format=tar", revision, "--", "data/candidates"],
            stdout=subprocess.PIPE, cwd=ROOT, env=env,
        ) as git:
            with tarfile.open(fileobj=git.stdout, mode="r|", bufsize=64 * 1024) as tar:
                for entry in tar:
                    p = Path(entry.name)
                    if entry.isfile() and p.name.startswith("0x") and p.suffix == ".json":
                        yield p.stem, json.load(tar.extractfile(entry))
            if git.wait():
                raise RuntimeError("candidate snapshot unavailable")

    return cutoff, clients, records()


def load_snapshot(key):
    if key == "checkout":
        cutoff = datetime.now(UTC)
        clients = json.loads((ROOT / CLIENTS).read_text(encoding="utf-8"))
        records = ((p.stem, json.loads(p.read_text(encoding="utf-8")))
                   for p in (ROOT / "data/candidates").glob("0x*.json"))
    else:
        cutoff, clients, records = _archived(CUTS[key])
    rows = []
    for wallet, row in records:
        if row.get("wallet", "").lower() != wallet.lower():
            raise ValueError("mismatched candidate file")
        candidate = profile(row, clients.get(wallet.lower(), {}), cutoff)
        if candidate:
            rows.append(candidate)
    if not rows:
        raise ValueError("no dated market profiles in snapshot")
    return cutoff, MarketIndex(rows)


def forecast(index, later, cutoff):
    """Score previously absent markets from a later scan, enforcing a 42-day embargo.

    The scanner can double its 21-day lookback for thin accounts. Use the
    training snapshot's date, never just the account's last activity. All
    wallets with qualifying later observations count, including misses.
    """
    totals = Counter()
    metrics = {name: Counter(hits=0, wallets_hit=0, abstained=0, selected=0)
               for name in ("weighted", "popular", "matched")}
    for future in later:
        prior = index.profiles.get(future.wallet)
        if not prior or len(prior.markets) < MIN_SHARED:
            continue
        if future.scanned < cutoff + timedelta(days=42):
            continue
        if not prior.client:
            continue
        targets = future.markets - prior.markets
        predictions = index.search(prior.wallet, limit=0)["markets"]
        totals.update(evaluated=1, new_markets=len(targets),
                      outside_catalog=len(targets - index.counts.keys()))
        for method, selected in predictions.items():
            k = len(targets.intersection(selected))
            metrics[method].update(hits=k, wallets_hit=int(k > 0), abstained=int(not selected),
                                   selected=len(selected))
    return {"max_per_wallet": MAX_MARKETS, **totals, "methods": metrics}


def shortlist(index, cutoff):
    """Replay every order-review seed before inspecting any later rulings."""
    from scripts.replay_behaviour_review import snapshot
    from src.behaviour_review import _blocked, _eligible

    revision = CUTS["dec09"]
    report = snapshot(revision)
    if datetime.fromisoformat(report["cutoff"]) != cutoff:
        raise ValueError("inconsistent review cutoff")
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")

    def archived(path):
        return json.loads(subprocess.check_output(["git", "show", revision + ":" + path],
                                                   cwd=ROOT, env=env))

    config = archived("config.json")
    excluded = _blocked(config, archived("data/casebook/latest.json"))
    excluded.update(archived("profile/backtest.json")["heldout_cohort"]["wallets"])
    eligible = {r["wallet"] for r in archived("data/roster/latest.json")["wallets"] if _eligible(r)}
    seeds = {row["wallet"] for row in report["review"]["leads"]}
    nominees = index.nominate(sorted(seeds), eligible - excluded)
    current = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    later = {w for w in current["known_self_wallets"]
             if (r := current["casebook_rulings"].get(w, {})).get("verdict") == "him"
             and datetime.fromisoformat(r["at"]) > cutoff} - set(report["anchors"])
    return {
        "seeds": sorted(seeds), "seeds_enrolled_later": sorted(seeds & later),
        "nominees": nominees,
        "added_enrolled_later": {name: sorted(set(peers.values()) & later)
                                 for name, peers in nominees.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", choices=[*CUTS, "checkout"], default="dec09")
    parser.add_argument("--seed", help="address with a scanner market profile")
    parser.add_argument("--validate", action="store_true",
                        help="compare the handover pair and test later market retrieval")
    args = parser.parse_args()
    if not (args.seed or args.validate):
        parser.error("supply --seed or --validate")
    start = time.monotonic()
    report = {"scope": "Research only. Similar markets may reflect common strategies or trends."}
    if args.validate:
        snapshots = {key: load_snapshot(key) for key in CUTS}
        report["pair"] = [{
            "snapshot": CUTS[key], "cutoff": cutoff.isoformat(),
            "forward": index.comparison(*PAIR), "reverse": index.comparison(*PAIR[::-1]),
        } for key, (cutoff, index) in snapshots.items()]
        cutoff, index = snapshots["oct27"]
        report["out_of_time"] = forecast(index, snapshots["dec09"][1].profiles.values(), cutoff)
        cutoff, index = snapshots["dec09"]
        report["dec09_order_review"] = shortlist(index, cutoff)
    if args.seed:
        if args.validate and args.snapshot in CUTS:
            cutoff, index = snapshots[args.snapshot]
        else:
            cutoff, index = load_snapshot(args.snapshot)
        if args.seed.lower() not in index.profiles:
            parser.error("no dated market scan for that address at this cutoff")
        report["search"] = {
            "snapshot": CUTS.get(args.snapshot, "checkout"), "cutoff": cutoff.isoformat(),
            "pool": len(index.profiles), **index.search(args.seed.lower()),
        }
    report["elapsed_seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
