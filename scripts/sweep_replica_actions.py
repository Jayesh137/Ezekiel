#!/usr/bin/env python3
"""Sweep his world's non-trading actions from SQD's replica-command feed.

Default: incremental. Reads from the stored cursor (`data/replica/state.json`,
`swept_to`) towards the dataset head, bounded by `--max-requests` and
`--time-budget`, and never past an unread range; it first absorbs whatever the
parallel backfill has read next to its cursor (`data/replica/backfill.json`).
`--ingest FILE` folds rows a local driver wrote (JSON lines of `replica_cmds` rows).

The parallel backfill (.github/workflows/replica-backfill.yml) reads the gap
between the history cursor and the tip on many runners at once, each its own
client of the portal: `--plan-shards` deals the gap's segments to shards,
`--read-shard` reads one shard's segments to a file (rewritten after every chunk,
so a step cut short keeps what it read), `--merge-shards` stores every shard's
rows and records the ranges read.

Writers: the incremental sweep owns `data/replica/state.json` and `latest.json`;
the merge owns `data/replica/backfill.json` and the `<day>-backfill.json` files in
`data/actions/<wallet>/`. Rows are keyed `replica:<block>:<index>` (the explorer's
rows keep their hash keys; `replica_sweep.dedupe` folds the two views at read time).
"""

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import replica_cmds as rc  # noqa: E402
from src import replica_sweep as rs  # noqa: E402
from src.hl_actions import ACTIONS_DIR, own_actions, record  # noqa: E402
from src.utils import (  # noqa: E402
    DATA_DIR,
    atomic_write_json,
    load_all_records,
    load_config,
    save_latest,
)

OUT_DIR = DATA_DIR / "replica"
STATE_FILE = OUT_DIR / "state.json"
BACKFILL_FILE = OUT_DIR / "backfill.json"
BACKFILL_STEM = "backfill"
DEFAULT_MAX_REQUESTS = 200
DEFAULT_TIME_BUDGET = 150
CHUNK_REQUESTS = 25
# The parallel backfill. One stream is served ~1,050 blocks a second however it
# is paced, and four from one address ~2,340 (measured 2026-12-12), so the
# ~365M-block gap is days for one runner and hours for several, each its own
# client. Segments are small enough that a run cut short loses little and the
# shards, dealt round-robin, all read from the old end.
BACKFILL_SEGMENT = 1_000_000
SHARD_FEED_RETRIES = 3        # consecutive refusals of one segment before it is left for the next run
SHARD_OVERLOAD_PAUSE = 15     # seconds after a sustained overload before the segment goes on
SHARD_MAX_HOURS = 5.5         # under the step cap (340 min) under the job cap (355 min)
RUNS_KEPT = 20
# Oldest first, the sweep could never reach the present: a filtered request is
# served ~2,300 blocks, so ten months of backlog is ~159,000 requests at about one
# served a second (2026-12-12). A TIP follows the dataset head on its own cursor
# (`tip_from`/`tip_to`), starting an hour back, and takes up to TIP_SHARE of each
# run; the backfill reads on from `swept_to` with the rest and never crosses into
# the tip. When they meet, the two cursors become one. Measured live 2026-12-12:
# one 150 s run read 56,706 tip blocks and 30,805 backfill blocks (the old loop
# ~20,000 in all) while the chain grows ~42,000 blocks between trace runs, so the
# tip keeps up from its first run; a day of pre-roll would take it three days.
TIP_START_BLOCKS = rc.BLOCKS_PER_MINUTE * 60
TIP_SHARE = 0.6


def load_state() -> dict:
    try:
        doc = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(STATE_FILE, state)


