#!/usr/bin/env python3
"""Watch his wallets on Base through SQD's keyless base-mainnet portal.

Base was a blind spot: the free Etherscan plan never served it, Blockscout's
Base host refuses every client (403, measured 2026-12-08), and the substrate's
Base files stop at 2026-10-06. Two modes, one writer each:

- `--mode tip` (watch.yml; data/base/latest.json and records.json)
  follows the chain's tip for his wallets (config plus the perimeter's members
  at weight >= 0.6): every transfer and native payment touching them, and the
  relay template on Base - his USDC to an address, then a Circle burn to
  HyperCore by that address within a day (src/base_watch.py), alerted through
  the relay tripwire's own alert. It records the block it took each wallet
  from (`joined`).
- `--mode history` (tape.yml; data/base_history/latest.json and
  records.json) reads each wallet's past from START_BLOCK up
  to where the tip took it, in resumable segments, and judges what it finds
  the same way. A segment that ends inside a payee's day re-reads that payee's
  burns over the tip's ground.

Both modes' records feed the close watch (scripts/check_watchlist.py): contacts
and the seen set at once, the new-payee check only from the tip and only for a
wallet whose history is complete, so an old payee is never announced as new.
Which payees' burns a walk reads is derived from BOTH record files each run.

The cursor moves only past blocks read in full; an overloaded portal (529) is
retried with a short backoff, never skipped. One response covers about 15
minutes of chain in either era (~400 blocks of 2 s, ~4,500 of 0.2 s; measured
2026-12-11), so the backlog since September is about 7,500 responses.

    python scripts/check_base.py --mode tip|history [--seconds N] [--no-alerts] [--data-dir PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import base_watch as bw  # noqa: E402
from src import relay_watch as rw  # noqa: E402
from src.utils import atomic_write_json  # noqa: E402

SQD_PORTAL = "https://portal.sqd.dev/datasets/base-mainnet"
HEADERS = {"User-Agent": "Mozilla/5.0 (research client)"}
SQD_TIMEOUT = (10, 60)
# Step caps (watch 3 min, tape 7 min) > these + one request in flight (70 s).
TIP_SECONDS = 60.0
HISTORY_SECONDS = 300.0
MAX_REQUESTS = 600
# Consecutive 529s before the cursor is held. Every 529 says retry-after 10,
# yet a retry after 0.5 s succeeds about half the time at any query shape and
# range (measured 2026-12-11: ~70% of archive requests 529): the overload is
# momentary, so the walk waits a second CALM_RETRIES times, then backs off 2,
# 4, 8, 10 s while it lasts, and never narrows (the portal already answers a
# partial range). One sequential client stays near one request a second.
CALM_RETRIES = 5
MAX_OVERLOADS = 15
# A week before the substrate's last Base record (block 52,023,206,
# 2026-10-01 06:22 UTC), so the two overlap and nothing between them is unread.
START_BLOCK = 51_720_000
# The tip's first run starts an hour back (Base makes a block every 0.2 s
# since its upgrade; 2 s in September); the history reads everything before.
FIRST_RUN_BLOCKS = 18_000
# A history segment that ends inside a payee's day re-reads that payee's burns
# over this many blocks after it: 25 hours at 0.2 s.
BOUNDARY_BLOCKS = 450_000
KEEP_RECORDS = 50_000
KEEP_FINDINGS = 200
KEEP_ALERTED = 500
RPC_HOSTS = ("https://base-rpc.publicnode.com", "https://mainnet.base.org")


class ReadError(Exception):
    pass


def _pads(addresses) -> list[str]:
    return sorted("0x" + "0" * 24 + a[2:] for a in addresses)


def _burn_selector(addresses) -> dict:
    return {"address": [rw.TOKEN_MESSENGER_V2], "topic0": [rw.DEPOSIT_FOR_BURN_V2],
            "topic2": _pads(addresses)}


def query(start: int, stop: int, his: set, burners: set) -> dict:
    """His transfers both ways, his native transactions, and the Circle burns of
    his wallets and of every address he paid in the last day."""
    return {"type": "evm", "fromBlock": start, "toBlock": stop,
            "fields": {"block": {"number": True, "timestamp": True},
                       "log": {"address": True, "topics": True, "data": True,
                               "transactionHash": True, "logIndex": True},
                       "transaction": {"from": True, "to": True, "value": True, "hash": True,
                                       "status": True}},
            "logs": [{"topic0": [rw.TRANSFER], "topic1": _pads(his)},
                     {"topic0": [rw.TRANSFER], "topic2": _pads(his)},
                     _burn_selector(set(his) | set(burners))],
            "transactions": [{"from": sorted(his)}, {"to": sorted(his)}]}


def _blocks(resp) -> list[dict]:
    out = []
    for line in resp.text.splitlines():
        if line.strip():
            block = json.loads(line)
            if isinstance((block.get("header") or {}).get("number"), int):
                out.append(block)
    return out


def _burns_of(block: dict) -> list[dict]:
    header = block["header"]
    return [{**log, "ts": header.get("timestamp"), "blockNumber": header["number"]}
            for log in block.get("logs") or []
            if [str(t).lower() for t in log.get("topics") or []][:1] == [rw.DEPOSIT_FOR_BURN_V2]]


def _reread_burns(lo: int, hi: int, addresses, *, post, usage, deadline, clock, sleep,
                  max_requests=MAX_REQUESTS, max_overloads=MAX_OVERLOADS) -> list[dict]:
    """The burns of newly paid addresses over a range already read: one page of
    the main walk can hold his payment AND the payee's burn a minute later."""
    out, start = [], lo
    for _ in range(50):
        body = {"type": "evm", "fromBlock": start, "toBlock": hi,
                "fields": {"block": {"number": True, "timestamp": True},
                           "log": {"address": True, "topics": True, "data": True,
                                   "transactionHash": True, "logIndex": True}},
                "logs": [_burn_selector(addresses)]}
        # The provider can refuse a single continuation after the transfer
        # query worked. Retry only that range, inside the original walk budget.
        streak = 0
        while True:
            if clock() >= deadline or usage["requests"] >= max_requests:
                raise ReadError("burn re-read budget exhausted")
            usage["requests"] += 1
            r = post(f"{SQD_PORTAL}/stream", body)
            if getattr(r, "status_code", None) != 529:
                break
            usage["overloads"] += 1
            streak += 1
            delay = min(10, 2 ** min(streak - 1, 4))
            hint = str((getattr(r, "headers", None) or {}).get("retry-after", ""))
            if hint.isdecimal():
                delay = max(delay, int(hint))
            if (streak > max_overloads or clock() + delay >= deadline
                    or usage["requests"] >= max_requests):
                raise ReadError("burn re-read overloaded (529), cursor held")
            sleep(delay)
        if getattr(r, "status_code", None) != 200:
            raise ReadError(f"burn re-read answered {getattr(r, 'status_code', '?')}")
        blocks = _blocks(r)
        if not blocks or not start <= blocks[-1]["header"]["number"] <= hi:
            raise ReadError("burn re-read returned no progress in range")
        for b in blocks:
            out.extend(_burns_of(b))
        last = blocks[-1]["header"]["number"]
        if last >= hi:
            return out
        start = last + 1
    raise ReadError("burn re-read did not reach its end")


