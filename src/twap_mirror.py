"""Mirrored TWAPs: a wallet of his sells by native TWAP while another account
buys the same size of the same coin, typed seconds apart, or the other way round.

That is how GCR moved his BTC book from `0x64b766b0…` into `0x5d2822d7…` on
2026-12-05 (`docs/incident-log.md`). He placed three pairs, each 15 minutes
and never randomised, typed 11-15 s apart with the lead alternating, and with
sizes within 0.3%: 673.47 / 675.28, 467.22 / 467.44 and 223.80 / 223.89 BTC.

`src/handover.py` cannot see this shape. It names the other side of a large
closing fill by trade id, and the two TWAPs slice on their own 30 s clocks, so
they rarely meet in one trade. The replica feed names the user behind every
`twapOrder` on the venue, so the two orders can be paired directly.

**Measured** (SQD `hyperliquid-replica-cmds`):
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
A new account of his keeps his habits whatever funds it, so a stranger's pair
is a registry candidate and casebook evidence (family `tooling`). It is never
paged and never a vote.

A copier can't make a mirror. It takes the OPPOSITE side, and its lead
alternates. Evidence for the casebook, and a page: HIGH, never CRITICAL,
because one reading names a lead and another vector must agree.
Pure: the reads are in `scripts/check_twap_mirror.py`.
"""

from __future__ import annotations

WINDOW_MS = 60_000
SIZE_TOL = 0.02
MIN_USD = 100_000
PAGE_USD = 1_000_000
KEEP_FINDINGS = 200
TAIL_MS = 2 * WINDOW_MS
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
        if (a.get("status") or "ok") != "ok":
            continue
        tw = (a.get("action") or {}).get("twap") or {}
        try:
            asset, size, minutes, t = int(tw["a"]), float(tw["s"]), int(tw["m"]), int(a["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if size <= 0 or not isinstance(tw.get("b"), bool) or not str(a.get("user") or "").startswith("0x"):
            continue
        rows.append({"user": str(a["user"]).lower(), "time": t, "block": a.get("block"),
                     "asset": asset, "buy": tw["b"], "size": size, "minutes": minutes,
                     "randomize": bool(tw.get("r")), "reduce_only": bool(tw.get("t"))})
    return rows


def row_key(row: dict) -> tuple:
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


def mirrors(rows, his_set) -> list[dict]:
    """Every (his TWAP, other TWAP) mirror pair. A pair of two wallets of his is
    `internal` (the positive control) and is listed once."""
    his_set = {str(w).lower() for w in his_set}
    rows = dedupe(rows)
    out, seen = [], set()
    for h in rows:
        if h["user"] not in his_set:
            continue
        for o in rows:
            if not is_mirror(h, o):
                continue
            internal = o["user"] in his_set
            key = pair_key(h, o)
            if internal:
                key = "|".join(sorted([f"{h['user']}:{h['time']}", f"{o['user']}:{o['time']}"]))
            if key in seen:
                continue
            seen.add(key)
            out.append({"his": h, "other": o, "internal": internal, "key": key})
    return out


def pair_key(his: dict, other: dict) -> str:
    return f"{his['user']}:{his['time']}:{other['user']}:{other['time']}"


def finding(pair: dict, *, coin: str | None, px: float | None, baseline: bool) -> dict:
    h, o = pair["his"], pair["other"]
    usd = round(h["size"] * px, 2) if isinstance(px, (int, float)) and px > 0 else None
    return {"key": pair["key"], "wallet": h["user"], "counterparty": o["user"],
            "internal": pair["internal"], "asset": h["asset"], "coin": coin,
            "his_side": "BUY" if h["buy"] else "SELL", "size": h["size"], "its_size": o["size"],
            "minutes": h["minutes"], "his_time": h["time"], "its_time": o["time"],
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
                if not pa or not pb:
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
