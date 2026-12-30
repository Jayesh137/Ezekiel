# src/boundary/provenance.py
"""Where did this account's money come from? Pure; every read is injected.

Spec §7. An HL account's ledger names how value entered it (Bridge2, Circle,
Unit, HyperEVM, or a send from another account); each entry is followed back
one hop to whoever funded it, and a quiet or unmeasured funder of real size one
hop further, classifying every source against the perimeter. Measured
2026-10-06 on the leads: 0x5b5d5120 and 0xb83de012 share their exchange hot
wallets with the target and one quiet funder with each other; 0xdd53c529 was
funded from the Binance hot wallet his own deposit address forwards into.
A source that could not be read is UNREADABLE, never "no source" (rule 5).
"""

from __future__ import annotations

import math

from src.boundary import bridge2
from src.boundary.perimeter import STRONG_ROLES, SYSTEM_PREFIXES, low
from src.boundary.readers import NoReader, PartialRows, ReadError
from src.chain.events import failed_or_removed, position

FORWARDER = "0x6b9e773128f453f5c2c60935ee2de2cbc5390a24"
RESOLVER_VERSION = 5
ROUTE_BRIDGE2, ROUTE_CIRCLE, ROUTE_UNIT = "bridge2", "circle", "unit"
ROUTE_HYPEREVM, ROUTE_HL_SEND = "hyperevm", "hl_send"
EXCHANGE_CLASSES = ("exchange", "busy")
# Value from another account. Not a vault withdrawal: that is the account's
# own earlier deposit coming back, and HLP reads as a hub ("exchange").
MOVES = ("send", "spotTransfer", "internalTransfer", "subAccountTransfer")
MIN_ENTRY_USD = 10_000.0
MAX_ENTRIES = 6
MAX_SOURCES = 6
LOOKBACK_S = 30 * 86400
HOP2_MIN_SHARE, HOP2_MIN_USD = 0.2, 50_000.0
UNIT_MATCH_S = 3600
DUST_USD = 100.0
HIGH_WEIGHT = 0.6
FUNDING_WINDOW_S = 3600
FOCUS_WINDOW_S = 1800
FOCUS_RETRY_S = 6 * 3600


class LedgerRows(PartialRows):
    """Usable observations from an incomplete read, possibly with a known gap."""

    def __init__(self, rows, *, error=None, gap=None):
        reason = f"ledger gap [{gap[0]}, {gap[1]}) ms" if gap else "ledger page limit"
        super().__init__(rows, f"{reason}: {error}" if error else reason, transient=bool(error))


def _coverage(rows, issues, **location):
    if isinstance(rows, PartialRows):
        issues.append({**location, "error": rows.reason, "transient": rows.transient})


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _usd(delta: dict, token: str) -> float | None:
    """Same rule as trace.hl_ledger: usdcValue, never a token quantity (rule 11)."""
    amount = _num(delta.get("amount")) if delta.get("amount") is not None else _num(delta.get("usdc"))
    value = _num(delta.get("usdcValue"))
    if value is not None:
        if value == 0 and (amount or 0) > 0 and token != "USDC":
            return None
        return abs(value)
    if token == "USDC" and amount is not None:
        return abs(amount)
    return None


def _entry(route, usd, ts, ref, source, chain, **extra) -> dict:
    return {"route": route, "usd": usd, "ts": ts, "ref": ref, "source": source,
            "source_chain": chain, **extra}


def unit_token(token) -> bool:
    """A Unit-bridged asset on HyperCore: "U" + its asset (UBTC, UETH, USOL,
    UZEC...). Never a USD stable: USDC, USDT0, USDE and USDH start with U too, and
    reading Unit for every USDC send asked its API about nearly every account."""
    t = str(token or "").upper()
    return len(t) >= 2 and t.startswith("U") and not t.startswith("USD")


def needs_unit(ledger) -> bool:
    """Whether an account's ledger holds anything Unit could have bridged."""
    return any(unit_token(((r or {}).get("delta") or {}).get("token")) for r in ledger or [])


def _unit_action(delta):
    nonce, via = str(delta.get("nonce")), low(delta.get("user"))
    if not nonce.isascii() or not nonce.isdecimal() or len(nonce) > 20 or len(via) != 42:
        return None
    return f"{via}:{nonce}"