def walk(start: int, head: int, his: set, windows: dict, *, post, stables: dict, sleep=time.sleep,
         clock=time.monotonic, deadline: float, max_requests: int = MAX_REQUESTS,
         max_overloads: int = MAX_OVERLOADS) -> dict:
    """Read forward from `start`. A page is kept whole or not at all, so the
    cursor (`last_block`) is always the end of a range read in full."""
    windows = dict(windows or {})
    records, burns = [], []
    cursor, last_ts = start - 1, None
    streak, error = 0, None
    usage = {"overloads": 0, "requests": 0}
    lo = start
    while lo <= head and usage["requests"] < max_requests and clock() < deadline:
        burners = set(windows)
        try:
            usage["requests"] += 1
            r = post(f"{SQD_PORTAL}/stream", query(lo, head, his, burners))
        except Exception as exc:                          # noqa: BLE001 - stop, never skip
            error = f"{type(exc).__name__}: {exc}"[:300]
            break
        status = getattr(r, "status_code", None)
        if status == 529:
            streak += 1
            usage["overloads"] += 1
            if streak > max_overloads:
                error = f"sqd overloaded {streak} times in a row; cursor held"
                break
            sleep(1 if streak <= CALM_RETRIES else min(10, 2 ** (streak - CALM_RETRIES)))
            continue
        streak = 0
        if status != 200:
            error = f"sqd stream answered {status}: {str(getattr(r, 'text', ''))[:120]}"
            break
        try:
            blocks = _blocks(r)
        except ValueError as exc:
            error = f"sqd page unreadable: {exc}"[:300]
            break
        if not blocks:
            break
        page_records, page_burns = [], []
        for b in blocks:
            page_records += bw.records(b, his, stables)
            page_burns += _burns_of(b)
        page_last, page_ts = blocks[-1]["header"]["number"], blocks[-1]["header"].get("timestamp")
        pays = bw.payments(page_records, his)
        fresh: dict[str, int] = {}
        for p in pays:
            if p["to"] not in burners and p["to"] not in his:
                fresh[p["to"]] = min(fresh.get(p["to"], p["block"]), p["block"])
        if fresh:
            try:
                page_burns += _reread_burns(min(fresh.values()), page_last, sorted(fresh),
                                             post=post, usage=usage, deadline=deadline, clock=clock,
                                             sleep=sleep, max_requests=max_requests, max_overloads=max_overloads)
            except Exception as exc:                      # noqa: BLE001 - the page is not kept
                error = f"{type(exc).__name__}: {exc}"[:300]
                break
        records += page_records
        burns += page_burns
        cursor, last_ts = page_last, page_ts if page_ts is not None else last_ts
        windows = bw.open_windows(windows, pays, his=his, now_ts=page_ts)
        lo = page_last + 1
    return {"records": records, "burns": burns, "last_block": cursor, "last_ts": last_ts,
            "blocks_read": max(0, cursor - start + 1), **usage,
            "error": error, "windows": windows}


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def stables(config: dict) -> dict:
    """{contract: symbol} for Base's canonical stablecoins, from the registry
    (rule 2: by contract, never by ticker)."""
    from src import utils
    from src.chain.assets import STABLES, load_canonical_contracts

    canon = load_canonical_contracts(config, utils.DATA_DIR / "labels" / "token_contracts.json")
    return {c: sym for (chain, sym), contracts in canon.items() if chain == bw.CHAIN and sym in STABLES
            for c in contracts if c != "native"}


