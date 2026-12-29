"""Offline regressions for the market extension and review-only burst search."""

import json
import sys

import pytest

from scripts import collect_tape as ct
from scripts import replay_adaptive_tape as replay
from src import adaptive_tape as at
from src import fills_feed as ff
from src import fingerprint, tape

A, B = "0x" + "a" * 40, "0x" + "b" * 40
D = 86_400_000
ZERO = "0x" + "0" * 64


def test_archived_target_and_adjacent_venue_programs_are_assessed_separately():
    rows = replay.venue_control()
    assert [w["scope"] for w in rows] == ["all selected", "DOGE", "all selected"]
    assert [w["subject_matches"] for w in rows] == [0, 1, 0]
    assert [w["other_measured"] for w in rows] == [11, 0, 11]
    assert sum(w["other_matches"] for w in rows) == 0


def burst(w=A, start=D, coin="DOGE", size=700, n=60, gap=1700):
    return [
        dict(wallet=w, t=start+i*gap, coin=coin, base_size=size, first_px=1, side="A",
             taker=True, oid=start+i, hash=f"0x{start+i:064x}")
        for i in range(n)
    ]


def reference():
    return at.reference(burst(size=500) + burst(start=2*D), 3*D)


def test_reconstruct_by_order_not_batch_or_zero_hash_and_avoid_repeated_fills():
    raw = dict(user=A, coin="BTC", px=3, sz=10, time=1000, side="A", crossed=True)
    fills = [
        ff.normalise_fill({**raw, "hash": h, "oid": oid, "tid": tid})
        for h, oid, tid in [(ZERO, 1, 1), (ZERO, 1, 1), (ZERO, 1, 2), (ZERO, 2, 3),
                            ("0xabc", 3, 4), ("0xabc", 4, 5), (ZERO, None, 6)]
    ]
    assert [(o["oid"], o["base_size"]) for o in ff.taker_orders(fills)] == [
        (1, 20), (2, 10), (3, 10), (4, 10)]
    assert ff.FILL_FIELDS["oid"] and ff.FILL_FIELDS["twapId"]
    assert tape.taker_orders([{**raw, "users": [B, A], "hash": ZERO}]) == []


def test_recover_changed_size_without_future_trades_or_retired_markets():
    ref = reference()
    assert not ref["clips"] and ref["extra"] == ["DOGE"]
    assert at.reference(burst(start=3*D), 3*D)["markets"] == []
    assert at.reference(burst(size=500) + burst(start=2*D), 200*D)["extra"] == []
    orders = burst(B, 3*D, size=1000)
    assert not tape.program_clip_hits(orders, ref["clips"])
    review = at.review(orders, ref)
    assert review["measured"] == 1 and review["matches"] == 1
    row, = review["leads"]
    assert row["wallet"] == B and row["clip"] == 1000
    assert row["first"]["oid"] == orders[0]["oid"]
    assert row["last"]["hash"] == orders[-1]["hash"]
    assert row["last"]["time_ms"] == orders[-1]["t"]
    assert row["target_cadence"] == ref["cadence"]
    assert at.review(orders, ref, exclude={B})["matches"] == 0


def test_count_cap_and_rank_by_last_active_even_on_unsorted_input():
    orders = []
    for i in range(15):
        orders += burst(start=D+i*100_000, coin=str(i), n=15)
        orders += burst(start=2*D+i*100_000, coin=str(i), n=15, size=200)
    ref = at.reference(orders[::-1], 3*D)
    assert ref["extra"] == [str(i) for i in range(14, 6, -1)]
    assert ref["deferred"] == 7


def test_abstain_on_short_or_unobservable_runs_and_noise_controls():
    ref = reference()
    for orders in [
        burst(B, 3*D, n=50),
        burst(B, 3*D, gap=2100),
        burst(B, 3*D, coin="SOL"),
        burst(B, 2*D),
        [dict(o, hash=ZERO) for o in burst(B, 3*D)],
        [dict(o, twapId=23) for o in burst(B, 3*D)],
        [dict(o, oid=None) for o in burst(B, 3*D)],
        [dict(o, base_size=i+1) for i, o in enumerate(burst(B, 3*D))],
        [dict(o, side="A" if i % 2 else "B") for i, o in enumerate(burst(B, 3*D))],
    ]:
        assert not at.review(orders, ref)["leads"]
    assert not at.review(burst(B, 3*D), {**ref, "cadence": None})["leads"]
    assert not at.review(burst(B, 3*D), at.reference(burst(), 3*D))["leads"]


