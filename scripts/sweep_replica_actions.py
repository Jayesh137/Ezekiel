#!/usr/bin/env python3
"""Sweep his world's non-trading actions from SQD's replica-command feed.

Default: incremental. Reads from the stored cursor (`data/replica/state.json`,
`swept_to`) towards the dataset head, bounded by `--max-requests` and
`--time-budget`, and never past an unread range. `--backfill` sweeps the whole
dataset from 2026-01-21 in parallel segments, resumable; `--ingest FILE` folds
rows a local backfill driver wrote (JSON lines of `replica_cmds` rows).

One writer of `data/replica/`; appends to `data/actions/<wallet>/` through
`hl_actions.record` with keys `replica:<block>:<index>` (the explorer's rows keep
their hash keys; `replica_sweep.dedupe` folds the two views at read time).
"""

import argparse
import json
import sys
import time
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
DEFAULT_MAX_REQUESTS = 200
DEFAULT_TIME_BUDGET = 150
CHUNK_REQUESTS = 25
BACKFILL_SEGMENT = 2_000_000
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


def store_rows(rows: list[dict]) -> dict[str, int]:
    """Append replica rows to the actions store, per wallet. Returns added counts."""
    added = {}
    for wallet, acts in rs.by_wallet(rows).items():
        added[wallet] = record(wallet, acts)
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
                head=None, stream=None, store=None, save=None, clock=time.time) -> dict:
    """The tip first when the history is more than a day behind, then the backfill
    from `swept_to`, bounded; each cursor moves only past blocks read in full.
    `head`/`stream`/`store`/`save` are injectable for tests."""
    head_fn, stream_fn = head or rc.head, stream or rc.stream
    store_fn, save_fn = store or store_rows, save or save_state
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


def backfill(users: list[str], state: dict, *, workers: int, max_segments: int | None) -> dict:
    head = rc.head()
    done = {tuple(s) for s in state.get("segments_done") or []}
    counts = {"rows": 0, "requests": 0, "segments": 0}

    def on_segment(seg, res):
        rows = res.get("actions") or []
        if res.get("complete"):
            store_rows(rows)
            done.add(tuple(seg))
            state["segments_done"] = sorted(done)
            state["backfill_head"] = head
            save_state(state)
        counts["rows"] += len(rows)
        counts["requests"] += int(res.get("requests") or 0)
        counts["segments"] += 1
        print(f"[replica] segment {seg} complete={res.get('complete')} rows={len(rows)} "
              f"requests={res.get('requests')} overloads={res.get('overloads')} "
              f"error={res.get('error')}", flush=True)

    segs = [s for s in rc.segments(rc.START_BLOCK, head, BACKFILL_SEGMENT) if s not in done]
    if max_segments is not None:
        segs = segs[:max_segments]
    skip = {s for s in rc.segments(rc.START_BLOCK, head, BACKFILL_SEGMENT) if s not in segs}
    out = rc.sweep_parallel(rc.START_BLOCK, head, segment_blocks=BACKFILL_SEGMENT, workers=workers,
                            users=users, action_types=rc.NON_TRADING_TYPES, skip=skip,
                            on_segment=on_segment, max_overloads=20)
    all_segments = rc.segments(rc.START_BLOCK, head, BACKFILL_SEGMENT)
    if all(tuple(s) in done for s in all_segments):
        state["backfill_complete"] = True
        # The incremental cursor takes over from the backfill's head.
        if int(state.get("swept_to") or 0) < head:
            state["swept_to"] = head
        save_state(state)
    return {"head": head, **counts, "incomplete": out["incomplete"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-segments", type=int, default=None)
    parser.add_argument("--ingest", type=str, default=None, help="JSON lines of replica rows")
    parser.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS)
    parser.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET)
    parser.add_argument("--no-agent-check", action="store_true")
    args = parser.parse_args()

    config = load_config()
    perimeter = _json(DATA_DIR / "perimeter" / "latest.json")
    roster = _json(DATA_DIR / "roster" / "latest.json")
    users = rs.world_users(config, perimeter, roster)
    cluster = rs.cluster_of(config)
    members = {rs._low(m) for m in (perimeter.get("members") or {})}
    ignore = {rs._low(a) for a in config.get("excluded_addresses") or []}
    ignore |= {rs._low(a) for a in config.get("hl_shared_destinations") or []}
    state = load_state()
    previous = previous_report()
    print(f"[replica] {len(users)} users in his world; cursor {state.get('swept_to')} "
          f"backfill_complete={bool(state.get('backfill_complete'))}")

    sweep: dict = {}
    try:
        if args.ingest:
            n, added = ingest_file(Path(args.ingest))
            sweep = {"ingested_rows": n, "added": added}
            print(f"[replica] ingested {n} row(s): {added}")
        elif args.backfill:
            sweep = backfill(users, state, workers=args.workers, max_segments=args.max_segments)
            print(f"[replica] backfill: {sweep}")
        else:
            sweep = incremental(users, state, max_requests=args.max_requests,
                                time_budget=args.time_budget)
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
                             registered=registered, now_iso=datetime.now(UTC).isoformat())
    report["sweep"] = sweep
    save_latest(str(OUT_DIR), report)
    print(f"[replica] {len(reports)} wallet(s) with history, {report['agents_total']} agent(s), "
          f"{report['outside_total']} outside destination(s), {len(registered)} registered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