def _merge(store: list[dict], rows: list[dict]) -> list[dict]:
    """His Base records, one per id (a record the substrate also holds has the
    same id), oldest first, the newest KEEP_RECORDS kept."""
    by_id = {r.get("id"): r for r in store}
    for r in rows:
        by_id.setdefault(r["id"], r)
    return sorted(by_id.values(), key=lambda r: (r.get("block") or 0, r.get("id") or ""))[-KEEP_RECORDS:]


def _unique(rows: list[dict]) -> list[dict]:
    """One row per finding: an undelivered row is judged again on each run."""
    out = {}
    for r in rows:
        out[rw.finding_key(r)] = r
    return list(out.values())


def _unique_burns(burns: list[dict]) -> list[dict]:
    out = {}
    for b in burns:
        out.setdefault((str(b.get("transactionHash")).lower(), b.get("logIndex")), b)
    return list(out.values())


# One directory per writer: the tip (watch.yml) and the history (tape.yml).
TIP, TIP_RECORDS = "base/latest.json", "base/records.json"
HISTORY, HISTORY_RECORDS = "base_history/latest.json", "base_history/records.json"


def _records(out_dir: Path, name: str) -> list[dict]:
    return _read(out_dir / name).get("records") or []


def _judge_and_alert(burns, *, world, his, stored, state, other, send, hl, observe, is_contract,
                     label) -> dict:
    """Judge burns against every stored payment of his; page each finding once
    across both modes (`other` is the other mode's document)."""
    pays = bw.payments(stored, his)
    allocations = rw.carry_allocations(pays, state, other)
    judged = bw.judge(burns, pays, index=world, cluster=world.core, is_contract=is_contract,
                      allocations=allocations)
    own_relays = set(state.get("relay_addresses") or [])
    known_relays = own_relays | set(other.get("relay_addresses") or [])
    alerted = list(state.get("alerted") or [])
    done = set(alerted) | set(other.get("alerted") or [])
    findings, evidence, undelivered = [], [], []
    for row in list(state.get("undelivered") or []) + judged:
        level = rw.severity(row, known_relays)
        if level is None:
            evidence.append(row)
            continue
        findings.append({**row, "severity": level})
        key = f"base:{rw.finding_key(row)}"
        if key in done:
            continue
        account = row.get("hl_account")
        print(f"[base {label}] {level} {row['kind']}: {row.get('funders') or row['depositor']} -> "
              f"{row['depositor']} -> HL {account} ${row['amount_usd']:,.2f} tx {row['tx_hash']}")
        if row["kind"] == rw.KIND_HIS_RELAY:
            known_relays.add(row["depositor"])
            own_relays.add(row["depositor"])
        state_now = hl(account) if (account and hl) else {"read_ok": False, "error": "no account named"}
        if send and send(row, level, state_now):
            alerted.append(key)
            done.add(key)
            if row["kind"] in (rw.KIND_RELAY_OUTSIDE, rw.KIND_HIS_WALLET_OUTSIDE) and account and observe:
                try:
                    observe(account, {"source": "relay", "positive": True, "status": "ok",
                                      "event_id": f"relay:base:{row['tx_hash']}:{row['log_index']}",
                                      "detail": row, "parent_event_ids": row.get("funding_txs") or []})
                except (ValueError, OSError) as exc:
                    print(f"[base {label}]   registry: {exc}")
        else:
            undelivered.append(row)
    return {"findings": _unique((state.get("findings") or []) + findings)[-KEEP_FINDINGS:],
            "evidence": _unique((state.get("evidence") or []) + evidence)[-KEEP_FINDINGS:],
            "relay_addresses": sorted(own_relays),
            "alerted": alerted[-KEEP_ALERTED:], "undelivered": undelivered,
            "funding_allocations": allocations, "payments_stored": len(pays)}