def _unit_match(delta, ts, unit_in, ledger_actions):
    """The Unit destination reference in observed deposits is sender:nonce.

    Check the account, asset and both sides' uniqueness as well. An action
    nonce alone is not a transaction ID. A time neighbour only indicates
    possible bridge activity, never a specific external payer.
    """
    token = str(delta.get("token") or "")
    if not unit_token(token) or not unit_in:
        return None, None
    asset, via, key = token[1:].lower(), low(delta.get("user")), _unit_action(delta)
    matches = [e for e in unit_in if key and low(e.get("destination_ref")) == key]
    if not matches:
        if any(low(e.get("destination_ref")).startswith(via + ":")
               or (e.get("asset") == asset and e.get("ts") and abs(e["ts"] - ts) <= UNIT_MATCH_S)
               for e in unit_in):
            return None, "unverified Unit destination"
        return None, None
    if len(matches) != 1 or len(ledger_actions[key]) != 1:
        return None, "ambiguous Unit destination"
    op = matches[0]
    if (op.get("ambiguous") or not op.get("ref") or op.get("asset") != asset
            or not 0 < (op.get("ts") or 0) <= ts or str(op.get("state")).lower() != "done"):
        return None, "inconsistent or unfinished Unit operation"
    return op, None


def route_entries(ledger, account, *, unit_events=(), unit_unread: bool = False) -> list[dict]:
    """Every value-bearing inbound ledger row, with the route it arrived by.

    `unit_unread`: Unit's operations could not be read, so a Unit-token credit
    with no matching operation is a Unit credit whose source is unknown
    (`unread`), never an HL send from Unit's own hot wallet."""
    account = low(account)
    unit_in = [e for e in unit_events or [] if e.get("direction") == "in"
               and low(e.get("hl_account")) == account]
    actions, seen = {}, set()
    if unit_in:
        for row in ledger or []:
            d = (row or {}).get("delta") or {}
            if d.get("type") in MOVES and low(d.get("destination")) == account:
                key = _unit_action(d)
                actions.setdefault(key, set()).add((row.get("hash"), row.get("time"),
                                                    d.get("token"), d.get("amount")))
    out = []
    for row in ledger or []:
        delta = (row or {}).get("delta") or {}
        kind = delta.get("type")
        try:
            ts = int(row.get("time") or 0) // 1000
        except (TypeError, ValueError):
            continue
        ref = row.get("hash")
        identity = (ref, ts, kind, delta.get("user"), delta.get("token"),
                    delta.get("destination"), delta.get("amount"), delta.get("usdc"))
        if ref and identity in seen:
            continue
        seen.add(identity)
        if kind == "deposit":
            out.append(_entry(ROUTE_BRIDGE2, _num(delta.get("usdc")), ts, ref, account, "arbitrum"))
            continue
        if kind not in MOVES:
            continue
        src, dst = low(delta.get("user")), low(delta.get("destination"))
        token = str(delta.get("token") or "USDC")
        usd = _usd(delta, token)
        if dst != account or not src or src == account:
            continue
        if src == FORWARDER:
            out.append(_entry(ROUTE_CIRCLE, usd, ts, ref, None, None))
        elif src.startswith(SYSTEM_PREFIXES):
            out.append(_entry(ROUTE_HYPEREVM, usd, ts, ref, account, "hyperevm"))
        else:
            op, issue = _unit_match(delta, ts, unit_in, actions)
            if op:
                out.append(_entry(ROUTE_UNIT, usd, ts, ref, op["counterparty"], op["chain"],
                                  unit_ref=op["ref"], unit_ts=op["ts"], unit_destination=low(op["destination_ref"]),
                                  unit_basis="sender_nonce", via=src))
            elif issue or (unit_unread and unit_token(token)):
                out.append(_entry(ROUTE_UNIT, usd, ts, ref, None, None, via=src,
                                  unread=True, unit_issue=issue))
            else:
                out.append(_entry(ROUTE_HL_SEND, usd, ts, ref, src, "hyperliquid"))
    return sorted(out, key=lambda e: e["ts"])


