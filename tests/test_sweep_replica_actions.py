"""The sweep script's shell: cursor semantics, the store, and the ingest path."""

import json

from scripts import sweep_replica_actions as sw
from src import hl_actions
from src import replica_cmds as rc

T = "0x" + "1" * 40
AG = "0x" + "a" * 40


def _row(block, index=0, kind="approveAgent", **payload):
    action = {"type": kind, "agentAddress": AG, "agentName": "bot", **payload}
    return {"user": T, "type": kind, "action": action, "nonce": block, "vault_address": None,
            "status": "ok", "block": block, "index": index, "time": block * 1000}


def test_incremental_moves_the_cursor_only_past_blocks_read_in_full():
    state = {"swept_to": 999}
    saved, stored, calls = [], [], []

    def stream(a, b, **kw):
        calls.append((a, b))
        assert kw["users"] == [T] and kw["action_types"] == rc.NON_TRADING_TYPES
        if a == 1000:
            return {"actions": [_row(1200)], "last_block": 1500, "last_ts": 1, "requests": 2,
                    "overloads": 1, "complete": False}          # read short: a bound stopped it
        return {"actions": [], "last_block": b, "last_ts": 2, "requests": 1, "overloads": 0,
                "complete": True}
    out = sw.incremental([T], state, max_requests=10, time_budget=60, head=lambda: 5000, stream=stream,
                         store=lambda rows: stored.extend(rows) or {}, save=lambda st: saved.append(dict(st)))
    assert calls == [(1000, min(5000, 1000 + rc.BLOCKS_PER_REQUEST * 20))]
    assert state["swept_to"] == 1500 and out["complete"] is False and out["rows"] == 1
    assert saved[-1]["swept_to"] == 1500 and len(stored) == 1
    out = sw.incremental([T], state, max_requests=10, time_budget=60, head=lambda: 5000, stream=stream,
                         store=lambda rows: {}, save=lambda st: None)
    assert state["swept_to"] == 5000 and out["complete"] is True
    assert sw.incremental([T], state, max_requests=10, time_budget=60, head=lambda: 5000,
                          stream=stream, store=lambda r: {}, save=lambda s: None)["requests"] == 0


def test_incremental_stops_at_its_budget_and_keeps_what_was_read():
    state = {}
    ticks = iter([0, 0, 1000, 1000, 1000])

    def stream(a, b, **kw):
        return {"actions": [_row(a + 1)], "last_block": b, "last_ts": 1, "requests": 1, "overloads": 0,
                "complete": True}
    out = sw.incremental([T], state, max_requests=10, time_budget=5,
                         head=lambda: rc.START_BLOCK + sw.TIP_START_BLOCKS - 1, stream=stream,
                         store=lambda r: {T: len(r)}, save=lambda s: None, clock=lambda: next(ticks))
    assert out["complete"] is False and out["rows"] == 1 and state["swept_to"] > rc.START_BLOCK


def _paged(calls, per_call=999):
    def stream(a, b, **kw):
        calls.append((a, b))
        last = min(b, a + per_call)
        return {"actions": [], "last_block": last, "last_ts": last, "requests": 1,
                "overloads": 0, "complete": last >= b, "stopped": None if last >= b else "bound"}
    return stream


def _quiet(**kw):
    return {"store": lambda rows: {}, "save": lambda st: None, **kw}


def test_a_chunk_stopped_by_its_request_bound_is_followed_by_the_next_while_budget_lasts():
    """2026-12-12: the loop broke after the first chunk whenever one read short,
    so a run made at most CHUNK_REQUESTS (25) of its 200 requests and the cursor
    moved ~20,000 blocks a run, ten months behind the dataset's head."""
    state, calls = {"swept_to": 999}, []
    out = sw.incremental([T], state, max_requests=100, time_budget=60, head=lambda: 4999,
                         stream=_paged(calls), **_quiet())
    assert len(calls) == 4 and state["swept_to"] == 4999 and out["complete"] is True