def _world(config, perimeter):
    from scripts.check_relays import World

    world = World(config, perimeter)
    return world, world.his_addresses()


def _failed(out_dir: Path, name: str, state: dict, error: str, **extra) -> dict:
    doc = {**state, "computed_at": datetime.now(UTC).isoformat(), "source": "sqd", "read_ok": False,
           "error": error[:300], **extra}
    atomic_write_json(out_dir / name, doc)
    return doc


def run_tip(data_dir: Path, *, config: dict, perimeter: dict | None, stables: dict, post, head,
            send, hl, observe, sleep=time.sleep, clock=time.monotonic, seconds: float = TIP_SECONDS,
            is_contract=None, now_ts: float | None = None) -> dict:
    out_dir = Path(data_dir)
    state = _read(out_dir / TIP)
    try:
        head_block = int(head())
    except Exception as exc:                              # noqa: BLE001
        return _failed(out_dir, TIP, state, f"head unreadable: {exc}")
    world, his = _world(config, perimeter)
    deadline = clock() + seconds
    first = "last_block" not in state
    last = int(state["last_block"]) if not first else max(START_BLOCK, head_block - FIRST_RUN_BLOCKS) - 1
    joined = {a: int(b) for a, b in (state.get("joined") or {}).items() if a in his}
    for a in sorted(his - set(joined)):
        joined[a] = last + 1
        if not first:
            print(f"[base tip] {a} joined his set: on the tip from block {last + 1:,}; "
                  f"the history reads its past")
    tip_rows = _records(out_dir, TIP_RECORDS)
    stored = tip_rows + _records(out_dir, HISTORY_RECORDS)
    windows = bw.open_windows({}, bw.payments(stored, his), his=his, now_ts=state.get("last_ts"))
    rd = walk(last + 1, head_block, his, windows, post=post, stables=stables, sleep=sleep,
              clock=clock, deadline=deadline)
    tip_rows = _merge(tip_rows, rd["records"])
    atomic_write_json(out_dir / TIP_RECORDS, {"computed_at": datetime.now(UTC).isoformat(),
                                              "records": tip_rows})
    judged = _judge_and_alert(_unique_burns(rd["burns"]), world=world, his=his,
                              stored=_merge(stored, rd["records"]), state=state,
                              other=_read(out_dir / HISTORY), send=send, hl=hl, observe=observe,
                              is_contract=is_contract, label="tip")
    last_ts = rd["last_ts"] or state.get("last_ts")
    now = time.time() if now_ts is None else now_ts
    doc = {
        "computed_at": datetime.now(UTC).isoformat(), "source": "sqd", "mode": "tip",
        "read_ok": rd["error"] is None, "error": rd["error"],
        "head_block": head_block, "last_block": rd["last_block"], "last_ts": last_ts,
        "last_day": bw.day(last_ts), "lag_blocks": head_block - rd["last_block"],
        "lag_seconds": round(now - last_ts) if isinstance(last_ts, (int, float)) else None,
        "blocks_read": rd["blocks_read"], "requests": rd["requests"], "overloads": rd["overloads"],
        "records_read": len(rd["records"]), "records_stored": len(tip_rows),
        "burns_read": len(rd["burns"]), "watched": sorted(his), "joined": joined,
        **judged,
    }
    atomic_write_json(out_dir / TIP, doc)
    return doc