def significant(entries, *, min_usd: float = MIN_ENTRY_USD, limit: int = MAX_ENTRIES) -> list:
    keep = [e for e in entries or [] if (e["usd"] is not None and e["usd"] >= min_usd)
            or (e["usd"] is None and e["route"] == ROUTE_UNIT)]
    return sorted(keep, key=lambda e: -(e["usd"] or 0))[:limit]


def not_a_funder(address: str) -> bool:
    """A mint (0x0), a HyperCore system address or Circle's deposit wallet moved
    the money; none chose to fund the account (live run, 2026-10-06)."""
    a = low(address)
    return a == "0x" + "0" * 40 or a == FORWARDER or a.startswith(SYSTEM_PREFIXES)


def _distinct_transfers(transfers, issues):
    """Prefer indexed observations. Never sum incompatible copies of a log."""
    indexed, provisional = {}, {}
    seen, conflicts = set(), set()
    for t in transfers or []:
        tx = low(t.get("tx_hash"))
        if not tx:
            if not failed_or_removed(t):
                yield t
            continue
        amount = _num(t.get("funding_usd", t.get("usd")))
        payload = (t.get("chain"), tx, low(t.get("from")), t.get("token"), amount, t.get("ts"))
        index = position(t.get("log_index"))
        if index is None:
            if not failed_or_removed(t):
                provisional.setdefault(payload, t)
            continue
        seen.add(payload)
        key = (t.get("chain"), tx, index)
        if failed_or_removed(t) or key in indexed and indexed[key][0] != payload:
            conflicts.add(key)
        indexed[key] = (payload, t)
    for key, (_, t) in indexed.items():
        if key not in conflicts:
            yield t
        elif issues is not None:
            issues.append({"error": "contradicted transfer", "chain": key[0],
                           "tx_hash": key[1], "log_index": key[2], "transient": False})
    for payload, t in provisional.items():
        if payload not in seen:
            yield t


def aggregate(transfers, *, before=None, claimed=None, issues=None) -> list[dict]:
    """Inbound transfers grouped by sender. Dust (valued < $100) is the shape of
    address poisoning, and a sender Blockscout flags as a scam is not a funder."""
    by: dict[str, dict] = {}
    for t in _distinct_transfers(transfers, issues):
        usd = _num(t.get("usd"))
        amount = _num(t.get("funding_usd", usd))
        if before is not None and not max(1, before - LOOKBACK_S) <= t.get("ts", 0) < before:
            continue
        if (t.get("from_is_scam") or not t.get("from")
                or (usd is not None and max(usd, amount or 0) < DUST_USD)):
            continue
        if not_a_funder(t["from"]):
            continue
        tx = low(t.get("tx_hash"))
        a = by.setdefault(t["from"], {"address": t["from"], "chain": t.get("chain"), "usd": 0.0,
                                      "unvalued": 0, "count": 0, "first_ts": t["ts"],
                                      "last_ts": t["ts"],
                                      "is_contract": bool(t.get("from_is_contract"))})
        a["count"] += 1
        if usd is None:
            a["unvalued"] += 1
        else:
            a["usd"] += float(usd)
        a["first_ts"], a["last_ts"] = min(a["first_ts"], t["ts"]), max(a["last_ts"], t["ts"])
        if before is None:
            continue
        # The month of contacts is context only. A token's current quoted
        # price cannot establish how much USDC arrived before this deposit.
        a.setdefault("funding_usd", 0.0)
        if (not amount or amount < DUST_USD or before - t["ts"] > FUNDING_WINDOW_S
                or ("funding_usd" in t and not tx)
                or (tx and claimed is not None and (t.get("chain"), low(t["from"]), tx) in claimed)):
            continue
        a["funding_usd"] += amount
        a["funding_first_ts"] = min(a.get("funding_first_ts", t["ts"]), t["ts"])
        a["funding_ts"] = max(a.get("funding_ts", 0), t["ts"])
        if tx:
            refs = a.setdefault("source_refs", [])
            if tx not in refs:
                refs.append(tx)
    return sorted(by.values(), key=lambda a: (-a.get("funding_usd", 0), -a["usd"]))


