"""Position handover: an account of his closes, and a stranger opens the same
position from flat, in the same trade.

Found 2026-12-16 (`docs/incident-log.md`). GCR's live account `0x091159a8…`
handed its book to `0x64b766b0…` through the order book. Its resting bid
(Close Short) for exactly 54,346.82 xyz:JPY (~$8.75M) was taken by the new
account (Open Short) in one trade. That was the new account's first ever JPY
trade, and nothing in the project read fills between two accounts.

**What is read.** Every fill of a wallet of his worth >= `MIN_USD` that closes
a position. Hyperliquid names only one side of a fill, so the trade's other
side is read from SQD's fills dataset, which names the user on every fill and
the trade id (`tid`) both sides share. Then the counterparty's own fill is
read from Hyperliquid: its `startPosition` and `dir` say whether it opened from
flat.

**Measured on his history (2026-12-16).** 90 single fills >= $1M on
`0x091159a8…` and `0x64b766b0…`; 73 counterparties named. Most were a few
recurring market makers (one took 18). 6 were flat before the trade. Exactly 2
were the full shape: he closes, they open from flat, at the same size, in the
same trade. One is `0x64b766b0…`, ruled his on three vectors. The other is a
$300K FX trader with no other link.

So this generates leads and never confirms alone: one vector, HIGH, a registry
candidate for the casebook to weigh against the others.
"""

from __future__ import annotations

from datetime import UTC, datetime

MIN_USD = 1_000_000.0
# A first reading of a wallet looks this far back. What it finds is recorded and
# registered, never paged: a wallet newly known to be his arrives with a past.
FIRST_LOOKBACK_MS = 3 * 86_400_000
# SQD blocks either side of a fill's block. Measured: ±120 missed 17 of 90 fills
# (the block search lands within 20 s), so a miss is read once more, wider.
NARROW_BLOCKS = 150
WIDE_BLOCKS = 900
# A fill whose counterparty could not be named is retried on later runs.
MAX_ATTEMPTS = 3
KEEP_FINDINGS = 200
KEEP_PENDING = 200
# Size equality, in coin units: both sides of one trade report the same size.
SIZE_TOLERANCE = 1e-9


def usd(fill: dict) -> float:
    try:
        return float(fill["sz"]) * float(fill["px"])
    except (KeyError, TypeError, ValueError):
        return 0.0


def closes(fill: dict) -> bool:
    return str(fill.get("dir") or "").startswith("Close")


def opens(fill: dict) -> bool:
    return str(fill.get("dir") or "").startswith("Open")


def large_closes(fills: list, min_usd: float = MIN_USD) -> list[dict]:
    """His fills worth naming a counterparty for: one fill, one trade id."""
    return [f for f in fills or [] if isinstance(f, dict) and f.get("tid") is not None
            and closes(f) and usd(f) >= min_usd]


def counterparty(sqd_fills: list, tid, me: str) -> str | None:
    """The other user in trade `tid`, from SQD fills, or None when not seen."""
    me = (me or "").lower()
    for f in sqd_fills or []:
        if f.get("tid") == tid and (f.get("user") or "").lower() != me:
            return (f.get("user") or "").lower() or None
    return None


def is_handover(his: dict, theirs: list, tid) -> dict | None:
    """The counterparty's own fill in trade `tid`, when it opened from flat at
    his size. `theirs` is the counterparty's fills around the trade, from
    Hyperliquid (which carries `startPosition` and `dir`)."""
    for f in theirs or []:
        if f.get("tid") != tid:
            continue
        try:
            start = float(f.get("startPosition"))
            size = float(f.get("sz"))
            his_size = float(his.get("sz"))
        except (TypeError, ValueError):
            return None
        if start == 0.0 and opens(f) and abs(size - his_size) <= SIZE_TOLERANCE * max(1.0, his_size):
            return f
        return None
    return None


def finding(wallet: str, his: dict, cp: str, their_fill: dict, *, baseline: bool) -> dict:
    return {
        "wallet": wallet, "counterparty": cp, "coin": his.get("coin"),
        "tid": his.get("tid"), "hash": his.get("hash"),
        "time": his.get("time"),
        "at": datetime.fromtimestamp(int(his.get("time") or 0) / 1000, UTC).isoformat(),
        "usd": round(usd(his), 2), "size": his.get("sz"), "px": his.get("px"),
        "his_dir": his.get("dir"), "their_dir": their_fill.get("dir"),
        "their_crossed": their_fill.get("crossed"), "baseline": bool(baseline),
    }


def judge_fill(wallet: str, his: dict, *, his_set: set, sqd_window, their_fills,
               baseline: bool) -> dict:
    """One large close of his, judged. Returns {"status", ...}:

    - `unnamed`: the trade's other side was not in the SQD window (retry);
    - `internal`: the counterparty is a wallet of his (a handover between known
      wallets: recorded, never a lead);
    - `no`: a stranger, not opening from flat at his size;
    - `handover`: the full shape (`finding`).

    `sqd_window(coin, time_ms, blocks)` returns SQD fills around the trade;
    `their_fills(user, time_ms)` returns the user's Hyperliquid fills around it.
    Both raise on a failed read; the caller keeps the fill pending.
    """
    tid = his.get("tid")
    cp = None
    for blocks in (NARROW_BLOCKS, WIDE_BLOCKS):
        cp = counterparty(sqd_window(his.get("coin"), int(his.get("time")), blocks), tid, wallet)
        if cp:
            break
    if not cp:
        return {"status": "unnamed"}
    if cp in his_set:
        return {"status": "internal", "counterparty": cp}
    theirs = is_handover(his, their_fills(cp, int(his.get("time"))), tid)
    if not theirs:
        return {"status": "no", "counterparty": cp}
    return {"status": "handover", "counterparty": cp,
            "finding": finding(wallet, his, cp, theirs, baseline=baseline)}


def pending_key(wallet: str, fill: dict) -> str:
    return f"{wallet}:{fill.get('tid')}"


def merge_pending(previous: list, new: list, *, keep: int = KEEP_PENDING) -> list:
    """Unnamed fills carried to the next run, each at most MAX_ATTEMPTS times,
    newest kept when the bound bites (a queue read newest-first)."""
    seen: dict[str, dict] = {}
    for row in (previous or []) + (new or []):
        if not isinstance(row, dict) or not row.get("key"):
            continue
        if int(row.get("attempts") or 0) >= MAX_ATTEMPTS:
            continue
        seen[row["key"]] = row
    rows = sorted(seen.values(), key=lambda r: int((r.get("fill") or {}).get("time") or 0))
    return rows[-keep:]


def merge_findings(previous: list, new: list, *, keep: int = KEEP_FINDINGS) -> list:
    by_key = {(f.get("wallet"), f.get("tid")): f for f in previous or [] if isinstance(f, dict)}
    for f in new or []:
        by_key.setdefault((f.get("wallet"), f.get("tid")), f)
    rows = sorted(by_key.values(), key=lambda f: int(f.get("time") or 0))
    return rows[-keep:]
