# src/trace/engine.py
"""One run of the trace engine: follow his money until it reaches Hyperliquid.

Work is a set of small units — (address, source) — never "expand a wallet":

    hl        the address's Hyperliquid ledger, incrementally from a cursor
    classify  whole-chain activity (keyless Blockscout), so a busy address or a
              contract is a boundary BEFORE anything is spent sweeping it
    l1        the existing per-chain substrate sweep, for quiet wallets holding
              his money that nothing has swept

Each unit records its own result and error. One failing never blocks another,
and a partial read is progress (the 2026-10-04 rule). Order comes from how much
of HIS money reached an address (`value.his_money`), not from how much anyone
sent it. Spec: docs/superpowers/specs/2026-10-04-trace-engine-design.md.

All IO goes through injected callables so a run is testable offline.
"""

from __future__ import annotations

import math
import time
from bisect import bisect_right
from datetime import UTC, datetime

from src.cctp_feed import FORWARDER_FALLBACK
from src.chain.events import stored_log_index
from src.trace import counterparties, hl_ledger, patterns, value

# Classes. Boundaries pass on none of his money and are never walked.
CLUSTER = "cluster"
SERVICE = "service"          # curated label or configured service
CEX_DEPOSIT = "cex_deposit"  # L1 address forwarding to an exchange hot wallet
HL_DEPOSIT = "hl_deposit"    # HyperCore address forwarding to an exchange hub
HL_FORWARDER = "hl_forwarder"  # Repeated sweeps with a small residual. Review only.
HUB = "hub"                  # HL account with hub-scale fan degree
CONTRACT = "contract"
BUSY = "busy"
QUIET = "quiet_eoa"
UNKNOWN = "unknown"
BOUNDARY_CLASSES = {SERVICE, CEX_DEPOSIT, HL_DEPOSIT, HL_FORWARDER, HUB, CONTRACT, BUSY}

# HyperCore system addresses (0x20…<token index>, 0x2222…): moves to them are
# transfers to HyperEVM or Circle withdrawals, already decoded elsewhere.
SYSTEM_PREFIXES = ("0x20000000000000000000000000000000000000", "0x2222222222")

SINGLE_PURPOSE_TXS = 100

DEFAULTS = {
    "hl_reads": 60,            # ledger units per run (HL weight is paced too)
    "classify_reads": 25,      # Blockscout activity readings per run
    "l1_sweeps": 6,            # substrate sweeps per run
    "seconds": 180,            # whole run; step timeout is larger (rule: order)
    "min_reach_usd": 10_000,   # an HL account reached by at least this much of his money
    "min_keep_usd": 1_000,     # below this, an address is not worth remembering
    "min_reach_share": 0.05,   # his money must be at least this share of its inflow
    "max_wallet_records": 5_000,  # stored history beyond this is not one person's wallet
    "hl_refresh_s": 6 * 3600,  # cluster/linked ledgers re-read this often
    "anchor_refresh_s": 15 * 60,  # rotation search benefits from every trace cycle
    "l1_refresh_s": 3 * 86400, # a quiet wallet holding his money is re-swept this often
}


def _low(a) -> str:
    return (a or "").strip().lower()


def _now_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def is_system(address: str) -> bool:
    address = _low(address)
    return address == FORWARDER_FALLBACK or address.startswith(SYSTEM_PREFIXES)