def _plan(segments: list[dict], covered: dict, joined: dict) -> list[dict]:
    """Every wallet the tip took, read from START_BLOCK (or where its history
    stopped) to the block before the tip took it, grouped by that block."""
    pending = {a for seg in segments for a in seg["addresses"]}
    wanted: dict[tuple, list] = {}
    for a, took in sorted(joined.items()):
        if a in pending:
            continue
        lo = int(covered[a]) + 1 if a in covered else START_BLOCK
        until = int(took) - 1
        if until >= lo:
            wanted.setdefault((lo, until), []).append(a)
    return segments + [{"addresses": addrs, "last_block": lo - 1, "until": until}
                       for (lo, until), addrs in sorted(wanted.items())]


def run_history(data_dir: Path, *, config: dict, perimeter: dict | None, stables: dict, post, head,
                send, hl, observe, sleep=time.sleep, clock=time.monotonic,
                seconds: float = HISTORY_SECONDS, is_contract=None) -> dict:
    out_dir = Path(data_dir)
    state = _read(out_dir / HISTORY)
    tip = _read(out_dir / TIP)
    if not tip.get("joined"):
        return _failed(out_dir, HISTORY, state, "the tip has not run: nothing to read behind it",
                       complete=False)
    try:
        head_block = int(head())
    except Exception as exc:                              # noqa: BLE001
        return _failed(out_dir, HISTORY, state, f"head unreadable: {exc}", complete=False)
    world, his = _world(config, perimeter)
    deadline = clock() + seconds
    joined = {a: int(b) for a, b in tip["joined"].items() if a in his}
    covered = {a: int(b) for a, b in (state.get("covered") or {}).items()}
    segments = _plan([dict(g) for g in state.get("segments") or []], covered, joined)
    rows = _records(out_dir, HISTORY_RECORDS)
    tip_rows = _records(out_dir, TIP_RECORDS)
    reads, boundary, errors, remaining = [], [], [], []
    for seg in segments:
        if clock() >= deadline or errors:
            remaining.append(seg)
            continue
        addrs = set(seg["addresses"]) & his
        if not addrs:
            continue
        stored = rows + tip_rows
        windows = bw.open_windows({}, bw.payments(stored, his), his=his, now_ts=seg.get("last_ts"))
        rd = walk(int(seg["last_block"]) + 1, int(seg["until"]), addrs, windows, post=post,
                  stables=stables, sleep=sleep, clock=clock, deadline=deadline)
        reads.append(rd)
        rows = _merge(rows, rd["records"])
        if rd["error"]:
            errors.append(rd["error"])
        if rd["last_block"] > int(seg["last_block"]):
            seg = {**seg, "last_block": rd["last_block"], "last_ts": rd["last_ts"] or seg.get("last_ts")}
        if rd["last_block"] < int(seg["until"]):
            remaining.append(seg)
            continue
        # Done. A payee still inside its day at the segment's end may burn on
        # ground the tip read before anyone knew to look for it.
        until = int(seg["until"])
        payees = sorted(bw.open_windows({}, bw.payments(rows + tip_rows, his), his=his,
                                        now_ts=seg.get("last_ts")))
        hi = min(head_block, until + BOUNDARY_BLOCKS)
        if payees and until < hi:
            try:
                boundary += _reread_burns(until + 1, hi, payees, post=post, usage=rd,
                                           deadline=deadline, clock=clock, sleep=sleep)
            except Exception as exc:                      # noqa: BLE001 - the segment is read again
                errors.append(f"boundary re-read: {exc}"[:300])
                remaining.append({**seg, "last_block": until - 1})
                continue
        for a in seg["addresses"]:
            covered[a] = max(covered.get(a, until), until)
    atomic_write_json(out_dir / HISTORY_RECORDS, {"computed_at": datetime.now(UTC).isoformat(),
                                                  "records": rows})
    burns = _unique_burns([b for rd in reads for b in rd["burns"]] + boundary)
    judged = _judge_and_alert(burns, world=world, his=his, stored=rows + tip_rows, state=state,
                              other=tip, send=send, hl=hl, observe=observe,
                              is_contract=is_contract, label="history")
    left = sum(int(g["until"]) - int(g["last_block"]) for g in remaining)
    pending = {a for g in remaining for a in g["addresses"]}
    # A wallet whose Base past is read in full, up to where the tip took it:
    # the close watch puts its new Base payees to the new-payee check from the
    # run after it first sees it here.
    complete_wallets = sorted(a for a, took in joined.items()
                              if a not in pending and (covered.get(a, -1) >= took - 1 or took - 1 < START_BLOCK))
    oldest = min((int(g["last_block"]) for g in remaining), default=None)
    through = min((g["last_ts"] for g in remaining if isinstance(g.get("last_ts"), (int, float))),
                  default=None)
    doc = {
        "computed_at": datetime.now(UTC).isoformat(), "source": "sqd", "mode": "history",
        "read_ok": not errors, "error": "; ".join(errors)[:300] or None,
        "start_block": START_BLOCK, "head_block": head_block,
        "segments": remaining, "covered": covered,
        "complete": not remaining and len(complete_wallets) == len(joined),
        "complete_wallets": complete_wallets,
        "left_blocks": left, "behind_block": oldest, "through_day": bw.day(through),
        "blocks_read": sum(rd["blocks_read"] for rd in reads),
        "requests": sum(rd["requests"] for rd in reads),
        "overloads": sum(rd["overloads"] for rd in reads),
        "records_read": sum(len(rd["records"]) for rd in reads), "records_stored": len(rows),
        "burns_read": len(burns),
        **judged,
    }
    atomic_write_json(out_dir / HISTORY, doc)
    return doc


