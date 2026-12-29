"""Check withdrawal endpoints from an isolated export. Offline, no operational writes.

The directory contains anchor-observations/<wallet>-0-<end_ms>.json.gz (ledger
lists), anchor-receipts/<tx>.json.gz (receipt under 'receipt') and optional
missing-windows/<tx>-arb.json (header, matching logs and scan coverage).
Only a matching event and transfer substantiate a supplemental endpoint.
No inference of subsequent activity, control or identity is made.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import movements  # noqa: E402
from src.boundary import bridge2 as b  # noqa: E402
from src.trace import hl_ledger  # noqa: E402

OLD_BRIDGE = "0xc67e9efdb8a66a4b91b1f3731c75f500130373a4"
USDC_E = "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8"
OLD_TOPIC = "0x10bbab89640b970dc9812da9ec3776047a5f2d03f488d141fb0e5cfd026f18e7"


def observed(debit, receipt, *, header=None):
    """Check status for receipts, or block membership for canonical log replays."""
    try:
        if header is None:
            if int(receipt["status"], 16) != 1:
                return None
            block, number = receipt["blockHash"], receipt["blockNumber"]
        else:
            block, number = header["hash"], header["number"]
        tx, account = debit["hash"], debit["wallet"]
        if not b.transaction_reference(tx) or not b.transaction_reference(block) or int(number, 16) <= 0:
            return None
        if header is None and receipt["transactionHash"] != tx:
            return None
        logs = receipt["logs"]
        if not logs or any(log.get("removed") or log["transactionHash"] != tx or log["blockHash"] != block
                           or log["blockNumber"] != number for log in logs):
            return None
        timestamp = int(header["timestamp"] if header else logs[0]["blockTimestamp"], 16)
        delay = debit["ts"] - timestamp
        # The Arbitrum eth_getLogs response can report 0x0 even on a
        # historical block. Only the separately bound header can fill it.
        allowed_times = {timestamp, 0} if header else {timestamp}
        if timestamp <= 0 or not 0 <= delay <= b.LEDGER_LAG_S or any(
                "blockTimestamp" in log and int(log["blockTimestamp"], 16) not in allowed_times for log in logs):
            return None
        amount = b.usdc(debit["amount"], ledger=True)
        if not amount:
            return None
        units = int(amount * 1_000_000)
        if debit["nonce"] == 0:
            # Legacy receipts show a transfer to the withdrawing address.
            # Do not project these events into the modern nonce index.
            bridge, token, dest, kind = OLD_BRIDGE, USDC_E, account, "legacy_usdc_e"
            event, = [log for log in logs if log["address"] == bridge and log["topics"] == [OLD_TOPIC]]
            if not event["data"].startswith(b.topic_address(account) + f"{units:064x}"):
                return None
        else:
            bridge, token, kind = b.BRIDGE, b.USDC, "bridge2"
            event, = [log for log in logs if log["address"] == bridge
                      and log["topics"] == [b.TOPIC_FINALIZED_WITHDRAWAL, b.topic_address(account)]]
            w = b.decode_withdrawal(event)
            if (not w or len(event["data"]) != 258 or w["nonce"] != debit["nonce"]
                    or int(event["data"][66:130], 16) != units):
                return None
            dest = w["destination"]
        transfer, = [log for log in logs if log["address"] == token
                     and log["topics"] == [b.TOPIC_TRANSFER, b.topic_address(bridge), b.topic_address(dest)]
                     and log["data"] == f"0x{units:064x}"]
        payment, finalized = int(transfer["logIndex"], 16), int(event["logIndex"], 16)
        if not 0 <= payment < finalized:
            return None
        return {"kind": kind, "destination": dest, "block": int(number, 16), "block_hash": block,
                "payment_log": payment, "event_log": finalized, "delay_seconds": delay}
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
        return None


def _zip(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def audit(root, index, anchors, end_ms):
    rows, empty, total, gaps = [], [], Counter(), Decimal()
    for wallet in sorted(anchors):
        ledger = _zip(root / "anchor-observations" / f"{wallet}-0-{end_ms}.json.gz")
        if not isinstance(ledger, list) or any(row["time"] > end_ms for row in ledger):
            raise ValueError(f"bad ledger or post-cutoff data for {wallet}")
        if not ledger:
            empty.append(wallet)
        total["ledger_rows"] += len(ledger)
        total["deposits"] += len(hl_ledger.bridge_deposits(ledger))
        for d in hl_ledger.exits(ledger, wallet):
            if d["via"] != "withdraw":
                total["system_sends"] += 1
                continue
            tx = d["hash"]
            d["wallet"] = wallet
            row = movements._withdrawal(index, d, tx, wallet, d["amount"], d["ts"])
            proof = None
            if row and all(row.get(k) for k in ("user", "tx_hash", "usd", "ts")):
                proof = {"kind": "stored_index", "destination": row["destination"], "delay_seconds": d["ts"] - row["ts"]}
            else:
                gaps += Decimal(str(d["amount"]))
                path = root / "anchor-receipts" / f"{tx}.json.gz"
                if path.is_file():
                    proof = observed(d, _zip(path)["receipt"])
            # A separate block read can also check an existing receipt.
            fallback = root / "missing-windows" / f"{tx}-arb.json"
            if fallback.is_file():
                window = json.loads(fallback.read_text(encoding="utf-8"))
                independent = observed(d, window, header=window["block"])
                if not independent or (proof and independent["destination"] != proof["destination"]):
                    raise ValueError(f"inconsistent payment evidence for {tx}")
                proof = proof or {**independent, "kind": "bridge2_block_logs"}
                if window.get("complete") and not window.get("error") and window.get("following") == []:
                    duration = int(window["end"]["timestamp"], 16) - int(window["block"]["timestamp"], 16)
                    if duration >= 3600:
                        proof["reported_empty_usdc_window_s"] = duration
            proof = proof or {"kind": "unresolved"}
            total[proof["kind"]] += 1
            total["same_address"] += int(proof.get("destination") == wallet)
            rows.append({**d, **proof})
    return {"anchors": len(anchors), "empty_ledger_responses": empty, "end_ms": end_ms,
            "counts": dict(total), "withdrawals": len(rows), "outside_index_usdc": str(gaps),
            "ownership_verified": False, "provider_calls": 0, "observations": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--end-ms", type=int, default=1797983999999)
    parser.add_argument("--index", type=Path, default=Path("data/boundary/latest.json"))
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    addresses = {cfg["target_wallet"].lower(), *(a.lower() for a in cfg.get("known_self_wallets", []))}
    index = json.loads(args.index.read_text(encoding="utf-8"))["core_withdrawals"]
    print(json.dumps(audit(args.directory, index, addresses, args.end_ms), indent=2))


if __name__ == "__main__":
    main()
