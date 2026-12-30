#!/usr/bin/env python3
"""Where did large new money into Hyperliquid accounts come from? trace.yml.

    python scripts/run_provenance.py                # the trace.yml step
    python scripts/run_provenance.py --dry-run DIR  # read-only: writes only DIR, no alerts

Spec §7 of docs/superpowers/specs/2026-10-06-boundary-trace-design.md. Owns the
Bridge2 deposit feed (the correlator's complete bridge pool), queues the
accounts large money just entered plus every lead the project holds, and
resolves each one's funding back to its first boundary. Single writer:
data/provenance/.
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import utils  # noqa: E402
from src.boundary.provenance import RESOLVER_VERSION  # noqa: E402

FIRST_RUN_BLOCKS = 14 * 345_600      # 14 days of Arbitrum
POOL_DAYS, POOL_MIN_USD = 30, 10_000.0
QUEUE_MIN_USD = 100_000.0
ACCOUNTS_PER_RUN = 30
LEAD_EVERY = 3              # one slot in three goes to a lead when any is waiting
RETRY_EVERY = 4             # spare slots return to other work when no retries are due
RECENT_S = 6 * 3600
# trace.yml gives this step 360s. One clock bounds every read: the deposit
# walk, the account loop (no account starts with less than MIN_LEFT), the
# Blockscout and HL budgets and the legacy log reads (2026-10-06 dry run: 216s
# on ONE account under a throttled host, with each budget timed separately).
RUN_SECONDS = 200.0
MIN_LEFT = 30.0
CACHE_TTL_S = 7 * 86400
# Bumped when resolution changes, so a record cached by the older resolver is
# resolved again now instead of keeping its verdict for the TTL. 2 (2026-10-06):
# mints, system addresses and Circle's wallet are no funders; an empty hop is
# unresolved; vault withdrawals are not funding.
KEEP_ACCOUNTS, KEEP_FINDINGS = 2000, 500
# Hyperliquid's CCTP extension on Arbitrum: a Circle deposit through it is a
# USDC transfer from the depositor's own address into this contract.
EXTENSION = "0xa95d9c1f655341597c94393fddc30cf3c08e4fce"
EVM_LOOKUPS = 25           # Circle-route payers read on HyperEVM per run (~4 calls each)
HEAD_TTL_S = 30.0          # the HyperEVM head is re-read at most this often


def _read(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def make_label_of(config: dict, data: Path):
    """What each source is, from what the project already measured (rule 9)."""
    from src.boundary.measure import load_services, measured
    from src.trace import store
    services, hot = load_services(config, data)
    contract, busy, known = measured(data)
    try:
        registry = store.load(data / "trace" / "registry")
    except RuntimeError:
        registry = {}

    def label_of(address: str, chain: str):
        a = (address or "").lower()
        if a in hot:
            return "exchange"
        if a in services:
            return "service"
        if chain == "hyperliquid":
            r = registry.get(a) or {}
            return "busy" if r.get("class") == "hub" or (r.get("hl") or {}).get("hub") else None
        if contract(a):
            return "contract"
        if busy(a):
            return "busy"
        return "quiet" if known(a) else None
    return label_of


def extension_payer(entry: dict, usd: float, budget, deadline: float | None = None):
    """Who paid Hyperliquid's Arbitrum CCTP extension `usd` in the 30 minutes
    before the credit: its own USDC transfer in (keyless Blockscout logs)."""
    from src import relay_watch as rw
    from src.boundary import bridge2, logs
    from src.boundary.readers import ReadError
    ts = int(entry.get("ts") or 0)
    if not budget.can(4):
        raise ReadError("read budget spent")
    budget.spend()
    try:
        lo = logs.block_at("arbitrum", ts - 1800, deadline=deadline)
        budget.spend()
        hi = logs.block_at("arbitrum", ts + 120, closest="after", deadline=deadline)
        budget.spend()
        rows = logs.read_logs("arbitrum", bridge2.USDC,
                              {0: bridge2.TOPIC_TRANSFER, 2: bridge2.topic_address(EXTENSION)},
                              lo, hi, deadline=deadline)
        budget.spend()
        burns = logs.read_logs("arbitrum", rw.TOKEN_MESSENGER_V2,
                               {0: rw.DEPOSIT_FOR_BURN_V2, 2: bridge2.topic_address(EXTENSION)},
                               lo, hi, deadline=deadline)
    except logs.LogReadError as exc:
        raise ReadError(str(exc)) from exc           # this run's problem: retried
    if max(len(rows), len(burns)) >= logs.PAGE:
        raise ReadError("extension log window may be truncated")
    # Exact payment + burn in the same transaction and an account-specific
    # hook. Full message reconciliation is reported separately by settlement.
    times = {(str(r.get("transactionHash")).lower(), logs.to_int(r.get("logIndex"))):
             logs.to_int(r.get("timeStamp")) for r in rows}
    hits = [r for r in rw.deposits(rw.transfers(rows), [], rw.burns(burns, usdc=rw.USDC))
            if r["route"] == rw.ROUTE_EXTENSION and r["hl_account"]
            and r["hl_account"] == (entry.get("account") or "").lower()
            and ts - 1800 <= times.get((r["tx_hash"], r["log_index"]), 0) <= ts
            and round(r["amount_usd"] * 1_000_000) == round(usd * 1_000_000)]
    if len(hits) != 1:
        return None
    return {"address": hits[0]["depositor"], "chain": "arbitrum",
            "ts": times[(hits[0]["tx_hash"], hits[0]["log_index"])], "paid_usd": usd,
            "tx_hash": hits[0]["tx_hash"], "log_index": hits[0]["log_index"],
            "burn_index": hits[0]["burn_index"], "basis": "extension_payment_and_hook"}


def circle_source_reader(budget, deadline: float | None = None, *, source=None, extension=None,
                         lookups: int = EVM_LOOKUPS, call=None):
    """The payer behind a credit from Circle's deposit wallet (spec §7.2).

    Read on HyperEVM (`src/boundary/hyperevm.py`): a Circle message names its
    source chain and sender, any other payer is a HyperEVM address. A message
    sent by Hyperliquid's Arbitrum extension names the extension, so the
    depositor is the extension's own transfer of the message's amount. A read
    that failed raises (retried next run); a payer that is not unique is None.
    """
    from src.boundary import hyperevm
    from src.boundary.readers import ReadError
    if source is None:
        call = call or hyperevm_call(deadline)

        def source(account, usd, ts):
            return hyperevm.deposit_source(account, usd, ts, call=call)
    if extension is None:
        def extension(entry, usd):
            return extension_payer(entry, usd, budget, deadline)
    left = [lookups]

    def resolve(entry: dict, account: str):
        usd, ts = entry.get("usd"), int(entry.get("ts") or 0)
        if not usd or not ts:
            return None
        if left[0] <= 0:
            raise ReadError("HyperEVM lookup budget spent")
        left[0] -= 1
        try:
            src = source(account, usd, ts)
        except hyperevm.EvmReadError as exc:
            raise ReadError(str(exc)) from exc
        if src and src["chain"] == "arbitrum" and src["address"] == EXTENSION:
            return extension({**entry, "account": account}, src.get("message_usd") or usd)
        return src
    return resolve


def hyperevm_call(deadline: float | None = None):
    """EVM JSON-RPC on chain 999: logs from SQD's keyless portal, blocks and
    receipts from the public RPC. Never starts a call past `deadline`
    (monotonic). Etherscan is not asked: it dropped chain 999 from its free plan
    on 2026-12-01 and refused every read until 2026-12-17 (src/boundary/hyperevm.py)."""
    from scripts.check_circle_flows import rpc
    from src.boundary import hyperevm
    stamps: dict = {}           # a block's time never changes
    head: list = []             # (read at, block); the head is re-read after HEAD_TTL_S

    def public(method, params):
        if deadline is not None and time.monotonic() >= deadline:
            raise RuntimeError("run deadline reached")
        if method == "eth_getBlockByNumber" and params and params[0] in stamps:
            return stamps[params[0]]
        if method == "eth_blockNumber" and head and time.monotonic() - head[0][0] < HEAD_TTL_S:
            return head[0][1]
        got = rpc(method, params, tries=3)
        if method == "eth_getBlockByNumber" and isinstance(got, dict) and got.get("timestamp"):
            stamps[params[0]] = {"timestamp": got["timestamp"]}
        elif method == "eth_blockNumber":
            head[:] = [(time.monotonic(), got)]
        return got
    return hyperevm.sqd_call(public, deadline=deadline)


def make_inbound(budget, *, deadline: float | None = None, call=None, post=None):
    """Value into an address before a deposit: Blockscout v2 (keyless) for the
    L1s it serves. On HyperEVM one interval covers the entire eligible payment
    window. Do not spend 14 days of calls on contacts ineligible for funding."""
    from src.boundary import hyperevm, provenance, readers
    call = call or hyperevm_call(deadline)       # one per run: its block times are cached
    spans: dict = {}                             # every HyperEVM span read in full, per address

    def inbound(chain, address, since_ts, until_ts):
        if chain != "hyperevm":
            return readers.inbound_transfers(chain, address, since_ts=since_ts,
                                             until_ts=until_ts, budget=budget)
        budget.spend()
        try:
            return hyperevm.inbound_transfers(
                address, since_ts=max(since_ts, until_ts - provenance.FUNDING_WINDOW_S),
                until_ts=until_ts, call=call, post=post, deadline=deadline, cache=spans)
        except hyperevm.EvmReadError as exc:
            raise readers.ReadError(str(exc)) from exc
    return inbound


def focused_ledger(account, post, focus_ts):
    """Two reads at most. Keep the prefix, then seek to a known deposit if
    the first page stopped before it. Never certify the skipped interval."""
    from src.boundary import provenance, readers
    from src.trace import hl_ledger

    rows, error, complete = hl_ledger.read(account, post, start_ms=0, max_pages=1)
    if complete:
        return rows
    if error or not rows:
        if not rows:
            raise readers.ReadError(error or "unusable ledger prefix")
        return provenance.LedgerRows(rows, error=error)
    # On a full page read() withheld ALL rows at its final millisecond.
    # Start immediately after the last retained millisecond when contiguous.
    resume = max(r["time"] for r in rows) + 1
    start = max(resume, (focus_ts - provenance.FOCUS_WINDOW_S) * 1000)
    more, error, complete = hl_ledger.read(account, post, start_ms=start, max_pages=1)
    rows.extend(more)
    if complete and start == resume:
        return rows
    gap = (resume, start) if start > resume else None
    return provenance.LedgerRows(rows, error=error, gap=gap)


def default_readers(config: dict, data: Path, hl_budget, deadline: float) -> dict:
    """The network readers, every one bounded by the run's `deadline` (monotonic)."""
    from scripts.run_trace_engine import paced_post
    from src.boundary import bridge2, logs, provenance, readers, unit
    from src.trace import hl_ledger
    budget = readers.Budget(120, seconds=max(0.0, deadline - time.monotonic()))
    post = paced_post(hl_budget)
    evm = hyperevm_call(deadline)    # one HyperEVM caller a run, so block times are read once

    def ledger(account):
        rows, error, complete = hl_ledger.read(account, post, start_ms=0, max_pages=2)
        if error and not rows:
            raise readers.ReadError(error)
        return rows if complete else provenance.LedgerRows(rows, error=error)
    return {
        "head": lambda: logs.head_block("arbitrum", deadline=deadline),
        "deposits": lambda lo, hi: logs.read_logs("arbitrum", bridge2.USDC,
                                                  bridge2.deposit_topics(), lo, hi,
                                                  deadline=deadline),
        "ledger": ledger,
        "focused_ledger": lambda a, ts: focused_ledger(a, post, ts),
        "unit": lambda a: unit.read_operations(a),
        "inbound": make_inbound(budget, deadline=deadline, call=evm),
        "first_gas": lambda chain, a: readers.first_gas(chain, a, budget=budget),
        "circle_source": circle_source_reader(budget, deadline, call=evm),
        "label_of": make_label_of(config, data),
    }


