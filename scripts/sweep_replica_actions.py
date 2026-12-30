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

from src import replica_authority  # noqa: E402
from src import replica_cmds as rc  # noqa: E402
from src import replica_sweep as rs  # noqa: E402
from src.hl_actions import ACTIONS_DIR, own_actions, record  # noqa: E402
from src.utils import (  # noqa: E402
    DATA_DIR,
    atomic_write_json,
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
# Per-user coverage. The history cursor is one block number, but each block was
# read for the users his world held at the time, and that list grows: a wallet
# ruled his, a new perimeter member, a roster CONFIRMED. Without a record of who
# a range was read FOR, a wallet joining on 2026-12-12 had its January to
# December actions (agents ever approved, Circle recipients, transfers out)
# never read, while every cursor said complete. `history_users` holds the users
# whose history is read from the dataset's start to the cursor; anyone else in
# the world opens a CATCH-UP: [start, the furthest block read], for those users
# only, read by the trace with what its budget leaves and by the parallel
# backfill (`--plan-shards` plans it when the history gap is closed). A request
# is served by the blocks it scans, not the users it names, so catching up every
# user costs the same as catching up one: the first catch-up takes the whole
# world, because the early incremental sweep (Jan 21 to early Feb, read in
# Oct-Nov) named whoever the world held then, and nothing recorded who.
CATCHUP_KEYS = ("catchup_users", "catchup_end", "catchup_read", "catchup_read_ts",
                "catchup_opened_at")
# The trace dispatches the parallel backfill itself when more is unread than its
# own runs would read in about a day (~80 requests x 2,300 blocks a run), never
# into a running one and at most once in DISPATCH_SPACING_HOURS (a dispatch reads
# ~5.5 h; the next plans what it left).
DISPATCH_MIN_BLOCKS = 5_000_000
DISPATCH_SPACING_HOURS = 6
BACKFILL_WORKFLOW = "replica-backfill.yml"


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


def stored_history(wallet: str, *, authority_copies=None) -> list[dict]:
    """Stream daily files. Keep conflicting authority copies before daily-key dedupe."""
    seen, variants, parsed = set(), set(), []
    for path in sorted((ACTIONS_DIR / wallet).glob("*.json")):
        if path.name == "latest.json":
            continue
        rows = json.loads(path.read_text(encoding="utf-8"))
        for raw in rows if isinstance(rows, list) else []:
            if not isinstance(raw, dict) or not isinstance(raw.get("action"), dict):
                continue
            if "type" in raw:
                row = raw
            else:
                decoded = own_actions([raw], wallet)
                if not decoded:
                    continue
                row = decoded[0]
            if authority_copies is not None and row.get("type") in replica_authority.KINDS:
                # Earlier normalizers omitted nullable nonce and the derived
                # parties list. Neither difference creates a second witness.
                fields = ("hash", "block", "time", "user", "type", "action", "destination",
                          "nonce", "error", "replica_status", "vault_address", "vaultAddress")
                key = json.dumps(["error" in raw, *[row.get(k) for k in fields]], sort_keys=True)
                if key not in variants:
                    variants.add(key)
                    witness = dict(row)
                    if "error" not in raw:
                        witness.pop("error", None)
                    authority_copies.append(witness)
            key = raw.get("_key")
            if key and key in seen:
                continue
            seen.add(key)
            parsed.append(row)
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


def open_catchup(state: dict, users: list[str], now_iso: str) -> list[str]:
    """Open a catch-up for every world user whose history is not read, unless one
    is open (newcomers then wait for the next). Returns the open catch-up's users."""
    if not isinstance(state.get("history_users"), list):
        state["history_users"] = []
    covered = set(state["history_users"])
    if state.get("catchup_users") is None:
        new = sorted({u for u in users if u} - covered)
        if new:
            front = max(int(state.get("swept_to") or rc.START_BLOCK - 1),
                        int(state.get("tip_to") or rc.START_BLOCK - 1))
            state.update({"catchup_users": new, "catchup_end": front,
                          "catchup_read": rc.START_BLOCK - 1, "catchup_read_ts": None,
                          "catchup_opened_at": now_iso})
    return list(state.get("catchup_users") or [])


def close_catchup(state: dict) -> bool:
    """A catch-up read to its end makes its users covered."""
    if state.get("catchup_users") is None:
        return False
    if int(state.get("catchup_read") or rc.START_BLOCK - 1) < int(state.get("catchup_end") or 0):
        return False
    state["history_users"] = sorted(set(state.get("history_users") or [])
                                    | set(state["catchup_users"]))
    for key in CATCHUP_KEYS:
        state.pop(key, None)
    return True


def backfill_catchup_ranges(state: dict, backfill: dict | None) -> list:
    """The parallel backfill's catch-up ranges, when they were read for (at
    least) the users of the open catch-up; a round for other users counts for
    nothing here."""
    cu = (backfill or {}).get("catchup") or {}
    users = state.get("catchup_users")
    if not users or not set(users) <= set(cu.get("users") or []):
        return []
    return list(cu.get("ranges") or [])


def catch_up(state: dict, *, max_requests: int, deadline: float, head: int, stream=None,
             store=None, save=None, clock=time.time, backfill=None) -> dict | None:
    """Absorb what the parallel backfill read for the open catch-up, then read on
    from its cursor within the budget left; close it once read to its end."""
    if state.get("catchup_users") is None:
        return None
    save_fn = save or save_state
    if absorb_backfill(state, backfill_catchup_ranges(state, backfill), key="catchup_read"):
        save_fn(state)
    users = list(state["catchup_users"])
    out = {"users": len(users), "requests": 0, "overloads": 0, "rows": 0, "complete": False}
    start, end = int(state["catchup_read"]) + 1, int(state["catchup_end"])
    if start <= end and max_requests > 0 and clock() < deadline:
        out.update(_walk(users, state, start, end, "catchup_read", head=head,
                         max_requests=max_requests, deadline=deadline,
                         stream_fn=stream or rc.stream, store_fn=store or store_rows,
                         save_fn=save_fn, clock=clock))
    out["complete"] = close_catchup(state)
    if out["complete"]:
        save_fn(state)
        print(f"[replica] catch-up complete: {len(users)} user(s) now read from the dataset's start")
    return out


def _plan(lo: int, hi: int, ranges: list, *, segment: int, shards: int) -> list[list]:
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


def plan_catchup(state: dict, backfill: dict | None, *, segment: int, shards: int) -> list[list]:
    """The open catch-up's unread blocks, cut and dealt as the gap's are."""
    if state.get("catchup_users") is None:
        return []
    lo = int(state.get("catchup_read") or rc.START_BLOCK - 1) + 1
    return _plan(lo, int(state["catchup_end"]), backfill_catchup_ranges(state, backfill),
                 segment=segment, shards=shards)


def catchup_unread(state: dict, backfill: dict | None) -> int:
    return sum(b - a + 1 for shard in plan_catchup(state, backfill, segment=1 << 62, shards=1)
               for a, b in shard)


def dispatch_due(state: dict, backfill: dict | None, head: int, runs: list[dict],
                 now: datetime) -> tuple[bool, str]:
    """Whether the trace should dispatch the parallel backfill: more history
    unread (the gap or the catch-up) than its own runs read in a day, no backfill
    queued or running, none started in the last DISPATCH_SPACING_HOURS."""
    gap = unread_blocks(state, (backfill or {}).get("ranges") or [], head)
    catch = catchup_unread(state, backfill)
    if max(gap, catch) < DISPATCH_MIN_BLOCKS:
        return False, f"{gap:,} gap and {catch:,} catch-up block(s) unread: the trace reads them"
    for run in runs:
        if run.get("status") != "completed":
            return False, f"backfill run {run.get('id')} is {run.get('status')}"
    started = [datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
               for r in runs if r.get("created_at")]
    if started and (now - max(started)).total_seconds() < DISPATCH_SPACING_HOURS * 3600:
        return False, f"a backfill started at {max(started).isoformat()}, under {DISPATCH_SPACING_HOURS} h ago"
    what = "the history gap" if gap >= DISPATCH_MIN_BLOCKS else (
        f"{len(state.get('catchup_users') or [])} user(s)' catch-up")
    return True, f"{max(gap, catch):,} block(s) of {what} unread"


def coverage_summary(state: dict, backfill: dict | None) -> dict:
    return {"history_users": len(state.get("history_users") or []),
            "catchup_users": state.get("catchup_users"),
            "catchup_end": state.get("catchup_end"),
            "catchup_read": state.get("catchup_read"),
            "catchup_opened_at": state.get("catchup_opened_at"),
            "catchup_unread_blocks": catchup_unread(state, backfill)
            if state.get("catchup_users") is not None else 0}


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
    return _plan(lo, hi, ranges, segment=segment, shards=shards)


def read_shard(segments: list, users: list[str], *, out_path: Path, workers: int, deadline: float,
               stream=None, sleep=time.sleep, clock=time.time, on_write=None, meta=None) -> dict:
    """Read a shard's segments, `workers` at a time, until done or `deadline`.

    Each segment is read in chunks of CHUNK_REQUESTS, oldest first; every chunk
    read is recorded as a range and the whole result is rewritten to `out_path`,
    so a step killed mid-segment keeps everything it read. A sustained overload
    pauses the segment and it goes on; a segment refused SHARD_FEED_RETRIES times
    in a row is left, with the part read kept, for the next run."""
    stream_fn = stream or rc.stream
    doc = {"ranges": [], "rows": [], "requests": 0, "overloads": 0, "errors": [],
           "segments": len(segments), **(meta or {})}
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
    catch, catch_users = [], None
    totals = {"shards": 0, "requests": 0, "overloads": 0, "errors": 0, "unreadable": 0}
    for path in paths:
        try:
            shard = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            totals["unreadable"] += 1
            continue
        totals["shards"] += 1
        rows.extend(shard.get("rows") or [])
        if shard.get("mode") == "catchup":
            # Read for the catch-up's users only: it covers them, not the world.
            catch.extend(shard.get("ranges") or [])
            catch_users = sorted(set(catch_users or []) | set(shard.get("users") or []))
        else:
            ranges.extend(shard.get("ranges") or [])
        totals["requests"] += int(shard.get("requests") or 0)
        totals["overloads"] += int(shard.get("overloads") or 0)
        totals["errors"] += len(shard.get("errors") or [])
    added = store_fn(rows)
    doc["ranges"] = merge_ranges(ranges)
    if catch_users is not None:
        prior = doc.get("catchup") or {}
        kept = list(prior.get("ranges") or []) if prior.get("users") == catch_users else []
        doc["catchup"] = {"users": catch_users, "ranges": merge_ranges(kept + catch)}
    doc["runs"] = ([*(doc.get("runs") or []),
                    {"run": run_id, "at": now_iso, "rows": len(rows), **totals}])[-RUNS_KEPT:]
    doc["merged_at"] = now_iso
    return {"rows": len(rows), "added": added, "ranges": len(doc["ranges"]), **totals}


def unread_blocks(state: dict, ranges: list, head: int) -> int:
    """Blocks of the history gap no backfill has read."""
    return sum(b - a + 1 for shard in plan_backfill(state, ranges, head, segment=1 << 62, shards=1)
               for a, b in shard)


def absorb_backfill(state: dict, ranges: list, key: str = "swept_to") -> bool:
    """Move a cursor (the history's, or the catch-up's) across backfill ranges
    that start at or before it and reach past it; never across a hole. Returns
    whether it moved."""
    moved = False
    for a, b, ts in merge_ranges(ranges):
        swept = int(state.get(key) or rc.START_BLOCK - 1)
        if a <= swept + 1 < b + 1:
            state[key] = b
            if ts is not None:
                state[f"{key}_ts"] = ts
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
    parser.add_argument("--dispatch", action="store_true",
                        help="dispatch the parallel backfill when enough history is unread")
    args = parser.parse_args()

    if args.dispatch:
        return dispatch_main()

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
                         deadline=t0 + hours * 3600, on_write=progress,
                         meta={"mode": plan.get("mode") or "gap", "users": plan.get("users") or []})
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
        doc["catchup_unread_blocks"] = catchup_unread(state, doc)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_json(BACKFILL_FILE, doc)
        print(f"[replica] merged {len(paths)} shard file(s): {out}; gap {lo:,}-{hi:,}, "
              f"{doc['unread_blocks']:,} block(s) still unread; catch-up "
              f"{doc['catchup_unread_blocks']:,} block(s) unread")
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
        backfill = load_backfill()
        shards = plan_backfill(state, backfill.get("ranges") or [], head,
                               segment=args.segment, shards=args.plan_shards)
        lo, hi = _gap(state, head)
        mode, plan_users = "gap", users
        if not shards:
            # The history gap is closed: read the open catch-up, for its users only.
            shards = plan_catchup(state, backfill, segment=args.segment, shards=args.plan_shards)
            if shards:
                mode, plan_users = "catchup", list(state["catchup_users"])
                lo, hi = int(state["catchup_read"]) + 1, int(state["catchup_end"])
        plan = {"planned_at": datetime.now(UTC).isoformat(), "head": head, "gap": [lo, hi],
                "mode": mode, "segment": args.segment, "users": plan_users, "shards": shards}
        Path(args.plan_out).write_text(json.dumps(plan), encoding="utf-8")
        blocks = sum(b - a + 1 for shard in shards for a, b in shard)
        print(f"[replica] plan ({mode}): {lo:,}-{hi:,}, {blocks:,} block(s) unread in "
              f"{sum(len(x) for x in shards)} segment(s) over {len(shards)} shard(s), "
              f"{len(plan_users)} users")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
                fh.write(f"shards={json.dumps(list(range(len(shards))))}\n")
        return 0
    previous = previous_report()
    print(f"[replica] {len(users)} users in his world; history cursor {state.get('swept_to')}, "
          f"tip {state.get('tip_from')}-{state.get('tip_to')}")

    catchup_users = open_catchup(state, users, datetime.now(UTC).isoformat())
    if catchup_users:
        save_state(state)
        print(f"[replica] catch-up open for {len(catchup_users)} user(s): blocks "
              f"{int(state['catchup_read']) + 1:,}-{int(state['catchup_end']):,}")
    sweep: dict = {}
    t_start = time.time()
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
            left = args.max_requests - int(sweep.get("requests") or 0)
            catch = catch_up(state, max_requests=left, deadline=t_start + args.time_budget,
                             head=int(sweep.get("head") or state.get("head_seen") or 0),
                             backfill=load_backfill())
            if catch is not None:
                sweep["catchup"] = catch
                print(f"[replica] catch-up: {catch}")
    except rc.FeedError as exc:
        sweep = {"error": str(exc)}
        print(f"[replica] feed unavailable: {exc}")

    reports, authority_histories = {}, {}
    for wallet in users:
        authority_histories[wallet] = []
        history = stored_history(wallet, authority_copies=authority_histories[wallet])
        if history:
            reports[wallet] = rs.wallet_report(wallet, history, members, cluster, ignore)

    now_ms = int(time.time() * 1000)
    readings = previous.get("agent_owner_readings") or {}
    findings = list(previous.get("agent_reused") or [])
    if not args.no_agent_check:
        from src.alerts import alert_explicit_link
        from src.utils import hl_read
        witnesses = replica_authority.agent_witnesses(authority_histories, cluster, now_ms)
        eligible = {w: {"agents": []} for w in cluster}
        for agent, witness in witnesses.items():
            eligible[witness["account"]]["agents"].append({"address": agent})
        due = rs.agents_to_check(eligible, readings, now_ms)
        readings, fresh = rs.check_agent_owners(due, cluster, hl_read, now_ms, readings, sleep=time.sleep)
        known = {(f["agent"], f["owner"]) for f in findings}
        for f in fresh:
            grant = witnesses[f["agent"]]
            f.update(approval_ref=grant["start_ref"], approval_ms=grant["start_ms"],
                     checked_ms=now_ms, confirms_owner=False)
            f["why"] += f". Approval record {grant['start_ref']} ({grant['source']})."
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
    report["coverage"] = coverage_summary(state, load_backfill())
    report["authority_review"] = replica_authority.review(
        authority_histories, anchors=cluster, as_of_ms=now_ms, owner_readings=readings,
        identities=_json(DATA_DIR / "identity" / "latest.json").get("identities"))
    save_latest(str(OUT_DIR), report)
    print(f"[replica] {len(reports)} wallet(s) with history, {report['agents_total']} agent(s), "
          f"{report['outside_total']} outside destination(s), {len(registered)} registered")
    return 0


