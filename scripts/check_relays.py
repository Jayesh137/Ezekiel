#!/usr/bin/env python3
"""His relay template, read on Arbitrum every watch run.

Every deposit into Hyperliquid on Arbitrum (CCTP extension, Bridge2, direct
Circle burns to HyperCore) is joined against the USDC his wallets paid out in
the day before it: money of his reaching a Hyperliquid account outside the
cluster, through a relay address or straight from a wallet of his, alerts.
The judging is src/relay_watch.py; this script reads and persists.

Reads, all keyless on the official public RPC (measured 2026-12-09): one hour
of the three deposit feeds is three getLogs calls, ~300 deposits and ~0.9 MB,
in under a second. His outbound USDC is read with one OR-list query per
100,000 blocks (the RPC's limit for a multi-value topic) and kept, so each run
reads only what is new. The cursor never passes an unread range.
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import relay_watch as rw  # noqa: E402
from src import utils  # noqa: E402
from src.utils import load_config, save_latest  # noqa: E402

HOSTS = ("https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com",
         "https://arbitrum.drpc.org")
TIMEOUT = (10, 30)
CONFIRM_BLOCKS = 20
FIRST_RUN_BLOCKS = 14_400           # an hour
CHUNK_BLOCKS = 14_400               # ~1 MB of burns an hour (measured)
MIN_CHUNK_BLOCKS = 300
MAX_CHUNKS = 12                     # 12 hours a run; the cursor carries the rest
PAYMENT_CHUNK_BLOCKS = 100_000      # the public RPC's span for a multi-value topic
READ_SECONDS = 100.0
KEEP_FINDINGS = 300
KEEP_ALERTED = 2_000
KEEP_EVIDENCE = 100
PATH = utils.DATA_DIR / "relays" / "latest.json"


class ReadError(RuntimeError):
    pass


class RangeTooWide(ReadError):
    pass


def rpc(method: str, params: list, *, post=None, sleep=time.sleep):
    """First host that answers. A refusal for SIZE is raised as RangeTooWide
    so the caller narrows; anything else moves to the next host."""
    post = post or requests.post
    last = None
    for url in HOSTS:
        for attempt in range(2):
            try:
                r = post(url, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                    "params": params}, timeout=TIMEOUT)
                if r.status_code == 429:
                    sleep(2.0 * (attempt + 1))
                    last = f"{url}: HTTP 429"
                    continue
                body = r.json()
            except Exception as exc:                   # noqa: BLE001 - transport
                last = f"{url}: {type(exc).__name__}: {exc}"
                break
            if isinstance(body, dict) and "result" in body and body.get("error") is None:
                return body["result"]
            message = str((body or {}).get("error") if isinstance(body, dict) else body)
            if any(w in message.lower() for w in ("range", "too many", "more than", "limit",
                                                  "exceed", "too large")):
                raise RangeTooWide(f"{url}: {message[:200]}")
            last = f"{url}: {message[:200]}"
            break
    raise ReadError(last or "no host answered")


def get_logs(flt: dict, lo: int, hi: int, *, call=None, min_blocks: int = MIN_CHUNK_BLOCKS) -> list:
    """Every log in [lo, hi], narrowing on a size refusal; raises on anything else."""
    call = call or rpc
    try:
        return call("eth_getLogs", [{**flt, "fromBlock": hex(lo), "toBlock": hex(hi)}]) or []
    except RangeTooWide:
        if hi - lo + 1 <= min_blocks:
            raise
        mid = (lo + hi) // 2
        return (get_logs(flt, lo, mid, call=call, min_blocks=min_blocks)
                + get_logs(flt, mid + 1, hi, call=call, min_blocks=min_blocks))


def read_deposits(lo: int, hi: int, *, call=None) -> list[dict]:
    ext = get_logs({"address": rw.USDC, "topics": [rw.TRANSFER, None, rw.pad(rw.EXTENSION)]},
                   lo, hi, call=call)
    b2 = get_logs({"address": rw.USDC, "topics": [rw.TRANSFER, None, rw.pad(rw.BRIDGE2)]},
                  lo, hi, call=call)
    burns = get_logs({"address": rw.TOKEN_MESSENGER_V2, "topics": [rw.DEPOSIT_FOR_BURN_V2]},
                     lo, hi, call=call)
    return rw.deposits(rw.transfers(ext), rw.transfers(b2), rw.burns(burns, usdc=rw.USDC))


def read_payments(addresses, lo: int, hi: int, *, call=None) -> list[dict]:
    """USDC transfers FROM any of `addresses` in [lo, hi]."""
    addresses = sorted({rw._low(a) for a in addresses if str(a).startswith("0x")})
    if not addresses or hi < lo:
        return []
    out = []
    start = lo
    while start <= hi:
        end = min(hi, start + PAYMENT_CHUNK_BLOCKS - 1)
        out += rw.transfers(get_logs(
            {"address": rw.USDC, "topics": [rw.TRANSFER, [rw.pad(a) for a in addresses]]},
            start, end, call=call))
        start = end + 1
    return out


class World:
    """His world for this tripwire: the perimeter at its measured weights, plus
    config's own wallets at 1.0 so a ruling counts before trace rebuilds it."""

    def __init__(self, config: dict, perimeter: dict | None):
        from src.boundary.perimeter import Index
        self.index = Index(perimeter)
        self.core = {rw._low(config.get("target_wallet"))}
        self.core |= {rw._low(w) for w in config.get("known_self_wallets") or []}
        self.core.discard("")

    def get(self, address):
        if rw._low(address) in self.core:
            return {"role": "core", "weight": 1.0}
        return self.index.get(address)

    def his_addresses(self) -> set:
        out = set(self.core)
        for address in self.index.members:
            if str(address).startswith("0x") and rw.weight(self.index, address) >= rw.HIS_MIN_WEIGHT:
                out.add(rw._low(address))
        return out