def queue(data: Path, deposits: list, previous: dict, core: set, *, circle=None, read=None) -> list[tuple]:
    """(rank, -usd, account, reason) — new money first, then the leads.

    Built from the persisted pools (Bridge2 30 days, Circle the correlator's
    window), never from one run's reads alone: the 2026-10-06 dry run queued
    1,529 accounts and reached 2, and work queued only by the run that first
    read it is gone once the cursor moves. The cache says what is done.
    """
    items: dict[str, tuple] = {}

    def add(account, rank, usd, reason):
        a = (account or "").lower()
        if not a.startswith("0x") or a in core:
            return
        key = (rank, -float(usd or 0))
        if a not in items or key < items[a][:2]:
            items[a] = (*key, a, reason)
    read = read or _read
    rotations = read(data / "rotations" / "latest.json")
    for match in rotations.get("findings") or []:
        if (match.get("priority") == "review" and not match.get("retained_since")
                and match.get("anchor") in core):
            add(match.get("wallet"), -1, match.get("deposit_usd"), "split funding")
    for route in rotations.get("bridge_routes") or []:
        if route.get("credit_status") == "credited" and route.get("anchor") in core:
            reason = "Circle payment history" if route["deposit"].get("via") == "cctp" else "Bridge2 payment history"
            add(route.get("wallet"), -1, route["deposit"]["amount"], reason)
    for d in deposits:
        if float(d.get("amount") or 0) >= QUEUE_MIN_USD:
            add(d.get("wallet"), 0, d.get("amount"), "bridge2 deposit")
    if circle is None:
        circle = read(data / "correlations" / "cctp_pool.json").get("deposits") or []
    for d in circle:
        if float(d.get("amount") or 0) >= QUEUE_MIN_USD:
            add(d.get("wallet"), 0, d.get("amount"), "circle deposit")
    for n in read(data / "newborn" / "latest.json").get("newborn") or []:
        add(n.get("wallet"), 1, n.get("account_value"), "newborn")
    for w in read(data / "roster" / "latest.json").get("wallets") or []:
        if w.get("tier") in ("POSSIBLE", "PROBABLE"):
            add(w.get("wallet"), 2, 0, f"roster {w.get('tier')}")
    for a in (read(data / "dormancy" / "latest.json").get("handoffs") or {}):
        add(a, 3, 0, "dormancy handoff")
    for m in read(data / "correlations" / "latest.json").get("matches") or []:
        if m.get("route") == "route_unknown":
            add(m.get("wallet"), 4, m.get("deposit_amount_usd"), "correlation route unknown")
    return sorted(items.values())