def classify_source(address, chain, *, index, label_of, is_contract: bool = False) -> dict:
    member = index.get(address)
    if member:
        return {"class": "perimeter", "role": member["role"], "weight": member["weight"],
                "member_why": member.get("why"), "member": member["address"],
                **({"research_only": True} if member.get("research_only") else {})}
    out: dict = {}
    label = label_of(address, chain)
    family = index.families.get(low(address))
    if family:
        out["family"], label = family, "exchange"
    if label is None and is_contract:
        label = "contract"
    out["class"] = label or "unmeasured"
    return out


def _single(address, chain, usd, ts, kind) -> list[dict]:
    return [{"address": low(address), "chain": chain, "usd": usd, "count": 1,
             "unvalued": int(usd is None), "first_ts": ts, "last_ts": ts, "kind": kind}]


def _hop1(entry, account, read_inbound, read_first_gas, circle_source, *, claimed, issues):
    route, ts = entry["route"], entry.get("payment_cutoff") or entry["ts"]

    def funding(chain):
        inbound = read_inbound(chain, account, since_ts=ts - LOOKBACK_S, until_ts=ts)
        _coverage(inbound, issues, hop=1, entry=entry["ref"])
        return aggregate((r for r in inbound if low(r.get("from")) != account),
                         before=ts, claimed=claimed, issues=issues)

    if route == ROUTE_BRIDGE2:
        rows = funding("arbitrum")
        try:
            gas = read_first_gas("arbitrum", account)
        except ReadError as exc:
            issues.append({"hop": 1, "entry": entry["ref"], "error": f"first gas: {exc}"[:160],
                           "transient": not isinstance(exc, NoReader)})
            gas = None
        if (gas and not failed_or_removed(gas) and 0 < (gas.get("ts") or 0) < ts and gas.get("from")
                and not not_a_funder(gas["from"]) and gas["from"] != account):
            hit = next((r for r in rows if r["address"] == gas["from"]), None)
            if hit:
                hit["kind"] = "first_gas"
            else:
                hit, = _single(gas["from"], "arbitrum", None, gas["ts"], "first_gas")
                hit["funding_usd"] = 0
                rows.append(hit)
            hit["gas_ref"] = gas.get("tx_hash")
        return rows
    if route == ROUTE_HYPEREVM:
        return funding("hyperevm")
    if route == ROUTE_CIRCLE:
        src = circle_source(entry, account)
        if src and src.get("ts"):
            if src["ts"] > ts:
                return None
            ts = entry["payment_cutoff"] = src["ts"]
        if src and src.get("tx_hash"):
            entry["payment_ref"] = src["tx_hash"]
        if src and low(src["address"]) == account:
            # Paid in from its own address - on HyperEVM, or on another chain
            # through Hyperliquid's extension: like a Bridge2 deposit, the
            # funders of that address are the first hop.
            return funding(src["chain"])
        if not src:
            return None
        row, = _single(src["address"], src["chain"], src.get("paid_usd", entry["usd"]), ts, "circle_sender")
        row["source_refs"] = [src["tx_hash"]] if src.get("tx_hash") else []
        if src.get("kind") == "circle_message":
            row["source_ref_chain"] = "hyperevm"
        return [row]
    if route == ROUTE_UNIT:
        row, = _single(entry["source"], entry["source_chain"], entry["usd"], entry["unit_ts"], "unit_source")
        if entry["usd"] is None:
            row["funding_usd"] = 0
        row["source_refs"] = [entry["unit_ref"]] if entry.get("unit_ref") else []
        return [row]
    row, = _single(entry["source"], "hyperliquid", entry["usd"], ts, "hl_sender")
    row["source_refs"] = [entry["ref"]] if entry.get("ref") else []
    return [row]


def _hop2(source, read_inbound, read_ledger, *, issues=None, claimed=None) -> list[dict]:
    before = source.get("funding_ts") or source.get("last_ts") or source.get("first_ts") or 0
    start = max(1, before - LOOKBACK_S)
    if source["chain"] == "hyperliquid":
        rows = []
        ledger = read_ledger(source["address"])
        if issues is not None:
            _coverage(ledger, issues, hop=2, via=source["address"])
        # Apply the cutoff BEFORE taking the largest six, or a later deposit
        # can both create an impossible route and displace the real source.
        prior, seen = [], set()
        for e in route_entries(ledger, source["address"], unit_unread=True):
            key = ("hyperliquid", e["source"], e.get("ref"))
            if (start <= e["ts"] < before and e["route"] == ROUTE_HL_SEND and e["source"]
                    and e.get("ref") and key not in seen and (claimed is None or key not in claimed)):
                prior.append(e)
                seen.add(key)
        for e in significant(prior):
            row, = _single(e["source"], e["source_chain"], e["usd"], e["ts"], "hl_sender")
            row["source_refs"] = [e["ref"]] if e.get("ref") else []
            rows.append(row)
        return [r for r in rows if r["address"] != source["address"]]
    inbound = read_inbound(source["chain"], source["address"], since_ts=start, until_ts=before)
    if issues is not None:
        _coverage(inbound, issues, hop=2, via=source["address"])
    return aggregate(inbound, before=before, claimed=claimed, issues=issues)