def test_interleaved_orders_kept_separate_replays_deduped_rulings_applied():
    ref = reference()
    orders = burst(B, 3*D) + burst(B, 3*D+300, coin="BTC")
    leads = at.review(sorted(orders, key=lambda o: o["t"]), ref)["leads"]
    assert len(leads) == 1
    assert at.retain(leads, leads) == leads
    assert at.retain(leads, [], exclude={B}) == []
    assert at.retain(leads, [dict(leads[0], wallet=A)], limit=1)[0]["wallet"] == A
    excluded = ct.review_exclusions({"target_wallet": A, "known_service_addresses": [B],
                                     "casebook_rulings": {"0xf": {"verdict": "not_him"}}})
    assert {A, B, "0xf"} <= excluded


def test_replay_holdout_recomputes_profile_without_testing_against_today():
    # Including today's executions in the ref would incorrectly recover SOL.
    history = burst(size=500) + burst(start=2*D)
    future = burst(B, 3*D, size=2000) + burst(B, 3*D+300_000, coin="SOL", size=800)
    result = replay.replay(history + future, 3*D, 4*D)
    assert result["orders"] == 120 and result["baseline_visible"] == 0
    assert result["adaptive_visible"] == 60
    assert result["window_offsets_minutes"][0] == {
        "exact_days": 0, "review_days": 1, "combined_days": 1, "accelerated_review_days": 0
    }


def test_live_selector_isolated_from_census_and_cursor_waits_for_review(tmp_path, monkeypatch):
    history = burst(size=500) + burst(start=2*D)
    extra = burst(B, 3*D, size=2000)
    selected, written = [], []
    monkeypatch.setattr(sys, "argv", ["collect_tape.py"])
    monkeypatch.setattr(ct, "target_signature", lambda: {"clip_table": {"BTC": {"size": 42}}})
    monkeypatch.setattr(ct, "load_config", lambda: {"target_wallet": A})
    monkeypatch.setattr(ct, "load_dormancy_state", lambda: None)
    monkeypatch.setattr(ct, "rejudge_grid_births", lambda *a, **kw: {
        "rejudged": [], "handoffs": [], "unread": [], "backlog": 0
    })
    monkeypatch.setattr(ct, "OUT_DIR", tmp_path)
    for name in ("REVIEW_FILE", "SKETCH_FILE", "CENSUS_FILE", "COFIRE_FILE"):
        monkeypatch.setattr(ct, name, tmp_path / (name + ".json"))
    monkeypatch.setattr(fingerprint, "load_fills", lambda: [])
    monkeypatch.setattr(ct.ep, "reconstruct_orders", lambda fills: history)
    monkeypatch.setattr(ct.time, "time", lambda: 3*D/1000 + 900)
    monkeypatch.setattr(ct, "write_cursor", lambda name, value: written.append(value))

    def fake_feed(markets, *, write):
        selected.extend(markets)
        write(101)
        return {
            "orders": extra, "seconds": 100, "last_ts": 3*D+120_000, "last_block": 100,
            "fills": 60, "from_block": 50, "requests": 1, "overloads": 0, "behind_blocks": 0,
            "to_block": 100, "head": 100, "bytes": 25_000, "complete": True,
        }

    monkeypatch.setattr(ct, "fetch_feed_window", fake_feed)
    ct.REVIEW_FILE.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        ct.main()
    assert not written
    ct.REVIEW_FILE.unlink()
    selected.clear()
    report = ct.main()
    assert selected == ["BTC", "DOGE"] and written == [101]
    assert report["adaptive_review"]["matches"] == 1
    assert json.loads(ct.REVIEW_FILE.read_text())["leads"][0]["wallet"] == B
    assert not json.loads(ct.SKETCH_FILE.read_text())["wallets"]
    assert report["hit_count"] == report["taker_orders"] == 0
    assert not report["newcomer_handoffs"] and not report["census_registered"]
