"""Look for changes in a taker's order size without treating timing as identity.

A search market needs recent activity. A lead also needs a regular run
and a measured cadence. Neither condition supplies a vote.
"""

from collections import Counter, defaultdict

from src import execution_program as ep
from src.candidate_registry import valid_wallet

DAY_MS = 86_400_000
MAX_EXTRA_MARKETS = 8
MAX_REVIEW_ROWS = 100
ZERO_HASH = "0x" + "0" * 64


def reference(orders: list[dict], before_ms: int) -> dict:
    """Select up to eight recent markets outside the lifetime clip table."""
    floor = before_ms - ep.CADENCE_WINDOW_DAYS * DAY_MS
    prior = [o for o in orders if o.get("taker") and o.get("coin") and o["t"] < before_ms]
    clips = ep.clip_table(prior)
    recent = [o for o in prior if o["t"] >= floor]
    counts, last = Counter(), {}
    for o in recent:
        coin = o["coin"]
        if coin not in clips:
            counts[coin] += 1
            last[coin] = max(last.get(coin, 0), int(o["t"]))
    ranked = sorted(
        (c for c in counts if counts[c] >= ep.MIN_PROGRAM_ORDERS),
        key=lambda c: (-last[c], -counts[c], c),
    )
    extra = ranked[:MAX_EXTRA_MARKETS]
    return {
        "before_ms": int(before_ms),
        "clips": clips,
        "markets": sorted(set(clips) | set(extra)),
        "extra": extra,
        "recent_orders": {c: counts[c] for c in extra},
        "deferred": len(ranked) - len(extra),
        "cadence": ep.cadence(recent),
    }


def _runs(rows):
    """Split each ordered coin/side stream at the existing program gap."""
    start = 0
    for i in range(1, len(rows)):
        if rows[i]["t"] - rows[i - 1]["t"] > ep.PROGRAM_GAP_BREAK_S * 1000:
            yield rows[start:i]
            start = i
    yield rows[start:]


def _witness(order):
    return {"time_ms": int(order["t"]), "oid": order["oid"], "hash": order["hash"]}


def review(orders: list[dict], ref: dict, *, exclude=()) -> dict:
    """Evaluate a single SQD window of reconstructed, time-ordered takers.

    Require disjoint order IDs, a reference predating the candidate, and
    at least 50 observed short gaps. Skip matches already covered by the
    existing exact-clip rule. Retain witnesses for independent inspection.
    """
    markets = set(ref["markets"])
    streams = defaultdict(list)
    skipped = 0
    for o in orders:
        if o["wallet"] in exclude or o["coin"] not in markets or o["t"] < ref["before_ms"]:
            continue
        if (
            not o.get("taker") or o.get("side") not in ("A", "B")
            or not o.get("oid") or not o.get("hash") or o["hash"] == ZERO_HASH
            or o.get("twapId") is not None
        ):
            skipped += 1
            continue
        streams[o["wallet"], o["coin"], o["side"]].append(o)

    leads = []
    measured = 0
    for (wallet, coin, _side), rows in streams.items():
        if len(rows) <= ep.MIN_CADENCE_GAPS:
            continue
        try:
            valid_wallet(wallet)
        except ValueError:
            continue
        for run in _runs(rows):
            if len(run) <= ep.MIN_CADENCE_GAPS or len({o["oid"] for o in run}) != len(run):
                continue
            cadence = ep.cadence(run)
            match = ep.cadence_match(ref, {"cadence": cadence})
            if match is None:
                continue
            measured += 1
            if not match:
                continue
            programs = ep.program_runs(run)
            if not programs:
                continue
            program = programs[0]
            exact = ref["clips"].get(coin, {}).get("size")
            if exact is not None and abs(exact - program["clip"]) < 1e-9:
                continue
            leads.append({
                "wallet": wallet, "coin": coin, "side": program["side"],
                "clip": program["clip"], "orders": program["orders"],
                "target_clip": exact, "target_cadence": ref["cadence"], "cadence": cadence,
                "reference_before_ms": ref["before_ms"],
                "first": _witness(run[0]), "last": _witness(run[-1]),
            })
    return {
        "measured": measured, "matches": len(leads),
        "unusable_orders": skipped, "leads": retain([], leads),
    }


def retain(previous, current, *, exclude=(), limit=MAX_REVIEW_ROWS):
    """Keep each wallet's newest witness. Re-reading a window adds no weight."""
    rows = sorted(
        (row for row in [*previous, *current] if row["wallet"] not in exclude),
        key=lambda r: (-r["last"]["time_ms"], -r["orders"], r["wallet"], r["coin"]),
    )
    by_wallet = {}
    for row in rows:
        by_wallet.setdefault(row["wallet"], row)
        if len(by_wallet) == limit:
            break
    return list(by_wallet.values())
