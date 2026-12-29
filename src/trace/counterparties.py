"""Research leads from repeated payments, independent of value propagation.

A recurring counterparty may be an OTC desk, lender or treasury. One such
intermediary is the hard limit. This search never asserts a common owner,
adds to the balance model, or makes any outside address an anchor.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import datetime

from src.boundary import perimeter
from src.chain.activity import REFRESH_DAYS, is_busy
from src.chain.assets import STABLES
from src.chain.events import failed_or_removed
from src.trace import patterns, value

DAY = 86400
# An ETH threshold is a review budget decision. It supplies no USD price.
MIN_NATIVE_ETH = 100
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
HASH = re.compile(r"0x[0-9a-f]{64}")
DIRECT_NATIVE = {"paid_anchor_eth", "received_anchor_eth"}


def measurement(reading, now):
    """Require actual activity and a negative code reading on this chain."""
    if not isinstance(reading, dict) or reading.get("is_contract") is not False:
        return None
    try:
        if is_busy(reading) or int(reading.get("txs") or 0) <= 0:
            return None
        checked = datetime.fromisoformat(reading.get("checked_at") or "")
        if checked.tzinfo is None or not 0 < checked.timestamp() <= now:
            return None
        return "stale" if now - checked.timestamp() >= DAY * REFRESH_DAYS else "current"
    except (ValueError, TypeError, OverflowError):
        return None


def review_rows(review):
    return [*(review.get("findings") or []), *(review.get("inquiries") or [])]


def _can_measure(reading):
    """No positive evidence of infrastructure. A missing counter is still unknown."""
    if reading is None:
        return True
    try:
        return (isinstance(reading, dict) and not reading.get("is_contract")
                and not is_busy(reading))
    except (TypeError, ValueError, OverflowError):
        return False


def followups(previous, *, anchors, blocked, activity, now):
    """Only follow recent, still-eligible evidence. Refresh stale activity first."""
    rows = review_rows((previous or {}).get("counterparty_review") or {})
    if not rows:
        return [], []
    try:
        stamp = datetime.fromisoformat(previous.get("computed_at") or "")
        if stamp.tzinfo is None or not 0 <= now - stamp.timestamp() <= DAY:
            return [], []
    except (TypeError, ValueError, OverflowError):
        return [], []
    ledgers, pending = [], set()
    for row in rows:
        if (row.get("payment_check") == "disputed" or row.get("activity_conflicts")
                or not row.get("research_only") or not row.get("anchors")
                or (not row.get("peers") and row.get("relation") not in DIRECT_NATIVE)
                or not set(row["anchors"]) <= anchors):
            continue
        chain, wallet = row["chain"], row["wallet"]
        parties = [wallet, *row.get("peers", [])]
        if any(w in anchors or not ADDRESS.fullmatch(w) or blocked(w, chain) for w in parties):
            continue
        readings = {w: activity(w, chain) for w in parties}
        if not all(map(_can_measure, readings.values())):
            continue
        states = {w: measurement(r, now) for w, r in readings.items()}
        stale = {(w, chain) for w, state in states.items() if state != "current"}
        if stale:
            pending.update(stale)
        elif (not row.get("needs_refresh") and wallet not in ledgers
              and ("unmeasured" not in row or row.get("payment_check") == "direct")):
            ledgers.append(wallet)
    return ledgers, sorted(pending)


def _payment(e, tokens, now):
    """Use only identified, priced, dollar-par transfers. Ignore ticker-only claims."""
    try:
        chain, symbol = e["chain"], e["asset"].upper()
        token = e["token_address"].lower()
        if (e.get("kind") != "erc20" or symbol not in STABLES
                or token not in tokens.get((chain, symbol), ())
                or not e.get("id") or not HASH.fullmatch(e["tx_hash"]) or not int(e["tx_hash"], 16)
                or not 0 < e["ts"] <= now or not ADDRESS.fullmatch(e["src"])
                or not ADDRESS.fullmatch(e["dst"]) or e["src"] == e["dst"]):
            return False
        units = float(e["amount"])
        return (math.isfinite(units) and units >= perimeter.SINK_MIN_USD
                and round(units, 2) == float(e["amount_usd"]))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def _native(e, now):
    """An ordinary Ethereum transaction. Never a ticker, trace or wrapped token."""
    try:
        h = e["tx_hash"]
        amount = float(e["amount"])
        return (e.get("kind") == "native" and e["chain"] == "ethereum" and e["asset"] == "ETH"
                and e.get("chain_id", 1) == 1 and not e.get("token_address")
                and HASH.fullmatch(h) and int(h, 16) and e["id"] == f"ethereum:{h}:native:0"
                and 0 < e["ts"] <= now and ADDRESS.fullmatch(e["src"]) and ADDRESS.fullmatch(e["dst"])
                and e["src"] != e["dst"] and math.isfinite(amount) and amount >= MIN_NATIVE_ETH
                and ("raw_value" not in e or int(e["raw_value"]) >= MIN_NATIVE_ETH * 10**18
                     and int(e["raw_value"]) / 10**18 == amount))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def _witness(rows):
    """Minimal chronological prefix to the existing associate threshold."""
    total = 0
    for i, row in enumerate(rows):
        total += round(float(row["amount"]) * 1_000_000)
        if total >= perimeter.ASSOCIATE_MIN_USD * 1_000_000:
            return rows[:i + 1]
    return []


def _bilateral(outward, inward, *, native=False):
    # Each native leg has passed an individual threshold in units of ETH.
    # Never add a dollar token to an ETH amount to pass either test.
    a, b = (outward[:1], inward[:1]) if native else (_witness(outward), _witness(inward))
    if not a or not b:
        return []
    proof = a + b
    day = a[0]["ts"] // DAY
    if all(e["ts"] // DAY == day for e in proof):
        # A return in one burst can be a refund. Wait for another observed day.
        later = [e for e in outward + inward if e["ts"] // DAY != day]
        if not later:
            return []
        proof.append(min(later, key=_order))
    return proof


def _order(e):
    return e["ts"], e["id"]


def _repeated(rows):
    """Earliest single-asset prefix spanning at least a full day, never a UTC rollover.

    Every ETH payment has already cleared the native threshold. Dollar-token
    payments must also clear the existing aggregate associate threshold.
    """
    groups = defaultdict(list)
    totals = Counter()
    for e in sorted(rows, key=_order):
        token = e.get("token_address")
        group = groups[token]
        group.append(e)
        if token:
            totals[token] += round(float(e["amount"]) * 1_000_000)
            if totals[token] < perimeter.ASSOCIATE_MIN_USD * 1_000_000:
                continue
        if e["ts"] - group[0]["ts"] >= DAY:
            return group if token else [group[0], group[-1]]
    return []


def _review(chain, wallet, relation, witnesses, stale):
    peers = [] if relation in DIRECT_NATIVE else sorted(witnesses)
    rows = sorted((e for _, proof in witnesses.values() for e in proof), key=_order)
    fields = ("id", "ts", "src", "dst", "kind", "asset", "token_address", "amount", "tx_hash",
              "block", "block_hash", "transaction_index", "log_index", "raw_value")
    return {"wallet": wallet, "chain": chain, "relation": relation, "peers": peers,
            "anchors": sorted({a for a, _ in witnesses.values()}),
            "first_match_ts": rows[-1]["ts"], "ownership": "unverified", "research_only": True,
            "needs_refresh": sorted(stale.intersection([wallet, *peers])),
            "parent_event_ids": [e["id"] for e in rows],
            "evidence": [{k: e[k] for k in fields if k in e} for e in rows],
            "alternative": "A broker, treasury or lender could transact with several independent customers."}


def _chain(chain, payments, anchors, activity, now, stats, inquiries):
    neighbors, flows = defaultdict(set), defaultdict(list)
    ether = defaultdict(list)
    for e in sorted(payments, key=_order):
        a, b = e["src"], e["dst"]
        neighbors[a].add(b)
        neighbors[b].add(a)
        (ether if e["kind"] == "native" else flows)[a, b].append(e)
    allowed, stale, missing = set(), set(), set()
    for w in neighbors.keys() - anchors:
        if len(neighbors[w]) >= patterns.HUB_DEGREE:
            stats["high_degree"] += 1
            continue
        reading = activity(w, chain)
        state = measurement(reading, now)
        if not state:
            stats["unmeasured_or_busy"] += 1
            if _can_measure(reading):
                missing.add(w)
            continue
        allowed.add(w)
        if state == "stale":
            stale.add(w)

    # Direct patterns compete by the time at which they became observable.
    primary, direct = {}, set()
    for anchor in sorted(anchors):
        direct.update(neighbors[anchor])
        # Enrolling a measured intermediary must not hide its unpriced ETH
        # contacts. Quoted direct contacts already have a value-based search.
        for w in sorted(neighbors[anchor] & (allowed | missing)):
            for role, pair in (("paid_anchor_eth", (w, anchor)),
                               ("received_anchor_eth", (anchor, w))):
                proof = _repeated([e for e in ether.get(pair, ()) if e.get("amount_usd") is None])
                if proof:
                    inquiries.append(_review(chain, w, role, {anchor: (anchor, proof)}, stale))
        for p in neighbors[anchor] & allowed:
            proof = _bilateral(flows[anchor, p], flows[p, anchor])
            if proof and (p not in primary or max(map(_order, proof)) < max(map(_order, primary[p][1]))):
                primary[p] = (anchor, proof)
    stats["reciprocal_peers"] += len(primary)
    shared = defaultdict(dict)
    # Keep a one-way payment hypothesis separate, even after a positive
    # activity reading. Missing measurements are allowed only at the leaf.
    eligible = (allowed | missing) - direct
    for p, (anchor, support) in sorted(primary.items()):
        for w in sorted(neighbors[p] & eligible):
            # The first hop always requires recurring, recognized dollar payments.
            # The second may be two-way ETH even when no historical quote exists.
            eth = _bilateral(ether.get((p, w), []), ether.get((w, p), []), native=True)
            if eth:
                yield _review(chain, w, "native_reciprocal", {p: (anchor, support + eth)}, stale)
            outgoing, incoming = flows[p, w], flows[w, p]
            for direction, rows, native in (
                ("repeated_sender", incoming, ether.get((w, p), [])),
                ("repeated_recipient", outgoing, ether.get((p, w), [])),
            ):
                repeated = _repeated([*rows, *native])
                if repeated:
                    inquiries.append(_review(chain, w, direction,
                                             {p: (anchor, support + repeated)}, stale))
            proof = _bilateral(outgoing, incoming)
            if proof:
                yield _review(chain, w, "reciprocal", {p: (anchor, support + proof)}, stale)
            for role, rows in (("common_sender", incoming), ("common_recipient", outgoing)):
                tokens = defaultdict(list)
                for e in rows:
                    tokens[e["token_address"]].append(e)
                for token, payments_for_token in tokens.items():
                    proof = _witness(payments_for_token)
                    if proof:
                        shared[w, role, token][p] = (anchor, support + proof)
    for (w, role, _), proofs in shared.items():
        if len(proofs) >= 2:
            first = sorted(proofs, key=lambda p: (max(map(_order, proofs[p][1])), p))[:2]
            yield _review(chain, w, role, {p: proofs[p] for p in first}, stale)


def _combine(stable, native):
    """One review entry. Keep both reasons and count each event just once."""
    if not stable or not native:
        return stable or native
    proofs = [stable, native]
    events = {e["id"]: e for r in proofs for e in r["evidence"]}
    ordered = sorted(events.values(), key=_order)
    return {**stable, "proofs": [{k: r[k] for k in ("relation", "peers", "anchors", "first_match_ts",
                                                  "parent_event_ids")} for r in proofs],
            **{k: sorted(set(stable[k]) | set(native[k])) for k in ("peers", "anchors", "needs_refresh")},
            "first_match_ts": min(r["first_match_ts"] for r in proofs),
            "parent_event_ids": [e["id"] for e in ordered], "evidence": ordered}


def find(edges, *, anchors, excluded, tokens, activity, now, reconciled=False, include_native=True):
    """One entry per candidate and chain. No recursive expansion."""
    if not reconciled:
        edges, uncertain, _ = value.reconcile([e for e in edges if 0 < (e.get("ts") or 0) <= now])
        excluded = excluded | uncertain
    stats = Counter()
    by_chain = defaultdict(list)
    # Avoid counting swap/relay or batching legs as separate relationships.
    # Seeing just one leg here still cannot establish that a transfer was direct.
    counts = Counter((e.get("chain"), e.get("tx_hash")) for e in edges
                     if e.get("tx_hash") and 0 < (e.get("ts") or 0) <= now)
    for e in edges:
        if failed_or_removed(e):
            continue
        is_native = include_native and e.get("kind") == "native" and _native(e, now)
        if not is_native and not _payment(e, tokens, now):
            continue
        if counts[e["chain"], e["tx_hash"]] != 1:
            stats["multi_leg_excluded"] += 1
            continue
        if any(perimeter.excluded(w, excluded) for w in (e["src"], e["dst"])):
            continue
        by_chain[e["chain"]].append(e)
        stats["payments"] += 1
        if is_native:
            stats["native_payments"] += 1
    inquiries = []
    rows = [r for chain, payments in by_chain.items()
            for r in _chain(chain, payments, anchors, activity, now, stats, inquiries)]
    rows.sort(key=lambda r: (r["first_match_ts"], r["relation"], r["peers"]))
    leads = defaultdict(dict)
    for r in rows:
        key = r["wallet"], r["chain"]
        leads[key].setdefault("ether" if r["relation"] == "native_reciprocal" else "stable", r)
    merged = [_combine(reasons.get("stable"), reasons.get("ether")) for reasons in leads.values()]

    def rank(r):
        return (bool(r["needs_refresh"]), -len(r["peers"]), -r["first_match_ts"], r["wallet"], r["chain"])

    findings, checks = [], {}
    for row in merged:
        if measurement(activity(row["wallet"], row["chain"]), now):
            findings.append(row)
        else:
            checks[row["wallet"], row["chain"]] = row
    for row in sorted(inquiries, key=lambda r: (r["first_match_ts"], r["peers"], r["relation"])):
        key = row["wallet"], row["chain"]
        if key not in leads:
            checks.setdefault(key, row)
    for (w, chain), row in checks.items():
        missing = [] if measurement(activity(w, chain), now) else [w]
        row["unmeasured"] = missing
        row["needs_refresh"] = sorted(set(row["needs_refresh"]).union(missing))
    ordered = sorted(checks.values(), key=rank)
    return {"coverage": {**stats, "candidates": len(findings), "inquiries": len(ordered),
                         "unmeasured_inquiries": sum(bool(r["unmeasured"]) for r in ordered)},
            "findings": sorted(findings, key=rank)[:100], "inquiries": ordered[:50]}
