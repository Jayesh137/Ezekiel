"""Offline controls for the bounded userRole sweep."""

from datetime import UTC, datetime, timedelta

import pytest

from scripts import check_identity as ci
from src import alerts, hl_identity

NOW = datetime(2026, 12, 9, 19, tzinfo=UTC)


def addr(n):
    return "0x" + format(n, "040x")


def previous(days=9, **extra):
    return {"address": addr(1), "checked_at": (NOW - timedelta(days=days)).isoformat(),
            "read_ok": True, "total_value": 5, "master": addr(2), "role": "subAccount", **extra}


def test_due_balances_cold_and_overdue_even_with_new_urgent_arrivals():
    old = [addr(i) for i in range(1, 41)]
    cold = [addr(i) for i in range(42, 82)]
    identities = {w: previous(8 + i) for i, w in enumerate(old)}
    pending = cold
    chosen = set()
    for tick in range(8):
        urgent = [addr(1000 + tick * 100 + i) for i in range(25)]
        due, pending = ci.select_due(urgent + old + cold, identities, NOW, pending)
        assert len(due) == len(set(due)) == 15
        assert due[:3] == urgent[:3]
        if not tick:
            assert old[-1] in due and cold[0] in due
        for w in due:
            identities[w] = previous(0)
        chosen.update(due)
    assert set(old + cold) <= chosen


def test_recent_order_reopens_missing_role_and_combined_evidence_wins_one_slot():
    anchor, both, other, paid, excluded, service, busy = (addr(i) for i in range(1, 8))
    config = {"target_wallet": anchor, "casebook_rulings": {excluded: {"verdict": "not_him"}},
              "known_service_addresses": [service]}
    stamp = int(NOW.timestamp() * 1000)

    def order(w, age=10):
        return {"wallet": w, "last": {"time_ms": stamp-age, "oid": 42, "hash": "0x" + "a"*64}}

    def payment(w, **kw):
        return {"wallet": w, "anchors": [anchor], "research_only": True, "needs_refresh": [],
                "payment_check": "direct", "parent_event_ids": ["one", "two"], **kw}

    trace = {"computed_at": NOW.isoformat(), "counterparty_review": {
        "inquiries": [payment(both), payment(paid), payment(busy, activity_conflicts=[{"address": busy}]),
                      payment(addr(9), needs_refresh=[addr(9)]), payment(addr(10), payment_check="pending")]}}
    tape = {"computed_at": NOW.isoformat(), "leads": [
        order(other), order(both, 500), order(excluded), order(service), order(busy), order(anchor),
        order(addr(8), 86_400_001), order(addr(11), -1), order(addr(12))]}
    cache = {both: previous(1, role="missing")}
    leads = ci.investigation_queue(tape, trace, cache, {addr(12): ci.TIER_INFRASTRUCTURE}, config, NOW)
    assert [r["wallet"] for r in leads] == [both, other, paid]
    assert leads[0]["reopened"] and leads[0]["payment_refs"] and leads[0]["order"]
    assert ci.select_due([both], cache, NOW, reopened=[both])[0] == [both]
    cache[both]["role_attempted_at"] = NOW.isoformat()
    assert not ci.investigation_queue(tape, trace, cache, {}, config, NOW)[-1]["due"]
    assert not ci.investigation_queue(tape, trace, cache, {}, config, NOW + timedelta(days=2))


@pytest.mark.parametrize("payload", [{}, None, {"role": "agent"}, {"role": "unfamiliar"},
                                    {"role": "subAccount", "data": {"master": 23}},
                                    {"role": "subAccount", "data": {"master": addr(1)}}])
def test_bad_role_preserves_previous_observation_without_restamping(monkeypatch, payload):
    monkeypatch.setattr(ci, "hl_read", lambda body: {"ok": True, "data": payload})
    result = ci.refresh(addr(1), previous(), hl_identity.ROLE)
    assert not result["read_ok"]
    assert result["role"] == "subAccount" and result["master"] == addr(2)
    assert result["role_checked_at"] == previous()["checked_at"]
    assert result["role_error"] and result["total_value"] == 5


def test_failed_role_is_retryable_and_valid_missing_clears_link(monkeypatch):
    monkeypatch.setattr(ci, "hl_read", lambda body: {"ok": False, "data": None, "error": "429"})
    bad = ci.refresh(addr(1), previous(), hl_identity.ROLE)
    now = datetime.fromisoformat(bad["role_attempted_at"])
    assert not ci._stale(bad, now)
    assert ci._stale(bad, now + timedelta(hours=12))
    monkeypatch.setattr(ci, "hl_read", lambda body: {"ok": True, "data": {"role": "missing"}})
    good = ci.refresh(addr(1), bad, hl_identity.ROLE)
    assert good["read_ok"] and good["role"] == "missing"
    assert not good.get("master") and not good.get("role_error")


def test_partial_context_does_not_overwrite_good_portfolio_or_role(monkeypatch):
    answers = {"webData2": {"agentAddress": addr(3)}, "userFees": {"stakingLink": None},
               "delegations": [], "portfolio": {}}
    monkeypatch.setattr(ci, "hl_read", lambda body: {"ok": True, "data": answers[body["type"]]})
    row = ci.refresh(addr(1), previous(), hl_identity.PROFILE)
    assert row["master"] == addr(2) and row["total_value"] == 5
    assert row["agent_address"] == addr(3)
    assert not row["read_ok"] and "portfolio" in row["profile_errors"][0]
    assert row["checked_at"] == previous()["checked_at"]


