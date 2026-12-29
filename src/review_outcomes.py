"""Prospective first exposures for the bounded investigation queue.

This state belongs to the identity writer. A delayed ruling is known only
when observed, even if the operator backdates the underlying decision.
"""
from copy import deepcopy
from datetime import datetime
from statistics import median

LIMIT = 2000
DAY = 86_400_000


def _ms(raw):
    try:
        t = datetime.fromisoformat(raw)
        return int(t.timestamp() * 1000) if t.tzinfo else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _evidence(row):
    if row.get("order"):
        order = row["order"]
        yield "orders", order.get("time_ms"), [order.get("hash"), str(order.get("oid"))]
    if row.get("payment_refs"):
        yield "payments", row.get("payment_ms"), row["payment_refs"]
    if row.get("circle_refs"):
        yield "circle", row.get("circle_ms"), row["circle_refs"]


def observe(previous, ranking, identities, rulings, *, ranked_at, completed_at, tape, trace, routes):
    now = int(ranked_at.timestamp() * 1000)
    done = int(completed_at.timestamp() * 1000)
    if now > done or previous.get("through_ms", 0) > now:
        return previous
    rows = deepcopy(previous.get("rows", {}))
    coverage = {"orders": _ms(tape.get("computed_at")), "payments": _ms(trace.get("computed_at")),
                "circle": routes.get("computed_at_ms")}
    fresh = sorted(k for k, t in coverage.items() if type(t) is int and 0 <= now - t <= DAY)
    days = deepcopy(previous.get("days", {}))
    counts = days.setdefault(ranked_at.date().isoformat(), {"runs": 0, "with_leads": 0})
    counts["runs"] += 1
    counts["with_leads"] += bool(ranking)
    for k in fresh:
        counts[k] = counts.get(k, 0) + 1
    for rank, row in enumerate(ranking, start=1):
        wallet = row["wallet"]
        item = rows.setdefault(wallet, {"first_ranked_ms": now, "rank": rank, "queue": len(ranking),
                                        "due": row["due"], "fresh_reports": fresh, "families": {}})
        for family, event, refs in _evidence(row):
            if type(event) is not int or not 0 < event <= now:
                event = None
            item["families"].setdefault(family, {"ranked_ms": now, "rank": rank, "event_ms": event,
                                                "refs": refs[:12], "omitted_refs": max(0, len(refs) - 12)})
    for wallet, item in rows.items():
        since = item["first_ranked_ms"]
        role = identities.get(wallet) or {}
        attempt = _ms(role.get("role_attempted_at"))
        observed = _ms(role.get("role_checked_at"))
        if attempt and since <= attempt <= done:
            item.setdefault("first_attempt_ms", attempt)
        if (observed and since <= observed <= done and role.get("role") and not role.get("role_error")
                and attempt == observed and "first_role" not in item):
            item["first_role"] = {"ms": observed, "role": role["role"]}
        ruling = rulings.get(wallet, {})
        verdict, at = ruling.get("verdict"), _ms(ruling.get("at"))
        if verdict in ("him", "not_him") and at and since < at <= done:
            item.setdefault("first_decision", {"verdict": verdict, "at_ms": at, "observed_ms": done})
            if item["first_decision"]["verdict"] != verdict:
                item.setdefault("reversed_ms", done)
    ordered = sorted(rows, key=lambda w: (-rows[w]["first_ranked_ms"], rows[w]["rank"], w))
    return {"through_ms": done, "days": {k: days[k] for k in sorted(days)[-365:]},
            "dropped": previous.get("dropped", 0) + max(len(rows) - LIMIT, 0),
            "rows": {w: rows[w] for w in ordered[:LIMIT]}}


def evaluate(history, *, as_of_ms=None):
    """Count each wallet once at its original rank. Do not infer negative labels."""
    stop = history.get("through_ms", 0)
    cutoff = stop if as_of_ms is None else min(as_of_ms, stop)
    rows = [r for r in history.get("rows", {}).values() if r["first_ranked_ms"] <= cutoff]

    def stats(group):
        counts = {"wallets": len(group), "him": 0, "not_him": 0, "unresolved": 0, "reversed": 0}
        delays, leads = [], []
        for r in group:
            role = r.get("first_role")
            if role and role["ms"] <= cutoff:
                delays.append(role["ms"] - r["first_ranked_ms"])
            choice = r.get("first_decision")
            if not choice or choice["observed_ms"] > cutoff:
                counts["unresolved"] += 1
            elif r.get("reversed_ms", cutoff + 1) <= cutoff:
                counts["reversed"] += 1
            else:
                counts[choice["verdict"]] += 1
                if choice["verdict"] == "him":
                    leads.append(choice["at_ms"] - r["first_ranked_ms"])
        return {**counts, "role_checks": len(delays),
                "median_ms_to_role": median(delays) if delays else None,
                "median_ms_before_positive_decision": median(leads) if leads else None}

    return {"as_of_ms": cutoff, "dropped_at_export": history.get("dropped", 0),
            "all": stats(rows), "first_rank_at_most": {
                str(k): stats([r for r in rows if r["rank"] <= k]) for k in (1, 10, 30)},
            "present_at_first_rank": {
                k: stats([r for r in rows if r["families"].get(k, {}).get("ranked_ms") == r["first_ranked_ms"]])
                for k in ("orders", "payments", "circle")},
            "scope": "Retained first queue appearances. Operator rulings are selective and can change."}
