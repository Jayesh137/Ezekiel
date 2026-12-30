"""Bounded order backfills keep live coverage and reviews separate."""
import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from scripts import check_rotations, check_twap_mirror, replay_wallet_discovery
from src import replica_cmds as rc
from src import twap_mirror as tm
from src import utils
from tests.test_twap_mirror import T0, Fake, G, S, _clock, doc, real_afternoon, run


def test_late_enrollment_can_recover_pairs_evicted_from_the_live_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "KEEP_ARCHIVE", 1)
    actions = [_clock(T0 - 120_000)] + real_afternoon() + [_clock(T0 + 3_100_000)]
    for i, row in enumerate(actions):
        row.update(index=i, block=999_000 + i)
    run(Fake(actions), tmp_path, {"target_wallet": S})
    state = doc(tmp_path)
    assert len(state["archive"]) == 1 and state["archive_evictions"] == 2
    assert state["run"]["journaled"] == 2
    late = Fake([], px=None)
    cfg = {"target_wallet": S, "known_self_wallets": [G]}
    run(late, tmp_path, cfg)
    state = doc(tmp_path)
    assert state["run"]["retrospective"] == 3 and not late.alerts and not late.calls
    assert len(state["archive"]) == 1
    assert len(late.observed) == 3 and all(r["baseline"] and r["retrospective"] for r in state["findings"])
    run(late, tmp_path, cfg)
    assert len(late.observed) == 3


def sample():
    sample = replay_wallet_discovery.load_sample()
    lo, hi = sample["meta"]["windows"]["2026-12-05"]["block_range"]
    return sample, lo, hi, {"actions": sample["orders"], "done": [(lo, hi)], "incomplete": []}


def test_a_historical_venue_window_can_recover_an_unlinked_pair_without_touching_live_state(tmp_path):
    sample_doc, lo, hi, window = sample()
    cfg = {"target_wallet": S}
    folder = tmp_path / "twap_mirror"
    utils.atomic_write_json(folder / "latest.json", {"cursor_block": hi + 1000, "anchors": [S],
                                                     "cursor_ts": sample_doc["meta"]["cutoff_s"] * 1000})
    path = folder / "latest.json"
    original = path.read_bytes()
    def no_news(*args, **kwargs):
        raise AssertionError("A backfill may not page, read another head, or create reviews")
    def sweep(start, end, **options):
        assert (start, end) == (lo, hi) and options["action_types"] == ["twapOrder"]
        assert not options.get("users")
        return window
    def backfill():
        check_twap_mirror.main(["--backfill", str(lo), str(hi)], head=no_news, sweep=sweep,
                               out_dir=folder, observe=no_news, alert=no_news, config=cfg)
    backfill()
    files = list((folder / "history").glob("*.json"))
    assert len(files) == 1 and len(json.loads(files[0].read_text())["pairs"]) == 37
    content = files[0].read_bytes()
    backfill()
    assert files[0].read_bytes() == content and original == path.read_bytes()
    now = sample_doc["meta"]["cutoff_s"]
    stamp = datetime.fromtimestamp(now, UTC).isoformat()
    for via, filename in (("bridge", "provenance/bridge_deposits.json"), ("cctp", "correlations/cctp_pool.json")):
        utils.atomic_write_json(tmp_path / filename, {"cursor_ms": now * 1000, "updated_at": stamp,
                                "deposits": [r for r in sample_doc["deposits"] if r["via"] == via]})
    report = check_rotations.run(tmp_path, cfg, now)
    assert report["ledger_queue"] == [sample_doc["meta"]["sender"]]
    assert report["research_pairs"][0]["wallet"] == sample_doc["meta"]["receiver"]
    assert not report["findings"]
    late = Fake([], head=hi + 1000)
    run(late, folder, {**cfg, "known_self_wallets": [sample_doc["meta"]["sender"]]})
    assert len(late.observed) == 3 and not late.alerts and not late.calls
    assert all(f["usd"] is None and f["match_state"] == "closed" for f in doc(folder)["findings"])
    assert all(not tm.scoreable(f) for f in doc(folder)["findings"])
    assert not check_rotations.run(tmp_path, cfg, now + 181 * 86400)["research_pairs"]


@pytest.mark.parametrize("fault", ["gapped", "overlap", "missing_tail", "incomplete", "oversized",
                                   "wrong_action", "no_reference", "conflicting_ref", "empty", "invalid"])
def test_a_bad_capture_cannot_write_a_history_shard(fault, tmp_path):
    _inputs, lo, hi, window = sample()
    if fault == "gapped":
        window["done"] = [(lo, lo + 10), (lo + 12, hi)]
    if fault == "overlap":
        window["done"] = [(lo, lo + 10), (lo + 10, hi)]
    if fault == "missing_tail":
        window["done"] = [(lo, hi - 10)]
    if fault == "incomplete":
        window["incomplete"] = [(lo, hi)]
    if fault == "oversized":
        hi = lo + rc.blocks_for_minutes(120)
        window["done"] = [(lo, hi)]
    if fault == "wrong_action":
        window["actions"][1]["type"] = "approveAgent"
    if fault == "no_reference":
        del window["actions"][1]["index"]
    if fault == "conflicting_ref":
        other = deepcopy(window["actions"][1])
        other["user"] = S
        window["actions"].append(other)
    if fault == "empty":
        window["actions"] = []
    if fault == "invalid":
        window["actions"][1]["action"]["twap"]["s"] = "nan"
    with pytest.raises(ValueError):
        check_twap_mirror.backfill(lo, hi, tmp_path, sweep=lambda *a, **kw: window)
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("body", ["", "{}", "null", '{"header":{"number":8,"timestamp":9}}',
                                  '{"header":{"number":2,"timestamp":9},"actions":[{}]}'])
def test_live_replica_twaps_hold_an_unreadable_segment(body):
    response = type("Page", (), {"status_code": 200, "text": body})()
    result = rc.sweep_parallel(1, 2, segment_blocks=2, action_types=["twapOrder"],
                               post=lambda url, query: response, max_requests_per_segment=1)
    assert result["done"] == [] and result["incomplete"] == [(1, 2)]