def _read_json(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def plan_window(previous: dict, head: int) -> tuple[int, int]:
    start = int(previous.get("to_block") or 0) + 1 if previous.get("to_block") else head - FIRST_RUN_BLOCKS
    return start, min(head, start + CHUNK_BLOCKS * MAX_CHUNKS - 1)


def update_payments(previous: dict, addresses: set, start: int, end: int, *, call=None) -> dict:
    """The stored record of his outbound USDC, complete from `start -
    LOOKBACK_BLOCKS` to `end` for every address in `addresses`."""
    floor = max(0, start - rw.LOOKBACK_BLOCKS)
    known = set(previous.get("payment_addresses") or [])
    rows = [p for p in previous.get("payments") or [] if int(p.get("block") or 0) >= floor]
    through = int(previous.get("payments_through") or 0)
    old = sorted(addresses & known)
    new = sorted(addresses - known)
    if old:
        rows += read_payments(old, max(floor, through + 1), end, call=call)
    if new:
        rows += read_payments(new, floor, end, call=call)
    seen, unique = set(), []
    for p in rows:
        key = (p.get("tx_hash"), p.get("log_index"))
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return {"payments": sorted(unique, key=lambda p: (p["block"], p["log_index"])),
            "payment_addresses": sorted(addresses), "payments_through": end}


def main() -> int:
    from scripts.check_deposit_sentinels import hl_state
    from src.alerts import alert_relay_deposit

    started = time.monotonic()
    config = load_config()
    previous = _read_json(PATH)
    world = World(config, _read_json(utils.DATA_DIR / "perimeter" / "latest.json"))
    cluster = set(world.core)
    report = {"computed_at": datetime.now(UTC).isoformat(), "read_ok": False, "error": None}
    try:
        head = int(rpc("eth_blockNumber", []), 16) - CONFIRM_BLOCKS
    except ReadError as exc:
        print(f"[relays] Arbitrum head unreadable: {exc} - cursor kept")
        save_latest(str(PATH.parent), {**previous, **report, "error": str(exc)[:300]})
        return 0
    start, end = plan_window(previous, head)
    if end < start:
        print(f"[relays] nothing new (cursor {previous.get('to_block')}, head {head})")
        return 0

    addresses = world.his_addresses()
    try:
        store = update_payments(previous, addresses, start, end, call=rpc)
    except ReadError as exc:
        print(f"[relays] his payments unreadable: {exc} - cursor kept")
        save_latest(str(PATH.parent), {**previous, **report, "error": str(exc)[:300]})
        return 0

    deposits, read_to, error = [], start - 1, None
    lo = start
    while lo <= end:
        hi = min(end, lo + CHUNK_BLOCKS - 1)
        if time.monotonic() - started > READ_SECONDS:
            error = f"read budget spent at block {read_to}"
            break
        try:
            deposits += read_deposits(lo, hi, call=rpc)
        except ReadError as exc:
            error = str(exc)[:300]
            break
        read_to = hi
        lo = hi + 1
    if read_to < start:
        print(f"[relays] deposits unreadable: {error} - cursor kept")
        save_latest(str(PATH.parent), {**previous, **report, "error": error})
        return 0

    contract_cache: dict = dict(previous.get("contracts") or {})

    def is_contract(address):
        a = rw._low(address)
        if a not in contract_cache:
            try:
                code = rpc("eth_getCode", [a, "latest"])
                if not isinstance(code, str) or not code.startswith("0x"):
                    return None
                contract_cache[a] = code not in ("0x", "0x0")
            except ReadError:
                return None
        return contract_cache[a]

    payments = [p for p in store["payments"] if p["block"] <= read_to]
    allocations = rw.carry_allocations(payments, previous)
    judged = rw.judge(deposits, payments, index=world, cluster=cluster, is_contract=is_contract,
                      allocations=allocations)
    known_relays = set(previous.get("relay_addresses") or [])
    alerted = list(previous.get("alerted") or [])
    alerted_set = set(alerted)
    undelivered = []
    findings, evidence = [], []
    for row in list(previous.get("undelivered") or []) + judged:
        level = rw.severity(row, known_relays)
        if level is None:
            evidence.append(row)
            continue
        findings.append({**row, "severity": level})
        key = rw.finding_key(row)
        if key in alerted_set:
            continue
        account = row.get("hl_account")
        state = hl_state(account) if account else {"read_ok": False, "error": "no account named"}
        print(f"[relays] {level} {row['kind']}: {row.get('funders') or row['depositor']} -> "
              f"{row['depositor']} -> HL {account} ${row['amount_usd']:,.2f} via {row['route']} "
              f"tx {row['tx_hash']}")
        if row["kind"] == rw.KIND_HIS_RELAY:
            known_relays.add(row["depositor"])
        if alert_relay_deposit(row, level, state):
            alerted.append(key)
            alerted_set.add(key)
            if row["kind"] in (rw.KIND_RELAY_OUTSIDE, rw.KIND_HIS_WALLET_OUTSIDE) and account:
                try:
                    from src.candidate_registry import observe_candidate
                    observe_candidate(account, {"source": "relay", "positive": True,
                                                "event_id": f"relay:{row['tx_hash']}:{row['log_index']}",
                                                "detail": row, "parent_event_ids": row.get("funding_txs") or [],
                                                "status": "ok"})
                except (ValueError, OSError) as exc:
                    print(f"[relays]   registry: {exc}")
        else:
            undelivered.append(row)

    by_route: dict = {}
    for d in deposits:
        r = by_route.setdefault(d["route"], {"count": 0, "usd": 0.0})
        r["count"] += 1
        r["usd"] = round(r["usd"] + d["amount_usd"], 2)
    report.update({
        "read_ok": error is None, "error": error,
        "from_block": start, "to_block": read_to, "head_block": head,
        "lag_blocks": head - read_to, "blocks_read": read_to - start + 1,
        "deposits_read": len(deposits), "by_route": by_route,
        "his_addresses": sorted(addresses), "payments_tracked": len(payments),
        "funding_allocations": allocations,
        "findings": ((previous.get("findings") or []) + findings)[-KEEP_FINDINGS:],
        "evidence": ((previous.get("evidence") or []) + evidence)[-KEEP_EVIDENCE:],
        "relay_addresses": sorted(known_relays),
        "alerted": alerted[-KEEP_ALERTED:], "undelivered": undelivered,
        "contracts": {a: v for a, v in list(contract_cache.items())[-500:]},
        **{k: v for k, v in store.items() if k != "payments"},
        "payments": [p for p in store["payments"] if p["block"] >= read_to - rw.LOOKBACK_BLOCKS],
    })
    save_latest(str(PATH.parent), report)
    print(f"[relays] blocks {start}..{read_to} (head {head}, {head - read_to} behind): "
          f"{len(deposits)} deposit(s) "
          + ", ".join(f"{k} {v['count']} ${v['usd']:,.0f}" for k, v in sorted(by_route.items()))
          + f"; {len(payments)} payment(s) of his in the look-back from {len(addresses)} address(es); "
          f"{len(findings)} finding(s), {len(evidence)} evidence row(s), {len(undelivered)} undelivered"
          + (f"; stopped: {error}" if error else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
