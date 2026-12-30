"""Priority scans are a selected population. A queue slot can never become a vote."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from src import behaviour_review as br
from src import roster, thresholds
from src.casebook.extract import classify_row, extract_items

NOW = datetime(2026, 12, 9, 18, 30, tzinfo=UTC)
SCORED = (NOW - timedelta(days=16)).isoformat()


def addr(i):
    return f"0x7a{i:038x}"


CONFIG = {"target_wallet": addr(800), "scanner": {"fills_lookback_days": 21}}
COHORT = {"wallets": [addr(700)], "frozen_at_ms": int((NOW.timestamp() - 86400) * 1000)}


def record(i, score=.4, *, when=SCORED, extra=None):
    return {
        "wallet": addr(i), "last_read_status": "ok", "last_checked": when,
        "latest_score": score, "last_seen": when, "last_scored": when, "best_score": .98,
        "latest_scoring_schema": thresholds.SCORING_SCHEMA,
        "latest_evidence": {"vetoes": [], "market_rarity": {"score_without_bonus": score}},
        "score_history": [{"scan_time": when, "score": score,
                           "scoring_schema": thresholds.SCORING_SCHEMA,
                           "dimensions": {"activity": .2, "order_profile": .7, "timing": extra}}],
    }


def roster_rows(candidates):
    return [{"wallet": c["wallet"], "tier": "WATCH", "vectors": [], "evidence": {}}
            for c in candidates]


def batch(n=50):
    rows = [record(i) for i in range(n)] + [record(100, .64)]
    rows[-1].update(last_read_status="partial", last_checked=NOW.isoformat())
    return rows


def review(candidates, *, rows=None, config=CONFIG, cohort=COHORT):
    return br.build_review(candidates, roster_rows(candidates) if rows is None else rows,
                           config, as_of=NOW, cohort=cohort)


def test_rank_only_among_other_wallets_with_all_same_measured_dimensions():
    rows = batch()
    rows[0]["score_history"] *= 100
    rows[1]["latest_score"] = rows[1]["score_history"][-1]["score"] = .77  # bonus
    result = review(rows + [record(200, .9, extra=.1)])
    assert result["coverage"]["undersized"] == 1
    assert result["coverage"]["comparable"] == 51
    lead, = result["leads"]
    assert lead["wallet"] == addr(100) and lead["rank"] == 1 and lead["peers"] == 50
    assert lead["measured"] == ["activity", "order_profile"]
    assert lead["score_without_bonus"] == .64 and lead["scored_at"] == SCORED
    assert lead["last_read_status"] == "partial" and lead["last_checked"] == NOW.isoformat()
    assert lead["review_only"] and lead["expires_at"] == (NOW + timedelta(days=5)).isoformat()
    assert review(rows[:-2] + rows[-1:] + [record(200, .9, extra=.1)])["leads"] == []


def test_ties_count_against_a_lead_and_never_break_by_wallet_id():
    assert review(batch() + [record(299, .64)])["leads"] == []
    tied = review(batch(99) + [record(299, .64)])["leads"]
    assert [(r["peers"], r["rank"]) for r in tied] == [(100, 2), (100, 2)]
    assert review(list(reversed(batch(99) + [record(299, .64)])))["leads"] == tied


def test_records_are_never_cherry_picked_from_stale_or_conflicting_history():
    rows = batch()
    top = rows[-1]
    for when in [(NOW - timedelta(days=21)).isoformat(), (NOW + timedelta(seconds=1)).isoformat(),
                 NOW.replace(tzinfo=None).isoformat(), "bad"]:
        assert not review(rows[:-1] + [record(100, .64, when=when)])["leads"]
    for key, value in [("last_scored", NOW.isoformat()), ("latest_score", .67),
                       ("last_checked", (NOW + timedelta(hours=1)).isoformat()),
                       ("latest_scoring_schema", "v0"), ("latest_evidence", {}),
                       ("score_history", [])]:
        assert not review(rows[:-1] + [{**top, key: value}])["leads"]
    for key, value in [("score", True), ("scoring_schema", "old"), ("dimensions", {"activity": .8}),
                       ("dimensions", {"order_profile": float("inf")}), ("dimensions", {"order_profile": None})]:
        changed = deepcopy(rows)
        changed[-1]["score_history"][-1][key] = value
        assert not review(changed)["leads"]
    for value in (None, float("nan"), float("inf"), "0.7", -.5, .82):
        changed = deepcopy(rows)
        changed[-1]["latest_evidence"]["market_rarity"]["score_without_bonus"] = value
        assert not review(changed)["leads"]
    assert not review([*rows, record(100, .23)])["leads"]


def test_blocked_wallets_are_neither_promoted_nor_used_as_background():
    rows = batch() + [record(i, .9) for i in range(201, 211)] + [record(700), record(800)]
    config = {**CONFIG, "excluded_addresses": [addr(201).upper()], "known_self_wallets": [addr(202)],
              "known_service_addresses": [addr(203)], "watch_wallets": [{"address": addr(204)}],
              "casebook_rulings": {addr(205): {"verdict": "not_him"}, addr(206): {"verdict": "him"}}}
    rows[57]["latest_evidence"]["vetoes"] = ["incompatible style"]
    rostered = roster_rows(rows)
    rostered[58]["is_service"] = True
    rostered[59]["tier"] = "INFRASTRUCTURE"
    rostered[60]["tier"] = "PROBABLE"
    lead, = review(rows, rows=rostered, config=config)["leads"]
    assert lead["wallet"] == addr(100) and lead["peers"] == 50


@pytest.mark.parametrize("cohort", [None, {}, {"wallets": []}, {**COHORT, "frozen_at_ms": 1900000000000}])
def test_missing_or_future_control_membership_fails_closed(cohort):
    result = review(batch(), cohort=cohort)
    assert result["status"] == "controls_unavailable" and not result["leads"]


def test_one_slot_inside_the_existing_budget_rotates_behind_payments():
    rows = batch() + [record(300+i, .6 if i == 50 else .3, extra=.5) for i in range(51)]
    doc = {"wallets": roster_rows(rows), "behaviour_review": review(rows), "computed_at": NOW.isoformat()}
    for r in doc["wallets"][:2]:
        r["evidence"]["bridge_history"] = {"first_seen_ts": 100}
    config = {**CONFIG, "watch_wallets": [addr(777)]}
    cases = {"cases": [{"address": addr(400+i), "central": 10, "hl": {"on_hl": True}}
                       for i in range(9)]}

    def picks(config=config, limit=10, now=NOW):
        return roster.detector_candidates(config, doc, limit, casebook=cases, as_of=now)

    assert picks() == [addr(i) for i in (777, 0, 1, 100, 400, 401, 402, 403, 404, 2)]
    assert picks(limit=3) == [addr(i) for i in (777, 0, 1)]
    assert picks(limit=0) == [addr(777)]
    assert addr(100) not in picks(now=NOW + timedelta(days=5))
    assert addr(100) not in picks(now=NOW - timedelta(days=1))
    assert addr(100) not in picks({**config, "casebook_rulings": {addr(100): {"verdict": "not_him"}}})
    doc["computed_at"] = (NOW + timedelta(hours=1)).isoformat()
    assert picks(now=NOW + timedelta(hours=1))[3] == addr(350)
    doc["computed_at"] = NOW.isoformat()
    cases["cases"].append({"address": addr(100), "ruling": "not_him"})
    assert picks()[3] == addr(350)
    doc["wallets"][-1]["is_service"] = True
    assert picks()[3] == addr(400)


def test_build_roster_review_is_context_only(tmp_path, monkeypatch):
    rows = batch()
    data = tmp_path / "data"
    (data / "candidates").mkdir(parents=True)
    (data / "candidates/latest.json").write_text(json.dumps({"candidates": rows}))
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile/backtest.json").write_text(json.dumps({"heldout_cohort": COHORT}))
    monkeypatch.setattr(roster, "DATA_DIR", data)
    monkeypatch.setattr(roster, "ROSTER_DIR", data / "roster")
    result = roster.build_roster(CONFIG, as_of=NOW)
    lead, = result["behaviour_review"]["leads"]
    row = next(r for r in result["wallets"] if r["wallet"] == addr(100))
    assert lead == row["evidence"]["behaviour_review"]
    assert row["vectors"] == [] and row["tier"] == "WATCH" and row["vector_count"] == 0
    items, _ = extract_items(row, CONFIG)
    item, = [i for i in items if i["kind"].startswith("behavioural")]
    assert item["kind"] == "behavioural_score"
    assert item["facts"]["review"]["peers"] == 50
    assert "partial" in item["summary"] and "1 of 51" in item["summary"]
    assert classify_row(row, CONFIG)["why"] == ["review:behaviour_review"]
    ordinary = next(r for r in result["wallets"] if r["wallet"] == addr(1))
    assert classify_row(ordinary, CONFIG)["status"] == "ignored"
    assert not roster.build_roster({**CONFIG, "known_self_wallets": [addr(100)]}, as_of=NOW)["behaviour_review"]["leads"]


def test_replay_freezes_rank_and_admission_before_scoring_future_decisions():
    from scripts import replay_behaviour_review as replay
    rows = batch()
    doc = {"wallets": roster_rows(rows), "computed_at": NOW.isoformat()}
    pop = {"samples": [{"scoring_schema": thresholds.SCORING_SCHEMA, "wallet": addr(19),
                        "feature_mask": ["activity"], "score": .4, "recorded_at": NOW.isoformat()}]}
    result = replay.evaluate(rows, doc, CONFIG, COHORT, {}, pop, NOW)
    assert result["leaderboard"] == {"distinct": 1, "with_order_profile": 0}
    assert result["added"] == [addr(100)] and len(result["displaced"]) == 1
    assert result["review"]["leads"][0]["prior_roster_rank"] == 51
    assert result["windows"]["14"] == [] and result["windows"]["21"] == [addr(100)]
    later = {"casebook_rulings": {
        addr(100): {"at": (NOW + timedelta(days=1)).isoformat(), "verdict": "him"},
        addr(0): {"at": NOW.isoformat(), "verdict": "him"},
        addr(5): {"at": (NOW + timedelta(days=1)).isoformat(), "verdict": "unsure"}},
        "known_self_wallets": [addr(100), addr(0), addr(5)]}
    metrics = replay.assess(result, later)
    assert metrics["later_enrollments"] == 1 and metrics["reviewed_later"] == [addr(100)]
    assert metrics["baseline_in_budget"] == 0 and metrics["review_in_budget"] == 1
    assert metrics["window_hits"]["14"] == 0 and metrics["window_hits"]["21"] == 1
    with pytest.raises(ValueError):
        replay.evaluate(rows, {**doc, "computed_at": (NOW + timedelta(days=1)).isoformat()},
                        CONFIG, COHORT, {}, pop, NOW)
