#!/usr/bin/env python3
"""Walk Circle's MessageTransmitterV2 logs on HyperEVM and check both ends.

See src/circle_flows.py for what the events carry and the tripwires they feed.

Two sources. With an Etherscan key (CI has one) the walk reads HyperEVM's logs
through Etherscan V2 (chainid 999) in wide chunks. Without one it falls back to
the public HyperEVM RPC, which caps eth_getLogs at 1,000 blocks and allows about
one call a minute, so that walk is paced and backs off. Both resume from a
stored block cursor, and a range that could not be read stops the walk rather
than being skipped — a skipped window is a hole that reads exactly like a quiet
hour (rule 5). Runs in watch.yml.

Single writer: data/circle_flows/.
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import circle_flows as cf
from src import core_routes, utils
from src.utils import load_config, save_latest

RPC_URL = "https://rpc.hyperliquid.xyz/evm"
WINDOW_BLOCKS = 1_000
# The first run starts at the present: the public RPC allows about one
# getLogs a minute (measured 2026-09-17), so a day of backfill would never
# catch up, and what this feed is FOR is the next transfer, not last week's.
FIRST_RUN_BLOCKS = 1_000
MAX_WINDOWS = 40
# Etherscan V2 serves HyperEVM (chainid 999) with the key CI already holds and
# takes wide ranges: ~4,500 Circle deposits a day, so a 5,000-block chunk
# (~1.4h) stays far under its 1,000-row page.
HYPEREVM_CHAIN_ID = 999
ETHERSCAN_CHUNK_BLOCKS = 5_000
ETHERSCAN_PAGE = 1_000
ETHERSCAN_MAX_PAGES = 10
MAX_CHUNKS = 30
READ_SECONDS = 120.0
PACE_SECONDS = 0.35
# SQD's public portal serves HyperEVM keyless (dataset `hyperliquid-mainnet`),
# filtered by address and topic over wide ranges. Measured 2026-12-08: the
# week-long gap Etherscan's refusal left (from block 52,719,995) came back
# 214K blocks and 44,932 Circle logs in 3 requests, 3.4 s, before a 529.
SQD_PORTAL = "https://portal.sqd.dev/datasets/hyperliquid-mainnet"
SQD_TIMEOUT = (10, 90)
SQD_MAX_REQUESTS = 40
SQD_MAX_OVERLOADS = 6
SQD_MIN_NARROW_BLOCKS = 2_000
KEEP_FINDINGS = 200
KEEP_ALERTED = 2_000
# A forwarder-burned withdrawal whose withdrawer could not be read is held and
# retried; past this many runs it is judged as unresolved rather than dropped.
HOLD_RUNS = 12
# The USDC system address's ledger runs at ~1,140 rows an hour (24,000 rows
# spanned 21.1 h, measured 2026-12-08). It is read from the oldest burn being
# judged to the present - never from a fixed look-back: a 36 h look-back capped at
# 8 pages covered 36 h -> 22 h ago and never reached the burns it judged (all 9
# stored "unattributed" findings were his own sends). Burns older than
# RECENT_LEDGER_HOURS (a catch-up) are settled from HIS accounts' own ledgers.
SYSTEM_LEDGER_HOURS = 36.0
LEDGER_ROWS_PER_HOUR = 1_140
RECENT_LEDGER_HOURS = 6.0
# A burn without a HyperEVM time (none since 2026-12-08: every source gives one)
# is taken to be this recent.
UNTIMED_LOOKBACK_HOURS = 2.0
OWN_LEDGER_PAGES = 4
# One-page system-ledger reads at the time of an old burn that paid his address
# without a matching send of his: each names an outsider who paid him.
TARGETED_READS_PER_RUN = 10


class RpcError(RuntimeError):
    pass


def rpc(method: str, params: list, *, post=None, sleep=time.sleep, tries: int = 6):
    """One JSON-RPC call; backs off on the rate limit; RAISES on failure."""
    post = post or requests.post
    last = None
    for attempt in range(tries):
        try:
            doc = post(RPC_URL, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                      "params": params}, timeout=30).json()
        except Exception as exc:                      # noqa: BLE001 - transport
            last = exc
            sleep(2 * (attempt + 1))
            continue
        error = (doc or {}).get("error")
        if error:
            last = error
            if error.get("code") == -32005:          # rate limited
                sleep(2 * (attempt + 1))
                continue
            raise RpcError(str(error))
        return doc.get("result")
    raise RpcError(f"{method} failed after {tries} tries: {last}")


def system_sends_since(hours: float, *, post=None, pages: int = 8,
                       to_present: bool = False) -> tuple[list, bool]:
    """Sends into the USDC system address over the last `hours`. (rows, readable).

    Strict: a read that fails is `readable=False`, never an empty ledger (rule 5).
    With `to_present`, a read the page cap stopped short of the present is
    unreadable too - a caller judging the NEWEST burns would otherwise take a
    send it never read for one that does not exist. Boundary attribution reads
    forward from an old mint and needs only the start, so it leaves this off.
    """
    from src.cctp_feed import strict_post
    post = post or (lambda body: strict_post(body, timeout=30, retries=2))
    cursor = int((time.time() - hours * 3600) * 1000)
    ledger = []
    try:
        for _ in range(pages):
            page = post({"type": "userNonFundingLedgerUpdates", "user": cf.SYSTEM_USDC,
                         "startTime": cursor})
            if not isinstance(page, list):
                return [], False
            ledger += page
            if len(page) < 2000:
                break
            cursor = int(page[-1].get("time") or cursor) + 1
        else:
            # Every page was full: the ledger runs on past what was read, so a
            # send after the last row would look absent. Not a whole ledger.
            if to_present:
                return [], False
    except Exception:  # noqa: BLE001 - unreadable; the caller holds the row
        return [], False
    return cf.system_sends(ledger), True


def ledger_pages(hours: float) -> int:
    """Pages for `hours` of system ledger: twice the measured rate, bounded."""
    need = hours * LEDGER_ROWS_PER_HOUR * 2 / 2000
    return max(2, min(16, int(need) + 1))


def own_sends_since(accounts, start_ms: int, *, post=None) -> tuple[list, bool]:
    """Sends into the USDC system address made by `accounts` since `start_ms`,
    from each account's OWN ledger: a few rows where the system address's own
    ledger holds ~27,000 a day. Strict: unreadable or cut off is (`[]`, False)."""
    from src.cctp_feed import strict_post
    post = post or (lambda body: strict_post(body, timeout=30, retries=2))
    out: list = []
    try:
        for account in sorted({(a or "").lower() for a in accounts or ()} - {""}):
            cursor = int(start_ms)
            for _ in range(OWN_LEDGER_PAGES):
                page = post({"type": "userNonFundingLedgerUpdates", "user": account,
                             "startTime": cursor})
                if not isinstance(page, list):
                    return [], False
                out += [s for s in cf.system_sends(page) if s["user"] == account]
                if len(page) < 2000:
                    break
                cursor = int(page[-1].get("time") or cursor) + 1
            else:
                return [], False
    except Exception:  # noqa: BLE001 - unreadable; the caller holds the rows
        return [], False
    return out, True


def system_sends_at(start_ms: int, *, until_ms: int, post=None) -> tuple[list, bool]:
    """One page of the system ledger from `start_ms`. Readable only if it reaches
    `until_ms` (a short page, or a full one whose last row is past it)."""
    from src.cctp_feed import strict_post
    post = post or (lambda body: strict_post(body, timeout=30, retries=2))
    try:
        page = post({"type": "userNonFundingLedgerUpdates", "user": cf.SYSTEM_USDC,
                     "startTime": int(start_ms)})
    except Exception:  # noqa: BLE001
        return [], False
    if not isinstance(page, list):
        return [], False
    if len(page) >= 2000 and int(page[-1].get("time") or 0) < until_ms:
        return [], False
    return cf.system_sends(page), True


def _resolve_old(rows: list, his_accounts, pays_him) -> list:
    """Burns older than RECENT_LEDGER_HOURS (a catch-up), settled without reading
    days of the system ledger. Only two questions can raise a finding about a
    forwarder burn: did one of HIS accounts make it, and did it pay HIS address.
    His own ledgers answer the first exactly; a burn that paid him without a send
    of his gets one targeted page of the system ledger at its time to name who
    did. Any other burn is a stranger's withdrawal to a stranger: judged, with no
    account, which classify reads as nothing."""
    start = min(cf.burn_ts(r) for r in rows) - cf.PAIR_BEFORE_MS - 1_000
    own, own_ok = own_sends_since(his_accounts, start)
    if not own_ok:
        return [{**r, "hl_account": None, "hl_account_basis": "unreadable"} for r in rows]
    index = cf.time_index(own)
    budget = TARGETED_READS_PER_RUN
    out = []
    for r in rows:
        account, _basis = cf.resolve_withdrawer(r, own, _index=index)
        if account:
            out.append({**r, "hl_account": account, "hl_account_basis": "own_ledger"})
            continue
        if not pays_him(r):
            out.append({**r, "hl_account": None, "hl_account_basis": "not_his"})
            continue
        if budget <= 0:
            out.append({**r, "hl_account": None, "hl_account_basis": "unreadable"})
            continue
        budget -= 1
        burn = cf.burn_ts(r)
        sends, ok = system_sends_at(burn - cf.PAIR_BEFORE_MS - 1_000,
                                    until_ms=burn + cf.PAIR_AFTER_MS)
        account, basis = cf.resolve_withdrawer(r, sends, readable=ok)
        out.append({**r, "hl_account": account, "hl_account_basis": basis})
    return out


def resolve_forwarded(rows: list, held: list, *, his_accounts=(), pays_him=None,
                      now_ms: int | None = None) -> tuple[list, list]:
    """(rows to judge, rows to hold). Forwarder-burned withdrawals get their
    account from the USDC system ledger (src/circle_flows.resolve_withdrawer),
    read from the oldest recent burn to the present; older burns go to
    `_resolve_old`. `pays_him(row)` says whether a row's recipient is his."""
    forwarded = [r for r in rows if r.get("direction") == "out"
                 and r.get("hl_account_basis") not in ("core_event", "core_conflict")
                 and (r.get("message_sender") or "").lower() == cf.FORWARDER]
    if not forwarded and not held:
        return rows, []
    fwd_ids = {id(r) for r in forwarded}
    now_ms = now_ms or int(time.time() * 1000)
    horizon = now_ms - int(RECENT_LEDGER_HOURS * 3.6e6)
    recent, old = [], []
    for r in forwarded + held:
        ts = cf.burn_ts(r)
        (old if ts is not None and ts < horizon else recent).append(r)
    resolved = []
    if recent:
        stamps = [cf.burn_ts(r) for r in recent if cf.burn_ts(r) is not None]
        start = min(stamps) - cf.PAIR_BEFORE_MS - 1_000 if stamps else now_ms
        if len(stamps) < len(recent):
            start = min(start, now_ms - int(UNTIMED_LOOKBACK_HOURS * 3.6e6))
        hours = max(0.01, (now_ms - start) / 3.6e6)
        sends, readable = system_sends_since(hours=hours, pages=ledger_pages(hours),
                                             to_present=True)
        resolved += cf.apply_withdrawers(recent, sends, readable=readable)
    if old:
        resolved += _resolve_old(old, his_accounts, pays_him or (lambda r: False))
    judge, hold = [], []
    for r in resolved:
        if r["hl_account_basis"] != "unreadable":
            judge.append(r)
        elif int(r.get("held_runs") or 0) + 1 >= HOLD_RUNS:
            judge.append({**r, "hl_account_basis": "unresolved"})
        else:
            hold.append({**r, "held_runs": int(r.get("held_runs") or 0) + 1})
    return [r for r in rows if id(r) not in fwd_ids] + judge, hold


