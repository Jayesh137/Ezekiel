# tests/test_roster.py
"""The roster tiers on how many INDEPENDENT vectors agree, not on one score.

Five detectors write five files. Read separately, a wallet showing up weakly in
three looks weaker than one showing up strongly in one — backwards, because the
ways the vectors can be fooled do not overlap.

The hazards pinned here are the ones that would let a single detector cast what
looks like two votes, and the one that let a stale record promote a wallet the
current scorer rejects.
"""

import json

import src.roster as roster
from src import thresholds as th

TARGET = "0x" + "11" * 20
# Not "22" * 20: 0x2222...2222 is Hyperliquid's HYPE system address, which the
# roster grades INFRASTRUCTURE since 2026-10-08 (src/not_wallets.py).
W = "0x" + "2b" * 20


def _write(tmp_path, name, key, items):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps({key: items}))


def _setup(tmp_path, monkeypatch, *, passed=True, **files):
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    profile = tmp_path.parent / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "backtest.json").write_text(json.dumps({"passed": passed, "self_score": .75,
                                                     "scoring_schema": th.SCORING_SCHEMA}))
    for name, (key, items) in files.items():
        _write(tmp_path, name, key, items)


def _node(**over):
    node = {"wallet": W, "classification": "DIRECT_RECIPIENT", "confidence": 0.3,
            "confidence_reasons": [], "evidence": {"transfer_count": 2},
            "totals": {}, "depth": 1, "chains": ["arbitrum"]}
    node.update(over)
    return node


def test_two_financial_detectors_remain_one_association():
    assert roster.assign_tier({"transfer", "linkage"}, 0.7, False, False) \
        == roster.TIER_POSSIBLE


def test_one_vector_alone_cannot_reach_confirmed():
    """Every single vector has a known way of being wrong by itself."""
    assert roster.assign_tier({"correlation"}, 0.99, False, False) \
        == roster.TIER_POSSIBLE


def test_high_graph_confidence_without_independent_evidence_is_only_possible():
    assert roster.assign_tier(set(), 0.9, False, False) == roster.TIER_POSSIBLE


def test_a_service_is_never_a_candidate():
    assert roster.assign_tier({"transfer", "linkage"}, 0.99, True, False) \
        == roster.TIER_INFRASTRUCTURE


def test_operator_ground_truth_outranks_measurement():
    assert roster.assign_tier(set(), 0.0, False, True) == roster.TIER_CONFIRMED


def test_nothing_at_all_is_a_watch():
    assert roster.assign_tier(set(), 0.1, False, False) == roster.TIER_WATCH


def test_a_correlation_only_wallet_gets_no_transfer_vector(tmp_path, monkeypatch):
    """An inferred correlation edge is not an observed transfer. If it counted
    as one, the correlator alone would supply two 'independent' vectors and
    promote a wallet on a single amount coincidence."""
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(evidence={"transfer_count": 0},
                                           classification="CORRELATION_LEAD")]),
           correlations=("matches", [{"wallet": W, "confidence": 0.99}]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert row["vectors"] == ["correlation"]
    # One vector at moderate confidence: a lead, not a conclusion.
    assert row["tier"] == roster.TIER_POSSIBLE


def test_transfer_plus_linkage_does_not_confirm_ownership(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(
               confidence=0.88,
               evidence={"transfer_count": 376, "direct_from_target": True,
                         "shared_deposit_address": True},
               totals={"received_from_target_usd": 50_000.0, "sent_to_target_usd": 0})]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert set(row["vectors"]) == {"transfer", "linkage"}
    assert row["tier"] == roster.TIER_POSSIBLE
    assert row['vector_count'] == 1 and row['detector_count'] == 2


def test_a_style_veto_cancels_the_behavioural_vote(tmp_path, monkeypatch):
    """A veto is a positive finding that this is a DIFFERENT human. It must not
    also count as a vote for being the same one."""
    _setup(tmp_path, monkeypatch, passed=True,
           candidates=("candidates", [{"wallet": W, "latest_score": 0.9,
                                       "latest_evidence": {"vetoes": ["freq 11x"]}}]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert "behavioural" not in row["vectors"]


def test_an_unvalidated_scorer_casts_no_behavioural_vote(tmp_path, monkeypatch):
    """The load-bearing guard. The self-match backtest fails live, so the scorer
    cannot pick the target out of a lineup — it cannot be evidence that some
    other wallet is him. A stored record carrying vetoes:[] and the retired tier
    "CONFIRMED_CANDIDATE" promoted a wallet that scores 0.45 with a veto when
    re-scored."""
    _setup(tmp_path, monkeypatch, passed=False,
           candidates=("candidates", [{"wallet": W, "latest_score": 0.9,
                                       "latest_evidence": {"vetoes": []}}]))
    out = roster.build_roster({"target_wallet": TARGET})
    assert out["behavioural_counts_as_a_vector"] is False
    row = out["wallets"][0]
    assert "behavioural" not in row["vectors"]
    # Still recorded as context, just not as a vote.
    assert row["evidence"]["behavioural_score"] == 0.9


def test_a_validated_scorer_does_vote(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, passed=True,
           candidates=("candidates", [{"wallet": W, "latest_score": 0.9,
                                       "latest_scoring_schema": th.SCORING_SCHEMA,
                                       "latest_evidence": {"vetoes": []}}]))
    out = roster.build_roster({"target_wallet": TARGET})
    assert out["behavioural_counts_as_a_vector"] is True
    assert "behavioural" in out["wallets"][0]["vectors"]


def test_the_target_is_never_in_his_own_roster(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(wallet=TARGET)]))
    assert roster.build_roster({"target_wallet": TARGET})["wallets"] == []


def test_a_missing_detector_does_not_break_the_roster(tmp_path, monkeypatch):
    """Four vectors still say something when the fifth never ran."""
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node()]))
    out = roster.build_roster({"target_wallet": TARGET})
    assert out["wallet_count"] == 1


