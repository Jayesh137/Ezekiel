# tests/test_feed_health.py
"""A detector that stops writing must be reported, not mistaken for calm."""

import json
from datetime import UTC, datetime, timedelta

from src import feed_health as fh

NOW = datetime(2026, 9, 17, 3, 0, tzinfo=UTC)


def _write(root, rel, doc):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_a_fresh_feed_is_quiet_and_a_stale_one_is_reported(tmp_path):
    feeds = {"a": ("a/latest.json", "computed_at", 60), "b": ("b/latest.json", "computed_at", 60)}
    _write(tmp_path, "a/latest.json", {"computed_at": (NOW - timedelta(minutes=30)).isoformat()})
    _write(tmp_path, "b/latest.json", {"computed_at": (NOW - timedelta(minutes=90)).isoformat()})
    got = fh.assess(feeds, tmp_path, NOW)
    assert [p["feed"] for p in got] == ["b"] and got[0]["age_minutes"] == 90.0


def test_missing_unreadable_and_undated_are_all_problems(tmp_path):
    feeds = {"gone": ("gone/latest.json", "computed_at", 60),
             "broken": ("broken/latest.json", "computed_at", 60),
             "undated": ("undated/latest.json", "computed_at", 60)}
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "latest.json").write_text("{not json")
    _write(tmp_path, "undated/latest.json", {"other": 1})
    problems = {p["feed"]: p["problem"] for p in fh.assess(feeds, tmp_path, NOW)}
    assert problems["gone"] == "never written"
    assert problems["broken"].startswith("unreadable")
    assert "no readable computed_at" in problems["undated"]


def test_a_circle_cursor_far_behind_is_reported_even_when_the_run_is_fresh(tmp_path):
    _write(tmp_path, "circle_flows/latest.json", {"computed_at": NOW.isoformat(),
                                                   "lag_blocks": fh.CIRCLE_MAX_LAG_BLOCKS + 1})
    got = fh.assess({"Circle flows": fh.WATCH_FEEDS["Circle flows"]}, tmp_path, NOW)
    assert len(got) == 1 and "behind" in got[0]["problem"]


def test_every_live_feed_names_a_real_writer_and_a_limit_above_its_cadence():
    for name, (rel, key, limit) in {**fh.WATCH_FEEDS, **fh.OTHER_FEEDS}.items():
        assert rel.endswith("latest.json") and key and limit >= 360, name


def test_the_script_alerts_each_problem(tmp_path, monkeypatch):
    import scripts.check_feed_health as script
    import src.alerts as alerts
    from src import utils
    sent = []
    monkeypatch.setattr(alerts, "alert_feed_stale", lambda feed, problem, path: sent.append(feed) or True)
    assert script.main(["x", "watch"]) == 0
    assert set(sent) == set(fh.WATCH_FEEDS), "nothing was written in the sandbox, so every feed is missing"
    assert script.main(["x", "nonsense"]) == 2
    assert utils.DATA_DIR != tmp_path


def test_the_alert_routes_as_high(monkeypatch):
    import src.alerts as alerts
    subjects = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda k, h, s, b: subjects.append(s) or True)
    alerts.alert_feed_stale("roster", "last reading 13.0h ago (limit 12h)", "roster/latest.json")
    assert alerts._severity_of(subjects[0]) == "HIGH"


# --- fresh but blind ---------------------------------------------------------------
#
# A detector whose reads all fail, or whose parser stops understanding an
# endpoint, keeps writing `computed_at` on time. Staleness cannot see it.