def his_identities(config: dict) -> tuple[set, set, set]:
    """(his EVM addresses, his raw bytes32 identities, his Hyperliquid accounts)."""
    cluster = {(config.get("target_wallet") or "").lower()}
    cluster |= {(w or "").lower() for w in config.get("known_self_wallets") or []}
    cluster.discard("")
    evm = set(cluster)
    try:
        with open(utils.DATA_DIR / "roster" / "latest.json") as f:
            evm |= {(r.get("wallet") or "").lower() for r in json.load(f).get("wallets") or []
                    if isinstance(r, dict) and r.get("tier") == "CONFIRMED"
                    and not r.get("is_service")}
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(utils.DATA_DIR / "deposit_sentinels" / "latest.json") as f:
            evm |= {(a or "").lower() for a in (json.load(f).get("sentinels") or {})}
    except (OSError, ValueError, AttributeError):
        pass
    raw = set()
    try:
        with open(utils.DATA_DIR / "labels" / "solana_addresses.json") as f:
            for address, rec in (json.load(f).get("addresses") or {}).items():
                if (rec or {}).get("role") != "cluster":
                    continue
                for h in (cf.base58_to_hex(address), rec.get("mint_recipient_hex")):
                    if h:
                        raw.add(h.lower())
    except (OSError, ValueError, AttributeError):
        pass
    evm.discard("")
    return evm, raw, cluster


