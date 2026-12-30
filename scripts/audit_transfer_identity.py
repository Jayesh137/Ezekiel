"""Replay indexed ERC-20 legs with their log positions hidden, completely offline.

Run from the root with no arguments for Base and Optimism. Each input directory
is one chain. Memory is linear in its usable, distinct logs. Raw integer values
were not archived on older days. Re-encode each transaction's scaled amounts at
one common precision so the comparison reflects *observed* amount equality.
"""
import argparse
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chain.collect import TRANSFERS_DIR, decode_records, normalise_row, substrate_files
from src.chain.events import stored_log_index
from src.chain.pagination import walk_blocks


def _masked(tx, group):
    amounts = [Decimal(str(row[3])) for row in group]
    scale = max(0, max(-n.as_tuple().exponent for n in amounts))
    return [{"hash": tx, "transactionIndex": "7", "from": src, "to": dst, "contractAddress": token,
             "tokenDecimal": str(scale), "value": str(int(n.scaleb(scale))), "tokenSymbol": "SAMPLE",
             "blockNumber": "1", "timeStamp": "1"}
            for (src, dst, token, _), n in zip(group, amounts, strict=True)]


def _replay(raw, chain):
    rows = walk_blocks(lambda *_: raw, 0, page_size=len(raw) + 1).rows
    return {record["id"] for row in rows
            if (record := normalise_row(row, chain, "erc20", lambda *_: None))}


def audit(directory):
    paths = substrate_files(directory)
    if not paths:
        raise ValueError(f"no stored transfers in {directory}")
    grouped = defaultdict(dict)
    invalid, repeated, conflicted = 0, 0, set()
    for path in paths:
        for rec in decode_records(path):
            if rec.get("kind") != "erc20" or rec.get("spam"):
                continue
            index = stored_log_index(rec)
            if index is None:
                invalid += 1
                continue
            tx = rec["tx_hash"].lower()
            item = (rec["src"].lower(), rec["dst"].lower(), rec["token_address"], rec["amount"])
            if index in grouped[tx]:
                if grouped[tx][index] != item:
                    conflicted.add(tx)
                else:
                    repeated += 1
            grouped[tx][index] = item
    for tx in conflicted:
        del grouped[tx]
    report = dict(files=len(paths), unknown_index_rows=invalid, repeated_rows=repeated,
                  conflicting_transactions=len(conflicted), indexed_events=sum(map(len, grouped.values())),
                  wallet_transactions=0, observations=0, identical_repeats=0, old_retained=0,
                  new_retained=0, lost_distinguishable=0, order_and_overlap_stable=True)
    chain = {"name": directory.name, "chain_id": 0, "native": "ETH"}
    for tx, events in grouped.items():
        if len(events) < 2:
            continue
        wallets = defaultdict(list)
        for item in events.values():
            for address in {item[0], item[1]}:
                wallets[address].append(item)
        for group in wallets.values():
            if len(group) < 2:
                continue
            raw = _masked(tx, group)
            observed = _replay(raw, chain)
            if observed != _replay(list(reversed(raw)) + raw, chain):
                report["order_and_overlap_stable"] = False
            distinguishable = len(set(group))
            report["wallet_transactions"] += 1
            report["observations"] += len(group)
            report["identical_repeats"] += len(group) - distinguishable
            # The former unindexed identity was just the transaction hash.
            report["old_retained"] += len({r["hash"] for r in raw})
            report["new_retained"] += len(observed)
            report["lost_distinguishable"] += distinguishable - len(observed)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="*",
                        default=[Path(TRANSFERS_DIR) / name for name in ("base", "optimism")])
    args = parser.parse_args()
    reports = {str(directory): audit(directory) for directory in args.directories}
    print(json.dumps(reports, indent=2))
    return int(any(r["lost_distinguishable"] or not r["order_and_overlap_stable"] for r in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
