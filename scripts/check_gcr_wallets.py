#!/usr/bin/env python3
"""Tripwire on the addresses GCR's own words led to, and on GCR's Hyperliquid accounts.

Four readings, each a page the day it changes:

  * graph — a GCR address among the counterparties of the target's world (the
    config cluster), read in one walk of the substrate. Flow between GCR and
    HIM: CRITICAL.
  * Hyperliquid — every watched address put to Hyperliquid strictly
    (`strict_post`: a failed read raises and is reported unknown, never clean).
    A known GCR account pages when it acts after its baseline — a fill, a
    ledger row it caused, or an L1 action it signed (the explorer). Any other
    watched address pages when it appears at all.
  * bridge — a GCR address in the complete Bridge2 deposit pool funding
    provenance owns (the per-address Blockscout read this replaced answered
    403 from 2026-10-06).
  * sharers — outside payers into labelled exchange destinations. Review
    the first observed venue role separately from the payment. Exchange
    custody and third-party transfers limit any ownership inference.
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.gcr_wallets import (
    HL_ROLES,
    WATCH_DIR,
    build_report,
    deposit_addresses,
    deposit_sharers,
    load_addresses,
    own_activity_ms,
    ruled_his,
    save,
    watched,
)
from src.utils import DATA_DIR, load_config

# Hyperliquid's info weight per request (1,200 a minute per IP); paced below
# this so the step never trips the limit for the job's later steps.
WEIGHT = {"userRole": 60, "clearinghouseState": 2, "spotClearinghouseState": 2}
DEFAULT_WEIGHT = 20
WEIGHT_PER_MINUTE = 900

# Etherscan chains GCR's deposit addresses were paid on, and the free plan reads.
L1_CHAINS = ("ethereum", "arbitrum")
ETHERSCAN_PAGE = 10_000

# Sharer classification shares one budget across the loop (never one per
# item): what is not reached stays unmeasured and is read next run.
SHARER_SECONDS = 240
# The Hyperliquid reads share one deadline too, under the step's 15 minutes.
HL_SECONDS = 420
TIER_ORDER = {"confirmed": 0, "linked": 1, "exchange_deposit": 2, "lead": 3}
REPROBE_PER_RUN = 10
DAY_MS = 86_400_000


class Pacer:
    """Sleeps so the requests made stay under WEIGHT_PER_MINUTE."""

    def __init__(self, per_minute: int = WEIGHT_PER_MINUTE, sleep=time.sleep):
        self.per_minute, self.sleep = per_minute, sleep

    def __call__(self, kind: str) -> None:
        self.sleep(WEIGHT.get(kind, DEFAULT_WEIGHT) * 60.0 / self.per_minute)


def _read(path: Path) -> dict | None:
    """A JSON file, or None when it is missing or unreadable."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _strict_post():
    from src.cctp_feed import strict_post
    return strict_post


def _explorer(address: str):
    from src.hl_actions import fetch_actions
    return fetch_actions(address)


def _ask(post, pace, body: dict, shape):
    pace(body["type"])
    answer = post(body)
    if not isinstance(answer, shape):
        raise RuntimeError(f"{body['type']}: unexpected answer {type(answer).__name__}")
    return answer


def _ledger_since(post, pace, addr: str, start_ms: int) -> list:
    from src.trace import hl_ledger

    rows, error, complete = hl_ledger.read(
        addr, lambda body: _ask(post, pace, body, list),
        start_ms=max(0, int(start_ms)), max_pages=10)
    if error or not complete:
        raise RuntimeError(error or "incomplete Hyperliquid ledger")
    return rows


