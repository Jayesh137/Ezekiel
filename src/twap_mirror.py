"""Mirrored TWAPs: a wallet of his sells by native TWAP while another account
buys the same size of the same coin, typed seconds apart, or the other way round.

In the frozen 2026-12-05 sample `0x64b766b0…` submitted BTC sells opposite
`0x5d2822d7…` buys. The three pairs ran for 15, 15 and 10 minutes as ordered.
The buyer submitted first once, the seller twice. Submission gaps were
11-15 s, sizes within 0.3%. This is a retrospective example of a pattern.

`src/handover.py` cannot see this shape. It names the other side of a large
closing fill by trade id, and the two TWAPs slice on their own 30 s clocks, so
they rarely meet in one trade. The replica feed names the user behind every
`twapOrder` on the venue, so the two orders can be paired directly.

**Prior project observations** (SQD `hyperliquid-replica-cmds`, unlabelled):
- **That afternoon** (2026-12-05 14:00-16:00): 107 BTC TWAPs by 57 accounts.
  The six of at least 100 BTC were all this pair.
- **14 days of venue BTC/ETH TWAPs** (2026-11-18..12-01): of 900 stranger
  TWAPs of at least $100K, none had a mirror by another account at sizes
  within 2% (ceiling 0.43%).
- **At 5% there was one**, a stranger's round 100-BTC buy 28 s from a leg of
  `0x091159a8`'s own BTC/ETH pair, with a different duration (5 vs 10 min).
  So a mirror here must have sizes within 2% and the same duration.

**Over 27 days** (2026-11-18..12-14, 13,523 venue BTC/ETH TWAPs by 1,398
accounts), every mirror touching his set was between two of his accounts.
`0x091159a8`/`0x64b766b0` mirrored on 11-21 and 11-24, and `0x64b766b0`/
`0x5d2822d7` three times on 12-05. No stranger mirrored him.

**His TWAP-pair habit is screened here too** (`pairs`). One account places a
BTC and an ETH TWAP on opposite sides, dollar legs within 20% and each at
least $100K, within a minute: a dollar-neutral pair typed seconds apart.
- **His accounts:** `0x64b766b0` did it on 5 days of the 27 and `0x091159a8`
  on 3.
- **Strangers:** 8 of 1,395 did it once, and 2 on two days, one of them with
  390-minute legs.
An outside pair can enter the registry and casebook as context (family
`tooling`). It is never paged and never a vote.

The observations above motivated the rule. Independent hedgers, copied or
coordinated trades and automated strategies can also produce it. A TWAP
instruction says nothing about the quantity actually executed or ownership.
Pure: the reads are in `scripts/check_twap_mirror.py`.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict, deque

WINDOW_MS = 60_000
SIZE_TOL = 0.02
MIN_USD = 100_000
PAGE_USD = 1_000_000
KEEP_FINDINGS = 200
# Closing B's window can still require a competitor up to a minute before
# A, where A itself was up to a minute before B.
TAIL_MS = 3 * WINDOW_MS
KEEP_ARCHIVE = 2048
ARCHIVE_MS = 180 * 86_400_000
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
PAIR_ASSETS = (0, 1)          # BTC, ETH on the main dex
PAIR_NOTIONAL_TOL = 0.20
PAIR_MIN_USD = 100_000


def twap_rows(actions) -> list[dict]:
    """Successful `twapOrder` actions as rows. Anything malformed is dropped,
    never guessed: a size or side that does not parse is not a TWAP to pair."""
    rows = []
    for a in actions or []:
        if not isinstance(a, dict) or a.get("type") != "twapOrder":
            continue
        if a.get("status") != "ok" or a.get("vault_address"):
            continue
        action = a.get("action")
        tw = action.get("twap") if isinstance(action, dict) else None
        if not isinstance(tw, dict):
            continue
        user = str(a.get("user") or "").lower()
        try:
            asset, size, minutes, t = int(tw["a"]), float(tw["s"]), int(tw["m"]), int(a["time"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if (not math.isfinite(size) or size <= 0 or minutes <= 0 or t <= 0 or asset < 0
                or not isinstance(tw.get("b"), bool) or not ADDRESS.fullmatch(user) or not int(user, 16)):
            continue
        block, index = a.get("block"), a.get("index")
        ref = (f"replica:{block}:{index}" if type(block) is int and type(index) is int else None)
        rows.append({"user": user, "time": t, "block": block, "ref": ref,
                     "asset": asset, "buy": tw["b"], "size": size, "minutes": minutes,
                     "randomize": bool(tw.get("t")), "reduce_only": bool(tw.get("r"))})
    return rows


def row_key(row: dict) -> tuple:
    if row.get("ref"):
        return (row["ref"],)
    return (row["user"], row["time"], row["asset"], row["buy"], row["size"], row["minutes"])


def dedupe(rows) -> list[dict]:
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: (r["time"], r["user"])):
        k = row_key(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def is_mirror(his: dict, other: dict) -> bool:
    if other["user"] == his["user"] or other["asset"] != his["asset"]:
        return False
    if other["buy"] == his["buy"] or other["minutes"] != his["minutes"]:
        return False
    if abs(other["time"] - his["time"]) > WINDOW_MS:
        return False
    return abs(other["size"] - his["size"]) / max(other["size"], his["size"]) <= SIZE_TOL


def pair_key(his: dict, other: dict) -> str:
    return "|".join(sorted(":".join(map(str, row_key(r))) for r in (his, other)))


def _matches(rows):
    """Look backwards only, once per unordered pair, bounding the time range."""
    active = defaultdict(deque)
    for b in dedupe(rows):
        group = b["asset"], b["minutes"]
        opposite = active[group, not b["buy"]]
        while opposite and opposite[0]["time"] < b["time"] - WINDOW_MS:
            opposite.popleft()
        for a in opposite:
            if is_mirror(a, b):
                yield a, b
        active[group, b["buy"]].append(b)


def orient(a, b, anchors):
    if a["user"] not in anchors:
        a, b = b, a
    if a["user"] not in anchors:
        return None
    return {"his": a, "other": b, "internal": b["user"] in anchors, "key": pair_key(a, b)}


def mirrors(rows, his_set) -> list[dict]:
    """All possible matches for a baseline. A leg may occur many times."""
    anchors = {str(w).lower() for w in his_set}
    return [p for a, b in _matches(rows) if (p := orient(a, b, anchors))]


def unique_mirrors(rows):
    """Require degree one on BOTH sides before archiving a possible mirror.

    Many-to-many bursts cannot generate independent evidence. Keep just the
    first partner and a count per leg even in dense markets.
    """
    degree, partner = defaultdict(int), {}
    total = 0
    for a, b in _matches(rows):
        total += 1
        ka, kb = row_key(a), row_key(b)
        degree[ka] += 1
        degree[kb] += 1
        partner[ka] = a, b
    pairs = [{"a": a, "b": b, "key": pair_key(a, b)} for k, (a, b) in partner.items()
             if degree[k] == degree[row_key(b)] == 1]
    return pairs, {"raw_pairs": total, "ambiguous_pairs": total - len(pairs)}


def retain(previous, closed, watermark):
    """Age by observed chain time so a stalled reader doesn't lose history."""
    floor = (watermark or 0) - ARCHIVE_MS
    by_key = {p["key"]: p for p in [*previous, *closed] if p["b"]["time"] >= floor}
    ordered = sorted(by_key.values(), key=lambda p: (p["b"]["time"], p["key"]))
    return ordered[-KEEP_ARCHIVE:], max(0, len(ordered) - KEEP_ARCHIVE)