def interleave(money: list, leads: list, every: int = LEAD_EVERY) -> list:
    """Every `every`-th slot to a lead (newborn, roster, dormancy, route), so a
    backlog of deposits can never starve the accounts most likely to be his."""
    out, m, n = [], 0, 0
    while m < len(money) or n < len(leads):
        for _ in range(every - 1):
            if m < len(money):
                out.append(money[m])
                m += 1
        if n < len(leads):
            out.append(leads[n])
            n += 1
    return out


def deposit_inputs(bridge, circle):
    """Persist identities per account, so a late event or a missed run
    cannot be masked by a newer global timestamp. Pools bound retention."""
    out = {}
    for route, items in (("bridge2", bridge), ("circle", circle)):
        for item in items:
            wallet = str(item.get("wallet") or "").lower()
            amount = float(item.get("amount") or 0)
            ts = int(item.get("ts") or 0)
            if not wallet or amount < QUEUE_MIN_USD or ts <= 0:
                continue
            key = f"{route}:{item.get('hash') or ''}:{item.get('log_index', '')}:{ts}:{amount}"
            out.setdefault(wallet, {})[key] = {"ts": ts, "route": route, "usd": amount,
                                               "ref": str(item.get("hash") or "").lower()}
    return out


def schedule(work, cache, triggers, retries, now_ts):
    """One retry per four slots while first reads remain. Reuse spare slots.
    Return the focus per account and keep only retries still in scope."""
    money, leads, waiting, retry_work = [], [], {}, []
    focus = {}
    for item in work:
        rank, _, wallet, _ = item
        rec = cache.get(wallet, {})
        inputs = triggers.get(wallet, {})
        changed = inputs.keys() - set(rec.get("checked_deposits", []))
        failed = retries.get(wallet)
        if failed and not (inputs.keys() - set(failed.get("inputs", []))):
            waiting[wallet] = failed
            if failed["next"] > now_ts:
                continue
            retry_work.append(item)
        elif (failed or changed or rec.get("retry") or rec.get("resolver") != RESOLVER_VERSION
              or now_ts - int(rec.get("resolved_at") or 0) >= CACHE_TTL_S):
            (money if rank == 0 else leads).append(item)
        else:
            continue
        if inputs:
            keys = changed or inputs.keys()
            chosen = max(keys, key=lambda k: (inputs[k]["ts"], inputs[k]["usd"], k))
            focus[wallet] = inputs[chosen]
    # Preserve existing value order within a cohort. Fresh deposits should not
    # have to wait for a historical backfill of every larger payment.
    money.sort(key=lambda item: focus.get(item[2], {}).get("ts", 0) < now_ts - RECENT_S)
    retry_work.sort(key=lambda item: waiting[item[2]]["last"])
    first = interleave(money, leads)
    if leads and leads[0][0] < 0:
        first.remove(leads[0])
        first.insert(0, leads[0])
    return interleave(first, retry_work, RETRY_EVERY), focus, waiting