def decode_timed(log: dict) -> dict | None:
    """`cf.decode`, plus the log's HyperEVM block time as `hyperevm_ts_ms` when the
    source gives one (Etherscan `timeStamp`, an RPC's `blockTimestamp`, SQD's block
    header). A forwarder burn is paired with its system send by this time
    (cf.PAIR_BEFORE_MS); decode itself stays time-free because boundary
    attribution decodes Arbitrum MINT logs, whose time is not the burn's."""
    row = cf.decode(log)
    if row is None:
        return None
    raw = log.get("timeStamp")
    if raw in (None, "", "0x"):
        raw = log.get("blockTimestamp")
    try:
        seconds = int(raw, 16) if isinstance(raw, str) and raw.startswith("0x") else int(raw)
    except (TypeError, ValueError):
        return row
    return {**row, "hyperevm_ts_ms": seconds * 1000} if seconds > 0 else row


def read_window(start: int, end: int, *, call=rpc) -> list[dict]:
    logs = call("eth_getLogs", [{
        "fromBlock": hex(start), "toBlock": hex(end),
        "address": cf.MESSAGE_TRANSMITTER_V2,
        "topics": [[cf.TOPIC_MESSAGE_RECEIVED, cf.TOPIC_MESSAGE_SENT]],
    }])
    return [row for row in (decode_timed(log) for log in logs or []) if row]


