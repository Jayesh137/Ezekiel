# src/boundary/hyperevm.py
"""Where a credit through Circle's deposit wallet came from, read on HyperEVM.

A send from `0x6b9e7731…` on HyperCore is Circle's CoreDepositWallet crediting
an account. The USDC that paid for it moved on HyperEVM in the block the credit
landed in: from Circle's CctpForwarder when it arrived as a Circle message from
another chain — whose `MessageReceived`, in the same transaction, names the
source domain and sender — or from whichever HyperEVM address paid it in.
Measured 2026-10-06: the dry run's "unresolved" $15.3M account had deposited
its own HyperEVM USDC; the Arbitrum-only reader could never have said so.

`call(method, params)` is an EVM JSON-RPC call. In production it is
`sqd_call`: logs from SQD's keyless portal, blocks and receipts from the public
RPC. Etherscan dropped chain 999 from its free plan on 2026-12-01, and until
2026-12-17 provenance still asked it for every HyperEVM read. Each refusal was
retried as transient, so 31 of the 32 accounts resolved in a six-hour window
were cut short. Anything `call` raises is an EvmReadError here: a read that
failed is never "no deposit" (rule 5).
"""

from __future__ import annotations

import json
import time

from src.chain.events import failed_or_removed, position

USDC = "0xb88339cb7199b77e23db6e890353e22632ba630f"
DEPOSIT_WALLET = "0x6b9e773128f453f5c2c60935ee2de2cbc5390a24"
CCTP_FORWARDER = "0xb21d281dedb17ae5b501f6aa8256fe38c4e45757"
TOPIC_TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
SECONDS_PER_BLOCK = 0.9837          # measured over 2M blocks, 2026-10-06
SOLANA_DOMAIN = 5
BEFORE, AFTER = 5, 2                # blocks around the credit's own
SEARCH_READS = 4
CHAIN_ID = 999
# SQD's public portal serves HyperEVM keyless (dataset `hyperliquid-mainnet`).
# Measured 2026-12-17: a credit's log window reads in 0.4 s; a Transfer-to
# filter scans ~75,000 blocks a request (~0.6 s), ~55,000 with native transfers
# too, so 30 days (~2.6M blocks) is ~45 requests. Every page carries the first
# and last block it scanned, and a range past the portal's head answers 204.
SQD_PORTAL = "https://portal.sqd.dev/datasets/hyperliquid-mainnet"
SQD_TIMEOUT = (10, 60)
SQD_FAST_RETRIES = 5        # a 529 is retried after SQD_FAST_WAIT this often before retry-after
SQD_FAST_WAIT = 0.5         # a retry half a second later succeeds about half the time (Base, 2026-12-11)
SQD_MAX_OVERLOADS = 20        # 529s are routine (3-7 of 12 requests, 2026-12-17): the deadline decides
# The funders of a HyperEVM address are read nearest first, and the read stops
# at the first window holding one: the money that paid for a deposit usually
# arrives shortly before it. The widest window is 14 days, not provenance's 30:
# 30 days is ~48 requests (~40 s), over INBOUND_SECONDS, so it could never
# finish and would be retried every run for ever; 14 days is ~24 (~20 s).
INBOUND_WINDOWS_S = (6 * 3600, 3 * 86400, 14 * 86400)
INBOUND_SECONDS = 30.0
ESTIMATE_MARGIN = 0.02      # block-from-time estimates drift; read this much wider
ESTIMATE_PAD = 600


class EvmReadError(RuntimeError):
    """A HyperEVM read that returned no answer."""


def _call(call, method, params):
    try:
        return call(method, params)
    except Exception as exc:  # noqa: BLE001 - transport or rate limit: unreadable
        raise EvmReadError(f"{method}: {type(exc).__name__}: {exc}") from exc


def _int(value) -> int:
    s = str(value)
    return int(s[2:] or "0", 16) if s.lower().startswith("0x") else int(s)


def block_at(ts: int, *, call) -> int:
    """The HyperEVM block stamped `ts`: estimated from the head, then refined."""
    def ts_of(block):
        return _int((_call(call, "eth_getBlockByNumber", [hex(block), False]) or {})["timestamp"])
    head = _int(_call(call, "eth_blockNumber", []))
    block = head - int((ts_of(head) - ts) / SECONDS_PER_BLOCK)
    for _ in range(SEARCH_READS):
        gap = ts - ts_of(block)
        if abs(gap) <= 1:
            return block
        block += round(gap / SECONDS_PER_BLOCK)
    raise EvmReadError(f"no HyperEVM block found for {ts}")


