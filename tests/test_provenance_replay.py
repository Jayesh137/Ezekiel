"""No use of the next report's candidates, labels or reads for selection."""

import pytest

from scripts.replay_provenance_queue import admissions, observed, replay


def tick(number):
    ts = number * 3600
    wallet = "0x" + f"{number:040x}"
    return {"ts": ts, "revision": str(number), "observed": [wallet], "capacity": 1,
            "work": [(0, -2e5, wallet, "test")], "triggers": {}, "cache": {}}


def test_the_next_snapshots_late_candidates_cannot_enter_the_current_simulation():
    frames = [tick(i) for i in range(1, 4)]
    proposed = list(admissions(frames, policy="fair", outcome="unavailable"))
    assert proposed[0] == frames[0]["observed"]
    assert proposed[1] == frames[0]["observed"]
    assert proposed[2] == frames[1]["observed"]
    assert replay(frames)["observed"]["distinct"] == 3
    with pytest.raises(ValueError, match="chronological"):
        replay(frames[::-1])


def test_omit_an_incomplete_day_rather_than_calling_it_zero_activity():
    with pytest.raises(ValueError, match="recover"):
        observed({"computed_at": "2026-12-09T14:01:00+00:00", "attempted": 30, "recent": []})


def test_compare_the_two_policies_under_identical_repeated_failures_and_no_new_deposits():
    frames = [tick(i) for i in range(1, 6)]
    backlog = [(0, -2e5, str(i), "test") for i in range(100)]
    for f in frames:
        f.update(work=backlog, capacity=8, observed=[q[2] for q in backlog[:8]])
    frames[0]["cache"] = {a: {"retry": True, "resolved_at": frames[0]["ts"]}
                          for a in frames[0]["observed"]}
    result = replay(frames)
    assert result["observed"]["distinct"] == 8
    assert result["unavailable"]["fixed"]["distinct"] == 8
    assert result["unavailable"]["fair"]["distinct"] >= 32
    assert result["unavailable"]["fair"]["attempts"] == 40
