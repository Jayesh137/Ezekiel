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
