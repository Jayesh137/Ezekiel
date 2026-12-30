#!/usr/bin/env python3
"""Audit archived provenance, without any network, alert or data writes.

Compare against the entry itself. For a second hop this is a conservative
test since the intermediary must have paid before the final credit. Cached
rows may aggregate more than one payment. We report mixed ranges separately.
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.trace import store  # noqa: E402


def _time(value):
    try:
        t = int(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return t if t > 0 else None


def audit(records):
    versions = Counter()
    unit_credits, missing_unit_ref = defaultdict(set), 0
    counts = {"accounts": len(records), "source_rows": 0, "unpriced_only": 0,
              "complete_despite_read_errors": 0, "unresolved_entry_time": 0,
              "missing_source_time": 0, "accounts_with_later_source": 0}
    for kind in ("hyperliquid_hop2", "first_gas", "other"):
        counts[kind] = {"rows": 0, "entirely_later": 0, "overlap_later": 0}
    for account, rec in records.items():
        versions[str(rec.get("resolver", "unknown"))] += 1
        if rec.get("complete") and rec.get("unreadable"):
            counts["complete_despite_read_errors"] += 1
        entries = defaultdict(set)
        for entry in rec.get("entries") or []:
            if entry.get("route") == "unit":
                if entry.get("ref") and entry.get("unit_ref") and entry.get("source_chain"):
                    key = (account, entry["source_chain"], entry["unit_ref"])
                    unit_credits[key].add(entry["ref"])
                else:
                    missing_unit_ref += 1
            if entry.get("ref"):
                entries[entry["ref"]].add(_time(entry.get("ts")))
        later = False
        for source in rec.get("sources") or []:
            counts["source_rows"] += 1
            if source.get("unvalued") and not source.get("usd"):
                counts["unpriced_only"] += 1
            if source.get("hop") == 2 and source.get("chain") == "hyperliquid":
                group = counts["hyperliquid_hop2"]
            elif source.get("kind") == "first_gas":
                group = counts["first_gas"]
            else:
                group = counts["other"]
            group["rows"] += 1
            times = entries.get(source.get("entry"), set())
            if len(times) != 1 or None in times:
                counts["unresolved_entry_time"] += 1
                continue
            cutoff, = times
            first, last = _time(source.get("first_ts")), _time(source.get("last_ts"))
            if first is None or last is None or first > last:
                counts["missing_source_time"] += 1
            elif first > cutoff:
                later = True
                group["entirely_later"] += 1
            elif last > cutoff:
                group["overlap_later"] += 1
        counts["accounts_with_later_source"] += int(later)
    reused = [k for k, refs in unit_credits.items() if len(refs) > 1]
    counts["unit"] = {"credits": sum(map(len, unit_credits.values())),
                      "unique_sources": len(unit_credits), "reused_sources": len(reused),
                      "accounts_with_reuse": len({k[0] for k in reused}),
                      "missing_reference": missing_unit_ref}
    counts["resolver_versions"] = dict(versions)
    return counts


def credit_controls(records, deposits):
    """Challenge the Bridge2 ledger join on separate stored pool observations."""
    from src.boundary import bridge2, provenance

    entries = defaultdict(list)
    for wallet, record in records.items():
        for e in record.get("entries") or []:
            if e.get("route") == "bridge2" and (ref := bridge2.transaction_reference(e.get("ref"))):
                entries[wallet.lower(), ref].append(e)
    pairs = []
    for d in deposits:
        ref = bridge2.transaction_reference(d.get("hash"))
        hits = entries.get((str(d.get("wallet")).lower(), ref), [])
        if len(hits) == 1:
            pairs.append((hits[0], {"ts": d["ts"], "usd": d["amount"], "ref": ref, "route": "bridge2"}))
    match = provenance.matches_payment
    lags = [e["ts"] - d["ts"] for e, d in pairs if match(e, d)]
    # Bound the quadratic control when running on a larger future archive.
    sample = pairs[:100]
    swaps = [(e, d) for e, _ in sample for _, d in sample if e["ref"].lower() != d["ref"]]
    return {"deposits": len(deposits), "matched": len(lags), "unique_reference_pairs": len(pairs),
            "same_second": lags.count(0), "lag_range_s": [min(lags), max(lags)] if lags else None,
            "late_pass": sum(match(e, dict(d, ts=e["ts"] + 1)) for e, d in pairs),
            "one_micro_more_pass": sum(match(e, dict(d, usd=round(d["usd"] + .000001, 6))) for e, d in pairs),
            "cross_tests": len(swaps), "cross_pass": sum(match(e, d) for e, d in swaps)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=Path, default=Path("data/provenance/accounts"))
    args = parser.parse_args(argv)
    if not args.accounts.is_dir():
        parser.error(f"unavailable archive {args.accounts}")
    records = store.load(args.accounts)
    if not records:
        parser.error("no account records to audit")
    report = audit(records)
    pool = args.accounts.parent / "bridge_deposits.json"
    if pool.is_file():
        report["bridge_controls"] = credit_controls(records, json.loads(pool.read_text(encoding="utf-8"))["deposits"])
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
