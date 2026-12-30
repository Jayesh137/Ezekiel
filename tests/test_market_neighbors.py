"""The market search can retrieve a peer, never infer shared control."""

from datetime import UTC, datetime

import pytest

from scripts import replay_market_neighbors as replay
from src.market_neighbors import MarketIndex, profile

NOW = datetime(2026, 10, 27, tzinfo=UTC)
T = int(NOW.timestamp() * 1000)
A, B, C = ("0x" + c * 40 for c in "abc")


def record(wallet, coins, stamp=NOW):
    return {
        "wallet": wallet, "last_seen": stamp.isoformat(),
        "score_history": [{"scan_time": stamp.isoformat()}],
        "latest_evidence": {"asset_overlap": {
            "candidate_only": list(coins[2:]), "overlap": list(coins[:2]),
            "target_only": ["DO_NOT_USE"],
        }},
    }


def reading(wallet, coins):
    return profile(record(wallet, coins), {"lab": "maker", "t": T}, NOW)


def test_only_observed_symbols_and_historical_client_class():
    row = record(A, ["ETH", "xyz:NEAR", "NEAR", "@107"])
    p = profile(row, {"lab": "maker", "t": T+1}, NOW)
    assert p.markets == {"ETH", "xyz:NEAR", "NEAR", "@107"} and p.client is None
    row["last_scored"] = "2026-10-26T23:00:00Z"
    assert profile(row, {}, NOW) is None
    assert profile(record(A, ["A"], datetime(2026, 11, 1, tzinfo=UTC)), {}, NOW) is None


def test_breadth_and_market_popularity_matter_and_ties_are_losses():
    rows = [
        reading(A, ["BTC", "SOL", "ETH", "RARE1", "RARE2", "RARE3"]),
        reading(B, ["BTC", "SOL", "ETH", "OTHER"]),
        reading(C, ["RARE1", "RARE2", "RARE3", "OTHER"]),
        *[reading(f"0x{i:040x}", ["BTC", "SOL", "ETH", "MORE"]) for i in range(10)],
    ]
    index = MarketIndex(rows)
    result = index.search(A, limit=3)
    assert result["neighbors"][0]["wallet"] == C
    assert result["neighbors"][0]["rank"] == 1
    assert result["neighbors"][1]["rank"] > 3
    assert result["neighbors"][0]["shared"] == {"RARE1": 2, "RARE2": 2, "RARE3": 2}
    assert "OTHER" in result["markets"]["weighted"]
    assert all(not set(x) & rows[0].markets for x in result["markets"].values())
    assert index.comparison(A, B)["matched"]["peers"] == 12


def test_one_or_two_shared_markets_cannot_generate_a_recommendation():
    index = MarketIndex([reading(A, ["BTC", "ETH", "ADA"]), reading(B, ["BTC", "ETH", "SOL"])])
    assert index.search(A)["neighbors"] == []
    assert index.search(A)["markets"]["weighted"] == []
    with pytest.raises(ValueError):
        MarketIndex([reading(A, ["ETH"]), reading(A, ["SOL"])])


def test_no_expansion_from_winners_or_tied_candidates():
    markets = ["X", "Y", "Z"]
    index = MarketIndex([reading(w, markets) for w in (A, B, C)] + [reading("0x" + "d"*40, ["Q"])])
    assert index.nominate([A], {A, B, C}) == {"weighted": {}, "jaccard": {}}
    assert index.nominate([B], {A, B}) == {"weighted": {B: A}, "jaccard": {B: A}}


def test_forward_test_demands_an_entire_later_window_and_counts_misses():
    rows = [reading(A, ["BTC", "ETH", "X"]), reading(B, ["BTC", "ETH", "X", "Z"]),
            reading(C, ["Y", "Z", "SOL"])]
    later = datetime(2026, 12, 9, tzinfo=UTC)
    future = [
        profile(record(A, ["Z"], later), {}, later),
        profile(record(B, ["BTC"], datetime(2026, 12, 7, tzinfo=UTC)), {}, later),
        profile(record(C, ["MISSING"], later), {}, later),
    ]
    result = replay.forecast(MarketIndex(rows), future, NOW)
    assert result["evaluated"] == 2 and result["new_markets"] == 2
    assert result["methods"]["weighted"]["hits"] == 1
    assert result["methods"]["weighted"]["abstained"] == 1
