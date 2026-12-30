"""Replay recorded Arbitrum burns, Iris messages, HyperEVM and HyperCore sends."""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import cctp_feed, circle_flows, route_index, settlement
from src import relay_watch as rw
from src.route_binding import transfer_binding

SAMPLES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "rotation"


def cases():
    with gzip.open(SAMPLES / "circle_credits.json.gz") as f:
        yield from json.load(f)
    for stem in ("direct_burn", "mixed_bridge", "two_payments", "forwarded_mint"):
        yield json.loads((SAMPLES / f"{stem}.json").read_text(encoding="utf-8"))


def inputs(case):
    """Independently reconstruct each source movement from the payment and burn logs."""
    arb = case["arbitrum"]
    iris = case["iris"]
    by_tx = {m["sourceTxHash"]: m for m in (iris if isinstance(iris, list) else [iris])}
    deposits = settlement.circle_deposits(rw.transfers(arb), arb)
    event, = (r for r in settlement.core_events(case["hyperevm"]) if r["direction"] == "in")
    event["hyperevm_ts_ms"] = 1000 * event["ts"]
    result = settlement.deposit(event, deposits, settlement._indexed(arb), lambda _, tx: by_tx.get(tx))
    if not result:
        raise ValueError("source, issuer and destination disagree")
    msg, _, _, detail = result
    tx = msg["source_tx_hash"]
    payment, = (r for r in rw.transfers(arb) if settlement._event(r) == detail["payment_event"])
    entry = {"id": detail["payment_event"], "chain": "arbitrum", "tx_hash": tx, "kind": "erc20",
             "src": payment["from"], "dst": payment["to"], "token_address": rw.USDC,
             "amount": payment["amount_usd"], "amount_usd": payment["amount_usd"], "ts": detail["payment_ts"]}
    decoded, = (m for m in route_index.decode_source_messages(by_tx[tx], tx, 3)
                if m["protocol_message_id"] == msg["protocol_message_id"])
    entry["route_decode"] = {**decoded, "transfer_binding": transfer_binding(entry)}
    send, = cctp_feed.parse_page([case["credit"]], circle_flows.FORWARDER, (), 0, evidence=True)
    return entry, event, send


def replay():
    records, events, sends = map(list, zip(*(inputs(c) for c in cases()), strict=True))
    # Each case supplies its own known sender. No simulated discovery claims.
    cluster = {r["src"] for r in records}
    now = max(s["time_ms"] for s in sends) + 5000
    report = route_index.index_routes(records, {}, events, cluster, ledger_sends=sends, now_ms=now)
    review = report["circle_review"]
    by_wallet = {}
    for row in review["source_credits"]:
        summary = by_wallet.setdefault(row["wallet"], {"credits": 0, "core_units": 0})
        summary["credits"] += 1
        summary["core_units"] += row["core_units"]
    return {"cases": len(records), "network_calls": 0, "coverage": review["coverage"],
            "credits_by_recipient": by_wallet, "ownership_validated": False,
            "forward_hash_only": sum(not r["route_decode"]["destination_tx"] for r in records)}


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