def test_an_unreadable_detector_file_is_survived(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, transfer_graph=("nodes", [_node()]))
    (tmp_path / "correlations").mkdir(parents=True, exist_ok=True)
    (tmp_path / "correlations" / "latest.json").write_text("{not json")
    assert roster.build_roster({"target_wallet": TARGET})["wallet_count"] == 1


def test_rows_are_ordered_by_tier_then_vector_count(tmp_path, monkeypatch):
    other = "0x" + "33" * 20
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [
               _node(wallet=other, confidence=0.2),
               _node(confidence=0.88,
                     evidence={"transfer_count": 5, "direct_from_target": True,
                                   "shared_deposit_address": True},
                     totals={"received_from_target_usd": 50_000.0, "sent_to_target_usd": 0}),
           ]))
    rows = roster.build_roster({"target_wallet": TARGET})["wallets"]
    assert rows[0]["wallet"] == W
    assert rows[0]["tier"] == roster.TIER_POSSIBLE


def test_known_self_wallets_are_confirmed_from_config(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, transfer_graph=("nodes", [_node(confidence=0.0)]))
    out = roster.build_roster({"target_wallet": TARGET, "known_self_wallets": [W]})
    assert out["wallets"][0]["tier"] == roster.TIER_CONFIRMED


def test_a_shared_agent_is_an_operator_association():
    """A shared delegate may manage accounts belonging to different people."""
    assert roster.assign_tier({roster.VECTOR_AGENT}, 0.0, False, False) \
        == roster.TIER_POSSIBLE


def test_a_shared_agent_does_not_override_infrastructure():
    """An exchange authorising agents says nothing about him."""
    assert roster.assign_tier({roster.VECTOR_AGENT}, 0.9, True, False) \
        == roster.TIER_INFRASTRUCTURE


def test_agent_links_reach_the_roster(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, transfer_graph=("nodes", [_node()]))
    d = tmp_path / "agent_links"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps(
        {"linked_to_target": {W: ["0xagent"]}}))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert roster.VECTOR_AGENT in row["vectors"]
    assert row["tier"] == roster.TIER_POSSIBLE
    assert row["evidence"]["shared_agents"] == ["0xagent"]


def test_portfolio_overlap_is_evidence_and_never_a_vector(tmp_path, monkeypatch):
    """A copy-trader holds the same basket in the same direction at the same
    time by definition — and this project exists because its owner copies this
    trader by hand. A high score is exactly as consistent with a copycat as with
    him, so it must inform a human without promoting a wallet."""
    _setup(tmp_path, monkeypatch, transfer_graph=("nodes", [_node()]))
    d = tmp_path / "portfolio_overlap"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps({"overlaps": {W: {
        "score": 0.95,
        "shared_rare": [{"market": "RARE1", "rarity": 0.9}]}}}))

    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert row["evidence"]["portfolio_overlap"] == 0.95
    assert row["evidence"]["shared_rare_markets"] == ["RARE1"]
    # Recorded, but it buys no tier.
    assert "portfolio" not in row["vectors"]
    assert row["tier"] != roster.TIER_CONFIRMED