def test_a_blind_reading_is_reported_only_after_it_has_lasted(tmp_path):
    feeds = {"shared agents": fh.OTHER_FEEDS["shared agents"]}
    _write(tmp_path, "agent_links/latest.json", {"computed_at": NOW.isoformat(),
                                                  "wallets_checked": 120, "agents_seen": 0,
                                                  "unreadable": 0})
    problems, since = fh.blind(feeds, tmp_path, {}, NOW)
    assert problems == [] and since == {"shared agents": NOW.isoformat()}, (
        "one blind run is a blip and must not wake anyone")

    later = NOW + timedelta(hours=fh.BLIND_HOURS)
    problems, since = fh.blind(feeds, tmp_path, since, later)
    assert [p["feed"] for p in problems] == ["shared agents"]
    assert "0 agents across 120 wallets" in problems[0]["problem"]
    assert since == {"shared agents": NOW.isoformat()}, "the clock must not restart while blind"


def test_a_feed_that_sees_again_restarts_the_clock(tmp_path):
    feeds = {"shared agents": fh.OTHER_FEEDS["shared agents"]}
    _write(tmp_path, "agent_links/latest.json", {"computed_at": NOW.isoformat(),
                                                  "wallets_checked": 120, "agents_seen": 214,
                                                  "unreadable": 0})
    problems, since = fh.blind(feeds, tmp_path, {"shared agents": "2026-01-01T00:00:00+00:00"}, NOW)
    assert problems == [] and since == {}


def test_each_blind_signal_names_what_it_saw():
    assert fh.BLIND_CHECKS["shared agents"]({"wallets_checked": 120, "unreadable": 60,
                                              "agents_seen": 5}) == "60 of 120 reads failed"
    assert fh.BLIND_CHECKS["HL account surface"]({"wallets_checked": 120, "unreadable": 0,
                                                   "subaccounts": {}}).startswith("0 sub-accounts")
    assert fh.BLIND_CHECKS["close watch"]({"watched": 3, "unreadable": ["a", "b", "c"]})
    assert fh.BLIND_CHECKS["close watch"]({"watched": 3, "unreadable": ["a"]}) is None
    assert fh.BLIND_CHECKS["X profiles"]({"accounts_watched": 2, "unreadable": ["a", "b"]})
    assert fh.BLIND_CHECKS["X profiles"]({"accounts_watched": 2, "unreadable": ["a"]}) is None
    assert "reads failing" in fh.BLIND_CHECKS["Circle flows"]({"error": "HTTPError: 403"})
    assert fh.BLIND_CHECKS["Circle flows"]({"blocks_read": 5_000, "deposits_read": 0,
                                             "withdrawals_read": 0}).startswith("0 Circle")
    # A short read with nothing in it is ordinary.
    assert fh.BLIND_CHECKS["Circle flows"]({"blocks_read": 600, "deposits_read": 0,
                                             "withdrawals_read": 0}) is None
    assert fh.BLIND_CHECKS["behavioural scan"]({"wallets_scanned": 0})
    assert fh.BLIND_CHECKS["amount correlation"]({"candidates_considered": 0})
    assert fh.BLIND_CHECKS["roster"]({"wallet_count": 0})
    assert fh.BLIND_CHECKS["dormancy handoff"]({"candidates_scored": 0})
    # Too few wallets for a zero to mean anything.
    assert fh.BLIND_CHECKS["shared agents"]({"wallets_checked": 3, "agents_seen": 0,
                                              "unreadable": 3}) is None


def test_every_blind_check_belongs_to_a_real_feed():
    assert set(fh.BLIND_CHECKS) <= set(fh.WATCH_FEEDS) | set(fh.OTHER_FEEDS)


def test_the_script_keeps_blind_state_per_group(tmp_path, monkeypatch):
    import scripts.check_feed_health as script
    import src.alerts as alerts
    from src import utils
    monkeypatch.setattr(alerts, "alert_feed_stale", lambda feed, problem, path: True)
    root = utils.DATA_DIR
    _write(root, "roster/latest.json", {"computed_at": datetime.now(UTC).isoformat(),
                                        "wallet_count": 0})
    assert script.main(["x", "other"]) == 0
    state = json.loads((root / "feed_health" / "other.json").read_text())
    assert list(state["blind_since"]) == ["roster"]
    assert not (root / "feed_health" / "watch.json").exists()