def reschedule(waiting, wallet, inputs, now_ts):
    previous = waiting.get(wallet, {})
    attempts = int(previous.get("attempts", 0)) + 1
    delay = min(6 * 3600, 1800 * (2 ** min(attempts - 1, 4)))
    waiting[wallet] = {"attempts": attempts, "last": now_ts, "next": now_ts + delay,
                       "inputs": sorted(inputs)}


def main(argv=None, *, readers=None, now=None, clock=time.monotonic) -> int:
    from src import alerts
    from src.boundary import attribution as at
    from src.boundary import bridge2, logs, provenance, unit
    from src.boundary import perimeter as pm
    from src.hl_budget import ReadBudget
    from src.trace import store

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", metavar="DIR")
    parser.add_argument("--perimeter", metavar="PATH",
                        help="read the perimeter from PATH (a dry run's own build)")
    args = parser.parse_args(argv)
    config, data = utils.load_config(), utils.DATA_DIR
    now_dt = datetime.fromisoformat(now) if now else datetime.now(UTC)
    now_ts, now_iso = int(now_dt.timestamp()), now_dt.isoformat()
    out_dir = Path(args.dry_run) if args.dry_run else data / "provenance"
    previous = _read(data / "provenance" / "latest.json")
    doc = _read(Path(args.perimeter) if args.perimeter else data / "perimeter" / "latest.json")
    index = pm.Index(doc if doc.get("members") else pm.core_only(config, now_iso))
    started = clock()

    def left() -> float:
        return RUN_SECONDS - (clock() - started)

    with ReadBudget(seconds=RUN_SECONDS, weight_per_minute=500) as hl_budget:
        readers = readers or default_readers(config, data, hl_budget,
                                             deadline=time.monotonic() + RUN_SECONDS)

        # 1. The Bridge2 deposit feed -> the correlator's complete pool.
        pool = _read(data / "provenance" / "bridge_deposits.json")
        cursor = pool.get("cursor")
        walk, start = {"logs": [], "last_block": cursor, "error": None}, None
        try:
            head = int(readers["head"]())
            start = int(cursor) + 1 if cursor is not None else max(0, head - FIRST_RUN_BLOCKS)
            walk = logs.walk(readers["deposits"], start, head, max_calls=40,
                             seconds=min(60.0, max(0.0, left() - MIN_LEFT)), clock=clock)
        except Exception as exc:  # noqa: BLE001 - the head itself was unreadable
            walk["error"] = f"{type(exc).__name__}: {exc}"
        fresh = [{"wallet": d["depositor"], "amount": d["usd"], "ts": d["ts"],
                  "hash": d["tx_hash"], "via": "bridge"}
                 for d in (bridge2.decode_deposit(x) for x in walk["logs"]) if d]
        horizon = now_ts - POOL_DAYS * 86400
        kept = {(d["hash"], d["wallet"]): d for d in (pool.get("deposits") or []) + fresh
                if d["amount"] >= POOL_MIN_USD and int(d["ts"]) >= horizon}
        pool = {"cursor": walk["last_block"], "updated_at": now_iso,
                "read_error": walk.get("error"),
                "deposits": sorted(kept.values(), key=lambda d: d["ts"])}

        # 2. A perimeter member opening its own HL account. Kept across runs by
        # key: the roster's evidence and the dashboard read it from this file.
        member_found = at.classify_all([at.from_bridge2_deposit(
            {"depositor": d["wallet"], "usd": d["amount"], "ts": d["ts"], "tx_hash": d["hash"],
             "log_index": 0}) for d in fresh], index)
        old_members = (previous.get("member_findings") or []) + (previous.get("held_members") or [])
        held_members = [] if doc.get("members") else old_members
        member_kept = {f["key"]: f for f in at.classify_all(old_members, index)} if doc.get("members") else {}
        member_kept.update({f["key"]: f for f in member_found})

        # 3. Queue, skipping accounts resolved inside the cache's lifetime.
        cache = {}
        try:
            cache = store.load(data / "provenance" / "accounts")
        except RuntimeError as exc:
            print(f"[provenance] cache unreadable, starting empty: {exc}")
        # New money re-resolves an account already cached; the rest waits for
        # its TTL unless its last read was cut short.
        seen_ts = int(previous.get("cctp_seen_ts") or 0)
        circle = _read(data / "correlations" / "cctp_pool.json").get("deposits") or []
        inputs = deposit_inputs(pool["deposits"], circle)
        work = queue(data, pool["deposits"], previous, index.core, circle=circle)
        todo, focus, retries = schedule(work, cache, inputs, previous.get("retries") or {}, now_ts)
        retry_attempts = 0
        cooling = sum(f["next"] > now_ts for f in retries.values())

        # 4. Resolve, one account never stopping the run.
        attempted, unreadable, retrying = 0, [], 0
        for _rank, _usd, account, reason in todo:
            if attempted >= ACCOUNTS_PER_RUN or left() < MIN_LEFT:
                break
            attempted += 1
            retry_attempts += int(account in retries)
            target = focus.get(account)
            refs = sorted(inputs.get(account, {}))
            try:
                if target and readers.get("focused_ledger"):
                    ledger = readers["focused_ledger"](account, target["ts"])
                else:
                    ledger = readers["ledger"](account)
                unit_events, unit_error = [], None
                if provenance.needs_unit(ledger):
                    # A Unit read that fails costs only the account's Unit credits:
                    # on 2026-12-17 Unit's API answered 403 to every client and,
                    # read for every USDC send, it failed all 30 accounts of a run.
                    try:
                        unit_events = unit.events(readers["unit"](account))
                    except unit.UnitReadError as exc:
                        unit_error = str(exc)
                record = provenance.resolve(
                    account, ledger=ledger, unit_events=unit_events, index=index,
                    label_of=readers["label_of"], read_inbound=readers["inbound"],
                    read_first_gas=readers["first_gas"], read_ledger=readers["ledger"],
                    circle_source=readers["circle_source"], now_ts=now_ts, unit_error=unit_error, focus=target,
                    payments=inputs.get(account, {}).values())
            except Exception as exc:  # noqa: BLE001
                unreadable.append({"account": account, "error": f"{type(exc).__name__}: {exc}"[:200]})
                reschedule(retries, account, refs, now_ts)
                continue
            record["reason"], record["resolver"] = reason, RESOLVER_VERSION
            record["checked_deposits"] = refs
            cache[account] = record
            if record.get("retry"):
                retrying += 1
                reschedule(retries, account, refs, now_ts)
            else:
                retries.pop(account, None)

    # 5. Keep old records for incremental refresh, never for votes. Regenerate
    # retries from the current evidence, including any changed or lost severity.
    keep = dict(sorted(cache.items(), key=lambda kv: -int(kv[1].get("resolved_at") or 0))
                [:KEEP_ACCOUNTS])
    active = {a: r for a, r in keep.items() if r.get("resolver") == RESOLVER_VERSION}
    reclassified = sum(provenance.reclassify(r, index, readers["label_of"], now_ts)
                       for r in active.values() if r.get("resolved_at") != now_ts)
    found = [f for a, rec in active.items() if a not in index.core for f in provenance.findings(rec)]
    alerted = list(previous.get("alerted") or [])
    undelivered = []
    queue_rows = []
    for row in previous.get("undelivered") or []:
        if row.get("key") in alerted or row.get("kind") == "provenance_touches_his_world":
            continue  # Provenance notices are regenerated from the current resolver below.
        if row.get("kind") == at.KIND_MEMBER_ACTIVE:
            if not doc.get("members"):
                undelivered.append(row)
                continue
            row = at.classify(row, index)
            if not row or row.get("severity") not in at.SEVERITIES or row["key"] in alerted:
                continue
        queue_rows.append(row)
    queue_rows += [f for f in found + member_found
                   if f.get("severity") in at.SEVERITIES and f["key"] not in alerted
                   and f["key"] not in {r.get("key") for r in queue_rows}]
    for row in queue_rows if not args.dry_run else []:
        if row.get("kind") == "provenance_touches_his_world":
            ok = alerts.alert_provenance_hit(row)
        else:
            ok = alerts.alert_boundary_finding(row)
        if ok:
            alerted.append(row["key"])
        else:
            undelivered.append(row)

    # 6. Persist.
    recent = list(active.values())[:50]
    blocks_read = (walk["last_block"] - start + 1
                   if start is not None and walk["last_block"] is not None else 0)
    cctp_ts = [int(d.get("ts") or 0) for d in circle]
    report = {
        "computed_at": now_iso, "deposit_cursor": walk["last_block"],
        "blocks_read": max(0, blocks_read), "deposits_read": len(fresh),
        "read_error": walk.get("error"), "queue": len(todo), "attempted": attempted,
        "deferred_accounts": len(todo) - attempted, "elapsed_s": round(clock() - started, 1),
        "resolved": attempted - len(unreadable), "unreadable_accounts": unreadable[:50],
        "retrying": retrying, "retry_attempts": retry_attempts, "cooling": cooling, "retries": retries,
        "attempted_accounts": [q[2] for q in todo[:attempted]], "reclassified_accounts": reclassified,
        "findings": sorted(found, key=lambda f: -int(f.get("ts") or 0))[:KEEP_FINDINGS],
        "held_members": held_members[:100],
        "member_findings": sorted(member_kept.values(),
                                  key=lambda f: -int(f.get("ts") or 0))[:100],
        "alerted": sorted(set(alerted)), "undelivered": undelivered,
        "resolver": RESOLVER_VERSION, "shared_funders": provenance.shared_funders(active)[:200],
        "cctp_seen_ts": max([seen_ts] + cctp_ts),
        "recent": [{"account": r["account"], "verdict": r.get("verdict"), "reason": r.get("reason"),
                    "routes": sorted({e["route"] for e in r.get("entries") or []}),
                    "usd": round(sum(e["usd"] or 0 for e in r.get("entries") or []), 2),
                    "hop1": [{k: s.get(k) for k in ("address", "class", "role", "family", "usd",
                                                    "chain", "context_only", "funding_usd", "source_refs")}
                             for s in r.get("sources") or [] if s.get("hop") == 1][:4],
                    "resolved_at": r.get("resolved_at"), "complete": r.get("complete")} for r in recent],
        "counts": {"accounts_cached": len(keep), "findings": len(found),
                   "legacy_pending": len(keep) - len(active), "current": len(active),
                   "partial": sum(not r.get("complete") for r in active.values()),
                   "context_only": sum(bool(s.get("context_only")) for r in active.values()
                                       for s in r.get("sources") or []),
                   "verdicts": {v: sum(r.get("verdict") == v for r in active.values())
                                for v in ("touches_his_world", "same_exchange", "exchange",
                                          "unresolved", "unrelated")}},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    utils.atomic_write_json(out_dir / "bridge_deposits.json", pool)
    store.save(out_dir / "accounts", keep)
    utils.atomic_write_json(out_dir / "latest.json", report)
    print(f"[provenance] {len(fresh)} deposit(s) read to block {walk['last_block']}; queue "
          f"{len(todo)}, resolved {report['resolved']}/{attempted}; findings {len(found)}; "
          f"verdicts {report['counts']['verdicts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