def classify(address: str, record: dict, *, cluster, services, inferred, activity,
             l1_seen: bool = False, has_code: bool = False, l1_sender: bool = False) -> str:
    """The class of one address from everything already known about it. Pure.

    `activity` is the list of whole-chain readings for the address (rule 9:
    nothing unmeasured is ever quiet). For an address seen only inside
    Hyperliquid, its own ledger read and found not to be a hub is the measure.
    An address seen on L1 needs an L1 reading: HL rows alone (airdrops land on
    token contracts too — 0x5d3a1ff2, 2026-10-04) never make it a person.
    """
    a = _low(address)
    if a in cluster:
        return CLUSTER
    if a in services or is_system(a):
        return SERVICE
    hl = record.get("hl") or {}
    if hl.get("hub"):
        return HUB
    if (record.get("l1") or {}).get("busy_history"):
        return BUSY
    if hl.get("deposit_hub"):
        return HL_DEPOSIT
    if hl.get("forwarding_review"):
        return HL_FORWARDER
    if a in inferred:
        return CEX_DEPOSIT
    if has_code:
        return CONTRACT
    seen_on = len(activity or [])
    readings = [r for r in activity or [] if isinstance(r, dict)]
    if l1_sender:
        # An address seen SENDING cannot have zero activity: such a reading is
        # a counter Blockscout never computed (0x153e996e, a Circle relayer).
        readings = [r for r in readings
                    if int(r.get("txs") or 0) + int(r.get("token_transfers") or 0) > 0]
    if any(r.get("is_contract") for r in readings):
        return CONTRACT
    from src.chain.activity import is_busy
    if any(is_busy(r) for r in readings):
        return BUSY
    # Quiet only when measured on EVERY chain it was seen on (rule 9): a wallet
    # read quiet on one chain and unread on another was swept on 2026-10-05
    # and held 131K records.
    if readings and len(readings) == seen_on:
        return QUIET
    if not l1_seen and hl.get("read_ok") and hl.get("rows") and not hl.get("incomplete"):
        return QUIET
    return UNKNOWN


def priority(info: dict, cls: str, record: dict, now_ts: float) -> float:
    """Where the next unit is most likely to lead to an HL account of his."""
    usd = float(info.get("in_usd") or 0)
    money = min(1.0, math.log10(1 + usd) / 9) + (0.05 if info.get("unvalued") else 0)
    weight = {QUIET: 1.0, UNKNOWN: 0.7}.get(cls, 0.0)
    if (record.get("hl") or {}).get("rows"):
        weight *= 1.5
    return round(money * weight * (0.9 ** max(0, int(info.get("depth") or 1) - 1)), 6)


def l1_edges(records) -> list[dict]:
    """Substrate records as the minimal edge shape the engine reads."""
    out = []
    for r in records or []:
        if r.get("spam"):
            continue
        out.append({**{k: r[k] for k in ("amount", "block", "kind", "token_address", "tx_hash", "removed",
                                        "chain_id", "isError", "txreceipt_status",
                                        "transaction_index", "block_hash", "raw_value", "value_basis")
                       if k in r},
                    "id": r.get("id"), "src": _low(r.get("src")), "dst": _low(r.get("dst")),
                    "amount_usd": r.get("amount_usd"), "ts": int(r.get("ts") or 0),
                    "chain": r.get("chain"), "asset": r.get("asset")})
        if (index := stored_log_index(r)) is not None:
            out[-1]["log_index"] = index
    return out


def reverse(edges) -> list[dict]:
    return [{**e, "src": e["dst"], "dst": e["src"]} for e in edges]


