#!/usr/bin/env python3
"""Watch for a wallet of his handing a position over through mirrored TWAPs.

`src/twap_mirror.py` has the rule and its measurement. This reads every
`twapOrder` on the venue since a block cursor from SQD's replica feed
(`hyperliquid-replica-cmds`, keyless). It pairs each TWAP of his with any
opposite TWAP on the same coin, of the same duration and within 2% of his size,
placed within a minute.
- **A stranger's mirror** becomes a `twap_mirror` candidate and pages HIGH. A
  stranger is any account outside the target and `known_self_wallets`.
- **A pair of two wallets of his** is the positive control: recorded, never
  paged.
- **The detector's first reading**, and any TWAP placed before its wallet was
  ruled his, is registered but never paged.
- **Retrospective search** keeps mutually unique matches with both time
  windows closed. Adding an anchor replays this bounded index without
  requesting another historical sweep, repricing old orders or paging.
- **--backfill FROM_BLOCK TO_BLOCK** scans a bounded historical window for
  closed pairs only. It never moves the live cursor or delivers alerts.

The cursor never passes an unread segment. One writer: `data/twap_mirror/`
(tape.yml).
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.check_handover import his_set, load_previous  # noqa: E402
from src import replica_cmds as rc  # noqa: E402
from src import twap_history  # noqa: E402
from src import twap_mirror as tm  # noqa: E402
from src.utils import DATA_DIR, joined_his_set, load_config, save_latest  # noqa: E402

OUT_DIR = DATA_DIR / "twap_mirror"
FIRST_LOOKBACK_MINUTES = 120
MAX_MINUTES_PER_RUN = 120
SEGMENT_BLOCKS = 10_000
WORKERS = 3
# Leave room in tape.yml's four-minute step for a pending request, pricing
# and the checkpoint. Queued segments share this cutoff with running ones.
READ_SECONDS = 165
# Measured 2026-12-05 14:00-16:00: 1,895 twapOrders venue-wide in two hours.
# Half an hour of chain that answers none is a feed that has gone blind.
BLIND_MINUTES = 30


class Prices:
    """Coin name and mid for an asset id, read once per run and only for the
    assets a mirror names. Strict: an unreadable answer is None, never 0."""

    def __init__(self, post):
        self.post = post
        self.cache: dict = {}

    def _get(self, body):
        key = repr(sorted(body.items()))
        if key not in self.cache:
            self.cache[key] = self.post(body)
        return self.cache[key]

    def lookup(self, asset: int) -> tuple[str | None, float | None]:
        try:
            if asset < 10_000:
                name = self._get({"type": "meta"})["universe"][asset]["name"]
                mid = self._get({"type": "allMids"}).get(name)
            elif asset < 100_000:
                index = asset - 10_000
                spot = self._get({"type": "spotMeta"})["universe"]
                name = next(u["name"] for u in spot if int(u.get("index", -1)) == index)
                mids = self._get({"type": "allMids"})
                mid = mids.get(name) or mids.get(f"@{index}")
            else:
                dex_i, index = divmod(asset - 100_000, 10_000)
                dex = self._get({"type": "perpDexs"})[dex_i]["name"]
                name = self._get({"type": "meta", "dex": dex})["universe"][index]["name"]
                mid = self._get({"type": "allMids", "dex": dex}).get(name)
        except Exception:  # noqa: BLE001 - an unpriced mirror is still a mirror
            return None, None
        try:
            px = float(mid) if mid is not None else None
        except (TypeError, ValueError):
            px = None
        return name, (px if px and math.isfinite(px) and px > 0 else None)


def _search(previous, rows, rows_new, his, prices, min_usd, run, *, active=(), directory=None):
    """Offer live observations immediately. Close the historical index only
    when the last possible competitor has passed on the contiguous stream.
    """
    prior_ts = previous.get("cursor_ts") or 0
    watermark = max([prior_ts, *(r["time"] for r in rows_new)])
    start_ts = previous.get("observed_from_ms") or min((r["time"] for r in rows), default=None)
    fresh = {tm.row_key(r) for r in rows_new}
    added = his - set(previous.get("anchors") or [])
    unique, stats = tm.unique_mirrors(rows)
    run.update(stats)
    keys = {p["key"] for p in unique}
    for row in active:
        if row.get("match_state") == "provisional":
            row["match_state"] = (tm.match_state(row, start_ts, watermark)
                                  if row["key"] in keys else "competing")
    closed, offers = [], {}
    for item in unique:
        a, b, key = item["a"], item["b"], item["key"]
        live = tm.row_key(a) in fresh or tm.row_key(b) in fresh
        # Avoid re-finalising a cropped tail without all its competitors.
        close_at = b["time"] + tm.WINDOW_MS
        due = prior_ts <= close_at < watermark and a["time"] - tm.WINDOW_MS >= start_ts
        pair = tm.orient(a, b, his)
        if not due and not (pair and live):
            continue
        coin, px = prices.lookup(a["asset"])
        if pair and live:
            offers[key] = pair, coin, px, False
        if due:
            usd = tm.estimate(max(a["size"], b["size"]), px)
            if usd is None or usd >= min_usd:
                closed.append({**item, "coin": coin, "px": px if usd is not None else None})
    archive, evicted = tm.retain(previous.get("archive") or [], closed, watermark)
    closing = {item["key"] for item in closed}
    days, extra, journaled = {}, [], 0
    if directory is not None:
        if evicted:
            kept = {p["key"] for p in archive}
            journaled = twap_history.write(directory, (p for p in [*(previous.get("archive") or []), *closed]
                                             if p["key"] not in kept and p["b"]["time"] >= watermark - tm.ARCHIVE_MS))
        days, extra = twap_history.for_anchors(directory, watermark or int(time.time() * 1000), his, previous)
        closing.update(p["key"] for p in extra)
    for item in twap_history.merge([*archive, *extra]):
        a, b, key = item["a"], item["b"], item["key"]
        if key not in closing and not added.intersection((a["user"], b["user"])):
            continue
        pair = tm.orient(a, b, his)
        if pair:
            offers.setdefault(key, (pair, item.get("coin"), item.get("px"), True))
    run.update(archived=len(closed), archive_evicted=evicted, retrospective=0, journaled=journaled)
    return offers.values(), {
        "history_days": days,
        "archive": archive, "anchors": sorted(his), "observed_from_ms": start_ts,
        "cursor_ts": watermark or None,
        "archive_evictions": (previous.get("archive_evictions") or 0) + evicted,
    }


def backfill(start, stop, directory, *, sweep):
    """A retrospective venue query cannot move the live cursor or use current prices."""
    if not (start > 0 and 0 < stop - start + 1 <= rc.blocks_for_minutes(MAX_MINUTES_PER_RUN)):
        raise ValueError("expected a positive, inclusive window of at most 100800 blocks")
    capture = sweep(start, stop, segment_blocks=SEGMENT_BLOCKS, workers=WORKERS,
                    action_types=["twapOrder"], max_requests_per_segment=40)
    if (capture.get("incomplete") != [] or tm.contiguous_end(start, capture.get("done"), []) != stop
            or sum(b - a + 1 for a, b in capture["done"]) != stop - start + 1):
        raise ValueError("incomplete historical TWAP window")
    rows = twap_history.checked_orders(capture["actions"], start, stop)
    if not rows:
        raise ValueError("no usable venue orders")
    first, last = min(r["time"] for r in rows), max(r["time"] for r in rows)
    pairs, stats = tm.unique_mirrors(rows)
    closed = [{**p, "coin": None, "px": None} for p in pairs
              if first <= p["a"]["time"] - tm.WINDOW_MS and p["b"]["time"] + tm.WINDOW_MS < last]
    return {**stats, "orders": len(rows), "closed": len(closed),
            "journaled": twap_history.write(directory / "history", closed),
            **{k: capture.get(k, 0) for k in ("requests", "overloads", "bytes")}}


def main(argv=None, *, head=None, sweep=None, prices=None, observe=None, alert=None,
         out_dir: Path | None = None, config: dict | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-minutes", type=float, default=MAX_MINUTES_PER_RUN)
    parser.add_argument("--min-usd", type=float, default=tm.MIN_USD)
    parser.add_argument("--page-usd", type=float, default=tm.PAGE_USD)
    parser.add_argument("--backfill", nargs=2, type=int, metavar=("FROM_BLOCK", "TO_BLOCK"))
    args = parser.parse_args(argv)

    if args.backfill:
        print("[twap-mirror] history", backfill(*args.backfill, Path(out_dir or OUT_DIR),
                                                sweep=sweep or rc.sweep_parallel))
        return 0
    if prices is None:
        from src.cctp_feed import strict_post
        prices = Prices(strict_post)
    if observe is None:
        from src.candidate_registry import observe_candidate as observe
    if alert is None:
        from src.alerts import alert_twap_mirror as alert
    head = head or rc.head
    sweep = sweep or rc.sweep_parallel
    out_dir = Path(out_dir or OUT_DIR)

    started = time.monotonic()
    config = config if config is not None else load_config()
    his = his_set(config)
    joined = joined_his_set(config)
    previous = load_previous(out_dir)
    first = "cursor_block" not in previous
    top = int(head())
    start = (int(previous["cursor_block"]) + 1 if not first
             else top - rc.blocks_for_minutes(FIRST_LOOKBACK_MINUTES) + 1)
    end = min(top, start + rc.blocks_for_minutes(args.max_minutes) - 1)
    run = {"from_block": start, "to_block": end, "head": top, "twaps": 0, "his_twaps": 0,
           "mirrors": 0, "internal": 0, "strangers": 0, "small": 0, "paged": 0,
           "his_pairs": 0, "stranger_pairs": 0,
           "incomplete_segments": 0, "requests": 0, "overloads": 0, "first_reading": first}
    read_to, rows_new = None, []
    run.update(recovered_blocks=0, deadline_segments=0)
    prefixes = {}

    def checkpoint(segment, result):
        # stream validates each TWAP page before moving last_block. A malformed
        # response invalidates its whole segment. Empty prefixes do not advance
        # on their own, in case the replica silently drops every order.
        if result.get("stopped") == "deadline":
            run["deadline_segments"] += 1
        if result.get("stopped") not in ("bound", "deadline", "overloaded"):
            return
        lo, hi = segment
        last = result.get("last_block")
        if type(last) is int and lo <= last < hi and tm.twap_rows(result.get("actions")):
            prefixes[lo] = last

    if end >= start:
        res = sweep(start, end, segment_blocks=SEGMENT_BLOCKS, workers=WORKERS,
                    action_types=["twapOrder"], on_segment=checkpoint, deadline=started + READ_SECONDS)
        run["incomplete_segments"] = len(res.get("incomplete") or [])
        run["requests"], run["overloads"] = int(res.get("requests") or 0), int(res.get("overloads") or 0)
        read_to = tm.contiguous_end(start, res.get("done"), res.get("incomplete"))
        # Salvage only pages touching the contiguous frontier. The first
        # missing page and everything beyond it remain due on the next run.
        gap = start if read_to is None else read_to + 1
        if gap in prefixes:
            read_to = prefixes[gap]
            run["recovered_blocks"] = read_to - gap + 1
        if read_to is not None:
            rows_new = [r for r in tm.twap_rows(res.get("actions"))
                        if r.get("block") is None or int(r["block"]) <= read_to]
    run["twaps"] = len(rows_new)
    run["his_twaps"] = sum(1 for r in rows_new if r["user"] in his)
    rows = tm.dedupe(list(previous.get("tail") or []) + rows_new)

    # Existing evidence is directional. Withdraw it from the active view if
    # its anchor is no longer trusted. Preserve the original event in archive.
    active = [{**f, "internal": f.get("counterparty") in his}
              for f in previous.get("findings") or [] if f.get("wallet") in his]
    offers, history = _search(previous, rows, rows_new, his, prices, args.min_usd, run, active=active,
                              directory=out_dir / "history")
    known = {f.get("key") for f in active}
    found = []
    for pair, coin, px, historical in offers:
        if pair["key"] in known:
            continue
        run["mirrors"] += 1
        h = pair["his"]
        baseline = historical or first or h["time"] < int(joined.get(h["user"], 0)) * 1000
        row = tm.finding(pair, coin=coin, px=px, baseline=baseline)
        row["retrospective"] = historical
        row["match_state"] = ("closed" if historical else
                              tm.match_state(row, history["observed_from_ms"], history["cursor_ts"]))
        if historical:
            run["retrospective"] += 1
        if pair["internal"]:
            run["internal"] += 1
            found.append(row)
            continue
        if row["usd"] is not None and row["usd"] < args.min_usd:
            run["small"] += 1
            continue
        run["strangers"] += 1
        found.append(row)
        if (config.get("casebook_rulings", {}).get(row["counterparty"]) or {}).get("verdict") == "not_him":
            continue
        observe(row["counterparty"], {"source": "twap_mirror", "positive": True,
                                      "parent_event_ids": row["refs"],
                                      "event_id": f"twapmirror:{row['key']}", "detail": row})
        if not baseline and (row["usd"] is None or row["usd"] >= args.page_usd):
            alert(row)
            run["paged"] += 1
        print(f"[twap-mirror] {row['wallet'][:12]}... {row['his_side']} {row['size']} {coin} "
              f"({row['minutes']} min); {row['counterparty']} mirrored it {row['gap_s']:+.1f}s "
              f"({row['its_size']})" + (" (baseline)" if baseline else ""))

    # His TWAP-pair habit on any account (src/twap_mirror.py `pairs`): his own
    # pairs are the positive control, a stranger's a candidate. Never paged.
    known_pairs = {p.get("key") for p in previous.get("pairs") or []}
    new_pairs = []
    for pair in tm.pairs(rows, lambda asset: prices.lookup(asset)[1]):
        if pair["key"] in known_pairs:
            continue
        pair["his"] = pair["wallet"] in his
        new_pairs.append(pair)
        if pair["his"]:
            run["his_pairs"] = run.get("his_pairs", 0) + 1
            continue
        run["stranger_pairs"] = run.get("stranger_pairs", 0) + 1
        observe(pair["wallet"], {"source": "twap_pair", "positive": True,
                                 "event_id": f"twappair:{pair['key']}", "detail": pair})
        print(f"[twap-pair] {pair['wallet']} placed a BTC/ETH TWAP pair {pair['gap_s']:.1f}s apart "
              f"(${pair['legs'][0]['usd']:,.0f} / ${pair['legs'][1]['usd']:,.0f})")

    blocks_read = (read_to - start + 1) if read_to is not None else 0
    blind = blocks_read >= rc.blocks_for_minutes(BLIND_MINUTES) and not rows_new
    if blind:
        # The feed has already been observed failing silently. Retry the
        # range instead of losing orders and closing windows across a gap.
        read_to = None
    report = {
        "computed_at": datetime.now(UTC).isoformat(),
        "cursor_block": read_to if read_to is not None else previous.get("cursor_block"),
        **history,
        "behind_blocks": top - (read_to if read_to is not None else start - 1),
        "tail": tm.tail(rows, history["cursor_ts"]),
        "findings": tm.merge_findings(active, found),
        "pairs": tm.merge_findings(previous.get("pairs"), new_pairs),
        "rule": {"window_ms": tm.WINDOW_MS, "size_tol": tm.SIZE_TOL, "min_usd": args.min_usd,
                 "page_usd": args.page_usd},
        "blind": blind,
        "run": {**run, "blocks_read": blocks_read, "seconds": round(time.monotonic() - started, 1)},
        # Nothing new on the dataset (its head has not moved) is up to date.
        "status": "ok" if (end < start or read_to == end) and not blind else "partial",
    }
    if first and read_to is None:
        report.pop("cursor_block")          # nothing read: the next run is still a first reading
    save_latest(str(out_dir), report)
    span = f"blocks {start}-{read_to} of {end}" if end >= start else "nothing new on the replica"
    print(f"[twap-mirror] {span} (head {top}): {run['twaps']} TWAP(s), "
          f"{run['his_twaps']} of his; mirrors {run['mirrors']} (internal {run['internal']}, "
          f"strangers {run['strangers']}, small {run['small']}), paged {run['paged']}; "
          f"BTC/ETH pairs: his {run['his_pairs']}, strangers {run['stranger_pairs']}"
          + (", BLIND" if blind else "") + (", first reading" if first else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