def deposit_source(account: str, usd: float, ts: int, *, call) -> dict | None:
    """The payer behind one deposit-wallet credit, or None when not unique."""
    from src import circle_flows as cf
    from src import core_routes
    from src.chain.bridges import CCTP_DOMAINS

    account = (account or "").lower()
    block = block_at(int(ts), call=call)
    logs = _call(call, "eth_getLogs", [{
        "fromBlock": hex(block - BEFORE), "toBlock": hex(block + AFTER), "address": USDC,
        "topics": [TOPIC_TRANSFER, None, "0x" + "0" * 24 + DEPOSIT_WALLET[2:]]}])
    if not isinstance(logs, list):
        raise EvmReadError("HyperEVM transfer logs unavailable")
    units = round(float(usd) * 1_000_000)
    hits = [x for x in logs if not x.get("removed") and x.get("transactionHash")
            and str(x.get("address")).lower() == USDC and len(x.get("topics") or []) == 3
            and x["topics"][0].lower() == TOPIC_TRANSFER
            and x["topics"][2].lower() == "0x" + "0" * 24 + DEPOSIT_WALLET[2:]
            and _int(x.get("data") or "0x0") == units > 0]
    if len(hits) != 1:
        return None
    payer = "0x" + hits[0]["topics"][1][-40:].lower()
    tx = hits[0]["transactionHash"].lower()
    if payer == account and payer != CCTP_FORWARDER:
        return {"address": payer, "chain": "hyperevm", "kind": "hyperevm_payer", "tx_hash": tx,
                "basis": "same_address_amount_window"}
    receipt = _call(call, "eth_getTransactionReceipt", [tx])
    if not isinstance(receipt, dict) or not isinstance(receipt.get("logs"), list):
        raise EvmReadError("HyperEVM receipt unavailable")
    if (_int(receipt.get("status", 1)) != 1
            or str(receipt.get("transactionHash", tx)).lower() != tx):
        return None
    evidence = [x for x in receipt["logs"] if str(x.get("transactionHash")).lower() == tx
                and _int(x.get("blockNumber")) == _int(hits[0]["blockNumber"]) and not x.get("removed")]
    if payer != CCTP_FORWARDER:
        ref = core_routes.direct_credit(evidence, account, units)
        return ({"address": payer, "chain": "hyperevm", "kind": "hyperevm_payer",
                 "tx_hash": tx, "core_event_id": ref} if ref else None)
    messages = [m for m in (cf.decode_received(x) for x in evidence) if m]
    mine = [m for m in core_routes.bind(messages, evidence)
            if m.get("hl_account") == account and m.get("core_event_id")
            and round(m["core_usd"] * 1_000_000) == units]
    if len(mine) != 1:
        return None
    m = mine[0]
    solana = m["domain"] == SOLANA_DOMAIN
    return {"address": m["counterparty_raw"] if solana else m["message_sender"],
            "raw": m["counterparty_raw"], "chain": CCTP_DOMAINS.get(m["domain"], m["chain"]),
            "domain": m["domain"], "kind": "circle_message", "message_usd": m["amount_usd"],
            "core_event_id": m["core_event_id"], "protocol_message_id": m["protocol_message_id"],
            "tx_hash": m["tx_hash"]}


def _sqd_post(url: str, body: dict):
    import requests
    return requests.post(url, json=body, timeout=SQD_TIMEOUT)


def _retry_after(response) -> float:
    try:
        return max(1.0, min(30.0, float((getattr(response, "headers", {}) or {}).get("retry-after", 10))))
    except (TypeError, ValueError):
        return 10.0