def estimate(size, px):
    if isinstance(px, (int, float)) and px > 0 and math.isfinite(size * px):
        return round(size * px, 2)
    return None


def scoreable(finding):
    """The historical comparison was large main-market BTC/ETH instructions.

    Old saved findings may only carry a symbol. New records must also wait
    for both competition windows to close on a contiguous observation.
    """
    asset = finding.get("asset")
    main_market = (asset in PAIR_ASSETS if asset is not None else finding.get("coin") in {"BTC", "ETH"})
    usd = finding.get("usd")
    return bool(main_market and finding.get("match_state", "closed") == "closed"
                and isinstance(usd, (int, float)) and math.isfinite(usd) and usd >= MIN_USD)


def match_state(row, start_ms, watermark):
    """A real-time lead may precede its full competition window."""
    early, late = sorted((row["his_time"], row["its_time"]))
    if start_ms is None or early - WINDOW_MS < start_ms:
        return "left_censored"
    if not watermark or late + WINDOW_MS >= watermark:
        return "provisional"
    return "closed"


def finding(pair: dict, *, coin: str | None, px: float | None, baseline: bool) -> dict:
    h, o = pair["his"], pair["other"]
    usd = estimate(h["size"], px)
    return {"key": pair["key"], "wallet": h["user"], "counterparty": o["user"],
            "internal": pair["internal"], "asset": h["asset"], "coin": coin,
            "his_side": "BUY" if h["buy"] else "SELL", "size": h["size"], "its_size": o["size"],
            "minutes": h["minutes"], "his_time": h["time"], "its_time": o["time"],
            "refs": [r["ref"] for r in (h, o) if r.get("ref")],
            "gap_s": round((o["time"] - h["time"]) / 1000, 3),
            "leader": "it" if o["time"] < h["time"] else "him",
            "usd": usd, "baseline": bool(baseline)}