def test_dormancy_handoff_is_research_context(tmp_path, monkeypatch):
    """An observed timing coincidence is retained without promoting identity."""
    import json

    from src import roster as r

    monkeypatch.setattr(r, "DATA_DIR", tmp_path)
    (tmp_path / "dormancy").mkdir(parents=True)
    (tmp_path / "dormancy" / "latest.json").write_text(json.dumps({
        "handoffs": {"0xDD53": {"score": 0.4286, "gap_length": 6, "delay_days": 2,
                                "candidate_first_day": 20685, "birth_source": "ledger"},
                     "0xzero": {"score": 0.0, "reason": "did not start during a silence"}}}))
    (tmp_path / "correlations").mkdir(parents=True)
    (tmp_path / "correlations" / "latest.json").write_text(json.dumps({
        "matches": [{"wallet": "0xdd53", "confidence": 0.6445}]}))
    monkeypatch.setattr(r, "behavioural_is_trustworthy", lambda: False)

    out = r.build_roster({"target_wallet": "0xTARGET", "known_self_wallets": []})
    row = next(w for w in out["wallets"] if w["wallet"] == "0xdd53")
    assert set(row["vectors"]) == {r.VECTOR_CORRELATION}
    assert row["tier"] == r.TIER_POSSIBLE
    assert row["evidence"]["dormancy_handoff"]["gap_length"] == 6
    # A scored-zero handoff is "did not happen", not a vector.
    assert all(w["wallet"] != "0xzero" for w in out["wallets"])


def test_stale_handoff_does_not_reappear_as_current_roster_evidence(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, dormancy=('handoffs', {W: {'score': .9, 'stale': True}}),
           correlations=('matches', [{'wallet': W, 'confidence': .7}]))
    row = next(r for r in roster.build_roster({'target_wallet': TARGET})['wallets'] if r['wallet'] == W)
    assert 'dormancy_handoff' not in row['evidence']


def _tape_handoff(score, **detail):
    return {"source": "tape_handoff", "positive": True, "status": "ok",
            "event_id": f"tapehandoff:{W}",
            "detail": {"score": score, "gap_start_day": 20780, "gap_length": 8,
                       "delay_days": 4, "candidate_first_day": 20784, "open": False,
                       "birth_day": 20784, "peak_value": 2_000_000.0,
                       "severity": "CRITICAL", "birth_source": "ledger", **detail}}


def test_a_tape_newcomer_born_in_his_silence_reaches_the_roster(tmp_path, monkeypatch):
    """The tape judges newcomers on his markets with the dormancy detector's own
    rule and pages through its alert, but registers them only in the candidate
    registry. The roster read handoffs from dormancy/latest.json alone, so on
    2026-12-11 two wallets paged CRITICAL ($2M+ and $5M on Hyperliquid) and
    neither reached the casebook, the digest or the phone's candidate list.
    Birth inside a silence of his is a permanent fact, so the registry's record
    of it is read every run. Same vector as the detector's: evidence, no vote."""
    _setup(tmp_path, monkeypatch,
           candidates=("candidates", [{"wallet": W, "observations": [
               _tape_handoff(0.4762),
               {"source": "tape_handoff", "positive": False, "status": "error",
                "detail": {"score": 0.99}}]}]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]
               if r["wallet"] == W)
    handoff = row["evidence"]["dormancy_handoff"]
    assert handoff["score"] == 0.4762 and handoff["gap_length"] == 8
    assert handoff["candidate_first_day"] == 20784 and handoff["source"] == "tape"
    assert row["vectors"] == [] and row["tier"] == roster.TIER_WATCH


def test_the_stronger_of_the_detector_and_the_tape_handoff_is_kept(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch,
           dormancy=("handoffs", {W: {"score": 0.6, "gap_length": 11, "delay_days": 2,
                                      "candidate_first_day": 20607, "birth_source": "ledger"}}),
           candidates=("candidates", [{"wallet": W, "observations": [_tape_handoff(0.4762)]}]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]
               if r["wallet"] == W)
    assert row["evidence"]["dormancy_handoff"]["score"] == 0.6
    assert row["evidence"]["dormancy_handoff"]["gap_length"] == 11


def test_a_stale_detector_reading_does_not_hide_the_tapes_permanent_record(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch,
           dormancy=("handoffs", {W: {"score": 0.9, "stale": True}}),
           candidates=("candidates", [{"wallet": W, "observations": [_tape_handoff(0.3)]}]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]
               if r["wallet"] == W)
    assert row["evidence"]["dormancy_handoff"]["score"] == 0.3