def sqd_read(query: dict, from_block: int, to_block: int, *, post=None, sleep=time.sleep,
             clock=time.monotonic, deadline: float | None = None, portal=SQD_PORTAL) -> list[dict]:
    """Every block SQD returns for `query` over [from_block, to_block], read in
    full or not at all. A page that cannot be read, a portal still short of
    `to_block` (204), an overload that outlasts its retries or the deadline
    RAISES: a range read in part is never a range with nothing in it."""
    post = post or _sqd_post
    blocks, cur, fast, overloads = [], int(from_block), 0, 0
    while cur <= int(to_block):
        if deadline is not None and clock() >= deadline:
            raise EvmReadError(f"sqd read stopped at block {cur} of {to_block}: time budget spent")
        try:
            r = post(f"{portal}/stream",
                     {"type": "evm", **query, "fromBlock": cur, "toBlock": int(to_block)})
        except Exception as exc:  # noqa: BLE001 - transport: unreadable
            raise EvmReadError(f"sqd: {type(exc).__name__}: {exc}") from exc
        status = getattr(r, "status_code", None)
        if status == 529:
            overloads += 1
            if overloads > SQD_MAX_OVERLOADS:
                raise EvmReadError(f"sqd overloaded {overloads} times at block {cur}")
            fast += 1
            if fast <= SQD_FAST_RETRIES:
                sleep(SQD_FAST_WAIT)
            else:
                fast = 0
                sleep(_retry_after(r))
            continue
        fast = 0
        if status == 204:
            raise EvmReadError(f"sqd has not reached block {cur} yet")
        if status != 200:
            raise EvmReadError(f"sqd answered {status}: {str(getattr(r, 'text', ''))[:120]}")
        try:
            page = [json.loads(line) for line in r.text.splitlines() if line.strip()]
            last = max(int(b["header"]["number"]) for b in page) if page else None
        except (ValueError, TypeError, KeyError) as exc:
            raise EvmReadError(f"sqd page unreadable: {type(exc).__name__}: {exc}") from exc
        if last is None or last < cur:
            raise EvmReadError(f"sqd made no progress at block {cur}")
        blocks.extend(page)
        cur = last + 1
    return blocks


def _rpc_log(block: dict, log: dict) -> dict:
    """An SQD log in the JSON-RPC shape `deposit_source` reads."""
    index = log.get("logIndex")
    return {**log, "blockNumber": hex(int(block["header"]["number"])),
            "logIndex": hex(index) if isinstance(index, int) else index}


def sqd_call(rpc_call, *, post=None, sleep=time.sleep, clock=time.monotonic,
             deadline: float | None = None):
    """`call(method, params)` for chain 999: `eth_getLogs` from SQD's portal,
    every other method (blocks, receipts) from `rpc_call`, the public RPC. The
    public RPC answers about one getLogs a minute; SQD has no such limit."""
    def call(method, params):
        if method != "eth_getLogs":
            return rpc_call(method, params)
        q = params[0]
        selector = {}
        if q.get("address"):
            selector["address"] = [str(q["address"]).lower()]
        for i, topic in enumerate(q.get("topics") or []):
            if topic:
                selector[f"topic{i}"] = [str(topic).lower()]
        query = {"fields": {"block": {"number": True, "timestamp": True},
                            "log": {"address": True, "topics": True, "data": True,
                                    "transactionHash": True, "logIndex": True}},
                 "logs": [selector]}
        blocks = sqd_read(query, _int(q["fromBlock"]), _int(q["toBlock"]), post=post,
                          sleep=sleep, clock=clock, deadline=deadline)
        return [_rpc_log(b, log) for b in blocks for log in b.get("logs") or []]
    return call


def _anchor(ts: int, *, call) -> tuple[int, int, int]:
    """(head, block, its time) for the block nearest `ts`: estimated from the
    head, then refined like `block_at`. Unlike `block_at` it keeps the nearest
    block it found when the search does not settle within a second; the caller
    reads with a margin, so near is enough."""
    def ts_of(block):
        return _int((_call(call, "eth_getBlockByNumber", [hex(block), False]) or {})["timestamp"])
    head = _int(_call(call, "eth_blockNumber", []))
    block, block_ts = head, ts_of(head)
    for _ in range(SEARCH_READS + 1):
        gap = ts - block_ts
        if abs(gap) <= 1:
            break
        block = min(head, max(0, block + round(gap / SECONDS_PER_BLOCK)))
        block_ts = ts_of(block)
    return head, block, block_ts


def _rows_of(blocks, address: str, topic: str, a: int, b: int) -> list[dict]:
    """Value into `address` in SQD blocks stamped [a, b]."""
    out = []
    for blk in blocks:
        ts = int(blk["header"].get("timestamp") or 0)
        if not a <= ts <= b:
            continue
        for log in blk.get("logs") or []:
            topics = log.get("topics") or []
            if (len(topics) != 3 or topics[0].lower() != TOPIC_TRANSFER or topics[2].lower() != topic
                    or failed_or_removed(log) or not log.get("transactionHash")):
                continue                              # 4 topics: an NFT, not value
            token = (log.get("address") or "").lower()
            value = _int(log.get("data") or "0x0")
            if not 0 < value < 2 ** 256 or not token:
                continue
            units = value / 1e6 if token == USDC else None
            out.append({"from": "0x" + topics[1][-40:].lower(),
                        "usd": units, "funding_usd": units, "ts": ts,
                        "log_index": position(log.get("logIndex")),
                        "chain": "hyperevm", "token": token,
                        "symbol": "USDC" if token == USDC else None,
                        "tx_hash": (log.get("transactionHash") or "").lower(),
                        "from_is_contract": False, "from_is_scam": False})
        for tx in blk.get("transactions") or []:
            if ((tx.get("to") or "").lower() != address or tx.get("status") not in (1, "0x1")
                    or failed_or_removed(tx) or _int(tx.get("value") or "0x0") <= 0):
                continue
            out.append({"from": (tx.get("from") or "").lower(), "usd": None, "ts": ts,
                        "chain": "hyperevm", "token": "native", "symbol": "HYPE",
                        "tx_hash": (tx.get("hash") or "").lower(),
                        "from_is_contract": False, "from_is_scam": False})
    return out