def dispatch_main() -> int:
    """Dispatch the parallel backfill when `dispatch_due` says so (trace.yml,
    after the sweep). Needs GITHUB_TOKEN with actions: write."""
    import requests
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("[replica] dispatch: no GITHUB_TOKEN/GITHUB_REPOSITORY; nothing dispatched")
        return 0
    state, backfill = load_state(), load_backfill()
    head = int(state.get("head_seen") or 0)
    api = f"https://api.github.com/repos/{repo}/actions/workflows/{BACKFILL_WORKFLOW}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    r = requests.get(f"{api}/runs", params={"per_page": 5}, headers=headers, timeout=(10, 30))
    if r.status_code >= 400:
        print(f"[replica] dispatch: listing runs answered {r.status_code}: {r.text[:200]}")
        return 1
    due, why = dispatch_due(state, backfill, head, r.json().get("workflow_runs") or [],
                            datetime.now(UTC))
    if not due:
        print(f"[replica] dispatch: not due ({why})")
        return 0
    r = requests.post(f"{api}/dispatches", json={"ref": "main"}, headers=headers, timeout=(10, 30))
    if r.status_code >= 400:
        print(f"[replica] dispatch: refused {r.status_code}: {r.text[:200]}")
        return 1
    print(f"[replica] dispatched the parallel backfill: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