def test_a_sustained_overload_ends_the_run_and_keeps_what_was_read():
    state, calls = {"swept_to": 999}, []

    def stream(a, b, **kw):
        calls.append(a)
        return {"actions": [], "last_block": 1500, "last_ts": 1, "requests": 9, "overloads": 8,
                "complete": False, "stopped": "overloaded"}
    out = sw.incremental([T], state, max_requests=100, time_budget=60, head=lambda: 4999,
                         stream=stream, **_quiet())
    assert calls == [1000] and state["swept_to"] == 1500 and out["complete"] is False


def test_far_behind_the_recent_past_is_read_first_and_the_backfill_gets_the_rest():
    """Oldest first, the sweep could never reach the present (~159,000 requests
    of backlog at about one served a second), so the recent actions - the ones
    a migration would show - were the last it would ever read. The tip follows
    the head on its own cursor; the backfill never crosses into it."""
    head = rc.START_BLOCK + 1_000 * sw.TIP_START_BLOCKS
    state, calls = {"swept_to": rc.START_BLOCK + 5_000}, []
    chunk = rc.BLOCKS_PER_REQUEST * 20
    out = sw.incremental([T], state, max_requests=100, time_budget=60, head=lambda: head,
                         stream=_paged(calls, per_call=chunk), **_quiet())
    tip_from = head - sw.TIP_START_BLOCKS + 1
    assert calls[0][0] == tip_from
    assert state["tip_from"] == tip_from and state["tip_to"] == head and out["tip"]["complete"]
    backfill = [(a, b) for a, b in calls if a < tip_from]
    assert backfill and backfill[0][0] == rc.START_BLOCK + 5_001
    assert all(b < tip_from for _a, b in backfill)
    assert state["swept_to"] > rc.START_BLOCK + 5_000 and out["complete"] is False


def test_the_tip_leaves_the_backfill_a_share_of_the_budget():
    head = rc.START_BLOCK + 10 * sw.TIP_START_BLOCKS
    state, calls = {"swept_to": rc.START_BLOCK}, []

    def stream(a, b, **kw):
        calls.append((a, b))
        last = min(b, a + 10)
        return {"actions": [], "last_block": last, "last_ts": last, "requests": 1, "overloads": 0,
                "complete": last >= b, "stopped": None if last >= b else "bound"}
    sw.incremental([T], state, max_requests=10, time_budget=60, head=lambda: head,
                   stream=stream, **_quiet())
    tip_from = head - sw.TIP_START_BLOCKS + 1
    assert sum(a >= tip_from for a, _b in calls) <= int(10 * sw.TIP_SHARE)
    assert any(a < tip_from for a, _b in calls)


def test_when_the_backfill_reaches_the_tip_the_two_cursors_become_one():
    state, calls = {"swept_to": 1_000, "tip_from": 2_001, "tip_to": 3_000, "tip_to_ts": 7}, []
    out = sw.incremental([T], state, max_requests=100, time_budget=60, head=lambda: 3_500,
                         stream=_paged(calls), **_quiet())
    assert state["swept_to"] == 3_500 and "tip_from" not in state and "tip_to" not in state
    assert out["complete"] is True


def test_store_rows_and_stored_history_round_trip_through_the_actions_store(tmp_path, monkeypatch):
    monkeypatch.setattr(hl_actions, "ACTIONS_DIR", tmp_path / "actions")
    monkeypatch.setattr(sw, "ACTIONS_DIR", tmp_path / "actions")
    added = sw.store_rows([_row(100), _row(100, index=1, kind="usdSend", destination=AG, amount="5")])
    assert added == {T: 2}
    assert sw.store_rows([_row(100)]) == {T: 0}            # same key, same day: not stored twice
    history = sw.stored_history(T)
    assert sorted(a["type"] for a in history) == ["approveAgent", "usdSend"]
    assert history[0]["hash"].startswith("replica:100:") and history[0]["nonce"] == 100


