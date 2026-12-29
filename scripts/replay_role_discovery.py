"""Offline role coverage audit and fixed-worklist scheduler comparison."""

import json
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import check_identity as ci


def simulate(ordered, identities, start, *, fair, runs=672):
    """Assume a successful run every 30 min with unchanged addresses and priority.

    Simulated reads update clocks only. Neither policy gets hypothetical role
    outcomes, inverse leads or extra capacity.
    """
    rows = dict(identities)
    cold, seen, measurements = [], set(), {}
    initial = set(ordered) - rows.keys()
    for i in range(runs):
        now = start + timedelta(minutes=30 * i)
        if fair:
            todo, cold = ci.select_due(ordered, rows, now, cold)
        else:
            todo = []
            for w in ordered:
                if ci._stale(rows.get(w), now):
                    todo.append(w)
                    if len(todo) == ci.MAX_OTHERS:
                        break
        seen.update(todo)
        for w in todo:
            rows[w] = {"checked_at": now.isoformat(), "total_value": None}
        if i + 1 in (48, 336, runs):
            measurements[i + 1] = {"unique": len(seen), "first_reads": len(seen & initial),
                                   "untouched": len(ordered) - len(seen)}
    return measurements


def audit():
    config = ci.load_config()
    snapshot = ci._doc(ci.IDENTITY_DIR / "latest.json")
    identities = snapshot["identities"]
    roster = ci._doc(ci.DATA_DIR / "roster" / "latest.json")
    tiers = {r["wallet"]: r["tier"] for r in roster["wallets"]}
    surface = ci._doc(ci.DATA_DIR / "hl_surface" / "latest.json")
    subs = surface["subaccounts"]
    start = max(ci._stamp(x["computed_at"]) for x in (snapshot, roster, surface))
    start = max(start, *(ci._stamp(i.get("role_attempted_at", i.get("checked_at"))) or start
                         for i in identities.values()))
    ordered = ci.candidates(config)
    review = ci.role_review(identities, tiers, config, subs, start)
    masters = {a: row["master"] for a, row in identities.items() if row.get("master")}
    return {"as_of": start.isoformat(), "anchors": len(ci.cluster(config)),
            "eligible": len(ordered), "unseen": len(set(ordered) - identities.keys()),
            "due_existing": sum(w in identities and ci._stale(identities[w], start) for w in ordered),
            "subaccount_edges": len(masters), "masters": len(set(masters.values())),
            "masters_outside_roster": len(set(masters.values()) - tiers.keys()),
            "absent_from_enumeration": len(masters.keys() - subs.keys()),
            "conflicting_masters": sum(masters[w] != subs[w]["master"] for w in masters.keys() & subs.keys()),
            "review": review["counts"], "follow_up_due": len(review["follow_up"]),
            "simulation": {name: simulate(ordered, identities, start, fair=fair)
                           for name, fair in (("fixed_prefix", False), ("rotating", True))},
            "limits": "Current config and saved observations. Simulated scheduling coverage only. "
                      "Assumes every read succeeds. No ownership labels or live requests."}


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
