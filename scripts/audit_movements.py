"""Replay the previous amount-only return rule and compare exact credit references.

Run from the root with no arguments to use local transfers and the target ledger.
Optional --records takes a gzip-compressed records_by_wallet projection for
repeating this audit on the same machine. No provider reads, writes or alerts.
"""

import argparse
import gzip
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import correlator, movements, utils  # noqa: E402
from src.boundary import gaps, perimeter  # noqa: E402


def compare(records, ledger, anchors, owner, *, current=None):
    """Recreate the old input-order traversal, including its one-use restriction."""
    current = current or movements.reconcile_movements(records, ledger, anchors, {}, ledger_owner=owner)
    outbound = {m["id"]: m for m in current["movements"] if m["source"] == "l1_outbound"}
    exact = {k: m for k, m in outbound.items() if m.get("return_deposit_ref")}
    deposits = []
    for row in ledger:
        if row["delta"].get("type") == "deposit":
            usd = movements.positive_number(row["delta"].get("usdc"))
            if usd and row.get("time"):
                deposits.append((int(row["time"]) // 1000, usd, str(row.get("hash") or "").lower()))
    deposits.sort(key=lambda d: d[:2])
    taken, assigned, visited = set(), {}, set()
    for record in records:
        key = movements.event_identity(record)
        if key in visited or key not in outbound or record.get("spam"):
            continue
        visited.add(key)
        payment = outbound[key]
        if payment["route_resolved"] and key not in exact:
            continue
        for i, (ts, amount, ref) in enumerate(deposits):
            if ts > payment["ts"] + 45 * 86400:
                break
            if i in taken or ts <= payment["ts"] or abs(amount - payment["amount"]) > .02 * payment["amount"]:
                continue
            taken.add(i)
            assigned[key] = ref
            break

    reopened = [{"exit_id": k, "exit_ref": outbound[k]["ref"], "amount_usd": outbound[k]["amount"],
                 "destination": outbound[k]["destination"], "alternative_deposit": ref}
                for k, ref in assigned.items() if k not in exact]
    correct = sum(assigned.get(k) == r["return_deposit_ref"] for k, r in exact.items())
    unique = {r["return_deposit_ref"] for r in exact.values()}
    assert len(unique) == len(exact), "a ledger credit was consumed twice"
    return {"old": {"assigned": len(assigned), "correct_reference": correct,
                    "different_reference": len(assigned) - len(reopened) - correct,
                    "other_destination": len(reopened)},
            "exact": {"assigned": len(exact), "only_observed_credit": len(unique),
                      "previously_missed": len(set(exact) - set(assigned)),
                      "unpaired_deposits": len(deposits) - len(unique),
                      "gross_usd": round(sum(m["amount"] for m in exact.values()), 2)},
            "deposits": len(deposits), "reopened": reopened, "provider_calls": 0, "validated_ownership": False}


def audit(by_wallet, config, directory):
    owner = config["target_wallet"].lower()
    anchors = {owner} | {w.lower() for w in config.get("known_self_wallets") or []}
    if not anchors.issubset(by_wallet):
        raise ValueError("missing anchor buckets in transfer input")
    records = [r for w in sorted(anchors) for r in by_wallet[w]]
    ledger = utils.load_all_records(str(directory / "ledger"))
    now = correlator.collect_target_movements(owner, config=config, data_dir=directory, by_wallet=by_wallet)
    report = compare(records, ledger, anchors, owner, current=now)
    index = perimeter.Index(json.loads((directory / "perimeter/latest.json").read_text(encoding="utf-8")))
    threshold = (config.get("correlation") or {}).get("min_amount_usd", 100_000)
    exits = gaps.exits(now["movements"], index=index, classify_destination=correlator._destination_classifier(config),
                       min_amount=threshold)
    keys = {r["exit_id"] for r in report["reopened"]}
    restored = [x for x in exits if x["id"] in keys]
    report.update(coverage=now["coverage"], stored_anchor_buckets=len(anchors), ledger_rows=len(ledger),
                  eligible=len(exits), floor_usd=threshold, restored_eligible=len(restored),
                  restored_by_gap=dict(Counter(x["gap"] for x in restored)),
                  restored_gross_usd=round(sum(x["amount"] for x in restored), 2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, help="optional cached gzip JSON grouped by anchor")
    args = parser.parse_args()
    started = time.monotonic()
    config = utils.load_config()
    if args.records:
        with gzip.open(args.records, "rt", encoding="utf-8") as handle:
            rows = json.load(handle)
    else:
        rows = correlator.records_by_wallet([config["target_wallet"], *config.get("known_self_wallets", [])])
    report = audit(rows, config, utils.DATA_DIR)
    report.update(seconds=round(time.monotonic() - started, 3), cached=bool(args.records))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
