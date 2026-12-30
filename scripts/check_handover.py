#!/usr/bin/env python3
"""Watch for a wallet of his handing a position to a stranger through the book.

`src/handover.py` has the rule and its measurement. This reads every fill of
the target and of `known_self_wallets` since each wallet's cursor, names the
other side of every large close from SQD, and asks Hyperliquid whether that
side opened from flat at his size. Findings become `position_handover`
candidates and page HIGH; a wallet's first reading, and anything dated before
its ruling, is recorded and registered but never paged.

One writer: `data/handover/latest.json` (tape.yml). The SQD block index is
shared with the tape's other SQD steps, all in the same job.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import fills_feed as ff  # noqa: E402
from src import handover as ho  # noqa: E402
from src.utils import (  # noqa: E402
    DATA_DIR,
    atomic_write_json,
    joined_his_set,
    load_config,
    save_latest,
)

OUT_DIR = DATA_DIR / "handover"
INDEX_FILE = DATA_DIR / "state" / "sqd_block_index.json"
PAGE = 2000
MAX_PAGES_PER_WALLET = 40
THEIR_WINDOW_MS = 2_000


def his_set(config: dict) -> set[str]:
    out = {str(config.get("target_wallet") or "").lower()}
    out |= {str(w).lower() for w in config.get("known_self_wallets") or [] if isinstance(w, str)}
    return {w for w in out if w.startswith("0x")}


def load_previous(directory: Path | None = None) -> dict:
    """The last reading, or {} when there is none. A file that exists and does
    not parse RAISES: rebuilding from nothing would re-read every wallet's
    lookback and re-register its past as if it were a first reading."""
    import json
    path = Path(directory or OUT_DIR) / "latest.json"
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not an object")
    return doc


def load_index(path: Path | None = None) -> ff.BlockIndex:
    import json
    try:
        with open(path or INDEX_FILE, encoding="utf-8") as handle:
            return ff.BlockIndex(json.load(handle))
    except (FileNotFoundError, ValueError):
        return ff.BlockIndex()


def read_fills_since(wallet: str, start_ms: int, end_ms: int, post) -> tuple[list, int, bool]:
    """(fills, last time read in full, complete). Strict: a failed page raises
    only when nothing was read; otherwise the walk stops and reports incomplete,
    so the cursor never passes an unread range."""
    fills: list = []
    cursor = start_ms
    last = start_ms - 1
    for _ in range(MAX_PAGES_PER_WALLET):
        try:
            page = post({"type": "userFillsByTime", "user": wallet, "startTime": cursor,
                         "endTime": end_ms, "aggregateByTime": False})
        except Exception:  # noqa: BLE001 - recorded by the caller as incomplete
            if not fills:
                raise
            return fills, last, False
        if not isinstance(page, list):
            raise RuntimeError(f"userFillsByTime answered {type(page).__name__}")
        fills.extend(page)
        if len(page) < PAGE:
            return fills, end_ms, True
        newest = max(int(f.get("time") or 0) for f in page)
        # The page may cut a millisecond in half: keep its fills, re-read from it.
        fills = [f for f in fills if int(f.get("time") or 0) < newest]
        last = newest - 1
        cursor = newest
    return fills, last, False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--time-budget", type=float, default=150.0)
    parser.add_argument("--min-usd", type=float, default=ho.MIN_USD)
    args = parser.parse_args(argv)

    from src.alerts import alert_position_handover
    from src.candidate_registry import observe_candidate
    from src.cctp_feed import strict_post

    started = time.monotonic()
    config = load_config()
    wallets = sorted(his_set(config))
    joined = joined_his_set(config)
    previous = load_previous()
    states = dict(previous.get("wallets") or {})
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    index = load_index()

    run = {"wallets_read": 0, "wallets_failed": 0, "wallets_deferred": 0, "fills_read": 0,
           "large_closes": 0, "named": 0, "internal": 0, "strangers": 0, "handovers": 0,
           "unnamed": 0, "errors": []}
    work: list[dict] = []
    for wallet in wallets:
        if time.monotonic() - started > args.time_budget * 0.5:
            run["wallets_deferred"] += 1
            continue
        state = dict(states.get(wallet) or {})
        first = "cursor_ms" not in state
        start = int(state.get("cursor_ms") or (now_ms - ho.FIRST_LOOKBACK_MS)) + 1
        try:
            fills, last, complete = read_fills_since(wallet, start, now_ms, strict_post)
        except Exception as exc:  # noqa: BLE001
            run["wallets_failed"] += 1
            run["errors"].append({"wallet": wallet, "error": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        run["wallets_read"] += 1
        run["fills_read"] += len(fills)
        ruled_ms = int(joined.get(wallet, 0)) * 1000
        for fill in ho.large_closes(fills, args.min_usd):
            baseline = first or int(fill.get("time") or 0) < ruled_ms
            work.append({"key": ho.pending_key(wallet, fill), "wallet": wallet,
                         "fill": fill, "baseline": baseline, "attempts": 0})
        state["cursor_ms"] = last
        state["read_at"] = datetime.now(UTC).isoformat()
        if not complete:
            state["incomplete"] = True
        else:
            state.pop("incomplete", None)
        states[wallet] = state
    run["large_closes"] = len(work)

    def sqd_window(coin, t, blocks):
        block = index.block_at(t)
        res = ff.stream(block - blocks, block + blocks, coins=[coin], max_requests=20)
        if not res.get("complete"):
            raise ff.FeedError("SQD window read short")
        return res["fills"]

    def their_fills(user, t):
        page = strict_post({"type": "userFillsByTime", "user": user,
                            "startTime": t - THEIR_WINDOW_MS, "endTime": t + THEIR_WINDOW_MS,
                            "aggregateByTime": False})
        if not isinstance(page, list):
            raise RuntimeError("userFillsByTime answered no list")
        return page

    queue = list(previous.get("pending") or []) + work
    seen = {ho.pending_key(r.get("wallet"), r) for r in previous.get("findings") or []}
    pending, found = [], []
    for item in queue:
        key = ho.pending_key(item["wallet"], item["fill"])
        if item["wallet"] not in wallets or key in seen:
            continue
        seen.add(key)
        item = {**item, "key": key}
        if time.monotonic() - started > args.time_budget:
            pending.append(item)
            continue
        try:
            verdict = ho.judge_fill(item["wallet"], item["fill"], his_set=set(wallets),
                                    sqd_window=sqd_window, their_fills=their_fills,
                                    baseline=bool(item.get("baseline")))
        except Exception as exc:  # noqa: BLE001 - kept pending, retried next run
            item = {**item, "attempts": int(item.get("attempts") or 0) + 1,
                    "error": f"{type(exc).__name__}: {exc}"[:160]}
            pending.append(item)
            continue
        status = verdict["status"]
        if status == "unnamed":
            run["unnamed"] += 1
            pending.append({**item, "attempts": int(item.get("attempts") or 0) + 1})
            continue
        run["named"] += 1
        if status == "internal":
            run["internal"] += 1
        elif status == "no":
            run["strangers"] += 1
        elif status == "handover":
            run["handovers"] += 1
            row = verdict["finding"]
            found.append(row)
            observe_candidate(row["counterparty"], {
                "source": "position_handover", "positive": True,
                "event_id": f"handover:{row['key']}", "detail": row})
            if not row["baseline"]:
                alert_position_handover(row)
            print(f"[handover] {row['wallet'][:12]}... closed {row['coin']} ${row['usd']:,.0f}; "
                  f"{row['counterparty']} opened it from flat in the same trade"
                  + (" (baseline)" if row["baseline"] else ""))

    try:
        atomic_write_json(INDEX_FILE, [list(p) for p in index.points], compact=True)
    except OSError as exc:
        run["errors"].append({"index": str(exc)[:160]})
    report = {
        "computed_at": datetime.now(UTC).isoformat(),
        "min_usd": args.min_usd,
        "wallets": states,
        "findings": ho.merge_findings(previous.get("findings"), found),
        "pending": ho.merge_pending([], pending),
        "run": run,
        "status": "ok" if not run["wallets_failed"] and not run["wallets_deferred"] else "partial",
    }
    save_latest(str(OUT_DIR), report)
    print(f"[handover] {run['wallets_read']}/{len(wallets)} wallet(s) read, {run['fills_read']} fill(s), "
          f"{run['large_closes']} large close(s); named {run['named']} (internal {run['internal']}, "
          f"strangers {run['strangers']}, handovers {run['handovers']}), unnamed {run['unnamed']}, "
          f"pending {len(report['pending'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