def test_ingest_file_reads_json_lines_and_skips_junk(tmp_path, monkeypatch):
    monkeypatch.setattr(hl_actions, "ACTIONS_DIR", tmp_path / "actions")
    path = tmp_path / "rows.jsonl"
    path.write_text(json.dumps(_row(7)) + "\n\n" + json.dumps({"nope": 1}) + "\n", encoding="utf-8")
    n, added = sw.ingest_file(path)
    assert n == 1 and added == {T: 1}


# ---- the parallel backfill: plan, shards, merge, absorb ------------------------------------------

def test_merged_ranges_union_what_touches_or_overlaps_and_keep_the_furthest_end_stamp():
    ranges = [[10, 20, 2], [21, 30, 3], [25, 28, 1], [40, 50, 5], [1, 4, None]]
    assert sw.merge_ranges(ranges) == [[1, 4, None], [10, 30, 3], [40, 50, 5]]
    assert sw.merge_ranges([]) == []


def test_the_plan_covers_the_gap_between_history_and_tip_minus_what_is_already_read():
    state = {"swept_to": 99, "tip_from": 1_001, "tip_to": 2_000}
    plan = sw.plan_backfill(state, [[300, 399, 7]], head=5_000, segment=100, shards=2)
    segs = sorted(s for shard in plan for s in shard)
    assert segs == [[100, 199], [200, 299], [400, 499], [500, 599], [600, 699], [700, 799],
                    [800, 899], [900, 999], [1_000, 1_000]]
    # Round-robin: every shard starts at the old end, so a run cut short leaves a
    # read prefix the trace's cursor can absorb, not scattered islands.
    assert plan[0][0] == [100, 199] and plan[1][0] == [200, 299]


def test_with_no_tip_the_plan_runs_to_the_head_and_an_empty_gap_plans_nothing():
    assert sorted(s for p in sw.plan_backfill({"swept_to": 99}, [], head=250, segment=100, shards=4)
                  for s in p) == [[100, 199], [200, 250]]
    assert sw.plan_backfill({"swept_to": 99, "tip_from": 100}, [], head=900, segment=100, shards=3) == []


def _chunked(per_chunk, rows_at=(), fail=None):
    calls = []

    def stream(a, b, **kw):
        calls.append((a, b))
        assert kw["action_types"] == rc.NON_TRADING_TYPES
        if fail is not None and fail(a):
            raise rc.FeedError("answered 500")
        last = min(b, a + per_chunk - 1)
        return {"actions": [_row(x) for x in rows_at if a <= x <= last], "last_block": last,
                "last_ts": last * 10, "requests": 1, "overloads": 0, "complete": last >= b,
                "stopped": None if last >= b else "bound"}
    return stream, calls


def test_a_shard_reads_its_segments_and_writes_what_it_read_after_every_chunk(tmp_path):
    out = tmp_path / "shard-0.json"
    stream, calls = _chunked(50, rows_at=(120, 260))
    writes = []
    doc = sw.read_shard([[100, 199], [200, 299]], [T], out_path=out, workers=2, deadline=1e18,
                        stream=stream, sleep=lambda s: None,
                        on_write=lambda d: writes.append(len(d["ranges"])))
    assert doc["ranges"] == [[100, 299, 2_990]] and len(doc["rows"]) == 2
    assert json.loads(out.read_text(encoding="utf-8"))["ranges"] == [[100, 299, 2_990]]
    assert len(calls) == 4 and len(writes) == 5    # one write per chunk read, and the last