def matches_payment(entry: dict, payment: dict) -> bool:
    """Bind a named payment to one specific account credit. Caller scopes the account."""
    ref = bridge2.transaction_reference(payment.get("ref"))
    route = payment.get("route")
    if not ref or bridge2.transaction_reference(entry.get("ref")) != ref or entry.get("route") != route:
        return False
    paid = bridge2.usdc(payment.get("usd"), ledger=route == ROUTE_CIRCLE)
    if paid is None or bridge2.usdc(entry.get("usd"), ledger=True) != paid:
        return False
    tx, credit = _num(payment.get("ts")), _num(entry.get("ts"))
    if tx is None or credit is None or tx <= 0:
        return False
    if route == ROUTE_BRIDGE2:
        return 0 <= credit - tx <= bridge2.MAX_CREDIT_DELAY_S
    # Circle's pool is built from the ledger credit, not the origin-chain burn.
    return route == ROUTE_CIRCLE and credit == tx


def _focus_entry(eligible, focus):
    if bridge2.transaction_reference(focus.get("ref")):
        same_ref = [e for e in eligible if low(e.get("ref")) == focus["ref"].lower()]
        if len(same_ref) == 1 and matches_payment(same_ref[0], focus):
            return same_ref[0]
        return None
    # Legacy pools may lack a usable hash. This only ranks work.
    near = [e for e in eligible if e["route"] == focus["route"] and e["usd"] is not None
            and abs(e["ts"] - focus["ts"]) <= FOCUS_WINDOW_S
            and abs(e["usd"] - focus["usd"]) <= max(2, focus["usd"] * 0.01)]
    return min(near, key=lambda e: (abs(e["usd"] - focus["usd"]), abs(e["ts"] - focus["ts"])), default=None)