def test_the_boundary_feeds_have_blind_checks():
    assert fh.WATCH_FEEDS["boundary attribution"][0] == "boundary/latest.json"
    assert fh.OTHER_FEEDS["his perimeter"][0] == "perimeter/latest.json"
    assert fh.OTHER_FEEDS["funding provenance"][0] == "provenance/latest.json"
    b = fh.BLIND_CHECKS["boundary attribution"]
    assert b({"blocks_read": 50_000, "withdrawals_read": 0}).startswith("0 Bridge2")
    assert b({"blocks_read": 500, "withdrawals_read": 0}) is None
    assert "failing" in b({"read_error": "429", "withdrawals_read": 0})
    assert fh.BLIND_CHECKS["his perimeter"]({"counts": {}}) and \
        fh.BLIND_CHECKS["his perimeter"]({"counts": {"core": 3}}) is None
    p = fh.BLIND_CHECKS["funding provenance"]
    assert p({"attempted": 6, "resolved": 0}) and p({"attempted": 6, "resolved": 2}) is None


def test_provenance_is_blind_when_every_account_it_tried_must_be_retried():
    # A throttled host makes every record transient: fresh, "resolved", and blind.
    p = fh.BLIND_CHECKS["funding provenance"]
    assert "retry" in p({"attempted": 6, "resolved": 6, "retrying": 6})
    assert p({"attempted": 6, "resolved": 6, "retrying": 2}) is None


def test_the_transfer_graph_is_blind_when_it_walks_nothing():
    """2026-09-18 → 10-13: `ok`, 0 lookups, every run, while 2,232 wallets waited."""
    ledger = ["0x" + f"{i:040x}" for i in range(1, 60)]
    walked_nothing = {"health": {"expansion": {
        "status": "ok", "lookups": 0, "lookup_budget": 40,
        "frontier_eligible": 0, "expanded_ledger": ledger}}}
    reason = fh.BLIND_CHECKS["transfer graph"](walked_nothing)
    assert reason and reason.startswith("0 lookups with 59 wallets")
    assert "failed" in fh.BLIND_CHECKS["transfer graph"](
        {"health": {"expansion": {"status": "failed", "error": "Blockscout 403",
                                  "expanded_ledger": ledger, "lookup_budget": 40}}})
    # A walk that looked at something, a disabled walk, or a young graph is ordinary.
    assert fh.BLIND_CHECKS["transfer graph"]({"health": {"expansion": {
        "status": "partial", "lookups": 3, "lookup_budget": 40,
        "expanded_ledger": ledger}}}) is None
    assert fh.BLIND_CHECKS["transfer graph"]({"health": {"expansion": {
        "status": "disabled", "lookups": 0, "lookup_budget": 40,
        "expanded_ledger": ledger}}}) is None
    assert fh.BLIND_CHECKS["transfer graph"]({"health": {"expansion": {
        "status": "ok", "lookups": 0, "lookup_budget": 40,
        "expanded_ledger": ledger[:5]}}}) is None
    assert fh.OTHER_FEEDS["transfer graph"] == ("transfer_graph/latest.json", "computed_at", 720)


def test_the_graph_is_blind_when_its_activity_readings_all_fail():
    """2026-12-08: Blockscout's arbitrum/base/polygon hosts answered 403 to
    every reading, so nothing new was measured busy and the walk swept bots
    and contracts as people - and the graph's health said nothing about it."""
    check = fh.BLIND_CHECKS["transfer graph"]
    ok = {"status": "partial", "lookups": 3, "lookup_budget": 40}
    gated = {"health": {"expansion": {**ok, "activity_readings": {
        "asked": 40, "measured": 12, "lookups": 28, "failed": 28}}}}
    reason = check(gated)
    assert reason and "28 of 28" in reason and "activity" in reason
    # Half failing is blind; a few failures, or too few reads to judge, is not.
    assert check({"health": {"expansion": {**ok, "activity_readings": {
        "lookups": 20, "failed": 10}}}})
    assert check({"health": {"expansion": {**ok, "activity_readings": {
        "lookups": 28, "failed": 3}}}}) is None
    assert check({"health": {"expansion": {**ok, "activity_readings": {
        "lookups": 4, "failed": 4}}}}) is None
    assert check({"health": {"expansion": ok}}) is None