def test_query_bound_staking_link_both_directions_and_pending_request(monkeypatch):
    # The documented userFees response returns only the *other* address.
    trading, staking = addr(1), addr(2)
    expected = {"staking_user": staking, "trading_user": trading}
    fees = {"stakingLink": {"type": "tradingUser", "stakingUser": staking}}
    assert hl_identity.parse_staking_link(fees, trading) == expected
    assert hl_identity.parse_staking_link(fees, staking) is None
    assert hl_identity.parse_staking_link(fees) is None
    reverse = {"stakingLink": {"type": "stakingUser", "tradingUser": trading}}
    assert hl_identity.parse_staking_link(reverse, staking) == expected
    forged = {"stakingLink": {**fees["stakingLink"], "tradingUser": addr(3)}}
    assert hl_identity.parse_staking_link(forged, trading) is None
    answers = {"webData2": {"agentAddress": None}, "userFees": fees,
               "delegations": [], "portfolio": []}
    monkeypatch.setattr(ci, "hl_read", lambda body: {"ok": True, "data": answers[body["type"]]})
    row = ci.refresh(trading, {}, hl_identity.PROFILE)
    assert row["read_ok"] and row["staking_link"] == expected
    assert hl_identity.explicit_links({trading: row}, {staking})[0]["kind"] == "staking_link"
    fees["stakingLink"]["type"] = "requested"
    pending = ci.refresh(trading, {}, hl_identity.PROFILE)
    assert pending["read_ok"] and pending["staking_link"] is None
    assert not hl_identity.explicit_links({trading: pending}, {staking})


def test_offline_rotation_reaches_tail_and_keeps_shape():
    from scripts.replay_role_discovery import simulate
    wallets = [addr(i) for i in range(1, 26)]
    rows = {w: previous(10) for w in wallets[:15]}
    baseline = simulate(wallets, rows, NOW, fair=False, runs=1)[1]
    fair = simulate(wallets, rows, NOW, fair=True, runs=1)[1]
    assert baseline["unique"] == fair["unique"] == 15
    assert baseline["first_reads"] == 0 < fair["first_reads"]


def test_reverse_review_only_for_anchor_or_eligible_child_and_no_expansion_from_parent():
    identities = {addr(1): previous(2), addr(2): previous(2, master=addr(3)),
                  addr(4): previous(3, role="agent", owner=addr(5), master=None),
                  addr(6): previous(10), addr(7): previous(3, role_error="429"),
                  addr(8): previous(1), addr(9): previous(1)}
    roster = {addr(i): "WATCH" for i in (1, 4, 6, 7, 8, 9)}
    roster[addr(9)] = "INFRASTRUCTURE"
    report = ci.role_review(identities, roster, {"target_wallet": addr(10)},
                            {addr(8): {"master": addr(11)}}, NOW)
    rows = {r["address"]: r for r in report["rows"]}
    assert set(rows) == {addr(1), addr(4), addr(6), addr(7), addr(8)}
    assert rows[addr(6)]["status"] == "stale"
    assert rows[addr(7)]["status"] == "unreadable"
    assert rows[addr(8)]["status"] == "conflict"
    assert rows[addr(4)]["kind"] == "agent"
    assert all(row["confirms_owner"] is False for row in rows.values())
    assert report["follow_up"] == [addr(5)]
    assert not hl_identity.explicit_links(identities, {addr(10)})


def test_roles_fit_before_profile_backlog_and_profiles_rotate(monkeypatch):
    from src.hl_budget import ReadBudget
    t = [0.0]
    budget = ReadBudget(ci.READ_SECONDS, ci.WEIGHT_PER_MINUTE, clock=lambda: t[0],
                        sleep=lambda s: t.__setitem__(0, t[0] + s))
    core, todo = [addr(i) for i in range(1, 17)], [addr(i) for i in range(17, 32)]
    seen = []
    answers = {"userRole": {"role": "user"}, "webData2": {"agentAddress": None},
               "userFees": {"stakingLink": None}, "delegations": [], "portfolio": []}

    def fake(body):
        assert budget.before(body)
        seen.append(body["type"])
        return {"ok": True, "data": answers[body["type"]]}

    monkeypatch.setattr(ci, "hl_read", fake)
    rows = {addr(32): previous(10, role_checked_at=NOW.isoformat())}
    stats = ci.run_batch(rows, core, todo, [*todo, addr(32)], budget)
    assert seen[:31] == ["userRole"] * 31
    assert stats["roles_attempted"] == 31 and stats["profiles_deferred"] > 0
    assert budget.weight <= 2800
    assert rows[addr(32)]["checked_at"] != previous()["checked_at"]


def test_operator_alerts_describe_limits(monkeypatch):
    messages = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda *args: messages.append(args[-1]))
    alerts.alert_shared_agent(addr(1), [addr(2), addr(3)])
    alerts.alert_new_target_agent(addr(2), {"address": addr(1)})
    alerts.alert_explicit_link("agent_reused", addr(1), addr(2), "reused")
    alerts.alert_foreign_destination(addr(2), "approveAgent", addr(1), None, None, None)
    alerts.alert_target_gained_agent(addr(1), None)
    assert len(messages) == 5
    for body in messages:
        assert "ownership" in body.lower()
        assert "same person" not in body.lower()