def test_a_handoff_judged_on_the_weekly_portfolio_point_is_not_evidence(tmp_path, monkeypatch):
    """Until 2026-12-16 births came from portfolio's weekly-sampled first point,
    up to a week late, and cohorts born the week before a sampling date read as
    born in his silences. A reading without a ledger birth is not a handoff."""
    other = "0x" + "4e" * 20
    unmarked = _tape_handoff(0.9)
    unmarked["detail"].pop("birth_source")
    _setup(tmp_path, monkeypatch,
           dormancy=("handoffs", {W: {"score": 0.6, "gap_length": 11, "delay_days": 2}}),
           candidates=("candidates", [{"wallet": other, "observations": [unmarked]}]),
           correlations=("matches", [{"wallet": W, "confidence": .7},
                                     {"wallet": other, "confidence": .7}]))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]}
    assert "dormancy_handoff" not in rows[W]["evidence"]
    assert "dormancy_handoff" not in rows[other]["evidence"]


# --- the transfer vote is money moved WITH him, not reach ---------------------------

def test_a_two_hop_reach_through_a_stranger_casts_no_transfer_vote(tmp_path, monkeypatch):
    """Measured 2026-09-16: 110 rows voted `transfer` on depth 2 with $0 direct
    flow, and two were PROBABLE — a market maker's accounts, reached through a
    hub the target paid once. Reach is kept as evidence; it does not vote."""
    hub = "0x" + "44" * 20
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(depth=2, path=[TARGET, hub, W],
                                           evidence={"transfer_count": 4})]),
           dormancy=("handoffs", {W: {"score": 0.71, "birth_source": "ledger"}}))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert "transfer" not in row["vectors"]
    assert row["evidence"]["graph_reach_only"] is True
    assert row["tier"] == roster.TIER_WATCH


def test_a_direct_transfer_with_the_target_still_votes(tmp_path, monkeypatch):
    """Even a $5 test transfer: sending a little to a new wallet first is what a
    migration looks like."""
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(evidence={"transfer_count": 1,
                                                     "funded_target": True},
                                           totals={"received_from_target_usd": 0,
                                                   "sent_to_target_usd": 5.0})]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert row["vectors"] == ["transfer"]


def test_a_direct_transfer_that_moved_no_measured_value_casts_no_vote(tmp_path, monkeypatch):
    """Measured 2026-10-09: 0x1606060b... and 0x3779a5d7... were POSSIBLE on ETH dust to the
    target (1e-7 and 0.0001515 ETH) whose price was never fetched. An edge we cannot value
    stays an edge, for discovery; it cannot satisfy a vote's bar."""
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(evidence={"transfer_count": 2, "funded_target": True},
                                           totals={"received_from_target_usd": 0,
                                                   "sent_to_target_usd": 0, "edge_count": 2,
                                                   "unvalued_edge_count": 2})]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert "transfer" not in row["vectors"]
    assert row["evidence"]["graph_reach_only"] is True


def test_real_money_with_his_own_config_wallet_votes(tmp_path, monkeypatch):
    """A counterparty that moved real money with his treasury moved it with him."""
    treasury = "0x" + "55" * 20
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(depth=2, path=[TARGET, treasury, W],
                                           evidence={"transfer_count": 3,
                                                     "self_flow_usd": 97_430.0})]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET,
                               "known_self_wallets": [treasury]})["wallets"] if r['wallet'] == W)
    assert "transfer" in row["vectors"]


def test_a_poisoner_beside_his_config_wallet_casts_no_vote(tmp_path, monkeypatch):
    """Measured 2026-09-17: 56 of 72 wallets adjacent to `0xf078969e…` moved $0
    or dust with it. Adjacency is where a poisoner lives, not evidence."""
    treasury = "0x" + "55" * 20
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(depth=2, path=[TARGET, treasury, W],
                                           evidence={"transfer_count": 34,
                                                     "self_flow_usd": 0.0})]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET,
                               "known_self_wallets": [treasury]})["wallets"] if r['wallet'] == W)
    assert "transfer" not in row["vectors"]
    assert row["evidence"]["graph_reach_only"] is True


def test_a_correlation_edge_path_to_the_target_is_not_a_transfer(tmp_path, monkeypatch):
    """A node joined to him only by an inferred edge has the path [target, node]
    and observed transfers with OTHER wallets. The path must not vote."""
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(depth=1, path=[TARGET, W],
                                           evidence={"transfer_count": 9})]))
    row = roster.build_roster({"target_wallet": TARGET})["wallets"][0]
    assert "transfer" not in row["vectors"]