def test_a_shard_stopped_by_its_deadline_keeps_the_part_of_a_segment_it_read(tmp_path):
    now = [0]
    inner, _calls = _chunked(50)

    def stream(a, b, **kw):
        now[0] = 10                                  # the first chunk ends past the deadline
        return inner(a, b, **kw)
    doc = sw.read_shard([[100, 299]], [T], out_path=tmp_path / "s.json", workers=1, deadline=5,
                        stream=stream, sleep=lambda s: None, clock=lambda: now[0])
    assert doc["ranges"] == [[100, 149, 1_490]]


def test_a_shard_waits_out_an_overload_and_carries_on_until_its_deadline(tmp_path):
    answers = iter([{"actions": [], "last_block": None, "last_ts": None, "requests": 12,
                     "overloads": 12, "complete": False, "stopped": "overloaded"}])
    slept = []

    def stream(a, b, **kw):
        try:
            return next(answers)
        except StopIteration:
            return {"actions": [], "last_block": b, "last_ts": 1, "requests": 1, "overloads": 0,
                    "complete": True, "stopped": None}
    doc = sw.read_shard([[100, 199]], [T], out_path=tmp_path / "s.json", workers=1, deadline=1e18,
                        stream=stream, sleep=slept.append)
    assert doc["ranges"] == [[100, 199, 1]] and slept and doc["overloads"] == 12


def test_a_segment_the_feed_keeps_refusing_is_given_up_with_what_was_read_kept(tmp_path):
    stream, calls = _chunked(50, fail=lambda a: a >= 150)
    doc = sw.read_shard([[100, 199]], [T], out_path=tmp_path / "s.json", workers=1, deadline=1e18,
                        stream=stream, sleep=lambda s: None)
    assert doc["ranges"] == [[100, 149, 1_490]]
    assert doc["errors"] and "500" in doc["errors"][0]
    assert len(calls) == 1 + sw.SHARD_FEED_RETRIES


def test_merging_shards_stores_rows_apart_from_the_trace_and_unions_the_ranges(tmp_path, monkeypatch):
    monkeypatch.setattr(hl_actions, "ACTIONS_DIR", tmp_path / "actions")
    monkeypatch.setattr(sw, "ACTIONS_DIR", tmp_path / "actions")
    a, b = tmp_path / "shard-0.json", tmp_path / "shard-1.json"
    a.write_text(json.dumps({"ranges": [[100, 199, 1]], "rows": [_row(150)], "requests": 3,
                             "overloads": 1, "errors": []}), encoding="utf-8")
    b.write_text(json.dumps({"ranges": [[200, 299, 2]], "rows": [_row(250)], "requests": 2,
                             "overloads": 0, "errors": ["x"]}), encoding="utf-8")
    doc = {"ranges": [[300, 399, 3]]}
    out = sw.merge_shards([a, b], doc, run_id="77", now_iso="2026-12-12T10:00:00Z")
    assert doc["ranges"] == [[100, 399, 3]] and out["rows"] == 2 and out["added"] == {T: 2}
    assert doc["runs"][-1]["run"] == "77" and doc["runs"][-1]["errors"] == 1
    # Rows land in a file only the backfill writes, so a trace run committing the
    # same day's file can never take them away in a rebase.
    files = sorted(p.name for p in (tmp_path / "actions" / T).iterdir())
    assert files and all(f.endswith(f"{sw.BACKFILL_STEM}.json") for f in files)
    assert sorted(x["nonce"] for x in sw.stored_history(T)) == [150, 250]


def test_the_trace_cursor_absorbs_backfill_ranges_it_touches_and_never_jumps_a_hole():
    state = {"swept_to": 99, "swept_to_ts": 1}
    assert sw.absorb_backfill(state, [[100, 199, 5], [150, 250, 6], [300, 400, 9]]) is True
    assert state == {"swept_to": 250, "swept_to_ts": 6}         # 251-299 unread: stop there
    assert sw.absorb_backfill(state, [[10, 50, 1]]) is False and state["swept_to"] == 250


