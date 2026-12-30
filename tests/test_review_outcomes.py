from datetime import UTC, datetime, timedelta

from scripts import check_identity as ci
from src import review_outcomes as outcome

T = datetime(2026, 12, 9, 15, tzinfo=UTC)
MS = int(T.timestamp() * 1000)
A, B, C = ("0x" + c * 40 for c in "abc")
CONFIG = {"target_wallet": A}
ORDER = {"oid": 42, "hash": "0x" + "af" * 32, "time_ms": MS - 5000}
TAPE = {"computed_at": T.isoformat(), "leads": [{"wallet": C, "last": ORDER}, {"wallet": B, "last": ORDER}]}
LEAD = {"wallet": B, "credit_ms": MS-2000, "research_only": True, "anchor": A,
        "relation": "anchor_payment", "parent_event_ids": ["burn", "payment", "wire"],
        "credits": [{"wallet": B, "credit_ms": MS-2000, "ledger_hash": ORDER["hash"]}]}
ROUTES = {"computed_at_ms": MS-1500, "circle_review": {"leads": [LEAD]}}


def test_confirmed_credit_reopens_and_combines_with_new_order_only_once():
    previous = {B: {"role": "missing", "role_attempted_at": (T - timedelta(seconds=3)).isoformat()}}
    rows = ci.investigation_queue(TAPE, {}, previous, {}, CONFIG, T, routes=ROUTES)
    assert [r["wallet"] for r in rows] == [B, C]
    assert rows[0]["reopened"] and "circle_refs" in rows[0] and "order" in rows[0]
    previous[B]["role_attempted_at"] = T.isoformat()
    assert not ci.investigation_queue({}, {}, previous, {}, CONFIG, T, routes=ROUTES)[0]["due"]
    assert not ci.investigation_queue({}, {}, {}, {}, CONFIG, T + timedelta(days=1), routes=ROUTES)
    for change in [{"anchor": C}, {"credits": []}, {"credit_ms": MS+2}, {"research_only": False}]:
        route = dict(ROUTES, circle_review={"leads": [{**LEAD, **change}]})
        assert not ci.investigation_queue({}, {}, {}, {}, CONFIG, T, routes=route)
    trace = {"computed_at": T.isoformat(), "counterparty_review": {
        "inquiries": [{"activity_conflicts": [{"address": B}]}]}}
    assert not ci.investigation_queue({}, trace, {}, {}, CONFIG, T, routes=ROUTES)


def observe(previous=None, rank=(), t=0, identities=None, rulings=None):
    return outcome.observe(previous or {}, rank, identities or {}, rulings or {},
                           ranked_at=T + timedelta(seconds=t), completed_at=T + timedelta(seconds=t+1),
                           routes=ROUTES, tape=TAPE, trace={})


def test_first_rank_never_rewritten_by_future_evidence_or_backdated_ruling():
    ranking = ci.investigation_queue(TAPE, {}, {}, {}, CONFIG, T)
    first = observe(rank=ranking)
    attempt = (T + timedelta(seconds=2)).isoformat()
    role = {B: {"role_attempted_at": attempt, "role_checked_at": attempt, "role": "user"}}
    second = observe(first, ci.investigation_queue(TAPE, {}, {}, {}, CONFIG, T, routes=ROUTES), 2, role)
    assert "circle" not in first["rows"][B]["families"]
    assert second["rows"][B]["rank"] == first["rows"][B]["rank"]
    assert second["rows"][B]["families"]["circle"]["ranked_ms"] == MS+2000
    verdict = {B: {"at": (T + timedelta(seconds=4)).isoformat(), "verdict": "him"}}
    last = observe(second, t=8, rulings=verdict)
    assert outcome.evaluate(last, as_of_ms=MS+1000)["all"]["role_checks"] == 0
    assert outcome.evaluate(last, as_of_ms=MS+8000)["all"]["unresolved"] == 2
    result = outcome.evaluate(last)
    assert result["present_at_first_rank"]["circle"]["wallets"] == 0
    assert result["all"]["median_ms_to_role"] == 2000
    assert result["all"]["median_ms_before_positive_decision"] == 4000
    assert result["all"]["unresolved"] == result["all"]["him"] == 1
    verdict[B]["verdict"] = "not_him"
    changed = observe(last, t=12, rulings=verdict)
    assert outcome.evaluate(changed)["all"]["reversed"] == 1
    assert outcome.evaluate(changed, as_of_ms=MS+9000)["all"]["him"] == 1


def test_no_prior_labels_or_stale_reads_and_bounded_retention(monkeypatch):
    ranking = ci.investigation_queue(TAPE, {}, {}, {}, CONFIG, T)
    failed = {B: {"role": "agent", "role_attempted_at": T.isoformat(),
                  "role_checked_at": (T - timedelta(days=1)).isoformat(), "role_error": "busy"}}
    monkeypatch.setattr(outcome, "LIMIT", 1)
    result = observe(rank=ranking, identities=failed, rulings={B: {"at": T.isoformat(), "verdict": "him"}})
    assert result["dropped"] == 1 and len(result["rows"]) == 1
    assert result["rows"][B]["first_attempt_ms"] == MS
    assert "first_role" not in result["rows"][B]
    assert result["days"]["2026-12-09"] == {"orders": 1, "circle": 1, "runs": 1, "with_leads": 1}
    assert outcome.evaluate(result)["all"]["unresolved"] == 1