def resolve(account, *, ledger, unit_events, index, label_of, read_inbound, read_first_gas,
            read_ledger, circle_source, now_ts, unit_error: str | None = None, focus=None, payments=()) -> dict:
    account = low(account)
    record = {"account": account, "resolved_at": now_ts, "entries": [], "sources": [],
              "unreadable": [], "complete": True}
    _coverage(ledger, record["unreadable"], hop=0, account=account)
    claimed = set()
    candidates = route_entries(ledger, account, unit_events=unit_events, unit_unread=unit_error is not None)
    eligible = significant(candidates, limit=len(candidates))
    selected = eligible[:MAX_ENTRIES]
    focused = None
    if focus:
        focused = _focus_entry(eligible, focus)
        if focused:
            if focused["route"] == ROUTE_BRIDGE2:
                # A delayed credit cannot be paid for with funds received
                # after the corresponding L1 deposit. Only tighten the cutoff.
                focused["payment_cutoff"] = min(focus["ts"], focused["ts"])
            selected = [focused, *(e for e in selected if e is not focused)][:MAX_ENTRIES]
        else:
            record["unreadable"].append({"hop": 0, "error": "no matching ledger credit in selected history",
                                         "transient": 0 <= now_ts - focus["ts"] < FOCUS_RETRY_S})
    record["selection"] = {"eligible": len(eligible), "selected": len(selected), "ledger_rows": len(ledger),
                           "focused": bool(focused), "requested": focus}
    # Multiple deposits may arrive between polls. Bind every selected
    # Bridge2 credit with an observed payment, even outside the newest focus.
    by_ref = {}
    for payment in payments:
        ref = bridge2.transaction_reference(payment.get("ref"))
        if ref and payment["route"] == ROUTE_BRIDGE2:
            by_ref.setdefault(ref, []).append(payment)
    for e in selected:
        named = by_ref.get(bridge2.transaction_reference(e.get("ref")))
        if not named:
            continue
        if len(named) == 1 and matches_payment(e, named[0]):
            e["payment_cutoff"] = named[0]["ts"]
        else:
            e["unread"] = True
            e["payment_issue"] = "conflicting named payment or ledger credit"
    record["entries"] = selected
    for entry in sorted(record["entries"], key=lambda e: e["ts"]):
        if entry.get("unread"):
            # Unit's API refused (Cloudflare, 2026-12-17): this credit's source is
            # unknown for now, and only this credit's - the rest still resolve.
            record["unreadable"].append({"hop": 1, "entry": entry["ref"],
                                         "error": entry.get("payment_issue") or
                                         entry.get("unit_issue") or f"unit operations unreadable: {unit_error}"[:160],
                                         "transient": bool(unit_error)})
            record["complete"] = False
            continue
        try:
            hop1 = _hop1(entry, account, read_inbound, read_first_gas, circle_source,
                         claimed=claimed, issues=record["unreadable"])
        except ReadError as exc:
            hop1, why, transient = None, str(exc)[:160], not isinstance(exc, NoReader)
        else:
            why, transient = "source not resolved" if hop1 is None else "no funder found", False
        if not hop1:
            # None: not resolvable; []: nothing in the lookback (older, or in an
            # index hole). Money arrived from somewhere — unknown, never a "no".
            record["unreadable"].append({"hop": 1, "entry": entry["ref"], "error": why,
                                         "transient": transient})
            record["complete"] = False
            continue
        total = sum(s.get("funding_usd", s.get("usd")) or 0 for s in hop1)
        material = max(MIN_ENTRY_USD, HOP2_MIN_SHARE * (entry["usd"] or 0))
        if all(s.get("funding_usd", material) < material for s in hop1):
            record["unreadable"].append({"hop": 1, "entry": entry["ref"],
                                         "error": "only contextual contacts", "transient": False})
        for s in hop1[:MAX_SOURCES]:
            if "funding_usd" in s:
                if s["funding_usd"] < material:
                    s["context_only"] = True
            keys = {(s["chain"], s["address"], tx) for tx in s.get("source_refs", [])}
            if keys & claimed:
                s["context_only"] = True
            if not s.get("context_only"):
                claimed.update(keys)
            info = classify_source(s["address"], s["chain"], index=index, label_of=label_of,
                                   is_contract=s.get("is_contract", False))
            record["sources"].append({**s, **info, "hop": 1, "entry": entry["ref"],
                                      "route": entry["route"]})
            amount = s.get("funding_usd", s.get("usd")) or 0
            big = (not s.get("context_only") and amount >= HOP2_MIN_USD
                   and (not total or amount / total >= HOP2_MIN_SHARE))
            if info["class"] not in ("quiet", "unmeasured") or not big:
                continue
            try:
                hop2 = _hop2(s, read_inbound, read_ledger, issues=record["unreadable"], claimed=claimed)
            except ReadError as exc:
                record["unreadable"].append({"hop": 2, "via": s["address"], "error": str(exc)[:160],
                                             "transient": not isinstance(exc, NoReader)})
                continue
            for t in hop2[:MAX_SOURCES]:
                if t["address"] in (account, s["address"]):
                    continue
                if t.get("funding_usd", t.get("usd") or 0) < max(MIN_ENTRY_USD, HOP2_MIN_SHARE * amount):
                    t["context_only"] = True
                else:
                    claimed.update((t["chain"], t["address"], tx) for tx in t.get("source_refs", []))
                info2 = classify_source(t["address"], t["chain"], index=index, label_of=label_of,
                                        is_contract=t.get("is_contract", False))
                record["sources"].append({**t, **info2, "hop": 2, "via": s["address"],
                                          "entry": entry["ref"], "route": entry["route"]})
    # A throttled or budget-cut read is this run's problem, not the account's:
    # the record is kept (its findings stand) and re-resolved next run.
    record["complete"] = not record["unreadable"]
    record["retry"] = any(u.get("transient") for u in record["unreadable"])
    record["exchange_sources"] = sorted({s["address"] for s in record["sources"]
                                         if s["class"] in EXCHANGE_CLASSES})
    record["verdict"] = verdict(record)
    return record