def test_a_blind_activity_reading_names_what_failed():
    doc = {"health": {"expansion": {"status": "partial", "activity_readings": {
        "lookups": 22, "failed": 12,
        "failed_sample": ["ethereum:0x493f461aead031cee2027f1b95370a692611acb9",
                          "ethereum:0xe24ba27551abe96ca401d39761ca2319ea14e3cb"]}}}}
    reason = fh.BLIND_CHECKS["transfer graph"](doc)
    assert "12 of 22" in reason and "ethereum:0x493f461a" in reason


def test_failed_activity_readings_are_blind_even_with_the_walk_disabled():
    gated = {"health": {"expansion": {"status": "disabled", "activity_readings": {
        "lookups": 30, "failed": 30}}}}
    assert "30 of 30" in fh.BLIND_CHECKS["transfer graph"](gated)


def test_gated_activity_without_a_safe_verdict_keeps_the_alarm():
    activity = {"lookups": 30, "failed": 2, "partial": 13, "partial_sample": ["ethereum:0xabc"]}
    doc = {"health": {"expansion": {"status": "partial", "activity_readings": activity}}}
    check = fh.BLIND_CHECKS["transfer graph"]
    reason = check(doc)
    assert "15 of 30" in reason and "13 inconclusive" in reason and "ethereum:0xabc" in reason
    activity["partial"] -= 1
    assert check(doc) is None


def test_bridge_destinations_are_blind_when_their_reads_fail():
    """2026-12-09: arbitrum.blockscout.com refused every read and Monad has no
    host, so his 15 newest Circle burns sat unreadable for two months while
    the step's output stayed fresh."""
    assert fh.OTHER_FEEDS["bridge destinations"] == (
        "bridge_destinations/latest.json", "computed_at", 720)
    check = fh.BLIND_CHECKS["bridge destinations"]
    reason = check({"transfers": 458, "decoded": 443, "unreadable": 15, "lookups_spent": 15})
    assert reason and "15 of 15" in reason
    assert check({"transfers": 458, "decoded": 456, "unreadable": 2, "lookups_spent": 15}) is None
    assert check({"transfers": 3, "unreadable": 3, "lookups_spent": 3}) is None  # too few to judge
    assert check({"transfers": 458, "decoded": 458, "lookups_spent": 0}) is None


def test_the_relay_and_solana_feeds_report_blindness():
    """2026-12-09: two new watch feeds. ~300 deposits an hour cross into
    Hyperliquid on Arbitrum, so a quarter hour with none read is blind."""
    assert fh._relays({"read_ok": True, "blocks_read": 14_400, "deposits_read": 305}) is None
    assert "0 deposits" in fh._relays({"read_ok": True, "blocks_read": 14_400, "deposits_read": 0})
    assert "reads failing" in fh._relays({"read_ok": False, "error": "no host answered"})
    assert fh._relays({"read_ok": True, "blocks_read": 100, "deposits_read": 0}) is None
    assert fh._solana({"wallets": [{"read_ok": True}, {"read_ok": False}]}) is None
    assert "every one of 2" in fh._solana({"wallets": [{"read_ok": False}, {"read_ok": False}]})
    assert "held unread" in fh._solana({"wallets": [{"read_ok": True}], "pending": [{}] * 5})