def etherscan_logs(from_block: int, to_block: int, topic: str, *, get=None) -> list:
    """Every log for one topic in a range, paged. RAISES on anything but an answer.

    `utils.etherscan_get` reports a failure as status "0" with an empty result —
    the same shape as a real "No records found". Only that exact message is an
    empty answer here; anything else stops the walk (rule 5).
    """
    get = get or utils.etherscan_get
    out, page = [], 1
    while True:
        doc = get({"module": "logs", "action": "getLogs", "fromBlock": from_block,
                   "toBlock": to_block, "address": cf.MESSAGE_TRANSMITTER_V2,
                   "topic0": topic, "page": page, "offset": ETHERSCAN_PAGE},
                  chain_id=HYPEREVM_CHAIN_ID)
        if str(doc.get("status")) != "1":
            if "no records" in str(doc.get("message") or "").lower():
                return out
            raise RpcError(f"etherscan getLogs: {doc.get('message')} {str(doc.get('result'))[:120]}")
        rows = doc.get("result") or []
        out.extend(rows)
        if len(rows) < ETHERSCAN_PAGE:
            return out
        if page >= ETHERSCAN_MAX_PAGES:
            raise RpcError(f"more than {ETHERSCAN_MAX_PAGES * ETHERSCAN_PAGE} logs in "
                           f"blocks {from_block}-{to_block}; refusing to read a partial range")
        page += 1


def etherscan_head(*, get=None) -> int:
    get = get or utils.etherscan_get
    doc = get({"module": "proxy", "action": "eth_blockNumber"}, chain_id=HYPEREVM_CHAIN_ID)
    result = doc.get("result")
    if not isinstance(result, str) or not result.startswith("0x"):
        raise RpcError(f"etherscan eth_blockNumber: {doc}")
    return int(result, 16)