def main(argv=None) -> int:
    import requests

    from scripts.check_deposit_sentinels import hl_state
    from src import utils

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("tip", "history"), required=True)
    parser.add_argument("--seconds", type=float, default=None, help="read budget")
    parser.add_argument("--no-alerts", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=utils.DATA_DIR)
    args = parser.parse_args(argv)
    config = utils.load_config()
    session = requests.Session()
    session.headers.update(HEADERS)

    def post(url, body):
        return session.post(url, json=body, timeout=SQD_TIMEOUT)

    def head():
        r = session.get(f"{SQD_PORTAL}/head", timeout=(10, 30))
        if r.status_code != 200:
            raise ReadError(f"head answered {r.status_code}")
        return int(r.json()["number"])

    cache: dict = {}

    def is_contract(address):
        a = rw._low(address)
        if a not in cache:
            for host in RPC_HOSTS:
                try:
                    r = session.post(host, json={"jsonrpc": "2.0", "id": 1, "method": "eth_getCode",
                                                 "params": [a, "latest"]}, timeout=(10, 20))
                    code = r.json().get("result")
                    if isinstance(code, str):
                        cache[a] = code not in ("0x", "0x0")
                        break
                except (requests.RequestException, ValueError, AttributeError):
                    continue
        return cache.get(a)

    if args.no_alerts:
        send, observe = None, None
    else:
        from src.alerts import alert_relay_deposit
        from src.candidate_registry import observe_candidate
        send, observe = alert_relay_deposit, observe_candidate

    started = time.monotonic()
    common = {"config": config, "perimeter": _read(args.data_dir / "perimeter" / "latest.json"),
              "stables": stables(config), "post": post, "head": head, "send": send, "hl": hl_state,
              "observe": observe, "is_contract": is_contract}

    def took() -> str:
        return f"{time.monotonic() - started:.0f}s"

    if args.mode == "tip":
        doc = run_tip(args.data_dir, seconds=args.seconds or TIP_SECONDS, **common)
        if "watched" not in doc:
            print(f"[base tip] {doc.get('error')} - cursor kept")
            return 0
        lag = doc.get("lag_seconds")
        print(f"[base tip] read to block {doc['last_block']:,} ({doc.get('last_day')}, "
              f"{'?' if lag is None else f'{lag / 60:.0f} min'} behind; head {doc['head_block']:,}): "
              f"{doc['blocks_read']:,} blocks in {doc['requests']} request(s), {doc['overloads']} "
              f"overload(s); {doc['records_read']} record(s) of his, {doc['burns_read']} burn(s); "
              f"{len(doc['watched'])} wallet(s); {took()}"
              + (f"; error: {doc['error']}" if doc.get("error") else ""))
        return 0
    doc = run_history(args.data_dir, seconds=args.seconds or HISTORY_SECONDS, **common)
    if "covered" not in doc:
        print(f"[base history] {doc.get('error')}")
        return 0
    behind = doc.get("behind_block")
    print(f"[base history] {doc['blocks_read']:,} blocks read in {doc['requests']} request(s), "
          f"{doc['overloads']} overload(s); {doc['records_read']} record(s) of his, "
          f"{doc['burns_read']} burn(s); "
          + ("complete" if doc["complete"] else
             f"{doc['left_blocks']:,} block(s) to go in {len(doc['segments'])} segment(s)"
             + (f", oldest at block {behind:,}" if behind is not None else ""))
          + f"; {took()}" + (f"; error: {doc['error']}" if doc.get("error") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
