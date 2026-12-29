# src/boundary/gaps.py
"""Custody-gap exits, and the route each one could re-emerge through (spec §8).

Measured 2026-10-06: the correlator's $3.39B of "unresolved exits" were mostly
DeFi positions he still held, bridges to himself and $370M of the target's own
withdrawals whose ledger row names no destination. Only money that crossed a
custody gap can re-emerge in a new account, and money that went into an
exchange can only come back out as that exchange's withdrawal.
"""

from __future__ import annotations

from src.boundary.perimeter import low

EXCHANGE_DEPOSIT, PERSON = "exchange_deposit", "person_transfer"
HL_WITHDRAWAL, HL_WITHDRAWAL_UNKNOWN = "hl_withdrawal_outside", "hl_withdrawal_unknown"
ROUTE_SLACK_S = 86400


def exits(movements, *, index, classify_destination, min_amount: float) -> list[dict]:
    """Movements that crossed a custody gap, each tagged with its `gap`. Pure.

    The movement's own fields (`source` = l1_outbound/hl_withdraw, `ref`,
    `event_ids`, `resolution`) are kept; `classify_destination(address, chain)`
    answers "contract", "busy", "service", "eoa" or "unmeasured" from what the
    project already measured.
    """
    out = []
    for mv in movements or []:
        try:
            amount = float(mv.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if amount < min_amount:
            continue
        base = {**mv, "amount": amount, "ts": int(mv.get("ts") or 0),
                "event_ids": mv.get("event_ids") or [mv.get("id")],
                "wallet": mv.get("source_wallet")}
        if mv.get("source") == "hl_withdraw":
            dest = low(mv.get("destination"))
            member = index.get(dest)
            if not dest:
                out.append({**base, "gap": HL_WITHDRAWAL_UNKNOWN})
            elif member and (member.get("role") == "deposit" or member.get("label_role") == "deposit"):
                out.append({**base, "gap": EXCHANGE_DEPOSIT, "destination": dest})
            elif not member or member.get("research_only"):
                out.append({**base, "gap": HL_WITHDRAWAL, "destination": dest})
            continue
        if mv.get("source") != "l1_outbound" or mv.get("route_resolved"):
            continue
        dest = low(mv.get("destination") or mv.get("immediate_destination"))
        member = index.get(dest)
        if member and (member.get("role") == "deposit" or member.get("label_role") == "deposit"):
            out.append({**base, "gap": EXCHANGE_DEPOSIT, "destination": dest})
            continue
        if member and not member.get("research_only"):
            continue
        kind = classify_destination(dest, mv.get("chain"))
        if kind in ("eoa", "unmeasured"):
            out.append({**base, "gap": PERSON, "destination": dest})
        elif kind == "service":
            # A conduit may forward to a broker or exchange. Keep its
            # custody gap visible without claiming a person or a venue.
            out.append({**base, "gap": "shared_service", "destination": dest, "research_only": True})
        elif kind == "busy":
            out.append({**base, "gap": EXCHANGE_DEPOSIT, "destination": dest})
    return out


def _seconds(value) -> int | None:
    try:
        t = int(value)
        return t if t > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _payment_time(match, record, ref, end):
    """An identically sized deposit in a different transaction is unrelated."""
    if not ref and record.get("resolver") is None:
        return end  # Legacy, unversioned reads had no credit references.
    from src.boundary import provenance

    if (record.get("resolver") != provenance.RESOLVER_VERSION or not ref
            or match.get("wallet") and low(record.get("account")) != low(match["wallet"])):
        return None
    entries = [e for e in record.get("entries") or [] if low(e.get("ref")) == ref]
    if len(entries) != 1 or entries[0].get("unread"):
        return None
    entry = entries[0]
    if not match.get("via") and not entry.get("route"):
        return end if entry.get("ts") == end else None
    route = {"bridge": provenance.ROUTE_BRIDGE2, "cctp": provenance.ROUTE_CIRCLE}.get(match.get("via"))
    payment = {"route": route, "ts": end, "usd": match.get("deposit_amount"), "ref": ref}
    if not route or not provenance.matches_payment(entry, payment):
        return None
    cutoff = _seconds(entry.get("payment_cutoff"))
    if route == provenance.ROUTE_BRIDGE2:
        return end if cutoff == end else None
    return cutoff if cutoff and cutoff <= end else None


def route_consistent(match: dict, record: dict | None) -> tuple[bool, str]:
    """Only a complete, relevant source read can rule out an exchange route."""
    if match.get("exit_gap") != EXCHANGE_DEPOSIT:
        return True, "unconstrained"
    if not record or not record.get("complete") or record.get("unreadable"):
        return True, "route_unknown"
    end = _seconds(match.get("deposit_ts"))
    ref = low(match.get("deposit_ref"))
    cutoff = end and _payment_time(match, record, ref, end)
    if not cutoff:
        return True, "route_unknown"
    start = _seconds(match.get("exit_ts"))
    if start is None:
        if "exit_ts" in match:
            return True, "route_unknown"
        start = end - int(float(match.get("gap_hours") or 0) * 3600) - ROUTE_SLACK_S
    sources = []
    for s in record.get("sources") or []:
        if (s.get("hop") not in (1, 2) or ref and low(s.get("entry")) != ref
                or any(s.get(k) for k in ("via_blocked", "context_only", "research_only"))):
            continue
        funding = _seconds(s.get("funding_ts", s.get("last_ts")))
        if not funding or funding < start or funding > cutoff:
            continue
        # The sender of a verified Circle burn participates in the payment.
        # All earlier funding must strictly precede that payment.
        if funding == cutoff and s.get("kind") != "circle_sender":
            continue
        sources.append(s)
    if not sources:
        return True, "route_unknown"
    on_route = [s for s in sources if s.get("class") == "exchange"]
    dest = low(match.get("exit_destination"))
    if dest and any(f"deposit:{dest}" in (s.get("family") or []) for s in on_route):
        return True, "same_exchange"
    if on_route:
        return True, "exchange"
    if any(s.get("class") in ("busy", "unmeasured", "service", "contract") for s in sources):
        return True, "route_unknown"
    return False, "no_exchange_source"