def test_when_the_backfill_closes_the_gap_the_trace_has_one_cursor_again():
    state, calls = {"swept_to": 999, "tip_from": 5_001, "tip_to": 9_000, "tip_to_ts": 90}, []
    out = sw.incremental([T], state, max_requests=100, time_budget=60, head=lambda: 9_500,
                         stream=_paged(calls), backfill_ranges=[[1_000, 5_000, 50]], **_quiet())
    assert "tip_from" not in state and state["swept_to"] == 9_500 and out["complete"] is True
    assert all(a > 5_000 for a, _b in calls)                     # nothing re-read below the tip


# Per-user coverage: a wallet joining his world after the history was read
# opens a catch-up over the whole dataset for the users nobody read it for.

U = "0x" + "2" * 40
S = rc.START_BLOCK


def test_a_state_without_coverage_catches_up_every_user_from_the_dataset_start():
    state = {"swept_to": S + 5_000}
    assert sw.open_catchup(state, [T, U], "2026-12-13T00:00:00Z") == [T, U]
    assert state["catchup_end"] == S + 5_000 and state["catchup_read"] == S - 1
    assert state["history_users"] == []


def test_a_newcomer_waits_for_the_open_catch_up_then_opens_its_own():
    state = {"swept_to": S + 5_000, "history_users": [T]}
    assert sw.open_catchup(state, [T, U], "t") == [U]
    V = "0x" + "3" * 40
    assert sw.open_catchup(state, [T, U, V], "t") == [U], "one catch-up at a time"
    state["catchup_read"] = state["catchup_end"]
    assert sw.close_catchup(state) is True
    assert state["history_users"] == [T, U] and "catchup_users" not in state
    state["swept_to"] = S + 9_000
    assert sw.open_catchup(state, [T, U, V], "t") == [V] and state["catchup_end"] == S + 9_000


def test_the_catch_up_ends_at_the_furthest_block_read_tip_included():
    state = {"swept_to": S + 100, "tip_from": S + 5_000, "tip_to": S + 7_000, "history_users": [T]}
    sw.open_catchup(state, [T, U], "t")
    assert state["catchup_end"] == S + 7_000


def test_a_covered_world_opens_nothing():
    state = {"swept_to": S + 100, "history_users": [T, U]}
    assert sw.open_catchup(state, [T, U], "t") == [] and "catchup_users" not in state


def test_the_trace_reads_the_catch_up_for_its_users_only_and_closes_it():
    state = {"swept_to": S + 3_000, "history_users": [T]}
    sw.open_catchup(state, [T, U], "t")
    seen = []

    def stream(a, b, **kw):
        seen.append(kw["users"])
        return {"actions": [], "last_block": b, "last_ts": b, "requests": 1, "overloads": 0,
                "complete": True}
    out = sw.catch_up(state, max_requests=50, deadline=1e18, head=S + 9_000, stream=stream,
                      store=lambda r: {}, save=lambda s: None)
    assert out["complete"] is True and seen and all(u == [U] for u in seen)
    assert state["history_users"] == [T, U] and "catchup_read" not in state


def test_the_catch_up_absorbs_backfill_ranges_read_for_its_users_and_no_others():
    state = {"swept_to": S + 3_000, "history_users": [T]}
    sw.open_catchup(state, [T, U], "t")
    other = {"catchup": {"users": [T], "ranges": [[S, S + 3_000, 7]]}}
    out = sw.catch_up(state, max_requests=0, deadline=1e18, head=S + 9_000, backfill=other,
                      save=lambda s: None)
    assert out["complete"] is False and state["catchup_read"] == S - 1, "read for another round"
    mine = {"catchup": {"users": [T, U], "ranges": [[S, S + 3_000, 7]]}}
    out = sw.catch_up(state, max_requests=0, deadline=1e18, head=S + 9_000, backfill=mine,
                      save=lambda s: None)
    assert out["complete"] is True and state["history_users"] == [T, U]