def test_a_rows_evidence_shows_the_money_its_transfer_vote_rests_on(tmp_path, monkeypatch):
    """Reading the roster alone, eight self-flow votes looked unbacked (2026-10-09): the
    row carried the target totals but not the config-wallet flow the vote rested on."""
    treasury = "0x" + "55" * 20
    _setup(tmp_path, monkeypatch,
           transfer_graph=("nodes", [_node(depth=2, path=[TARGET, treasury, W],
                                           evidence={"transfer_count": 3,
                                                     "self_flow_usd": 97_430.0})]))
    row = next(r for r in roster.build_roster({"target_wallet": TARGET,
                               "known_self_wallets": [treasury]})["wallets"] if r['wallet'] == W)
    assert row["evidence"]["self_flow_usd"] == 97_430.0


def test_a_rare_hedge_match_is_evidence_and_never_a_vote(tmp_path, monkeypatch):
    common = "0x" + "3c" * 20
    base = {"coin": "BTC", "side": "long", "basis": "short", "size": 400.4, "want_size": 400.0,
            "deviation": 0.001, "pool": "hl_spot", "token": "UBTC", "on_hl": True,
            "known": False, "first_seen": "2026-12-11T10:00:00+00:00", "tracked": 0, "untracked": 0}
    _setup(tmp_path, monkeypatch, hedge_match=("matches", [
        {**base, "address": W, "chance_any": 0.02},
        {**base, "address": common, "chance_any": 0.4},
        {**base, "address": TARGET, "chance_any": 0.01, "known": True}]))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]}
    assert rows[W]["evidence"]["hedge_match"]["chance_any"] == 0.02
    assert rows[W]["vectors"] == [] and rows[W]["tier"] == roster.TIER_WATCH
    assert common not in rows


def test_a_position_handover_is_evidence_and_never_a_vote(tmp_path, monkeypatch):
    f = {"wallet": TARGET, "counterparty": W, "coin": "xyz:JPY", "usd": 8.7e6, "size": "1",
         "his_dir": "Close Short", "their_dir": "Open Short", "tid": 7, "hash": "0x1",
         "at": "2026-12-05T21:47:55+00:00", "baseline": False}
    _setup(tmp_path, monkeypatch, handover=("findings", [f, dict(f), {**f, "counterparty": TARGET}]))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]}
    assert [h["tid"] for h in rows[W]["evidence"]["position_handover"]] == [7]
    assert rows[W]["vectors"] == [] and rows[W]["tier"] == roster.TIER_WATCH


def test_a_mirrored_twap_is_evidence_never_a_vote_and_internal_pairs_are_skipped(tmp_path, monkeypatch):
    f = {"key": "k1", "wallet": TARGET, "counterparty": W, "internal": False, "coin": "BTC",
         "usd": 2.9e7, "size": 673.47, "its_size": 675.28, "his_side": "SELL", "minutes": 15,
         "gap_s": -13.0, "leader": "it", "his_time": 1, "baseline": False}
    own = {**f, "key": "k2", "counterparty": "0x" + "7" * 40, "internal": True}
    _setup(tmp_path, monkeypatch, twap_mirror=("findings", [f, dict(f), own]))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]}
    assert [h["key"] for h in rows[W]["evidence"]["twap_mirror"]] == ["k1"]
    assert rows[W]["vectors"] == [] and rows[W]["tier"] == roster.TIER_WATCH
    assert "0x" + "7" * 40 not in rows


def test_a_twap_pair_of_his_shape_is_evidence_and_his_own_pairs_are_skipped(tmp_path, monkeypatch):
    p = {"key": "p1", "wallet": W, "his": False, "time": 1, "gap_s": 9.0,
         "legs": [{"asset": 0, "side": "BUY", "size": 100, "minutes": 10, "usd": 4.3e6},
                  {"asset": 1, "side": "SELL", "size": 3440, "minutes": 10, "usd": 4.3e6}]}
    own = {**p, "key": "p2", "wallet": "0x" + "7" * 40, "his": True}
    _setup(tmp_path, monkeypatch, twap_mirror=("pairs", [p, dict(p), own]))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": TARGET})["wallets"]}
    assert [h["key"] for h in rows[W]["evidence"]["twap_pair"]] == ["p1"]
    assert rows[W]["vectors"] == [] and "0x" + "7" * 40 not in rows
