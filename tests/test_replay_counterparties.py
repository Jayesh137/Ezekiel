"""A frozen replay cannot consult later enrollments, custody labels or activity."""
import json
from datetime import UTC, datetime

from scripts import replay_counterparties as rp

A, X, W, T = ("0x" + k * 40 for k in "abcd")
DAY = 86400
NOW = 10 * DAY


def write(root, path, value):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value), encoding="utf8")


def event(a, b, n):
    h = f"0x{n:064x}"
    return {"id": f"ethereum:{h}:erc20:1", "tx_hash": h, "src": a, "dst": b,
            "amount": 2_000_000.0, "amount_usd": 2_000_000.0, "kind": "erc20",
            "token_address": T, "asset": "USDC", "chain": "ethereum", "ts": n * DAY}


def frozen(folder):
    write(folder, "config.json", {"target_wallet": A, "known_self_wallets": []})
    write(folder, "data/state/transfer_cursors.json", {f"ethereum:{X}:erc20": 1})
    write(folder, "data/transfers/ethereum/1970-01-09.json",
          [event(A, X, 1), event(X, A, 2), event(X, W, 3), event(W, X, 4)])
    reading = {"txs": 20, "is_contract": False, "checked_at": datetime.fromtimestamp(NOW, UTC).isoformat()}
    write(folder, "data/labels/address_activity.json", {"ethereum:" + a: reading for a in (X, W)})
    write(folder, "data/labels/token_contracts.json", {
        "tokens": [{"chain": "ethereum", "symbol": "USDC", "contract": T}]})


def test_later_labels_score_a_completed_search_and_dated_records_are_strict(tmp_path):
    frozen(tmp_path)
    before = rp.evaluate(tmp_path, NOW)
    assert before["anchors"] == [A]
    assert [w["wallet"] for w in before["review"]["findings"]] == [W]
    assert before["queries"] == {"classify": 0, "hl": 0, "l1": 0}
    later = {"known_self_wallets": [X, W], "casebook_rulings": {
        w: {"verdict": "him", "at": datetime.fromtimestamp(NOW+60, UTC).isoformat()} for w in (X, W)}}
    scores = rp.score(before, later, NOW)
    assert scores == {"later_enrollments": 2, "material_direct": 1, "additional_review": 1,
                      "combined": 2, "unrecovered": 0}
    assert not rp.evaluate(tmp_path, 3 * DAY)["review"]["findings"]
    write(tmp_path, "data/labels/token_contracts.json", {"tokens": []})
    assert not rp.evaluate(tmp_path, NOW)["review"]["findings"]


def test_a_different_or_missing_history_is_never_scored_as_a_negative(tmp_path):
    import pytest
    frozen(tmp_path)
    write(tmp_path, "data/transfers/ethereum/1970-01-10.json", {})
    with pytest.raises(ValueError, match="unreadable"):
        rp.evaluate(tmp_path, NOW)


def test_previous_visibility_is_measured_after_search_and_never_called_first_discovery(tmp_path):
    frozen(tmp_path)
    write(tmp_path, "data/roster/latest.json", {"wallets": [{"wallet": W, "tier": "WATCH"}]})
    write(tmp_path, "data/trace/registry/dd.json", {X: {"class": "unknown", "first_seen": "1970-01-02"}})
    current = {"known_self_wallets": [X, W], "casebook_rulings": {
        w: {"verdict": "him", "at": datetime.fromtimestamp(NOW+60, UTC).isoformat()} for w in (X, W)}}
    report = rp.evaluate(tmp_path, NOW)
    prior = rp.visibility(tmp_path, report, current, NOW)
    assert prior["in_roster"] == 1 and prior["in_trace"] == 1
    assert prior["retrieved_absent_from_both"] == 0
    # X returned its entire balance to A before paying W.
    assert prior["review"][W] == {"tier": "WATCH", "in_trace": False, "ordered_downstream": False}
    assert report["review"] == report["stable_only"]