def test_the_backfill_plans_the_catch_up_once_the_gap_is_closed():
    state = {"swept_to": S + 3_000, "history_users": [], "catchup_users": [U],
             "catchup_end": S + 2_999, "catchup_read": S - 1}
    backfill = {"catchup": {"users": [U], "ranges": [[S, S + 999, 1]]}}
    assert sw.plan_backfill(state, [], S + 3_000, segment=1_000, shards=2) == []
    shards = sw.plan_catchup(state, backfill, segment=1_000, shards=2)
    assert shards == [[[S + 1_000, S + 1_999]], [[S + 2_000, S + 2_999]]]
    assert sw.catchup_unread(state, backfill) == 2_000


def test_merging_keeps_catch_up_ranges_apart_from_the_history_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(hl_actions, "ACTIONS_DIR", tmp_path / "actions")
    monkeypatch.setattr(sw, "ACTIONS_DIR", tmp_path / "actions")
    a = tmp_path / "shard-0.json"
    a.write_text(json.dumps({"mode": "catchup", "users": [U], "ranges": [[S, S + 99, 1]],
                             "rows": [], "requests": 1, "overloads": 0, "errors": []}),
                 encoding="utf-8")
    doc = {"ranges": [[S + 500, S + 600, 2]], "catchup": {"users": [T], "ranges": [[S, S + 50, 0]]}}
    sw.merge_shards([a], doc, run_id="1", now_iso="t")
    assert doc["ranges"] == [[S + 500, S + 600, 2]], "a catch-up range covers its users, not the world"
    assert doc["catchup"] == {"users": [U], "ranges": [[S, S + 99, 1]]}, "another round starts afresh"
    a.write_text(json.dumps({"mode": "catchup", "users": [U], "ranges": [[S + 100, S + 199, 3]],
                             "rows": [], "requests": 1, "overloads": 0, "errors": []}),
                 encoding="utf-8")
    sw.merge_shards([a], doc, run_id="2", now_iso="t")
    assert doc["catchup"]["ranges"] == [[S, S + 199, 3]]


def test_a_shard_carries_its_plan_mode_and_users(tmp_path):
    stream, _calls = _chunked(50)
    doc = sw.read_shard([[100, 149]], [U], out_path=tmp_path / "s.json", workers=1, deadline=1e18,
                        stream=stream, sleep=lambda s: None, meta={"mode": "catchup", "users": [U]})
    saved = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert doc["mode"] == saved["mode"] == "catchup" and saved["users"] == [U]


def test_the_trace_dispatches_the_backfill_only_when_much_is_unread_and_none_runs():
    from datetime import UTC, datetime
    now = datetime(2026, 12, 13, 12, tzinfo=UTC)
    big = sw.DISPATCH_MIN_BLOCKS + 10
    state = {"swept_to": S + big, "history_users": [], "catchup_users": [U],
             "catchup_end": S + big, "catchup_read": S - 1}
    due, why = sw.dispatch_due(state, {}, S + big, [], now)
    assert due and "catch-up" in why
    running = [{"id": 1, "status": "in_progress", "created_at": "2026-12-13T01:00:00Z"}]
    assert sw.dispatch_due(state, {}, S + big, running, now)[0] is False
    recent = [{"id": 1, "status": "completed", "created_at": "2026-12-13T09:00:00Z"}]
    assert sw.dispatch_due(state, {}, S + big, recent, now)[0] is False
    old = [{"id": 1, "status": "completed", "created_at": "2026-12-13T01:00:00Z"}]
    assert sw.dispatch_due(state, {}, S + big, old, now)[0] is True
    small = {**state, "catchup_end": S + 1_000}
    assert sw.dispatch_due(small, {}, S + big, [], now)[0] is False
    read = {"catchup": {"users": [U], "ranges": [[S, S + big, 1]]}}
    assert sw.dispatch_due(state, read, S + big, [], now)[0] is False, "read but not yet absorbed"