def walk_etherscan(previous: dict | None, *, get=None, clock=time.monotonic,
                   max_chunks=MAX_CHUNKS, seconds=READ_SECONDS) -> tuple[list, dict]:
    head = etherscan_head(get=get)
    cursor = (previous or {}).get("last_block")
    start = (int(cursor) + 1) if cursor else max(0, head - FIRST_RUN_BLOCKS)
    first = start
    deadline = clock() + seconds
    rows, chunks, error = [], 0, None
    while start <= head and chunks < max_chunks and clock() < deadline:
        end = min(start + ETHERSCAN_CHUNK_BLOCKS - 1, head)
        try:
            logs = (etherscan_logs(start, end, cf.TOPIC_MESSAGE_RECEIVED, get=get)
                    + etherscan_logs(start, end, cf.TOPIC_MESSAGE_SENT, get=get))
        except Exception as exc:                      # noqa: BLE001 - stop, never skip
            error = f"{type(exc).__name__}: {exc}"
            break
        rows.extend(row for row in (decode_timed(log) for log in logs) if row)
        cursor, start, chunks = end, end + 1, chunks + 1
    return rows, {"head_block": head, "last_block": cursor, "windows_read": chunks,
                  "blocks_read": (int(cursor) - first + 1) if chunks else 0,
                  "lag_blocks": head - int(cursor or head), "error": error,
                  "source": "etherscan"}


def sqd_head(*, get=None) -> int:
    """SQD's current HyperEVM block. RAISES when it cannot be read."""
    get = get or (lambda url: requests.get(url, timeout=SQD_TIMEOUT))
    r = get(f"{SQD_PORTAL}/head")
    if getattr(r, "status_code", None) != 200:
        raise RpcError(f"sqd head answered {getattr(r, 'status_code', '?')}")
    number = int(r.json()["number"])
    if number <= 0:
        raise RpcError(f"sqd head is {number}")
    return number


def _sqd_log(block: dict, log: dict) -> dict:
    """An SQD log in the shape Etherscan and the RPC give, so `cf.decode` reads
    it unchanged and its `event_id` - the key the alerted set is held by - is
    the same whichever source read it (SQD gives `logIndex` as an int, the other
    two as hex)."""
    index = log.get("logIndex")
    header = block["header"]
    out = {**log, "blockNumber": hex(int(header["number"])),
           "logIndex": hex(index) if isinstance(index, int) else index}
    if isinstance(header.get("timestamp"), int):
        out["timeStamp"] = hex(header["timestamp"])   # seconds, measured 2026-12-08
    return out