def merge_findings(previous, new) -> list[dict]:
    by = {}
    for f in list(previous or []) + list(new or []):
        if isinstance(f, dict) and f.get("key"):
            by[f["key"]] = f
    return sorted(by.values(), key=lambda f: int(f.get("his_time") or f.get("time") or 0))[-KEEP_FINDINGS:]


def tail(rows, read_to_ms: int | None) -> list[dict]:
    """The rows a later run still needs: a TWAP placed in the last minute of
    this read can be mirrored in the first minute of the next."""
    if read_to_ms is None:
        return []
    return [r for r in dedupe(rows) if r["time"] >= read_to_ms - TAIL_MS]


def contiguous_end(start: int, done, incomplete) -> int | None:
    """The last block read without a hole from `start`, or None when the first
    segment was not read. Segments read after a hole are read again next run."""
    end = None
    expected = int(start)
    unread = {tuple(s) for s in incomplete or []}
    for a, b in sorted({tuple(s) for s in done or []} | unread):
        if a != expected or (a, b) in unread:
            break
        end, expected = b, b + 1
    return end


def pairs(rows, px_of) -> list[dict]:
    """Each account's BTC/ETH TWAP pairs: opposite sides, within WINDOW_MS, dollar
    legs within PAIR_NOTIONAL_TOL and each at least PAIR_MIN_USD. `px_of(asset)`
    gives a price or None; an unpriced leg cannot be sized, so it pairs nothing."""
    by_user: dict = {}
    for r in dedupe(rows):
        if r["asset"] in PAIR_ASSETS:
            by_user.setdefault(r["user"], []).append(r)
    out = []
    for user, legs in by_user.items():
        legs.sort(key=lambda r: r["time"])
        for i, a in enumerate(legs):
            for b in legs[i + 1:]:
                if b["time"] - a["time"] > WINDOW_MS:
                    break
                if b["asset"] == a["asset"] or b["buy"] == a["buy"]:
                    continue
                pa, pb = px_of(a["asset"]), px_of(b["asset"])
                if not estimate(a["size"], pa) or not estimate(b["size"], pb):
                    continue
                na, nb = a["size"] * pa, b["size"] * pb
                if min(na, nb) < PAIR_MIN_USD or abs(na - nb) / max(na, nb) > PAIR_NOTIONAL_TOL:
                    continue
                out.append({"key": f"{user}:{a['time']}:{b['time']}", "wallet": user,
                            "time": a["time"], "gap_s": round((b["time"] - a["time"]) / 1000, 3),
                            "legs": [{"asset": x["asset"], "side": "BUY" if x["buy"] else "SELL",
                                      "size": x["size"], "minutes": x["minutes"], "usd": round(n, 2)}
                                     for x, n in ((a, na), (b, nb))]})
    return out
