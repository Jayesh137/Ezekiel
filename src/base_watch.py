"""His wallets on Base, read from SQD's keyless base-mainnet portal. Pure.

Base became unreadable to this project in steps: Etherscan's free plan never
served it, and Blockscout's Base host answers 403 to every client (measured
2026-12-08), so the substrate's Base files stop at 2026-10-06 and nothing read
his Base activity for two months while he moved money there (P160F, F078).
SQD's portal serves Base's logs and transactions filtered server-side.

Two readings come out of one walk (scripts/check_base.py, watch.yml):

- `records`: every transfer and native payment touching his wallets, in the
  substrate's own record shape and ids (`base:<tx>:erc20:<logIndex>`,
  `base:<tx>:native:0`), so the close watch reads them beside the substrate
  (contacts, new payees, the seen set) and a record the substrate also holds
  is the same record;
- the relay join, the Arbitrum relay tripwire's template on Base: his USDC to
  an address, then a Circle burn to HyperCore by that address within a day.
  `DepositForBurn` indexes its depositor (topic2), so the burns read are only
  those of his wallets and of addresses he paid in the last day.

Priced by contract only (rule 2): a stablecoin whose contract is the registry's
canonical one for Base reads at par; everything else is unpriced, never zero.
"""

from __future__ import annotations

from datetime import UTC, datetime

from src import relay_watch as rw

CHAIN = "base"
CHAIN_ID = 8453
TOKEN_MESSENGER_V2 = rw.TOKEN_MESSENGER_V2     # the same CREATE2 address on Base (burns read there 2026-12-11)
# A payment opens a relay window for a day, on timestamps: Base's block time
# fell from 2 s to 0.2 s inside the backlog this reads.
LOOKBACK_SECONDS = 86_400
STABLE_DECIMALS = 6


def _low(value) -> str:
    return str(value or "").strip().lower()


def _addr(topic) -> str:
    t = _low(topic)
    return "0x" + t[-40:] if len(t) >= 42 else ""


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        text = str(value)
        return int(text, 16) if text.startswith("0x") else int(text)
    except (TypeError, ValueError):
        return None


def day(ts) -> str | None:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")


def _iso(ts) -> str | None:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def _record(kind, tx, index, number, ts, src, dst, **rest) -> dict:
    return {"id": f"{CHAIN}:{tx}:{kind}:{index}", "chain": CHAIN, "chain_id": CHAIN_ID,
            "block": number, "ts": ts, "timestamp": _iso(ts), "tx_hash": tx, "src": src, "dst": dst,
            "kind": kind, "spam": False, "spam_reason": None, **rest}


def records(block: dict, his: set, stables: dict) -> list[dict]:
    """One SQD block's transfers and native payments touching `his`.

    `stables`: {contract: symbol} of the canonical stablecoins on Base. A
    transfer of nothing is an address-poisoning spoof (three of five "payments"
    of his in six days on Arbitrum were): kept, marked spam.
    """
    header = block.get("header") or {}
    number, ts = _int(header.get("number")), _int(header.get("timestamp"))
    his = {_low(a) for a in his}
    out = []
    for log in block.get("logs") or []:
        if log.get("removed"):
            continue
        topics = [_low(t) for t in log.get("topics") or []]
        if len(topics) != 3 or topics[0] != rw.TRANSFER:      # 4 topics is an NFT
            continue
        src, dst = _addr(topics[1]), _addr(topics[2])
        if not src or not dst or src == dst or not ({src, dst} & his):
            continue
        token = _low(log.get("address"))
        raw = _int(log.get("data") or "0x0")
        if raw is None:
            continue
        tx = _low(log.get("transactionHash"))
        symbol = stables.get(token)
        if symbol:
            amount = raw / 10 ** STABLE_DECIMALS
            priced = {"asset": symbol, "amount": amount, "amount_usd": amount,
                      "value_basis": "par_contract"}
        else:
            priced = {"asset": token, "amount": None, "amount_raw": str(raw), "amount_usd": None,
                      "value_basis": "unpriced"}
        row = _record("erc20", tx, _int(log.get("logIndex")), number, ts, src, dst,
                      token_address=token, **priced)
        if raw == 0:
            row.update(spam=True, spam_reason="zero_amount")
        out.append(row)
    for t in block.get("transactions") or []:
        src, dst = _low(t.get("from")), _low(t.get("to"))
        value = _int(t.get("value") or "0x0") or 0
        if not dst or src == dst or value <= 0 or _int(t.get("status")) != 1 or not ({src, dst} & his):
            continue
        out.append(_record("native", _low(t.get("hash")), 0, number, ts, src, dst,
                           asset="ETH", token_address=None, amount=value / 1e18, amount_usd=None,
                           value_basis="price_unavailable"))
    return out


def payments(rows: list[dict], his: set) -> list[dict]:
    """His USDC payments, in the relay tripwire's row shape. Dust moves nothing."""
    his = {_low(a) for a in his}
    return [{"from": r["src"], "to": r["dst"], "amount_usd": r["amount_usd"],
             "tx_hash": r["tx_hash"], "block": r["block"], "ts": r["ts"],
             "log_index": int(r["id"].rsplit(":", 1)[1] or 0)}
            for r in rows
            if (r.get("src") in his and r.get("kind") == "erc20" and not r.get("spam")
                and r.get("value_basis") == "par_contract" and r.get("token_address") == rw.BASE_USDC
                and float(r.get("amount_usd") or 0) >= rw.MIN_PAYMENT_USD)]


def open_windows(previous: dict, new_payments: list[dict], *, his: set, now_ts: int | None = None,
                 lookback: int = LOOKBACK_SECONDS) -> dict[str, int]:
    """{address: until_ts}: the addresses whose burns this watch reads, each for
    a day after his last payment to it. A wallet of his paying another is not a relay."""
    his = {_low(a) for a in his}
    out = {a: int(u) for a, u in (previous or {}).items()}
    for p in new_payments:
        if p["to"] in his or not isinstance(p.get("ts"), int):
            continue
        out[p["to"]] = max(out.get(p["to"], 0), p["ts"] + lookback)
    if now_ts is not None:
        out = {a: u for a, u in out.items() if u >= now_ts}
    return out


def judge(burn_logs: list[dict], his_payments: list[dict], *, index, cluster: set,
          is_contract=None, allocations=None) -> list[dict]:
    """The relay tripwire's judgement on Base, on timestamps. `burn_logs` are
    raw DepositForBurn logs each carrying the `ts` of its block."""
    rows = []
    for log in burn_logs:
        decoded = rw.burns([log], usdc=rw.BASE_USDC)
        if decoded:
            rows.append({**decoded[0], "ts": log.get("ts")})
    deposits = rw.deposits([], [], rows)
    by_tx = {(r["tx_hash"], r["log_index"]): r for r in rows}
    for d in deposits:
        d["ts"] = by_tx[(d["tx_hash"], d["log_index"])]["ts"]
    judged = rw.judge(deposits, his_payments, index=index, cluster=cluster, is_contract=is_contract,
                      axis="ts", per_second=1.0, lookback_blocks=LOOKBACK_SECONDS, allocations=allocations)
    return [{**r, "chain": CHAIN} for r in judged]
