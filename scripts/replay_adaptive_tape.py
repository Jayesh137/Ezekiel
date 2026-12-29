#!/usr/bin/env python3
"""Offline event-time replay of the tape selector and size-change review.

Each active day uses a frozen profile from earlier UTC days. The subject's
own unseen orders act as a new account, with a deliberately faster loop as
a negative control. This measures retrieval, not owner identification.
"""

import argparse
import gzip
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import adaptive_tape as at
from src import execution_program as ep
from src import tape
from src.fingerprint import load_fills

SUBJECT = "0x" + "1" * 40
WINDOW_MS = 20 * 60 * 1000
CONTROL = Path(__file__).resolve().parents[1] / "tests/fixtures/rotation/cadence_control.json.gz"


def venue_control(path=CONTROL):
    """Re-evaluate the SQD programs separately from the local target history.

    Population totals are archived counts. The compact witness contains
    only account/coin/side streams long enough to supply 50 gaps.
    """
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    result = []
    for window in data["windows"]:
        start = window["start_ms"]
        rows = window["streams"]
        if data["reference"]["before_ms"] > start or any(
                not start <= o["t"] < start + WINDOW_MS for o in rows):
            raise ValueError("invalid venue control chronology")
        own = at.review([o for o in rows if o["wallet"] == data["subject"]], data["reference"])
        others = at.review(rows, data["reference"], exclude={data["subject"]})
        result.append({k: v for k, v in window.items() if k != "streams"} | {
            "subject_measured": own["measured"], "subject_matches": own["matches"],
            "other_measured": others["measured"], "other_matches": others["matches"],
        })
    return result


def reconstruct(fills):
    # Use venue order IDs like the SQD reader, retaining transaction references.
    source = {f["oid"]: f for f in fills if f.get("oid") is not None}
    return [
        {**o, "wallet": SUBJECT, "hash": source[o["oid"]].get("hash"),
         "twapId": source[o["oid"]].get("twapId")}
        for o in ep.reconstruct_orders(fills)
        if o["taker"] and o.get("oid") in source
    ]


def compare_windows(rows, ref, offset):
    windows = defaultdict(list)
    for o in rows:
        if o["coin"] in ref["markets"]:
            windows[int((o["t"] - offset) // WINDOW_MS)].append(o)
    exact = review = faster = 0
    first = None
    for orders in windows.values():
        base = [o for o in orders if o["coin"] in ref["clips"]]
        exact += len(tape.program_clip_hits(base, ref["clips"]))
        found = at.review(orders, ref)
        review += found["matches"]
        if found["leads"] and first is None:
            lead = found["leads"][0]
            first = {
                "coin": lead["coin"], "first": lead["first"], "last": lead["last"],
                "from_first_day_order_s": (lead["last"]["time_ms"] - rows[0]["t"]) / 1000,
                "window_end_delay_s": (
                    (int((orders[0]["t"] - offset) // WINDOW_MS) + 1) * WINDOW_MS
                    + offset - rows[0]["t"]
                ) / 1000,
            }
        t0 = orders[0]["t"]
        accelerated = [dict(o, t=t0 + (o["t"] - t0) / 2) for o in orders]
        faster += at.review(accelerated, ref)["matches"]
    return {"exact": exact, "review": review, "faster": faster, "first_review": first}


def replay(orders, start_ms, end_ms):
    days = defaultdict(list)
    for o in orders:
        if start_ms <= o["t"] < end_ms:
            days[int(o["t"]) // at.DAY_MS * at.DAY_MS].append(o)
    counts = Counter()
    offsets = {m: Counter() for m in (0, 5, 10, 15)}
    details = []
    for day, rows in sorted(days.items()):
        ref = at.reference(orders, day)
        visible = {
            "orders": len(rows),
            "baseline_visible": sum(o["coin"] in ref["clips"] for o in rows),
            "adaptive_visible": sum(o["coin"] in ref["markets"] for o in rows),
        }
        counts.update(visible)
        for minute, result in offsets.items():
            observed = compare_windows(rows, ref, minute * 60_000)
            result.update({
                "exact_days": int(observed["exact"] > 0),
                "review_days": int(observed["review"] > 0),
                "combined_days": int(observed["exact"] + observed["review"] > 0),
                "accelerated_review_days": int(observed["faster"] > 0),
            })
            if minute == 0:
                details.append({
                    "day": datetime.fromtimestamp(day / 1000, UTC).date().isoformat(),
                    **visible, "extra": ref["extra"], **observed,
                })
    return {"active_days": len(days), **counts, "window_offsets_minutes": offsets,
            "aligned_windows": details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 10, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 5),
                        help="exclusive end date UTC")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--venue-control", action="store_true",
                        help="also inspect three fixed Nov 25 SQD samples independently")
    args = parser.parse_args()
    if args.end <= args.start:
        parser.error("--end must follow --start")
    started = time.monotonic()
    epoch = date(1970, 1, 1)
    result = replay(
        reconstruct(load_fills()),
        (args.start - epoch).days * at.DAY_MS,
        (args.end - epoch).days * at.DAY_MS,
    )
    if not args.details:
        result.pop("aligned_windows")
    if args.venue_control:
        result["nov_25_venue_control"] = venue_control()
    print(json.dumps({
        "scope": "Retrospective target self-retrieval, event time only. No ownership labels.",
        "start": str(args.start), "end_exclusive": str(args.end),
        "elapsed_seconds": round(time.monotonic() - started, 3), **result,
    }, indent=2))


if __name__ == "__main__":
    main()
