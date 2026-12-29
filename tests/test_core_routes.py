"""Real Dec 5 HyperEVM events. The contract and ledger must agree."""
import json
from pathlib import Path

import pytest

from scripts import check_circle_flows as watch
from src import circle_flows as cf
from src.trace import hl_ledger

FIXTURE = Path(__file__).parent / "fixtures/rotation/settlement.json"


def sample():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def bind(logs):
    from src import core_routes
    return core_routes.bind([r for log in logs if (r := watch.decode_timed(log))], logs)


def test_core_events_recover_withdrawers_without_reading_a_shared_ledger(monkeypatch):
    doc = sample()
    rows = bind(doc["hyperevm"])
    anchor = doc["meta"]["a"]
    withdrawals = [r for r in rows if r["direction"] == "out"]
    assert len(rows) == 6 and len(withdrawals) == 3
    assert {r["hl_account"] for r in withdrawals} == {anchor}
    exits = hl_ledger.exits(doc["ledger"], anchor)
    assert [e["nonce"] for e in exits] == [1796481295610, 1796481657020, 1796483031329]
    assert [e["nonce"] for e in exits] == [r["core_nonce"] for r in withdrawals]
    assert all(r["hl_account_basis"] == "core_event" and r["core_event_id"] != r["event_id"]
               for r in withdrawals)
    assert [r["amount_usd"] for r in withdrawals] == [4e6, 6e6, 4.5e6]
    assert all(r["protocol_message_id"] is None for r in withdrawals)
    monkeypatch.setattr(watch, "system_sends_since", lambda **kw: pytest.fail("redundant ledger"))
    result, pending = watch.resolve_forwarded(rows, [], his_accounts={anchor})
    assert len(result) == 6 and not pending


def test_mint_and_forward_confirmation_separates_six_and_eight_decimal_units():
    doc = sample()
    credits = [r for r in bind(doc["hyperevm"]) if r["direction"] == "in"]
    assert all(r["core_event"] == "send_asset" and r["hl_account"] == doc["meta"]["b"]
               for r in credits)
    assert [r["core_usd"] for r in credits] == [299999.8, 9699999.4, 4499999.6]
    assert [r["fee_usd"] for r in credits] == [0.2, 0.2, 0.2]
    assert all(r["forward_event_id"] and not r["credit_confirmed"] for r in credits)
    spot, = bind(doc["spot"])
    assert spot["core_event"] == "spot_transfer"
    assert spot["core_usd"] == pytest.approx(spot["amount_usd"] - spot["fee_usd"])


def test_a_contradicted_or_ambiguous_event_cannot_be_rescued_by_a_time_match(monkeypatch):
    doc = sample()
    sent, core = doc["hyperevm"][:2]
    assert sent["topics"][0] == cf.TOPIC_MESSAGE_SENT
    wrong = "0x" + "0" * 24 + "f1" * 20
    variants = [
        [sent, {**core, "topics": [core["topics"][0], wrong, *core["topics"][2:]]}],
        [sent, {**core, "topics": [*core["topics"][:3], "0x" + "0" * 64]}],
        [sent, {**core, "data": "0x" + "0" * 64 + core["data"][66:]}],
        [sent, core, {**core, "logIndex": "0x42"}],
        [sent, core, {**sent, "logIndex": "0x43"}],
    ]
    monkeypatch.setattr(watch, "system_sends_since", lambda **kw: pytest.fail("conflict overwritten"))
    for logs in variants:
        rows = bind(logs)
        judged, pending = watch.resolve_forwarded(rows, [])
        assert not pending and judged
        assert all(not r["hl_account"] and r["hl_account_basis"] == "core_conflict" for r in judged)


def test_wrong_emitter_removed_wrong_transaction_or_malformed_topic_cannot_bind():
    doc = sample()
    sent, core = doc["hyperevm"][:2]
    for change in ({"address": doc["meta"]["a"]}, {"removed": True},
                   {"transactionHash": "0x" + "a" * 64}, {"topics": core["topics"][:2]}):
        row, = bind([sent, {**core, **change}])
        assert not row.get("core_event_id")
    for change in ({"removed": True}, {"address": doc["meta"]["b"]}):
        assert cf.decode({**sent, **change}) is None
    incoming = next(r for r in doc["hyperevm"] if r["topics"][0] == cf.TOPIC_MESSAGE_RECEIVED)
    assert cf.decode({**incoming, "removed": True}) is None
    assert cf.decode({**incoming, "address": doc["meta"]["a"]}) is None


def test_sqd_filters_both_events_in_one_request_and_tracks_coverage():
    doc = sample()
    by_height = {}
    for r in doc["hyperevm"]:
        height = int(r["blockNumber"], 16)
        b = by_height.setdefault(height, {"header": {"number": height, "timestamp": int(r["timeStamp"], 16)},
                                          "logs": []})
        b["logs"].append({**r, "logIndex": int(r["logIndex"], 16)})
    head = max(by_height)
    asked = []

    class Response:
        status_code = 200
        text = "\n".join(json.dumps(b) for b in by_height.values())

        def json(self):
            return {"number": head}

    def post(url, body):
        asked.append(body)
        return Response()

    rows, stats = watch.walk_sqd({"last_block": min(by_height) - 1}, get=lambda _: Response(), post=post)
    assert len(asked) == 1 and cf.FORWARDER in str(asked[0]["logs"])
    assert len(rows) == 6 and stats["core_events"] == 6 and not stats["core_conflicts"]
    assert stats["last_block"] == head