def reclassify(record: dict, index, label_of, now_ts: int) -> bool:
    """Replay only stored observations against current local classifications.

    A new ruling can reveal an old payment. A newly identified service
    invalidates paths across it. Keep both the payment and decision times.
    """
    fields = ("class", "family", "role", "member", "weight", "member_why", "research_only")
    sources = record.get("sources") or []
    eligible = set()
    changed = False
    for source in sources:
        label = classify_source(source["address"], source["chain"], index=index,
                                label_of=label_of, is_contract=source.get("is_contract", False))
        if any(source.get(k) != label.get(k) for k in fields):
            for key in fields:
                source.pop(key, None)
            source.update(label)
            source["reclassified_at"] = now_ts
            changed = True
        if (source.get("hop") == 1 and source["class"] in ("quiet", "unmeasured")
                and not source.get("context_only")):
            eligible.add((source.get("entry"), source["address"]))
    for source in sources:
        if source.get("hop") != 2:
            continue
        blocked = (source.get("entry"), source.get("via")) not in eligible
        if bool(source.get("via_blocked")) != blocked:
            source["via_blocked"] = blocked
            source["reclassified_at"] = now_ts
            changed = True
    if changed:
        record["exchange_sources"] = sorted({s["address"] for s in sources if s["class"] in EXCHANGE_CLASSES})
        record["verdict"] = verdict(record)
    return changed


def verdict(record: dict) -> str:
    sources = [s for s in record.get("sources") or [] if not s.get("via_blocked")]
    if any(s["class"] == "perimeter" and not s.get("context_only") and not s.get("research_only")
           and s.get("weight", 0) >= HIGH_WEIGHT for s in sources):
        return "touches_his_world"
    if any(s.get("family") for s in sources):
        return "same_exchange"
    if not record.get("complete"):
        return "unresolved"
    if any(s["class"] in EXCHANGE_CLASSES for s in sources if s.get("hop") == 1):
        return "exchange"
    return "unrelated"


def findings(record: dict) -> list[dict]:
    entries = {e["ref"]: e for e in record.get("entries") or []}
    out, seen = [], set()
    for s in record.get("sources") or []:
        if s.get("class") != "perimeter" or s.get("context_only") or s.get("via_blocked"):
            continue
        role, weight, hop = s["role"], s.get("weight", 0), s["hop"]
        if s.get("research_only"):
            severity, vote = None, None
        elif hop == 1 and role in STRONG_ROLES:
            severity, vote = "CRITICAL", "transfer"
        elif weight >= HIGH_WEIGHT:
            severity, vote = "HIGH", None
        else:
            severity, vote = None, None
        e = entries.get(s.get("entry")) or {}
        key = f"provenance:{record['account']}:{s['address']}:{s.get('entry')}"
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": "provenance_touches_his_world", "account": record["account"],
                    "severity": severity, "vote": vote, "hop": hop, "role": role,
                    **({"research_only": True, "ownership": "unverified"} if s.get("research_only") else {}),
                    "member": s.get("member") or s["address"], "member_why": s.get("member_why"),
                    "via": s.get("via"), "source_refs": s.get("source_refs", []),
                    "source_chain": s.get("chain"), "source_ts": s.get("funding_ts", s.get("last_ts")),
                    "source_ref_chain": s.get("source_ref_chain", s.get("chain")),
                    "retro": bool(s.get("reclassified_at")), "reclassified_at": s.get("reclassified_at"),
                    "partial": not record.get("complete"),
                    "source_usd": s.get("funding_usd", s.get("usd")),
                    "route": s.get("route"), "usd": e.get("usd"), "ts": e.get("ts"),
                    "entry_ref": s.get("entry"), "key": key})
    return out


def shared_funders(records: dict) -> list[dict]:
    by: dict[str, set] = {}
    for account, rec in (records or {}).items():
        for s in (rec or {}).get("sources") or []:
            if s.get("hop") == 1 and s.get("class") == "quiet" and not s.get("context_only"):
                by.setdefault(s["address"], set()).add(account)
    return [{"funder": f, "accounts": sorted(a)} for f, a in sorted(by.items()) if len(a) >= 2]