def run(*, cluster, registry: dict, hl_store: dict, previous: dict | None,
        l1_records_for, hl_post, activity, sweep, services: set, inferred: set,
        research_ledgers=(), review_tokens=None, review_excluded=frozenset(),
        review_native=True,
        cex_hot: set = frozenset(), code: dict | None = None,
        already_swept: set = frozenset(), budgets: dict | None = None, now_ts: float | None = None,
        clock=time.monotonic) -> dict:
    """One bounded run. Mutates `registry` and `hl_store`; returns the report.

    l1_records_for(addresses) -> {address: [substrate records]}
    hl_post(body) -> list            (raises on failure; paced by the caller)
    activity.get(address, chain) / .cached(address, chain) -> reading | None
                                     (chain.activity.ActivityCache)
    sweep(address) -> sweep result   (chain.collect.sweep_wallet, bound)
    code: {"chain:address": has bytecode}   (labels/code_cache.json)
    already_swept: wallets the substrate already holds a sweep for — read, not re-swept
    """
    b = {**DEFAULTS, **(budgets or {})}
    now_ts = now_ts if now_ts is not None else time.time()
    started = clock()
    cluster = {_low(c) for c in cluster}
    spent = {"hl": 0, "classify": 0, "l1": 0}
    errors: list[dict] = []
    needs_lookup = getattr(activity, "needs_lookup", lambda *_: True)
    unsupported_unpriced = set()

    def out_of_time() -> bool:
        return clock() - started >= b["seconds"]

    def refresh_activity(addr, chain):
        if ((addr, chain) in tried_classify or spent["classify"] >= b["classify_reads"]
                or getattr(activity, "out_of_time", False) or out_of_time() or not needs_lookup(addr, chain)):
            return
        tried_classify.add((addr, chain))
        prior_failures = getattr(activity, "failed", 0)
        reading = activity.get(addr, chain)
        if getattr(activity, "out_of_time", False):
            reason = "unmeasured: out of time"
        else:
            spent["classify"] += 1
            if reading is not None and prior_failures == getattr(activity, "failed", 0):
                return
            reason = "refresh failed, using stale reading" if reading else "unmeasured: no reading"
        errors.append({"unit": "classify", "address": addr, "chain": chain, "error": reason})

    def rec(addr: str) -> dict:
        return registry.setdefault(addr, {"first_seen": _now_iso(now_ts)})

    code = code or {}
    already_swept = {_low(a) for a in already_swept}
    known: set = set()
    tried_hl, tried_l1, tried_classify = set(), set(), set()

    # Prune on entry as well as on exit: a registry bloated by an earlier run
    # (63,660 entries on 2026-10-05) must not be paid for before it is fixed.
    for a in [a for a, r in registry.items()
              if a not in cluster and not (r.get("hl") or {}).get("read_at")
              and not (r.get("l1") or {}).get("swept_at")
              and float((r.get("his_money") or {}).get("in_usd") or 0) < b["min_keep_usd"]]:
        registry.pop(a)

    def swept_addresses() -> set:
        mine = {a for a, r in registry.items() if (r.get("l1") or {}).get("swept_at")}
        # Histories are loaded only for wallets holding a real share of his
        # money (`known`): value-directed, one depth deeper per pass. Loading
        # every wallet ever swept put 292K edges into one run (2026-10-05).
        return cluster | ((mine | already_swept) & known)

    def all_edges():
        edges = []
        for addr, rows in l1_records_for(sorted(swept_addresses())).items():
            # A stored history this large is infrastructure, not a person: it
            # becomes a boundary and its history is not walked (2026-10-05:
            # 705K edges from WETH, Paraswap and CoW left no time for a unit).
            total = getattr(rows, "total", len(rows))   # a caller may pre-trim
            if addr not in cluster and total > b["max_wallet_records"]:
                rec(addr).setdefault("l1", {})["busy_history"] = total
                edges.extend(l1_edges([r for r in rows if _low(r.get("src")) in cluster
                                       or _low(r.get("dst")) in cluster]))
                continue
            edges.extend(l1_edges(rows))
        for rows in hl_store.values():
            edges.extend(rows)
        return value.reconcile(edges)

    chain_index: dict[str, set] = {}
    senders: set = set()
    vaults: set = set()
    inferred = {_low(a) for a in inferred}

    def infer(edges) -> None:
        # A wallet swept THIS run can be a deposit address; the graph's own
        # inference only runs after, so without this it would be walked as a
        # wallet for a run first. Same rule as everywhere: labels.infer_*.
        from src.chain.labels import infer_deposit_addresses
        if not cex_hot:
            return
        l1 = [e for e in edges if e.get("chain") != hl_ledger.CHAIN]
        inferred.update(infer_deposit_addresses(l1, cex_hot))
        # Deposit by deposit as well: the rule above calls a deposit address
        # used for weeks a wallet (patterns.l1_deposit_hot).
        watched = {addr: [] for addr in swept_addresses() - cluster - inferred}
        for edge in l1:
            for endpoint in (edge["src"], edge["dst"]):
                if endpoint in watched:
                    watched[endpoint].append(edge)
        for addr, incident in watched.items():
            if incident and patterns.l1_deposit_hot(incident, addr, hot=cex_hot):
                inferred.add(addr)

    def index(edges) -> None:
        chain_index.clear()
        senders.clear()
        vaults.clear()
        for e in edges:
            c = e.get("chain")
            if e.get("kind") == "vaultDeposit":
                vaults.add(e["dst"])
            elif e.get("kind") == "vaultWithdraw":
                vaults.add(e["src"])
            if not c or c == hl_ledger.CHAIN:
                continue
            chain_index.setdefault(e["src"], set()).add(c)
            senders.add(e["src"])
            chain_index.setdefault(e["dst"], set()).add(c)

    def chains_of(addr: str, _edges=None) -> list[str]:
        return sorted(chain_index.get(addr, ()))

    def class_of(addr: str, _edges=None) -> str:
        if addr in vaults and addr not in cluster:
            return SERVICE
        chains = chains_of(addr)
        readings = [activity.cached(addr, c) for c in chains]
        return classify(addr, registry.get(addr) or {}, cluster=cluster, services=services,
                        inferred=inferred, activity=readings, l1_seen=bool(chains),
                        has_code=any(code.get(f"{c}:{addr}") is True for c in chains),
                        l1_sender=addr in senders)

    def read_hl(addr: str) -> None:
        tried_hl.add(addr)
        r = rec(addr)
        hl = r.setdefault("hl", {})
        old_cursor = int(hl.get("cursor_ms") or 0)
        # An existing ledger cursor says nothing about archived withdrawals.
        # Backfill once for each new anchor, keeping the incremental cursor
        # intact across budget stops or failures.
        index_exits = addr in cluster or addr in research or hl.get("exits_indexed")
        replay = (index_exits and not hl.get("exits_indexed")
                  or addr in research and (not hl.get("deposits_indexed") or not hl.get("circle_indexed")))
        cursor = int(hl.get("replay_ms") or 0) if replay else old_cursor
        rows, err, complete = hl_ledger.read(addr, hl_post, start_ms=cursor, max_pages=2)
        spent["hl"] += 1
        hl["read_at"] = _now_iso(now_ts)
        if err and not rows:
            hl["error"] = err
            hl["read_ok"] = False
            errors.append({"unit": "hl", "address": addr, "error": err})
            return
        stored = hl_store.get(addr, [])
        hl["read_ok"] = True
        hl.pop("error", None)
        hl["rows"] = int(hl.get("rows") or 0) + sum(x["time"] >= old_cursor for x in rows)
        if rows:
            end = max(x["time"] for x in rows) + 1
            hl["cursor_ms"] = max(old_cursor, end)
            if replay:
                hl["replay_ms"] = end
        if index_exits:
            history = list(hl.get("exit_history") or []) + hl_ledger.exits(rows, addr)
            # Preserve contradictory observations for rotation._events. A
            # last-write-wins merge would turn either amount into a match.
            by_id = {(p["time_ms"], p["hash"], p["amount"], p["via"], p.get("nonce", -1)): p
                     for p in history}
            hl["exit_history"] = [by_id[k] for k in sorted(by_id)]
            if replay or hl.get("deposits_indexed"):
                for name, incoming in (("bridge_deposits", hl_ledger.bridge_deposits(rows)),
                                       ("circle_deposits", hl_ledger.circle_deposits(rows, addr))):
                    deposits = [*hl.get(name, []), *incoming]
                    credits = {(p["time_ms"], p["hash"], p["amount"]): p for p in deposits}
                    hl[name] = [credits[k] for k in sorted(credits)]
                if complete:
                    hl["deposits_indexed"] = True
                    if replay:
                        hl["circle_indexed"] = True
            if complete:
                hl["exits_indexed"] = True
                hl.pop("replay_ms", None)
        if not complete:
            hl["incomplete"] = True
            if err:
                errors.append({"unit": "hl", "address": addr, "error": err, "partial": True})
        else:
            hl.pop("incomplete", None)
        fresh = hl_ledger.normalise(rows, addr)
        versions = {(e["id"], value.event_version(e)) for e in stored}
        history = stored + [e for e in fresh if (e["id"], value.event_version(e)) not in versions]
        busy, hub = patterns.history_shape(history, addr) if addr not in cluster else (False, None)
        if addr not in cluster and (busy or hl["rows"] >= patterns.SATURATED_ROWS):
            hl["hub"] = True           # summary only: a hub's ledger is never stored
            hl.pop("deposit_hub", None)
            hl.pop("forwarding_review", None)
            hl.pop("exit_history", None)
            hl.pop("bridge_deposits", None)
            hl.pop("circle_deposits", None)
            hl.pop("circle_indexed", None)
            hl.pop("deposits_indexed", None)
            hl.pop("exits_indexed", None)
            hl_store.pop(addr, None)
            return
        if complete:
            hl.pop("forwarding_review", None)
            if addr in cluster:
                hl.pop("hub", None)  # a prior summary cannot freeze an enrolled account
            if hub:
                hl["deposit_hub"] = hub
            else:
                hl.pop("deposit_hub", None)
                if addr not in cluster and (review := patterns.forwarding_review(history, addr)):
                    hl["forwarding_review"] = review
        hl_store[addr] = history

    def sweep_due(addr: str, r: dict) -> bool:
        """Never swept, or stale while it still holds a real share of his money.

        A relay that sits on his money and moves it weeks later is the delayed
        route the 2026-09-25 review flagged; the sweep is incremental from its
        cursors, so looking again costs a few calls.
        """
        swept_at = (r.get("l1") or {}).get("swept_at")
        if not swept_at:
            return True
        try:
            age = now_ts - datetime.fromisoformat(swept_at).timestamp()
        except (TypeError, ValueError):
            return True
        held = max(float((side.get(addr) or {}).get("in_usd") or 0) for side in (money, funding))
        return age >= b["l1_refresh_s"] and held >= b["min_reach_usd"]

    money: dict = {}
    funding: dict = {}

    def due_hl(addr: str) -> bool:
        if addr in tried_hl:
            return False
        hl = (registry.get(addr) or {}).get("hl") or {}
        if addr in cluster and not hl.get("exits_indexed"):
            return True
        if not hl.get("read_at"):
            return True
        if hl.get("hub") and addr not in cluster:
            return False
        try:
            last = datetime.fromisoformat(hl["read_at"]).timestamp()
        except (TypeError, ValueError):
            return True
        refresh = b["hl_refresh_s"]
        if addr in cluster:
            refresh = min(refresh, b["anchor_refresh_s"])
        return now_ts - last >= refresh or hl.get("incomplete") or not hl.get("read_ok")

    # 1. His own wallets first: their HL ledgers name his first HL-native hop.
    research = []
    for addr in sorted(cluster):
        if spent["hl"] >= b["hl_reads"] or out_of_time():
            break
        if due_hl(addr):
            read_hl(addr)

    # A forwarding address is a stop for propagation, but it needs a new
    # reading to reveal another sender or contradict the old classification.
    due_deposits = sorted((hl.get("read_at") or "", addr)
                          for addr, record in registry.items() if addr not in cluster
                          and (hl := record.get("hl")) and (hl.get("deposit_hub") or hl.get("forwarding_review"))
                          and not hl.get("hub") and due_hl(addr))
    for _, addr in due_deposits[:2]:
        if spent["hl"] >= b["hl_reads"] or out_of_time():
            break
        read_hl(addr)

    # Never-read peers first, then least recently attempted. Repeated
    # failures cannot monopolise both slots. Ties preserve detector rank.
    def last_attempt(addr):
        return (registry.get(_low(addr), {}).get("hl") or {}).get("read_at") or ""

    def blocked_peer(addr, chain):
        state = registry.get(addr) or {}
        hl = state.get("hl") or {}
        return (addr in review_excluded or addr in services or addr in inferred or is_system(addr)
                or code.get(f"{chain}:{addr}") is True or state.get("class") in BOUNDARY_CLASSES
                or hl.get("hub") or hl.get("deposit_hub") or (state.get("l1") or {}).get("busy_history"))

    follow, refresh = [], []
    if review_tokens:
        follow, refresh = counterparties.followups(
            previous, anchors=cluster, blocked=blocked_peer, activity=activity.cached, now=now_ts)
    # Advance after an attempt, even if the provider failed or the job
    # consistently misses the same wall-clock slots.
    last_review = (previous or {}).get("counterparty_refresh") or []
    if refresh and b["classify_reads"] and not out_of_time():
        start = bisect_right(refresh, tuple(last_review))
        for addr, chain in refresh[start:] + refresh[:start]:
            if reconsider := getattr(activity, "reconsider_empty", None):
                reconsider(addr, chain)
            if needs_lookup(addr, chain):
                refresh_activity(addr, chain)
                last_review = [addr, chain]
                break
    # Rotation ledgers have priority. Structural inquiries share the same
    # two peer slots and may occupy only one of them.
    requested = sorted(research_ledgers or (), key=last_attempt)
    requested.extend(sorted((w for w in follow if w not in requested and due_hl(w)), key=last_attempt)[:1])
    for raw in requested:
        if len(research) >= 2 or spent["hl"] >= b["hl_reads"] or out_of_time():
            break
        addr = _low(raw)
        state = registry.get(addr, {})
        if (not addr or addr in research or addr in cluster or addr in review_excluded
                or addr in services or addr in inferred
                or is_system(addr) or state.get("class") in BOUNDARY_CLASSES
                or (state.get("hl") or {}).get("hub") or (state.get("hl") or {}).get("deposit_hub")):
            continue
        hl = registry.get(addr, {}).get("hl") or {}
        if (not hl.get("exits_indexed") or not hl.get("deposits_indexed")
                or not hl.get("circle_indexed") or due_hl(addr)):
            research.append(addr)
            read_hl(addr)

    # 2-4. Rank by his money, then spend each source's budget on the best units.
    # Each pass can expose one more cached L1 history. Never pay twice
    # for an unsuccessful unit just because the graph is deeper.
    for _pass in range(value.MAX_DEPTH):
        if out_of_time():
            break
        before = len(known), sum(spent.values())
        edges, uncertain, _ = all_edges()
        index(edges)
        infer(edges)
        classes = {a: class_of(a) for a in {e["src"] for e in edges} | {e["dst"] for e in edges}}
        boundaries = {a for a, c in classes.items() if c in BOUNDARY_CLASSES}
        # Keep unmeasured endpoints on the lookup queue. Never project their
        # payments onto the next address until they have passed classification.
        stops = boundaries | uncertain | {a for a, c in classes.items() if c == UNKNOWN}
        money = value.his_money(edges, seeds=cluster, boundaries=stops, reconciled=True)
        funding = value.his_money(edges, seeds=cluster, boundaries=stops, upstream=True, reconciled=True)
        # Only wallets holding a real amount of his money are worth loading
        # from the substrate: a busy wallet swept elsewhere (0x160f6ef9) floods
        # the run with thousands of counterparties (2026-10-05: 1.2M edges).
        known.update(a for side in (money, funding) for a, info in side.items()
                     if a not in boundaries and float(info["in_usd"]) >= b["min_keep_usd"])
        best: dict[str, float] = {}
        # Anyone can emit an ERC-20 Transfer naming a wallet. A worthless
        # unsolicited ticker alone cannot justify an address or ledger query.
        # A recognised major missing a price or native gas still can.
        # An unpriced direct contact on the first pass must not exhaust the
        # budget before a funded wallet's stored history can be looked up.
        defer_unpriced = len(known) > before[0] and _pass + 1 < value.MAX_DEPTH
        price_missing = set()
        for edge in edges:
            if edge.get("amount_usd") is not None:
                continue
            a, w = edge["src"], edge["dst"]
            if a not in cluster:
                a, w = w, a
            if a not in cluster or w in cluster:
                continue
            if edge.get("kind") == "erc20" and edge.get("value_basis") != "price_unavailable":
                unsupported_unpriced.add(w)
            else:
                price_missing.add(w)
        for side in (money, funding):
            for a, info in side.items():
                # Units are spent only where a real amount of his money is, or
                # on a direct counterparty whose transfers could not be valued
                # (old ETH): never on crumbs.
                worth_a_unit = (float(info["in_usd"]) >= b["min_keep_usd"]
                                or (not defer_unpriced and info.get("unvalued")
                                    and info["depth"] == 1 and a in price_missing))
                if a not in boundaries and worth_a_unit:
                    p = priority(info, class_of(a), registry.get(a) or {}, now_ts)
                    best[a] = max(best.get(a, 0.0), p)
        ranked = sorted(((p, a) for a, p in best.items()), reverse=True)
        for _p, addr in ranked:
            if out_of_time():
                break
            if spent["hl"] < b["hl_reads"] and due_hl(addr):
                read_hl(addr)
            if (spent["classify"] < b["classify_reads"] and not getattr(activity, "out_of_time", False)
                    and class_of(addr, edges) == UNKNOWN):
                for chain in chains_of(addr, edges):
                    refresh_activity(addr, chain)
            if out_of_time():
                break
            r = registry.get(addr) or {}
            if (addr not in tried_l1 and spent["l1"] < b["l1_sweeps"] and class_of(addr, edges) == QUIET
                    and sweep_due(addr, r) and chains_of(addr, edges)):
                tried_l1.add(addr)
                spent["l1"] += 1
                result = sweep(addr) or {}
                l1 = rec(addr).setdefault("l1", {})
                read = [c for c in (result.get("chains") or {})
                        if c not in (result.get("degraded_sources") or [])
                        and c not in (result.get("unsupported_sources") or [])]
                if read:
                    l1["swept_at"] = _now_iso(now_ts)
                    l1["chains_read"] = read
                l1["degraded"] = list(result.get("degraded_sources") or [])
                if l1["degraded"]:
                    errors.append({"unit": "l1", "address": addr, "error": "could not read "
                                   + ", ".join(l1["degraded"])})
        if before == (len(known), sum(spent.values())):
            break

    # 5. Findings.
    edges, uncertain, coverage = all_edges()
    index(edges)
    infer(edges)
    classes = {a: class_of(a, edges) for a in {e["src"] for e in edges} | {e["dst"] for e in edges}}
    boundaries = {a for a, c in classes.items() if c in BOUNDARY_CLASSES}
    unmeasured = {a for a, c in classes.items() if c == UNKNOWN}
    diagnostics = {**coverage, "downstream": {}, "upstream": {}, "unmeasured_stops": len(unmeasured),
                   "unsupported_unpriced": len(unsupported_unpriced)}
    stops = boundaries | unmeasured | uncertain
    money = value.his_money(edges, seeds=cluster, boundaries=stops, reconciled=True,
                            diagnostics=diagnostics["downstream"])
    funding = value.his_money(edges, seeds=cluster, boundaries=stops, reconciled=True,
                              upstream=True, diagnostics=diagnostics["upstream"])
    # Remember what matters, and only that: his wallets, anything read or swept,
    # and addresses holding a real amount of his money either way. Everything
    # else is recomputed from the substrate when needed. (2026-10-05: storing
    # every address his money touched grew the registry to 63,660 entries and
    # the run past its budget and the job past its ceiling.)
    def worth(a: str) -> bool:
        r = registry.get(a) or {}
        held = max(float((side.get(a) or {}).get("in_usd") or 0) for side in (money, funding))
        return (a in cluster or bool((r.get("hl") or {}).get("read_at"))
                or bool((r.get("l1") or {}).get("swept_at")) or held >= b["min_keep_usd"])
    for a in [a for a in registry if not worth(a)]:
        registry.pop(a)
    for a in set(money) | set(funding) | set(cluster):
        if worth(a):
            rec(a)["class"] = classes.get(a, rec(a).get("class"))
    # The perimeter reads this field. A path cut by a fresh service reading
    # must also disappear from a retained account's old attribution.
    for r in registry.values():
        r.pop("his_money", None)
    for a, info in money.items():
        if a in registry:
            rec(a)["his_money"] = {k: info[k] for k in ("in_usd", "share", "depth", "unvalued", "parents")}

    # Payees must be MEASURED single-purpose: quiet, with a small whole-chain
    # history (0x734c9213: 5 transactions in its life).
    def single_purpose(addr: str) -> bool:
        readings = [activity.cached(addr, c) for c in chains_of(addr)]
        readings = [r for r in readings if isinstance(r, dict)]
        return bool(readings) and all(int(r.get("txs") or 0) <= SINGLE_PURPOSE_TXS
                                      for r in readings)
    payees = {a for a, c in classes.items() if c == QUIET and single_purpose(a)}
    links = [{**row, "kind": "shared_payee"}
             for row in patterns.shared_payees(edges, cluster=cluster, quiet=payees,
                                               boundaries=boundaries | uncertain)]
    links.extend(patterns.shared_hl_deposits(edges, registry, cluster, boundaries | uncertain))

    # This is a separate view of actual payments. It cannot forward value
    # through an unmeasured rail, change the registry or trigger a page.
    review = {"coverage": {"enabled": False}, "findings": []}
    if review_tokens:
        review = counterparties.find(
            edges, anchors=cluster, tokens=review_tokens, activity=activity.cached,
            now=now_ts, reconciled=True, include_native=review_native,
            excluded=boundaries | uncertain | set(review_excluded))

    # Quiet wallets that FUNDED him, and where their own money came from: a
    # fresh wallet filled from an exchange and emptied into his is the shape a
    # new wallet of his takes (0x68797748: Binance 16 -> it -> 0xf078969e, $6M).
    funders = []
    for a, info in funding.items():
        direct = info.get("direct") or {}
        if a in boundaries or direct.get("in_usd", 0) < b["min_reach_usd"]:
            continue
        sources = sorted(info.get("sources", {}), key=lambda s: (-info["sources"][s], s))
        funders.append({"address": a, "paid_him_usd": direct["in_usd"], "class": classes.get(a),
                        "path": direct["path"], "path_usd": direct["path_usd"],
                        "swept": bool(((registry.get(a) or {}).get("l1") or {}).get("swept_at")),
                        "funded_by": [{"address": s, "class": classes.get(s)} for s in sources[:5]]})
    funders.sort(key=lambda row: -float(row["paid_him_usd"]))

    reached = []
    for a, info in money.items():
        hl = (registry.get(a) or {}).get("hl") or {}
        if (a in cluster or a in boundaries or a in unmeasured or not hl.get("rows")
                or not hl.get("read_ok") or hl.get("incomplete")):
            continue
        # A real amount AND a real share: $344K that is 0.07% of a busy
        # trader's $490M inflow (0x8d4d699a, 2026-10-05) is not his destination.
        if float(info["in_usd"]) < b["min_reach_usd"] or float(info["share"]) < b["min_reach_share"]:
            continue
        reached.append({"address": a, "in_usd": info["in_usd"], "share": info["share"],
                        "depth": info["depth"], "parents": info["parents"],
                        "path": info["path"], "path_usd": info["path_usd"],
                        "hl_rows": hl.get("rows"), "class": classes.get(a)})
    reached.sort(key=lambda row: -float(row["in_usd"]))

    paid_by_him = {e["dst"] for e in edges if e["src"] in cluster}
    deposit_addresses = [
        {"address": a, "kind": c, "hub": ((registry.get(a) or {}).get("hl") or {}).get("deposit_hub")}
        for a, c in sorted(classes.items()) if c in (CEX_DEPOSIT, HL_DEPOSIT) and a in paid_by_him]
    stops = sorted(({"address": a, "class": classes.get(a), "in_usd": money[a]["in_usd"]}
                    for a in boundaries if a in money), key=lambda r: -float(r["in_usd"]))

    prev_keys = {(row.get("kind"), row.get("wallet"), row.get("via"))
                 for row in (previous or {}).get("links") or []}
    prev_reached = {row.get("address") for row in (previous or {}).get("reached_hl_accounts") or []}
    return {
        "computed_at": _now_iso(now_ts),
        "units": spent,
        "research_ledgers": research,
        "counterparty_refresh": last_review,
        "counterparty_review": review,
        "budgets": {k: b[k] for k in ("hl_reads", "classify_reads", "l1_sweeps", "seconds")},
        "elapsed_seconds": round(clock() - started, 1),
        "errors": errors[:200],
        "addresses_known": len(registry),
        "edges": len(edges),
        "flow_model": "time_ordered_proportional_v1",
        "flow_coverage": diagnostics,
        "upstream_paths": sorted(
            ({"address": a, **info["indirect"]} for a, info in funding.items()
             if info.get("indirect", {}).get("in_usd", 0) >= b["min_reach_usd"]
             and classes.get(a) == QUIET),
            key=lambda row: (-row["in_usd"], row["address"]))[:100],
        "reached_hl_accounts": reached[:200],
        "new_reached": [row for row in reached if row["address"] not in prev_reached],
        "funders": funders[:200],
        "links": links,
        "new_links": [row for row in links
                      if (row.get("kind"), row.get("wallet"), row.get("via")) not in prev_keys],
        "deposit_addresses": deposit_addresses,
        "forwarding_review": [
            {**hl["forwarding_review"], "read_at": hl.get("read_at"),
             "partial": bool(hl.get("incomplete") or not hl.get("read_ok"))}
            for a in sorted(paid_by_him) if classes.get(a) == HL_FORWARDER
            and (hl := registry.get(a, {}).get("hl")) and hl.get("forwarding_review")],
        "boundaries": stops[:100],
    }