def hl_state(addr: str, rec: dict, floor_ms: int = 0, *, post=None, explorer=None,
             pace=None) -> dict:
    """Ask Hyperliquid about one address, strictly. Any failure is read_ok False.

    `userRole` first: "missing" means no account at all and nothing else is
    worth asking; an agent signs for another account, which is presence.

    A known GCR account (`hl_known`) is read for when it last acted: its newest
    fills, its ledger since a day before its baseline, and its signed L1
    actions from the explorer.

    Any other address is asked across its whole surface, because an account can
    exist without a perp position — spot only, in a vault, under a sub-account,
    or having authorised an agent. Two things are deliberately NOT presence,
    because both flagged every address in the cluster when measured naively:
    userFees' `exchange` field is the WHOLE VENUE's volume (only userCross and
    userAdd are the account's), and a fill with dir "Spot Dust Conversion" is
    the venue sweeping balances, not the account trading.
    """
    post = post or _strict_post()
    explorer = explorer or _explorer
    pace = pace or Pacer()
    out = {"read_ok": True, "fills": 0, "outbound_ledger": 0, "account_value": "0",
           "vaults": 0, "subaccounts": 0, "agents": 0, "open_orders": 0,
           "historical_orders": 0, "user_volume": 0.0}
    try:
        role_doc = _ask(post, pace, {"type": "userRole", "user": addr}, dict)
        role = role_doc.get("role")
        if role not in HL_ROLES:
            raise RuntimeError("unrecognised Hyperliquid role")
        out["role"] = role
        if role == "missing":
            out["last_activity_ms"] = None
            return out
        if role == "agent":
            out["agent_of"] = ((role_doc.get("data") or {}).get("user") or "").lower() or None
            return out
        if role == "subAccount":
            out["subaccounts"] = 1
        if role == "vault":
            out["vaults"] = 1

        state = _ask(post, pace, {"type": "clearinghouseState", "user": addr}, dict)
        out["account_value"] = (state.get("marginSummary") or {}).get("accountValue", "0")
        fills = _ask(post, pace, {"type": "userFills", "user": addr}, list)
        out["fills"] = sum(1 for f in fills
                           if "dust conversion" not in str(f.get("dir", "")).lower())

        if rec.get("hl_known"):
            ledger = _ledger_since(post, pace, addr, int(floor_ms) - DAY_MS)
            actions, error = explorer(addr)
            if error:
                raise RuntimeError(f"explorer: {error}")
            out["last_activity_ms"] = own_activity_ms(fills, ledger, addr, actions)
            return out

        ledger = _ledger_since(post, pace, addr, 0)
        # Inbound-only ledger rows are airdrop spam, not the address acting.
        # 0x398d2824... looks "active" on that basis alone and is not.
        out["outbound_ledger"] = sum(
            1 for e in ledger
            if str((e.get("delta") or {}).get("user") or "").lower() == addr.lower())
        for key, req in (("vaults", "userVaultEquities"), ("agents", "extraAgents"),
                         ("open_orders", "openOrders"),
                         ("historical_orders", "historicalOrders")):
            out[key] = max(out[key], len(_ask(post, pace, {"type": req, "user": addr}, list)))
        subs = _ask(post, pace, {"type": "subAccounts", "user": addr}, (list, type(None)))
        out["subaccounts"] = max(out["subaccounts"], len(subs or []))
        fees = _ask(post, pace, {"type": "userFees", "user": addr}, dict)
        total = 0.0
        for row in fees.get("dailyUserVlm") or []:
            for k in ("userCross", "userAdd"):
                try:
                    total += float(row.get(k) or 0)
                except (TypeError, ValueError):
                    pass
        out["user_volume"] = total
    except Exception as exc:                          # noqa: BLE001 - transport
        out["read_ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _canonical():
    from src.chain.assets import load_canonical_contracts
    return load_canonical_contracts(load_config(), DATA_DIR / "labels" / "token_contracts.json")


def _etherscan_rows(doc) -> list:
    if not isinstance(doc, dict):
        raise RuntimeError(f"etherscan: unexpected answer {type(doc).__name__}")
    if str(doc.get("status")) == "1" and isinstance(doc.get("result"), list):
        return doc["result"]
    if "no transactions found" in str(doc.get("message") or "").lower():
        return []
    raise RuntimeError(f"etherscan: {doc.get('message')} {str(doc.get('result'))[:120]}")


def l1_inflows(deposit: str, *, get=None, canonical=None) -> list[dict]:
    """Every payment INTO an L1 deposit address on Ethereum and Arbitrum: tokens
    (a stablecoin valued by contract, anything else unvalued) and native ETH.
    Raises on any read that is not an answer, or a page that may be truncated."""
    from src.boundary.logs import ETHERSCAN_CHAIN_IDS
    from src.chain.assets import STABLES, canonical_symbol
    if get is None:
        from src.utils import etherscan_get as get
    canonical = canonical if canonical is not None else _canonical()
    deposit = deposit.lower()
    rows = []
    for chain in L1_CHAINS:
        for action in ("tokentx", "txlist"):
            got = _etherscan_rows(get({"module": "account", "action": action, "address": deposit,
                                       "startblock": 0, "endblock": 99_999_999_999, "page": 1,
                                       "offset": ETHERSCAN_PAGE, "sort": "asc"},
                                      chain_id=ETHERSCAN_CHAIN_IDS[chain]))
            if len(got) >= ETHERSCAN_PAGE:
                raise RuntimeError(f"etherscan {action} on {chain}: {len(got)} rows, truncated")
            for r in got:
                if str(r.get("to") or "").lower() != deposit or str(r.get("isError")) == "1":
                    continue
                try:
                    ts = int(r.get("timeStamp") or 0)
                    if action == "txlist":
                        eth = int(r.get("value") or 0) / 1e18
                        if eth <= 0:
                            continue
                        usd = None
                    else:
                        eth = None
                        amount = int(r.get("value") or 0) / 10 ** int(r.get("tokenDecimal") or 0)
                        sym = canonical_symbol(r.get("contractAddress"), chain, canonical)
                        usd = amount if sym in STABLES else None
                except (TypeError, ValueError):
                    continue
                rows.append({"src": str(r.get("from") or "").lower(), "usd": usd, "eth": eth,
                             "asset": "ETH" if action == "txlist" else str(r.get("contractAddress") or "").lower(),
                             "log_index": r.get("logIndex"),
                             "ts": ts, "chain": chain, "tx_hash": str(r.get("hash") or "").lower()})
    return rows


def core_inflows(deposit: str, *, post=None, pace=None) -> list[dict]:
    """Every send INTO a HyperCore deposit address, from its own ledger, valued
    by the venue's own `usdcValue`."""
    post = post or _strict_post()
    pace = pace or Pacer()
    deposit = deposit.lower()
    rows = []
    for e in _ledger_since(post, pace, deposit, 0):
        d = e.get("delta") or {}
        if str(d.get("destination") or "").lower() != deposit:
            continue
        try:
            usd = float(d.get("usdcValue")) if d.get("usdcValue") is not None else None
        except (TypeError, ValueError):
            usd = None
        rows.append({"src": str(d.get("user") or "").lower(), "usd": usd, "eth": None,
                     "ts": int(e.get("time") or 0) // 1000, "chain": "hyperliquid",
                     "tx_hash": str(e.get("hash") or "").lower()})
    return rows


def _nonce_reading(address: str, chain: str):
    """Bytecode and nonce over the chain's public RPC (src/chain/activity.py)."""
    from src.chain.activity import CODE_RPC, RPC_FALLBACK, fetch_rpc_activity
    return fetch_rpc_activity(address, chain, url=CODE_RPC.get(chain) or RPC_FALLBACK.get(chain))


def classify_sharer(sharer: dict, *, activity=None, rpc=None, post=None, pace=None) -> dict:
    """Measure sender activity separately from a Hyperliquid role.

    Blockscout's counters read 0 for many old senders, and a zero for an
    address seen sending is no reading at all; its nonce over public RPC is
    one (an EOA's nonce counts what it sent: a person a handful, a hot wallet
    millions). Its Hyperliquid role is asked only of a quiet sender — for any
    other the answer could not change what it is.
    """
    from src.deposit_sentinels import CLASS_QUIET, classify
    post = post or _strict_post()
    pace = pace or Pacer()
    chains = [c for c in sharer.get("chains") or [] if c in L1_CHAINS]
    if chains:
        if activity is None:
            from src.chain.activity import fetch_activity as activity
        rpc = rpc or _nonce_reading
        readings = []
        for c in chains:
            reading = activity(sharer["address"], c)
            if not reading or int(reading.get("txs") or 0) + int(reading.get("token_transfers") or 0) == 0:
                reading = rpc(sharer["address"], c) or reading
            readings.append(reading)
        cls = classify(readings, sender=True)
    else:
        # A HyperCore sender: busy when its ledger fills a whole page.
        page = _ask(post, pace, {"type": "userNonFundingLedgerUpdates",
                                 "user": sharer["address"], "startTime": 0}, list)
        cls = "busy" if len(page) >= 2000 else CLASS_QUIET
    if cls != CLASS_QUIET:
        return {"class": cls, "hl_role": None}
    role = _ask(post, pace, {"type": "userRole", "user": sharer["address"]}, dict).get("role")
    if role not in HL_ROLES:
        raise RuntimeError("unrecognised Hyperliquid role")
    return {"class": cls, "hl_role": role}


def read_sharers(data: dict, previous: dict | None, *, l1=None, core=None,
                 classify=None, deadline: float | None = None, clock=time.monotonic):
    """(sharers, reads, unreadable deposits). Readings are kept between runs:
    a new sharer is classified now; a stored quiet one without an account is
    re-asked for its Hyperliquid role, a few a run, oldest first."""
    l1 = l1 or l1_inflows
    core = core or core_inflows
    classify = classify or classify_sharer
    inflows, unreadable = {}, []
    for venue, reader in (("l1", l1), ("hyperliquid", core)):
        for deposit in deposit_addresses(data, venue=venue):
            try:
                inflows[deposit] = reader(deposit)
            except Exception as exc:                  # noqa: BLE001 - transport
                print(f"[gcr] deposit {deposit} unreadable: {type(exc).__name__}: {exc}")
                unreadable.append(deposit)
    sharers = deposit_sharers(inflows, data)
    stored = dict((previous or {}).get("sharer_reads") or {})
    now_iso = datetime.now(UTC).isoformat()
    # Combine every observed chain before classifying a sender. A quiet
    # reading on one network may coexist with a hub on another.
    by_sender = {}
    for row in sorted(sharers, key=lambda s: -(s.get("last_ts") or 0)):
        sender = by_sender.setdefault(row["address"], {**row, "chains": []})
        sender["chains"] = sorted(set(sender["chains"]) | set(row["chains"]))
    todo = [s for a, s in by_sender.items() if a not in stored]
    stale = []
    for addr, row in by_sender.items():
        read = stored.get(addr)
        if not read or read.get("class") in ("busy", "contract"):
            continue
        # Revisit quiet senders after later payments, a classification gap,
        # or a change in observed networks. No old role survives an outage.
        changed = (row["last_ts"] > (read.get("last_payment_ts") or 0)
                   or row["chains"] != read.get("chains"))
        if changed or read.get("class") == "unmeasured" or read.get("hl_role") in (None, "missing"):
            if changed:
                stored[addr] = {**read, "class": "unmeasured", "hl_role": None}
            stale.append(row)
    stale.sort(key=lambda s: stored[s["address"]].get("checked_at") or "")
    todo += stale[:REPROBE_PER_RUN]
    for s in todo:
        if deadline is not None and clock() > deadline:
            print("[gcr] sharer budget spent; the rest are read next run")
            break
        try:
            stored[s["address"]] = {**classify(s), "checked_at": now_iso, "chains": s["chains"],
                                    "last_payment_ts": s["last_ts"]}
        except Exception as exc:  # Retry an unknown role after other due senders.
            stored[s["address"]] = {"class": "unmeasured", "hl_role": None, "checked_at": now_iso}
            print(f"[gcr] sharer {s['address']} unreadable ({type(exc).__name__})")
    return sharers, stored, unreadable


def read_states(data: dict, previous: dict | None, *, reader=None,
                deadline: float | None = None, clock=time.monotonic) -> dict:
    """Every watched address put to Hyperliquid, GCR's known accounts first,
    then by tier. Past the deadline an address is unknown, never clean."""
    reader = reader or hl_state
    baselines = (previous or {}).get("hl_baselines") or {}
    order = sorted(watched(data).items(),
                   key=lambda kv: (not kv[1].get("hl_known"),
                                   TIER_ORDER.get(kv[1].get("tier"), 9), kv[0]))
    states = {}
    for addr, rec in order:
        if deadline is not None and clock() > deadline:
            states[addr] = {"read_ok": False, "error": "not reached in this run's budget"}
            continue
        floor = max(int(rec.get("hl_baseline_ms") or 0),
                    int((baselines.get(addr) or {}).get("last_activity_ms") or 0))
        states[addr] = reader(addr, rec, floor)
    return states


def cluster_graph(config: dict) -> set:
    """Every counterparty of the target's world (the config cluster), one walk."""
    from src.chain.collect import records_by_wallet
    cluster = {w.lower() for w in [config.get("target_wallet") or ""]
               + list(config.get("known_self_wallets") or []) if w}
    graph = set()
    for rows in records_by_wallet(sorted(cluster)).values():
        for r in rows:
            for key in ("src", "dst"):
                v = str(r.get(key) or "").lower()
                if v:
                    graph.add(v)
    return graph - cluster


def _pending(report, previous, config, data, states, pool, graph_failed):
    """Keep observations separate from delivery and recheck pending claims.

    A changed role or ruling can invalidate a lead. A failed read must
    preserve the pending item until the evidence can be checked again.
    """
    excluded = {str(a).lower() for a in config.get("known_self_wallets") or ()}
    excluded.add(str(config.get("target_wallet", "")).lower())
    excluded.update(a.lower() for a, r in (config.get("casebook_rulings") or {}).items()
                    if isinstance(r, dict) and r.get("verdict") in ("him", "not_him"))
    missing = {r["address"] for r in report["unreadable"]}
    senders = {r["address"]: r for r in report["sharer_hl_accounts"]}
    labels = watched(data)
    graph = {r["address"]: r for r in report["graph_hits"]}
    deposits = pool.get("deposits") if isinstance(pool, dict) else None
    bridge = {(str(r.get("wallet")).lower(), r.get("hash")) for r in (deposits if isinstance(deposits, list) else [])
              if isinstance(r, dict)}
    pending = {}
    for notice in (previous or {}).get("undelivered") or []:
        kind, hit = notice["kind"], notice["hit"]
        addr = hit["address"]
        if addr in excluded:
            continue
        held = addr in missing
        if kind == "new_hl_accounts":
            if addr in senders:
                hit = senders[addr]
            elif held or hit.get("deposit") in missing:
                held = True
            else:
                continue
        elif kind == "graph":
            if report["ruled"]:
                continue
            if graph_failed or held or (hit.get("deposit") and hit["deposit"] in missing):
                held = True
            elif addr in graph:
                hit = graph[addr]
            else:
                continue
        elif kind == "bridge" and addr in labels:
            held = any("Bridge2" in r["why"] for r in report["unreadable"])
            if not held and (addr, hit["hash"]) not in bridge:
                continue
        elif kind == "hyperliquid" and addr in labels:
            if not held:
                state = states.get(addr) or {}
                if hit.get("woke"):
                    if (state.get("last_activity_ms") or 0) < hit["last_activity_ms"]:
                        continue
                elif not any(r["address"] == addr for r in report["hyperliquid_hits"]):
                    continue
        else:
            continue
        pending[_key(kind, hit)] = {**notice, "hit": hit, "held": held}

    for kind, hits in report["due"].items():
        for hit in hits:
            if hit["address"] not in excluded:
                pending.setdefault(_key(kind, hit), {"kind": kind, "hit": hit, "held": False,
                                                     "first_seen": report["computed_at"], "attempts": 0})
    return list(pending.values())


def _key(kind, hit):
    return kind, hit["address"], hit.get("hash") or hit.get("last_activity_ms") or ""


def _deliver(report, alert):
    """Persist pending events with the baseline before any external effect."""
    queue = report["undelivered"]
    delivery = report["delivery"] = {"attempted": 0, "failed": 0,
                                     "held": sum(n["held"] for n in queue)}
    save(report)
    if not queue:
        return
    report["undelivered"] = [n for n in queue if n["held"]]
    for notice in queue:
        if notice["held"]:
            continue
        delivery["attempted"] += 1
        try:
            delivered = alert(notice["kind"], notice["hit"])
        except Exception as exc:  # Transport can fail independently of the read.
            print(f"[gcr] notification failed ({type(exc).__name__})")
            delivered = False
        if delivered is False:
            delivery["failed"] += 1
            notice["attempts"] += 1
            report["undelivered"].append(notice)
    if report["undelivered"]:
        report["clean"] = False
        report["reading"] += f" {len(report['undelivered'])} notice(s) awaiting delivery or recheck."
    save(report)


def main(*, now: datetime | None = None, graph=None, states=None, pool=None,
         sharer_reader=None, alert=None) -> int:
    data = load_addresses()
    if not data:
        print("[gcr] no address labels on disk — nothing to watch")
        return 1
    config = load_config()
    previous = _read(WATCH_DIR / "latest.json")
    started = time.monotonic()

    graph_failed = False
    if graph is None:
        try:
            graph = cluster_graph(config)
        except Exception as exc:                      # noqa: BLE001
            print(f"[gcr] graph unreadable: {type(exc).__name__}: {exc}")
            graph = set()
            graph_failed = True

    if states is None:
        states = read_states(data, previous, deadline=time.monotonic() + HL_SECONDS)

    if pool is None:
        pool = _read(DATA_DIR / "provenance" / "bridge_deposits.json")

    reader = sharer_reader or (lambda: read_sharers(
        data, previous, deadline=time.monotonic() + SHARER_SECONDS))
    sharers, reads, unreadable = reader()

    ruled = ruled_his(config, data)
    report = build_report(graph_addresses=graph, hl_states=states, bridge_pool=pool,
                          data=data, previous=previous, sharers=sharers,
                          sharer_reads=reads, sharers_unreadable=unreadable, now=now,
                          ruled=ruled)
    if graph_failed:
        report["unreadable"].append({"address": None, "status": "unknown", "why": "transfer graph unreadable"})
        report.update(coverage="partial", clean=False)
        report["reading"] += " Transfer graph unavailable."
    report["undelivered"] = _pending(report, previous, config, data, states, pool, graph_failed)
    report["sharer_reads"] = reads
    report["deposit_reads"] = {"total": len(deposit_addresses(data))
                               + len(deposit_addresses(data, venue="hyperliquid")),
                               "unreadable": len(unreadable)}
    report["seconds"] = round(time.monotonic() - started, 1)

    print(f"[gcr] watching {report['watched']} address(es) against {len(graph)} "
          f"counterparties, {len(sharers)} deposit relationships, "
          f"{len(report['sharer_hl_accounts'])} senders with a Hyperliquid account")
    for kind, hits in report["due"].items():
        for hit in hits:
            print(f"[gcr]   {kind.upper():<16} {hit['address']}  {hit.get('why') or ''}")
    for u in report["unreadable"]:
        print(f"[gcr]   UNREADABLE {u['address']}  {u['why']}")
    print(f"[gcr] {report['reading']}")

    if alert is None:
        from functools import partial

        from src.alerts import alert_gcr
        alert = partial(alert_gcr, ruled=bool(ruled))
    _deliver(report, alert)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