def _gaps(a: int, b: int, covered) -> list[tuple[int, int]]:
    """The parts of [a, b] (whole seconds) no interval in `covered` holds."""
    out, at = [], a
    for lo, hi in sorted((lo, hi) for lo, hi, _rows in covered):
        if hi < at or lo > b:
            continue
        if lo > at:
            out.append((at, lo - 1))
        at = max(at, hi + 1)
        if at > b:
            break
    if at <= b:
        out.append((at, b))
    return out


def inbound_transfers(address: str, *, since_ts: int, until_ts: int, call, post=None,
                      sleep=time.sleep, clock=time.monotonic, deadline: float | None = None,
                      found=None, cache: dict | None = None) -> list[dict]:
    """Value INTO `address` on HyperEVM in [since_ts, until_ts], newest first.

    ERC-20 transfers and native HYPE, read from SQD nearest first in widening
    windows (`INBOUND_WINDOWS_S`). It stops after the first window where
    `found(rows)` holds (by default: any row), so the answer is the nearest
    funding, not the whole look-back. Block bounds are estimated from the
    deposit's own block over `call` and read wider; rows are kept by their
    block's own time. `cache` (one per run) keeps every span already read in
    full for an address, so the credits of one account, read before each of
    them, read only what the earlier reads did not. Native USDC is valued by its
    contract (rule 2); every other token, and HYPE, stays unvalued (rule 6). Any
    read that fails RAISES (rule 5), and only a span read in full is cached."""
    address = (address or "").lower()
    found = found or bool
    stop = clock() + INBOUND_SECONDS
    deadline = stop if deadline is None else min(deadline, stop)
    covered = (cache if cache is not None else {}).setdefault(address, [])
    topic = "0x" + "0" * 24 + address[2:]
    query = {"fields": {"block": {"number": True, "timestamp": True},
                        "log": {"address": True, "topics": True, "data": True,
                                "transactionHash": True, "logIndex": True},
                        "transaction": {"from": True, "to": True, "value": True, "hash": True,
                                        "status": True}},
             "logs": [{"topic0": [TOPIC_TRANSFER], "topic2": [topic]}],
             "transactions": [{"to": [address]}]}
    anchored = []

    def block_for(ts: int, wider: int) -> int:
        # Sized from the deposit's own block, so the margin grows with the
        # window, never with the deposit's age: estimated from the head, a
        # year-old deposit read ~600K blocks too wide on each side (2026-12-17).
        if not anchored:
            anchored.append(_anchor(int(until_ts), call=call))
        head, anchor, anchor_ts = anchored[0]
        back = (anchor_ts - ts) / SECONDS_PER_BLOCK
        return min(head, max(0, anchor - int(back) + wider * (int(abs(back) * ESTIMATE_MARGIN)
                                                              + ESTIMATE_PAD)))

    def span(a: int, b: int) -> list[dict]:
        for g1, g2 in _gaps(a, b, covered):
            first, last = block_for(g1, -1), block_for(g2, 1)
            blocks = (sqd_read(query, first, last, post=post, sleep=sleep, clock=clock,
                               deadline=deadline) if first <= last else [])
            covered.append((g1, g2, _rows_of(blocks, address, topic, g1, g2)))
        seen, rows = set(), []
        for lo, hi, held in covered:
            if hi < a or lo > b:
                continue
            for r in held:
                key = (r["tx_hash"], r.get("log_index"), r["from"], r["token"], r["usd"], r["ts"])
                if a <= r["ts"] <= b and key not in seen:
                    seen.add(key)
                    rows.append(r)
        return rows

    out, b = [], int(until_ts)
    for width in INBOUND_WINDOWS_S:
        a = max(int(since_ts), int(until_ts) - width)
        if a <= b:
            out += span(a, b)
        b = a - 1
        if found(out) or a <= int(since_ts):
            break
    return sorted(out, key=lambda t: -t["ts"])