def test_the_hedge_match_is_blind_when_it_cannot_see_him_or_its_pools():
    assert fh.OTHER_FEEDS["hedge match"][0] == "hedge_match/latest.json"
    ok = {"read_ok": True, "pools": [{"read_ok": True}] * 4 + [{"read_ok": False}],
          "control_recall": {"expected": 3, "read": 3, "found": 3}}
    assert fh._hedge(ok) is None
    assert "reads failing" in fh._hedge({"read_ok": False, "error": "his book is unreadable"})
    assert "3 of 5" in fh._hedge({**ok, "pools": [{"read_ok": True}] * 2 + [{"read_ok": False}] * 3})
    lost = {**ok, "control_recall": {"expected": 3, "read": 2, "found": 0}}
    assert "his own" in fh._hedge(lost)
    # A control whose pool was not read is not a miss - but it is a part of the
    # matcher nobody can vouch for. Blindness pages only after BLIND_HOURS of
    # it, so one run that did not reach a pool never pages, and a pool that
    # stays unread does (2026-12-11: UNI unread on the first two runs, which
    # the half-the-pools rule would never have reported).
    unread = fh._hedge({**ok, "control_recall": {"expected": 3, "read": 2, "found": 2}})
    assert unread and "1 of 3" in unread and "unread" in unread and "his own" not in unread


def test_the_base_watch_is_blind_when_it_cannot_read_or_falls_behind():
    """The tip is written by watch.yml (checked from trace), the history by
    tape.yml (checked from watch): each in the group its writer is not."""
    assert fh.WATCH_FEEDS["Base tip"][0] == "base/latest.json"
    assert fh.OTHER_FEEDS["Base history"][0] == "base_history/latest.json"
    tip = {"read_ok": True, "lag_seconds": 40}
    assert fh._base_tip(tip) is None
    assert "reads failing" in fh._base_tip({"read_ok": False, "error": "sqd stream answered 503"})
    assert "behind" in fh._base_tip({**tip, "lag_seconds": 3 * 3600})
    assert fh._base_tip({**tip, "lag_seconds": None}) is None
    history = {"read_ok": True, "complete": False, "blocks_read": 70_000}
    assert fh._base_history(history) is None
    assert fh._base_history({**history, "complete": True, "blocks_read": 0}) is None
    assert "nothing" in fh._base_history({**history, "blocks_read": 0})
    assert "reads failing" in fh._base_history({"read_ok": False, "error": "head unreadable: 503"})
    # A backlog read against an archive that answers 529 ~70% of the time can end
    # on an overload streak after real progress (2026-12-12: 43,812 blocks, 09-28
    # -> 10-06, then "sqd overloaded 16 times in a row"). Progress is not
    # blindness; a run that read nothing still is, whatever it says.
    progressed = {"read_ok": False, "error": "sqd overloaded 16 times in a row; cursor held",
                  "complete": False, "blocks_read": 43_812}
    assert fh._base_history(progressed) is None
    assert "reads failing" in fh._base_history({**progressed, "blocks_read": 0})


def test_the_gcr_tripwire_is_blind_when_its_halves_cannot_read():
    """Its bridge half answered 403 for every address from 2026-10-06 and said
    so only in a file nobody read; the reading kept its timestamp fresh."""
    assert fh.OTHER_FEEDS["GCR tripwire"] == ("gcr_wallets/latest.json", "computed_at", 4_320)
    ok = {"watched": 4, "unreadable": [], "deposit_reads": {"total": 6, "unreadable": 1}}
    assert fh._gcr(ok) is None
    hl = {**ok, "unreadable": [{"address": f"0x{i}", "why": "Hyperliquid read failed"} for i in range(2)]}
    assert "2 of 4" in fh._gcr(hl)
    pool = {**ok, "unreadable": [{"address": None, "why": "Bridge2 deposit pool is 80h old"}]}
    assert "Bridge2" in fh._gcr(pool)
    deps = {**ok, "deposit_reads": {"total": 6, "unreadable": 3}}
    assert "3 of 6" in fh._gcr(deps)
