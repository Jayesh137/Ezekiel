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

The cursor never passes an unread segment. One writer: `data/twap_mirror/`
(tape.yml).
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.check_handover import his_set, load_previous  # noqa: E402
from src import replica_cmds as rc  # noqa: E402
from src import twap_mirror as tm  # noqa: E402
from src.utils import DATA_DIR, joined_his_set, load_config, save_latest  # noqa: E402

OUT_DIR = DATA_DIR / "twap_mirror"
FIRST_LOOKBACK_MINUTES = 120
MAX_MINUTES_PER_RUN = 120
SEGMENT_BLOCKS = 10_000
WORKERS = 3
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
        return name, (px if px and px > 0 else None)


def main(argv=None, *, head=None, sweep=None, prices=None, observe=None, alert=None,
         out_dir: Path | None = None, config: dict | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-minutes", type=float, default=MAX_MINUTES_PER_RUN)
    parser.add_argument("--min-usd", type=float, default=tm.MIN_USD)
    parser.add_argument("--page-usd", type=float, default=tm.PAGE_USD)
    args = parser.parse_args(argv)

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
    if end >= start:
        res = sweep(start, end, segment_blocks=SEGMENT_BLOCKS, workers=WORKERS,
                    action_types=["twapOrder"])
        run["incomplete_segments"] = len(res.get("incomplete") or [])
        run["requests"], run["overloads"] = int(res.get("requests") or 0), int(res.get("overloads") or 0)
        read_to = tm.contiguous_end(start, res.get("done"), res.get("incomplete"))
        if read_to is not None:
            rows_new = [r for r in tm.twap_rows(res.get("actions"))
                        if r.get("block") is None or int(r["block"]) <= read_to]
    run["twaps"] = len(rows_new)
    run["his_twaps"] = sum(1 for r in rows_new if r["user"] in his)
    rows = tm.dedupe(list(previous.get("tail") or []) + rows_new)

    known = {f.get("key") for f in previous.get("findings") or []}
    found = []
    for pair in tm.mirrors(rows, his):
        if pair["key"] in known:
            continue
        run["mirrors"] += 1
        h = pair["his"]
        coin, px = prices.lookup(h["asset"])
        baseline = first or h["time"] < int(joined.get(h["user"], 0)) * 1000
        row = tm.finding(pair, coin=coin, px=px, baseline=baseline)
        if pair["internal"]:
            run["internal"] += 1
            found.append(row)
            continue
        if row["usd"] is not None and row["usd"] < args.min_usd:
            run["small"] += 1
            continue
        run["strangers"] += 1
        found.append(row)
        observe(row["counterparty"], {"source": "twap_mirror", "positive": True,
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

    new_ts = [r["time"] for r in rows_new]
    blocks_read = (read_to - start + 1) if read_to is not None else 0
    blind = blocks_read >= rc.blocks_for_minutes(BLIND_MINUTES) and not rows_new
    report = {
        "computed_at": datetime.now(UTC).isoformat(),
        "cursor_block": read_to if read_to is not None else previous.get("cursor_block"),
        "cursor_ts": max(new_ts) if new_ts else previous.get("cursor_ts"),
        "behind_blocks": top - (read_to if read_to is not None else start - 1),
        "tail": tm.tail(rows, max(new_ts) if new_ts else None) or list(previous.get("tail") or []),
        "findings": tm.merge_findings(previous.get("findings"), found),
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
