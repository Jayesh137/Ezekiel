"""The two entry rails must compete for the same underlying exit."""

import json

from src import correlator
from src.boundary import gaps
from tests.test_correlator_pools import T, _wire_pools

A, B, C = ("0x" + x * 40 for x in "abc")


def credit(account, amount, ref="one", ts=1_002_000):
    return {"wallet": account, "amount": amount, "ts": ts, "hash": ref}


def test_one_exit_cannot_nominate_both_a_bridge_and_a_circle_credit(tmp_path, monkeypatch):
    alerts = _wire_pools(monkeypatch, tmp_path, bridge=([credit(A, 1_230_000)], None),
                         cctp=([credit(B, 1_234_567, "two")], None))
    result = correlator.run_correlation()
    hit, = result["matches"]
    assert hit["wallet"] == B and hit["via"] == "cctp"
    assert hit["ambiguous"] and hit["research_only"] and not alerts
    alt, = hit["alternatives"]
    assert alt["wallet"] == A and alt["via"] == "bridge" and alt["deposit_ref"] == "one"
    assert result["pools"]["bridge"]["candidates_considered"] == 1
    assert hit["ownership"] == "unverified"


def test_two_distinct_instructions_can_both_survive(tmp_path, monkeypatch):
    _wire_pools(monkeypatch, tmp_path, bridge=([credit(A, 1_230_000)], None),
                cctp=([credit(B, 2_000_000, "two")], None))
    monkeypatch.setattr(correlator, "collect_target_exits", lambda *_: [
        {"ts": 1_000_000, "amount": 1_230_000, "ref": "first"},
        {"ts": 1_000_000, "amount": 2_000_000, "ref": "second"}])
    result = correlator.run_correlation()
    assert {m["wallet"] for m in result["matches"]} == {A, B}
    assert all(not m.get("research_only") for m in result["matches"])


def test_reread_single_pool_never_counts_saved_observation_twice(tmp_path, monkeypatch):
    stored = {"pools": {"bridge": {"candidates_considered": 10, "computed_at": "earlier",
                                   "matches": [{"wallet": A, "confidence": 0.62, "via": "bridge",
                                                "exit_ref": "0xexit", "deposit_ref": "old"}]}}}
    alerts = _wire_pools(monkeypatch, tmp_path, stored=stored, bridge=([], None),
                         cctp=([credit(B, 1_234_567, "two")], None))
    doc = correlator.run_correlation(pools=("cctp",))
    assert doc["pools"]["bridge"] == stored["pools"]["bridge"]
    row, = doc["matches"]
    assert row["research_only"] and row["ambiguous"] and not alerts
    assert row["alternatives"][0]["wallet"] == A


def test_known_accounts_are_removed_before_assignment_and_review_is_neutral(tmp_path, monkeypatch):
    alerts = _wire_pools(monkeypatch, tmp_path,
                         bridge=([credit(T, 1_234_567), credit(B, 1_234_566, "p2")], None),
                         cctp=([], None))
    monkeypatch.setattr(correlator, "collect_target_exits", lambda *_: [
        {"ts": 1_000_000, "amount": 1_234_567, "id": "exit1", "ref": "tx-1",
         "possible_return": {"ts": 1_003_000, "ref": "other", "amount": 1_234_567}}])
    doc = correlator.run_correlation()
    row, = doc["matches"]
    assert row["wallet"] == B and row["possible_return"]["ref"] == "other"
    assert row["research_only"] and not alerts
    from src import roster, transfer_graph
    from src.casebook import extract
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    monkeypatch.setattr(transfer_graph, "DATA_DIR", tmp_path)
    assert not transfer_graph._load_correlations()
    target, = [r for r in roster.build_roster({"target_wallet": T})["wallets"] if r["wallet"] == B]
    assert target["vectors"] == []
    items, _ = extract.extract_items(target, {"target_wallet": T})
    assert [i["kind"] for i in items] == ["correlation_context"]
    assert not extract.supporting(items[0])


def test_service_evidence_overrides_apparent_person(tmp_path, monkeypatch):
    monkeypatch.setattr(correlator, "DATA_DIR", tmp_path)
    (tmp_path / "trace").mkdir()
    (tmp_path / "trace/latest.json").write_text(json.dumps(
        {"boundaries": [{"address": C, "class": "service"}]}))
    classify = correlator._destination_classifier({})
    assert classify(C, "ethereum") == "service"
    from src.boundary.perimeter import Index
    ex, = gaps.exits([{"amount": 1e6, "destination": C, "ts": 1_000, "source": "l1_outbound"}],
                     index=Index(None), classify_destination=classify, min_amount=1e5)
    assert ex["gap"] == "shared_service" and ex["research_only"]


def test_bridge_cursor_errors_and_invalid_rows_stay_visible(tmp_path, monkeypatch):
    from tests.test_correlator_gaps import _pool
    monkeypatch.setattr(correlator, "DATA_DIR", tmp_path)
    now = int(correlator.time.time())
    _pool(tmp_path, 1, [credit(A, 1e6, ts=now - 60), credit(B, "NaN", ts=now - 40),
                        credit(C, 1e6, ts=now + 600)])
    path = tmp_path / "provenance/bridge_deposits.json"
    doc = json.loads(path.read_text())
    path.write_text(json.dumps({**doc, "read_error": "log timeout"}))
    entries, issue = correlator.bridge_pool_from_file(14, 100_000)
    assert [e["wallet"] for e in entries] == [A] and "log timeout" in issue
    path.write_text(json.dumps({**doc, "deposits": {}}))
    assert correlator.bridge_pool_from_file(14, 100_000)[1]