def walk_sqd(previous: dict | None, *, get=None, post=None, sleep=time.sleep,
             clock=time.monotonic, seconds=READ_SECONDS,
             max_requests=SQD_MAX_REQUESTS) -> tuple[list, dict]:
    """Read forward from the cursor through SQD's portal. Same contract as the
    other walks: the cursor only ever moves past blocks read in full, a failed
    request stops the walk, and an overloaded portal (529) is narrowed and then
    waited on - never skipped (src/fills_feed.py measured the convention)."""
    post = post or (lambda url, body: requests.post(url, json=body, timeout=SQD_TIMEOUT))
    head = sqd_head(get=get)
    cursor = (previous or {}).get("last_block")
    start = (int(cursor) + 1) if cursor else max(0, head - FIRST_RUN_BLOCKS)
    first = start
    deadline = clock() + seconds
    selector = {"address": [cf.MESSAGE_TRANSMITTER_V2],
                "topic0": [cf.TOPIC_MESSAGE_RECEIVED, cf.TOPIC_MESSAGE_SENT]}
    rows, requests_made, overloads, error, narrow = [], 0, 0, None, None
    last = None
    while start <= head and requests_made < max_requests and clock() < deadline:
        stop = head if narrow is None else min(head, start + narrow - 1)
        body = {"type": "evm", "fromBlock": start, "toBlock": stop,
                "fields": {"block": {"number": True, "timestamp": True},
                           "log": {"address": True, "topics": True, "data": True,
                                   "transactionHash": True, "logIndex": True}},
                "logs": [selector, *core_routes.SELECTORS]}
        try:
            r = post(f"{SQD_PORTAL}/stream", body)
        except Exception as exc:                      # noqa: BLE001 - stop, never skip
            error = f"{type(exc).__name__}: {exc}"
            break
        requests_made += 1
        status = getattr(r, "status_code", None)
        if status == 529:
            if stop - start + 1 > SQD_MIN_NARROW_BLOCKS:
                narrow = max(SQD_MIN_NARROW_BLOCKS, (stop - start + 1) // 2)
                continue
            overloads += 1
            if overloads > SQD_MAX_OVERLOADS:
                error = f"sqd overloaded {overloads} times; cursor held"
                break
            try:
                wait = int((getattr(r, "headers", {}) or {}).get("retry-after", 10))
            except (TypeError, ValueError):
                wait = 10
            sleep(max(1, min(60, wait)))
            continue
        if status != 200:
            error = f"sqd stream answered {status}: {str(getattr(r, 'text', ''))[:120]}"
            break
        page_last = None
        try:
            page = []
            for line in r.text.splitlines():
                if not line.strip():
                    continue
                block = json.loads(line)
                header = block["header"]
                number = header["number"]
                if (type(number) is not int or not start <= number <= stop
                        or (page_last is not None and number <= page_last)
                        or type(header.get("timestamp")) is not int):
                    raise ValueError("malformed, unordered or out-of-range block")
                page_last = number
                raw = block.get("logs", [])
                if not isinstance(raw, list) or any(not isinstance(log, dict) for log in raw):
                    raise ValueError("malformed logs")
                logs = [_sqd_log(block, log) for log in raw]
                messages = [row for row in (decode_timed(log) for log in logs) if row]
                page.extend(core_routes.bind(messages, logs))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            error = f"sqd page unreadable: {type(exc).__name__}: {exc}"
            break
        if page_last is None:
            error = f"sqd made no progress at block {start}"
            break
        rows.extend(page)
        last = page_last
        start = page_last + 1
        if narrow is not None:
            narrow = narrow * 2 if narrow * 2 < head - start else None
    held = last if last is not None else cursor
    return rows, {"head_block": head, "last_block": held, "windows_read": requests_made,
                  "blocks_read": (int(last) - first + 1) if last is not None else 0,
                  "lag_blocks": head - int(held if held is not None else head),
                  "core_events": sum(bool(r.get("core_event_id")) for r in rows),
                  "core_conflicts": sum(r.get("hl_account_basis") == "core_conflict" for r in rows),
                  "error": error, "source": "sqd"}


def walk(previous: dict | None, *, call=rpc, clock=time.monotonic, sleep=time.sleep,
         max_windows=MAX_WINDOWS, seconds=READ_SECONDS) -> tuple[list, dict]:
    """Read forward from the cursor. Returns (rows, walk summary)."""
    head = int(call("eth_blockNumber", []), 16)
    cursor = (previous or {}).get("last_block")
    start = (int(cursor) + 1) if cursor else max(0, head - FIRST_RUN_BLOCKS)
    first = start
    deadline = clock() + seconds
    rows, windows, error = [], 0, None
    while start <= head and windows < max_windows and clock() < deadline:
        end = min(start + WINDOW_BLOCKS - 1, head)
        try:
            rows.extend(read_window(start, end, call=call))
        except Exception as exc:                      # noqa: BLE001 - stop, never skip
            error = f"{type(exc).__name__}: {exc}"
            break
        cursor = end
        start = end + 1
        windows += 1
        sleep(PACE_SECONDS)
    return rows, {"head_block": head, "last_block": cursor, "windows_read": windows,
                  "blocks_read": (int(cursor) - first + 1) if windows else 0,
                  "lag_blocks": head - int(cursor or head), "error": error, "source": "rpc"}


def read_sources(previous: dict | None) -> tuple[list, dict | None, dict]:
    """Walk the first source that reads; (rows, summary, {source: why refused}).

    Until 2026-12-08 the source was chosen by whether a KEY existed, not by
    whether it worked: with ETHERSCAN_API_KEY set the public RPC was never
    asked, so when Etherscan dropped chainid 999 from its free plan (2026-12-01)
    every run printed "HyperEVM unreadable" and returned, and the feed was
    silent for a week. Now a source that cannot start, or starts and reads
    nothing before failing, hands over to the next one. SQD comes first: it is
    keyless, complete and wide. A source that read SOME blocks and then failed
    keeps what it read - the next run resumes from its cursor.
    """
    import os
    order = [("sqd", walk_sqd)]
    if os.environ.get("ETHERSCAN_API_KEY"):
        order.append(("etherscan", walk_etherscan))
    order.append(("rpc", walk))
    refused: dict = {}
    for name, walker in order:
        try:
            rows, summary = walker(previous)
        except Exception as exc:                      # noqa: BLE001 - next source
            refused[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
            continue
        if summary.get("error") and not summary.get("blocks_read"):
            refused[name] = str(summary["error"])[:160]
            continue
        return rows, summary, refused
    return [], None, refused


def main() -> int:
    from scripts.check_deposit_sentinels import hl_state
    from src.alerts import alert_circle_flow

    config = load_config()
    path = utils.DATA_DIR / "circle_flows" / "latest.json"
    try:
        with open(path) as f:
            previous = json.load(f)
    except (OSError, ValueError):
        previous = {}
    his_evm, his_raw, cluster = his_identities(config)

    rows, summary, refused = read_sources(previous)
    if summary is None:
        print(f"[circle] HyperEVM unreadable from every source {refused} — cursor kept")
        return 0
    summary["sources_refused"] = refused
    if refused:
        print(f"[circle] sources refused this run: {refused}")

    # A forwarder-burned withdrawal names the forwarder, not the account
    # (src/circle_flows.py, measured on his own 2026-09-15 withdrawal). Resolve
    # it before anything judges it; an unreadable ledger holds it for later.
    rows, pending = resolve_forwarded(
        rows, list(previous.get("pending_resolution") or []), his_accounts=cluster,
        pays_him=lambda r: ((r.get("counterparty") or "").lower() in his_evm
                            or (r.get("counterparty_raw") or "").lower() in his_raw))

    # Persist all decoded observations before advancing the JSON cursor. Small
    # and non-cluster deposits can become useful when a later source leg joins.
    from src.discovery_store import DiscoveryStore
    with DiscoveryStore(utils.DATA_DIR / ".local" / "discovery.sqlite3") as store:
        store.ingest_observations("circle", rows, int(time.time() * 1000))

    found = []
    for row in rows:
        kind = cf.classify(row, his_evm, his_raw, cluster)
        if kind:
            found.append({**row, "kind": kind})
    alerted = list(previous.get("alerted") or [])
    alerted_set = set(alerted)
    retry = [r for r in previous.get("undelivered") or []]
    undelivered = []
    for row in retry + found:
        key = cf.finding_key(row)
        if key in alerted_set:
            continue
        state = hl_state(row["hl_account"])
        print(f"[circle] {row.get('kind')}: {row.get('direction')} {row.get('chain')} "
              f"{row.get('counterparty') or row.get('counterparty_raw')} <-> HL "
              f"{row.get('hl_account')} ${float(row.get('amount_usd') or 0):,.2f} "
              f"tx {row.get('tx_hash')}")
        if alert_circle_flow(row["kind"], row, state):
            alerted.append(key)
            alerted_set.add(key)
        else:
            undelivered.append(row)

    ins = [r for r in rows if r["direction"] == "in"]
    outs = [r for r in rows if r["direction"] == "out"]
    report = {
        "computed_at": datetime.now(UTC).isoformat(),
        **summary,
        "deposits_read": len(ins), "withdrawals_read": len(outs),
        "deposit_usd": round(sum(r["amount_usd"] for r in ins), 2),
        "withdrawal_usd": round(sum(r["amount_usd"] for r in outs), 2),
        "his_identities": {"evm": len(his_evm), "raw": len(his_raw), "accounts": len(cluster)},
        # Every flow touching one of his Hyperliquid accounts, kept as a record
        # of who funds him and where he withdraws to, whether or not it tripped.
        "cluster_flows": ((previous.get("cluster_flows") or [])
                          + [r for r in rows if (r.get("hl_account") or "") in cluster])[-KEEP_FINDINGS:],
        "findings": ((previous.get("findings") or []) + found)[-KEEP_FINDINGS:],
        "alerted": alerted[-KEEP_ALERTED:],
        "undelivered": undelivered,
        "pending_resolution": pending,
    }
    save_latest(str(path.parent), report)
    print(f"[circle] read {summary['windows_read']} window(s) to block {summary['last_block']} "
          f"(head {summary['head_block']}, {summary['lag_blocks']} behind)"
          + (f", stopped: {summary['error']}" if summary["error"] else "")
          + f"; {len(ins)} deposit(s) ${report['deposit_usd']:,.0f}, {len(outs)} withdrawal(s) "
          f"${report['withdrawal_usd']:,.0f}; {len(found)} finding(s), {len(undelivered)} undelivered")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