def previous_report() -> dict:
    try:
        doc = json.loads((OUT_DIR / "latest.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def store_rows(rows: list[dict], stem: str | None = None) -> dict[str, int]:
    """Append replica rows to the actions store, per wallet. Returns added counts."""
    added = {}
    for wallet, acts in rs.by_wallet(rows).items():
        added[wallet] = record(wallet, acts, stem=stem)
    return added


def stored_history(wallet: str) -> list[dict]:
    """Every stored non-trading action of a wallet, explorer and replica rows alike."""
    rows = load_all_records(str(ACTIONS_DIR / wallet))
    # Explorer rows were stored already parsed (own_actions shape); keep them.
    parsed = [r for r in rows if "type" in r and "action" in r]
    raw = [r for r in rows if "type" not in r and isinstance(r.get("action"), dict)]
    if raw:
        parsed.extend(own_actions(raw, wallet))
    return parsed


def ingest_file(path: Path) -> tuple[int, dict[str, int]]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                row = json.loads(line)
                if isinstance(row, dict) and row.get("user") and isinstance(row.get("action"), dict):
                    rows.append(row)
    return len(rows), store_rows(rows)


def _walk(users: list[str], state: dict, start: int, end: int, key: str, *, head: int,
          max_requests: int, deadline: float, stream_fn, store_fn, save_fn, clock) -> dict:
    """Read [start, end] in chunks, moving `state[key]` only past blocks read in
    full. A chunk stopped by its own request bound is followed by the next while
    the budget lasts; one stopped by the portal ends the walk."""
    rows = requests_made = overloads = 0
    stopped = None
    cursor = start
    while cursor <= end and requests_made < max_requests and clock() < deadline:
        chunk = min(end, cursor + rc.BLOCKS_PER_REQUEST * 20)
        # A chunk is bounded in REQUESTS as well as blocks, because the time budget
        # is checked only between chunks: with ~40% of requests refused and waited
        # on, 20 blocks' worth of pages can cost far more than 20 requests.
        out = stream_fn(cursor, chunk, users=users, action_types=rc.NON_TRADING_TYPES,
                        max_requests=max(1, min(CHUNK_REQUESTS, max_requests - requests_made)))
        requests_made += out["requests"]
        overloads += out["overloads"]
        if out["last_block"] is None:
            stopped = out.get("stopped") or "nothing read"
            break
        added = store_fn(out["actions"])
        rows += len(out["actions"])
        state[key] = out["last_block"]
        state[f"{key}_ts"] = out["last_ts"]
        state["head_seen"] = head
        save_fn(state)
        cursor = out["last_block"] + 1
        if added:
            print(f"[replica] blocks {out['last_block']}: {len(out['actions'])} row(s) "
                  f"{dict(added)}")
        if not out["complete"] and out.get("stopped") != "bound":
            stopped = out.get("stopped") or "incomplete"
            break
    return {"requests": requests_made, "overloads": overloads, "rows": rows,
            "complete": cursor > end, "stopped": stopped, "from": start, "to": state.get(key)}


def incremental(users: list[str], state: dict, *, max_requests: int, time_budget: float,
                head=None, stream=None, store=None, save=None, clock=time.time,
                backfill_ranges=None) -> dict:
    """The tip first when the history is more than an hour behind, then the
    backfill from `swept_to`, bounded; each cursor moves only past blocks read in
    full. Ranges the parallel backfill read next to the cursor are absorbed first.
    `head`/`stream`/`store`/`save` are injectable for tests."""
    head_fn, stream_fn = head or rc.head, stream or rc.stream
    store_fn, save_fn = store or store_rows, save or save_state
    if backfill_ranges and absorb_backfill(state, backfill_ranges):
        save_fn(state)
        print(f"[replica] absorbed the parallel backfill: history cursor at {state['swept_to']}")
    head = head_fn()
    swept = int(state.get("swept_to") or rc.START_BLOCK - 1)
    if swept >= head and state.get("tip_from") is None:
        return {"head": head, "requests": 0, "rows": 0, "complete": True, "from": swept + 1}
    t0 = clock()
    walk = {"head": head, "stream_fn": stream_fn, "store_fn": store_fn, "save_fn": save_fn,
            "clock": clock}
    totals = {"requests": 0, "overloads": 0, "rows": 0}
    tip = None
    if state.get("tip_from") is None and head - swept > TIP_START_BLOCKS:
        state["tip_from"] = head - TIP_START_BLOCKS + 1
    if state.get("tip_from") is not None:
        tip_start = int(state.get("tip_to") or int(state["tip_from"]) - 1) + 1
        tip = _walk(users, state, tip_start, head, "tip_to",
                    max_requests=max(1, int(max_requests * TIP_SHARE)),
                    deadline=t0 + time_budget * TIP_SHARE, **walk)
        if state.get("tip_to") is None:
            state.pop("tip_from", None)        # nothing read: the next run starts it afresh
        for k in totals:
            totals[k] += tip[k]
    end = int(state["tip_from"]) - 1 if state.get("tip_from") is not None else head
    back = None
    if swept + 1 <= end and totals["requests"] < max_requests:
        back = _walk(users, state, swept + 1, end, "swept_to",
                     max_requests=max_requests - totals["requests"], deadline=t0 + time_budget, **walk)
        for k in totals:
            totals[k] += back[k]
    if (state.get("tip_from") is not None
            and int(state.get("swept_to") or rc.START_BLOCK - 1) >= int(state["tip_from"]) - 1):
        state["swept_to"] = state.pop("tip_to")
        state["swept_to_ts"] = state.pop("tip_to_ts", state.get("swept_to_ts"))
        state.pop("tip_from")
        save_fn(state)
        print(f"[replica] the backfill reached the tip: one cursor at {state['swept_to']}")
    complete = state.get("tip_from") is None and int(state.get("swept_to") or 0) >= head
    return {"head": head, **totals, "complete": complete, "from": swept + 1,
            "to": state.get("swept_to"), "tip": tip, "backfill": back}


def merge_ranges(ranges: list) -> list[list]:
    """Union of [first, last, last_ts] block ranges; touching ranges join. The
    stamp is the one of the furthest end."""
    out: list[list] = []
    for a, b, ts in sorted((int(r[0]), int(r[1]), r[2] if len(r) > 2 else None) for r in ranges or []):
        if out and a <= out[-1][1] + 1:
            if b > out[-1][1]:
                out[-1][1], out[-1][2] = b, ts
        else:
            out.append([a, b, ts])
    return out


def _gap(state: dict, head: int) -> tuple[int, int]:
    lo = int(state.get("swept_to") or rc.START_BLOCK - 1) + 1
    hi = int(state["tip_from"]) - 1 if state.get("tip_from") is not None else int(head)
    return lo, hi


def plan_backfill(state: dict, ranges: list, head: int, *, segment: int, shards: int) -> list[list]:
    """The gap between the history cursor and the tip (the head when there is no
    tip), less the ranges a backfill already read, cut into segments and dealt
    round-robin, so every shard reads from the old end and a run cut short leaves
    a read prefix the trace's cursor can absorb."""
    lo, hi = _gap(state, head)
    todo, cursor = [], lo
    for a, b, _ts in merge_ranges(ranges):
        if b < cursor or a > hi:
            continue
        if a > cursor:
            todo.append((cursor, min(a - 1, hi)))
        cursor = max(cursor, b + 1)
    if cursor <= hi:
        todo.append((cursor, hi))
    segs = [list(seg) for a, b in todo for seg in rc.segments(a, b, segment)]
    return [p for p in (segs[i::max(1, shards)] for i in range(max(1, shards))) if p]


def read_shard(segments: list, users: list[str], *, out_path: Path, workers: int, deadline: float,
               stream=None, sleep=time.sleep, clock=time.time, on_write=None) -> dict:
    """Read a shard's segments, `workers` at a time, until done or `deadline`.

    Each segment is read in chunks of CHUNK_REQUESTS, oldest first; every chunk
    read is recorded as a range and the whole result is rewritten to `out_path`,
    so a step killed mid-segment keeps everything it read. A sustained overload
    pauses the segment and it goes on; a segment refused SHARD_FEED_RETRIES times
    in a row is left, with the part read kept, for the next run."""
    stream_fn = stream or rc.stream
    doc = {"ranges": [], "rows": [], "requests": 0, "overloads": 0, "errors": [],
           "segments": len(segments)}
    lock = threading.Lock()

    def write():
        atomic_write_json(out_path, doc)
        if on_write is not None:
            on_write(doc)

    def one(seg):
        cursor, end, refusals = int(seg[0]), int(seg[1]), 0
        while cursor <= end and clock() < deadline:
            try:
                res = stream_fn(cursor, end, users=users, action_types=rc.NON_TRADING_TYPES,
                                max_requests=CHUNK_REQUESTS)
            except rc.FeedError as exc:
                refusals += 1
                with lock:
                    doc["errors"].append(f"{cursor}-{end}: {exc}"[:200])
                if refusals >= SHARD_FEED_RETRIES:
                    return
                sleep(SHARD_OVERLOAD_PAUSE)
                continue
            last = res.get("last_block")
            with lock:
                doc["requests"] += int(res.get("requests") or 0)
                doc["overloads"] += int(res.get("overloads") or 0)
                if last is not None:
                    doc["rows"].extend(res.get("actions") or [])
                    doc["ranges"] = merge_ranges(doc["ranges"] + [[cursor, int(last), res.get("last_ts")]])
                    write()
            if last is not None:
                cursor, refusals = int(last) + 1, 0
            elif res.get("stopped") == "overloaded":
                sleep(SHARD_OVERLOAD_PAUSE)
            else:
                refusals += 1                       # nothing read and no reason given
                if refusals >= SHARD_FEED_RETRIES:
                    return

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        list(pool.map(one, segments))
    with lock:
        write()
    return doc


def merge_shards(paths: list[Path], doc: dict, *, run_id: str, now_iso: str, store=None) -> dict:
    """Store every shard's rows (in the backfill's own day file) and fold its
    ranges into `doc` (the contents of data/replica/backfill.json)."""
    store_fn = store or (lambda rows: store_rows(rows, stem=BACKFILL_STEM))
    rows, ranges = [], list(doc.get("ranges") or [])
    totals = {"shards": 0, "requests": 0, "overloads": 0, "errors": 0, "unreadable": 0}
    for path in paths:
        try:
            shard = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            totals["unreadable"] += 1
            continue
        totals["shards"] += 1
        rows.extend(shard.get("rows") or [])
        ranges.extend(shard.get("ranges") or [])
        totals["requests"] += int(shard.get("requests") or 0)
        totals["overloads"] += int(shard.get("overloads") or 0)
        totals["errors"] += len(shard.get("errors") or [])
    added = store_fn(rows)
    doc["ranges"] = merge_ranges(ranges)
    doc["runs"] = ([*(doc.get("runs") or []),
                    {"run": run_id, "at": now_iso, "rows": len(rows), **totals}])[-RUNS_KEPT:]
    doc["merged_at"] = now_iso
    return {"rows": len(rows), "added": added, "ranges": len(doc["ranges"]), **totals}


def unread_blocks(state: dict, ranges: list, head: int) -> int:
    """Blocks of the history gap no backfill has read."""
    return sum(b - a + 1 for shard in plan_backfill(state, ranges, head, segment=1 << 62, shards=1)
               for a, b in shard)


def absorb_backfill(state: dict, ranges: list) -> bool:
    """Move the history cursor across backfill ranges that start at or before it
    and reach past it; never across a hole. Returns whether it moved."""
    moved = False
    for a, b, ts in merge_ranges(ranges):
        swept = int(state.get("swept_to") or rc.START_BLOCK - 1)
        if a <= swept + 1 < b + 1:
            state["swept_to"] = b
            if ts is not None:
                state["swept_to_ts"] = ts
            moved = True
    return moved


def load_backfill() -> dict:
    return _json(BACKFILL_FILE)

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingest", type=str, default=None, help="JSON lines of replica rows")
    parser.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS)
    parser.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET)
    parser.add_argument("--no-agent-check", action="store_true")
    parser.add_argument("--plan-shards", type=int, default=None, metavar="K",
                        help="deal the history gap to K shards; writes --plan-out")
    parser.add_argument("--segment", type=int, default=BACKFILL_SEGMENT)
    parser.add_argument("--plan-out", type=str, default="replica_plan.json")
    parser.add_argument("--read-shard", type=str, default=None, metavar="PLAN",
                        help="read shard --shard of PLAN into --out")
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--out", type=str, default="shard.json")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--hours", type=float, default=SHARD_MAX_HOURS)
    parser.add_argument("--merge-shards", type=str, default=None, metavar="DIR",
                        help="store the rows and ranges of every DIR/shard-*.json")
    args = parser.parse_args()

    if args.read_shard:
        plan = json.loads(Path(args.read_shard).read_text(encoding="utf-8"))
        segs = (plan.get("shards") or [])[args.shard] if args.shard < len(plan.get("shards") or []) else []
        hours = min(float(args.hours), SHARD_MAX_HOURS)
        print(f"[replica] shard {args.shard}: {len(segs)} segment(s), {args.workers} worker(s), {hours} h")
        t0, shown = time.time(), [0.0]
        planned = sum(b - a + 1 for a, b in segs) or 1

        def progress(doc):
            if time.time() - shown[0] < 60:
                return
            shown[0] = time.time()
            done = sum(b - a + 1 for a, b, _ts in doc["ranges"])
            el = time.time() - t0
            print(f"[replica] shard {args.shard}: {done:,}/{planned:,} blocks ({done / planned:.0%}) "
                  f"in {el:.0f}s = {done / max(el, 1):,.0f} blocks/s; {len(doc['rows'])} row(s), "
                  f"{doc['requests']} requests, {doc['overloads']} overloads", flush=True)
        doc = read_shard(segs, plan.get("users") or [], out_path=Path(args.out), workers=args.workers,
                         deadline=t0 + hours * 3600, on_write=progress)
        blocks = sum(b - a + 1 for a, b, _ts in doc["ranges"])
        print(f"[replica] shard {args.shard}: {blocks:,} of {planned:,} blocks ({blocks / planned:.0%}) "
              f"in {time.time() - t0:.0f}s, {len(doc['rows'])} row(s), {doc['requests']} requests, "
              f"{doc['overloads']} overloads, {len(doc['errors'])} error(s)")
        return 0

    if args.merge_shards:
        paths = sorted(Path(args.merge_shards).glob("**/shard-*.json"))
        doc = load_backfill()
        out = merge_shards(paths, doc, run_id=os.environ.get("GITHUB_RUN_ID", "local"),
                           now_iso=datetime.now(UTC).isoformat())
        state = load_state()
        try:
            head = rc.head()
        except rc.FeedError:
            head = int(state.get("head_seen") or 0)
        lo, hi = _gap(state, head)
        doc["gap"], doc["unread_blocks"] = [lo, hi], unread_blocks(state, doc["ranges"], head)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_json(BACKFILL_FILE, doc)
        print(f"[replica] merged {len(paths)} shard file(s): {out}; gap {lo:,}-{hi:,}, "
              f"{doc['unread_blocks']:,} block(s) still unread")
        return 0

    config = load_config()
    perimeter = _json(DATA_DIR / "perimeter" / "latest.json")
    roster = _json(DATA_DIR / "roster" / "latest.json")
    users = rs.world_users(config, perimeter, roster)
    cluster = rs.cluster_of(config)
    members = {rs._low(m) for m in (perimeter.get("members") or {})}
    ignore = {rs._low(a) for a in config.get("excluded_addresses") or []}
    ignore |= {rs._low(a) for a in config.get("hl_shared_destinations") or []}
    state = load_state()
    if args.plan_shards:
        head = rc.head()
        shards = plan_backfill(state, load_backfill().get("ranges") or [], head,
                               segment=args.segment, shards=args.plan_shards)
        lo, hi = _gap(state, head)
        plan = {"planned_at": datetime.now(UTC).isoformat(), "head": head, "gap": [lo, hi],
                "segment": args.segment, "users": users, "shards": shards}
        Path(args.plan_out).write_text(json.dumps(plan), encoding="utf-8")
        blocks = sum(b - a + 1 for shard in shards for a, b in shard)
        print(f"[replica] plan: gap {lo:,}-{hi:,}, {blocks:,} block(s) unread in "
              f"{sum(len(x) for x in shards)} segment(s) over {len(shards)} shard(s), {len(users)} users")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
                fh.write(f"shards={json.dumps(list(range(len(shards))))}\n")
        return 0
    previous = previous_report()
    print(f"[replica] {len(users)} users in his world; history cursor {state.get('swept_to')}, "
          f"tip {state.get('tip_from')}-{state.get('tip_to')}")

    sweep: dict = {}
    try:
        if args.ingest:
            n, added = ingest_file(Path(args.ingest))
            sweep = {"ingested_rows": n, "added": added}
            print(f"[replica] ingested {n} row(s): {added}")
        else:
            sweep = incremental(users, state, max_requests=args.max_requests,
                                time_budget=args.time_budget,
                                backfill_ranges=load_backfill().get("ranges"))
            print(f"[replica] incremental: {sweep}")
    except rc.FeedError as exc:
        sweep = {"error": str(exc)}
        print(f"[replica] feed unavailable: {exc}")

    reports = {}
    for wallet in users:
        history = stored_history(wallet)
        if history:
            reports[wallet] = rs.wallet_report(wallet, history, members, cluster, ignore)

    now_ms = int(time.time() * 1000)
    readings = previous.get("agent_owner_readings") or {}
    findings = list(previous.get("agent_reused") or [])
    if not args.no_agent_check:
        from src.alerts import alert_explicit_link
        from src.utils import hl_read
        due = rs.agents_to_check({w: r for w, r in reports.items() if w in cluster}, readings, now_ms)
        readings, fresh = rs.check_agent_owners(due, cluster, hl_read, now_ms, readings, sleep=time.sleep)
        known = {(f["agent"], f["owner"]) for f in findings}
        for f in fresh:
            if (f["agent"], f["owner"]) not in known:
                findings.append({**f, "found_at": datetime.now(UTC).isoformat()})
            alert_explicit_link("agent_reused", f["owner"], f["approved_by"], f["why"])
            print(f"[replica] AGENT REUSED: {f['why']}")
        print(f"[replica] agent owners: {len(due)} read, {len(fresh)} reused")

    registered = []
    from src.candidate_registry import observe_candidate
    for dest, row in rs.outside_addresses(reports).items():
        if dest in users:
            continue
        observe_candidate(dest, {"source": "replica_actions", "positive": True,
                                 "event_id": f"replica:{row.get('from')}:{dest}",
                                 "detail": {k: row.get(k) for k in ("type", "chain", "amount",
                                                                    "token", "time", "from")}})
        registered.append(dest)

    report = rs.build_report(reports, state=state, head=sweep.get("head") or state.get("head_seen"),
                             users=users, agent_readings=readings, agent_findings=findings,
                             registered=registered, now_iso=datetime.now(UTC).isoformat(),
                             backfill=load_backfill())
    report["sweep"] = sweep
    save_latest(str(OUT_DIR), report)
    print(f"[replica] {len(reports)} wallet(s) with history, {report['agents_total']} agent(s), "
          f"{report['outside_total']} outside destination(s), {len(registered)} registered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
