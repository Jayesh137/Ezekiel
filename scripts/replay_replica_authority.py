"""Read-only authority audit of archived Hyperliquid commands and role observations."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.sweep_replica_actions import stored_history
from src import replica_authority, replica_sweep
from src.utils import DATA_DIR, load_config


def _latest(name):
    return json.loads((DATA_DIR / name / "latest.json").read_text(encoding="utf-8"))


def replay(as_of_ms=None, *, all_archived=False):
    config = load_config()
    users = replica_sweep.world_users(config, _latest("perimeter"), _latest("roster"))
    if all_archived:
        users = sorted(d.name for d in (DATA_DIR / "actions").glob("0x*") if d.is_dir())
    saved, identity = _latest("replica"), _latest("identity")
    if as_of_ms is None:
        as_of_ms = max(int(datetime.fromisoformat(_latest(name)["computed_at"]).timestamp() * 1000)
                       for name in ("roster", "replica", "identity"))
    histories = {}
    for wallet in users:
        histories[wallet] = []
        stored_history(wallet, authority_copies=histories[wallet])
    return replica_authority.review(
        histories, anchors=replica_sweep.cluster_of(config), as_of_ms=as_of_ms,
        owner_readings=saved["agent_owner_readings"], identities=identity["identities"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of-ms", type=int, help="Event-time cutoff in milliseconds")
    parser.add_argument("--all-archived", action="store_true", help="Include former watch addresses")
    parser.add_argument("--details", action="store_true", help="Include dated witnesses and references")
    args = parser.parse_args()
    result = replay(args.as_of_ms, all_archived=args.all_archived)
    if not args.details:
        from collections import Counter

        intervals = result.pop("intervals")
        result["displayed_end_reasons"] = dict(Counter(r["end_reason"] or "unknown" for r in intervals))
        result["displayed_matching_roles"] = sum("role_observation" in r for r in intervals)
    print(json.dumps(result, indent=2))
