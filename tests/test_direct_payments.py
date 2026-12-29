"""Archived public transaction/receipt pairs and adversarial changes to one field."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

from src.trace import direct_payments as dp

FIXTURE = Path(__file__).parent / "fixtures/rotation/ethereum_payments.json"
NOW = 1797899000


def all_payments():
    return json.loads(FIXTURE.read_text(encoding="utf8"))["payments"]


def payments():
    return {h: d for h, d in all_payments().items() if d["event"].get("kind") != "native"}


def test_every_frozen_payment_is_a_direct_single_log_call_with_a_real_position():
    observations = payments()
    assert len(observations) == 11
    for doc in observations.values():
        event = doc["event"]
        assert event["id"].endswith(":erc20:0")
        result = dp.verify(event, doc)
        assert result["status"] == "direct" and result["log_index"] > 0
        assert result["block_hash"] == doc["tx"]["blockHash"]
    usds = next(d for d in observations.values() if d["event"]["asset"] == "USDS")
    assert dp.verify(usds["event"], usds)["raw_value"] == "747127759340635078204008"


@pytest.mark.parametrize("field", [
    "from", "to", "hash", "chainId", "input", "value", "status", "blockHash",
    "blockNumber", "transactionIndex", "removed", "topics", "data", "logIndex", "duplicate",
    "amount", "log_index", "raw_value", "ts",
])
def test_tampered_or_indirect_legs_never_pass_as_direct(field):
    doc = next(iter(payments().values()))
    e = doc["event"]
    tx, receipt = doc["tx"], doc["receipt"]
    log = receipt["logs"][0]
    if field in ("amount", "log_index", "raw_value", "ts"):
        e[field] = 9999
    elif field in tx:
        tx[field] = "0x1234"
    elif field == "status":
        receipt[field] = "0x0"
    elif field == "duplicate":
        receipt["logs"].append(log)
    elif field == "removed":
        log["removed"] = True
    else:
        log[field] = None
    assert dp.verify(e, doc)["status"] != "direct"


def test_partial_progress_reuse_stale_evidence_and_no_calls_in_offline_mode():
    observations, calls = payments(), []

    def fetch(txs):
        calls.append(txs)
        return {tx: observations[tx] for tx in txs}

    def make():
        return {"findings": [{"chain": "ethereum", "evidence": [deepcopy(d["event"])
                                                               for d in observations.values()]}]}

    previous = {}
    for i in range(3):
        report = make()
        dp.attach(report, previous, NOW + i, fetch=fetch)
        assert len(calls) == i + 1 and len(calls[-1]) <= 4
        previous = report
    assert sum(map(len, calls)) == 11
    assert report["findings"][0]["payment_check"] == "direct"
    next_report = make()
    dp.attach(next_report, report, NOW + 30, fetch=fetch)
    assert len(calls) == 3
    assert next_report == report
    revised = make()
    revised["findings"][0]["evidence"][0]["amount"] += 10
    dp.attach(revised, report, NOW + 32)
    assert revised["findings"][0]["payment_check"] == "pending"
    dp.attach(revised, report, NOW + 33, fetch=fetch)
    assert revised["findings"][0]["payment_check"] == "disputed"
    assert len(calls[-1]) == 1


def test_inquiries_share_the_receipt_budget_and_nonce_veto_survives_the_cache():
    from src.trace import counterparties as cp
    docs = json.loads(FIXTURE.with_name("recurring_inquiries.json").read_text())["payments"]
    assert len(docs) == 12
    events = [dict(d["event"], chain="ethereum", amount_usd=None if d["event"]["kind"] == "native"
                   else round(d["event"]["amount"], 2)) for d in docs.values()]
    anchor = "0x45d26f28196d226497130c4bac709d808fed4029"
    tokens = {("ethereum", e["asset"]): {e["token_address"]} for e in events}
    peers = {e["dst"] for e in events if e["src"] == anchor}

    def activity(w, _chain):
        return {"is_contract": False, "txs": 100 if w in peers else 0,
                "checked_at": "2026-12-08T00:00:00+00:00"}

    def search():
        return cp.find(events, anchors={anchor}, excluded=set(), tokens=tokens, activity=activity,
                       now=1796841126)

    initial = search()
    assert len(initial["inquiries"]) == 4 and not initial["findings"]
    assert all(not row.get("activity_conflicts") for row in initial["inquiries"])
    previous = {}
    for i in range(4):
        report = search()
        calls = dp.attach(report, previous, NOW+i, fetch=lambda batch: {h: docs[h] for h in batch})
        assert calls["requested"] == (4 if i < 3 else 0)
        previous = report
    assert all(row["payment_check"] == "direct" for row in report["inquiries"])
    busy, = [row for row in report["inquiries"] if row.get("activity_conflicts")]
    assert busy["activity_conflicts"][0]["sender_nonce"] == 4_916_375
    assert busy["wallet"].startswith("0x56eddb7a")
    assert all(row["unmeasured"] == [row["wallet"]] for row in report["inquiries"])
    prior = {"computed_at": "2026-12-09T18:32:06+00:00", "counterparty_review": report}
    ledgers, refresh = cp.followups(prior, anchors={anchor}, activity=activity,
                                    blocked=lambda *_: False, now=1796841126)
    assert not ledgers and len(refresh) == 3 and (busy["wallet"], "ethereum") not in refresh
    for doc in docs.values():
        assert dp.verify(dict(doc["event"], ts=1), doc)["status"] == "disputed"
        doc["tx"]["nonce"] = "-1"
        assert dp.verify(doc["event"], doc)["status"] != "direct"


def test_incomplete_reader_and_other_chains_cannot_supply_positive_evidence():
    e = next(iter(payments().values()))["event"]
    report = {"findings": [{"chain": "base", "evidence": [e]}, {"chain": "ethereum", "evidence": [e]}]}
    calls = []

    def refused(txs):
        calls.append(txs)
        raise OSError("transport")

    dp.attach(report, {}, NOW, fetch=refused)
    assert [r["payment_check"] for r in report["findings"]] == ["unsupported", "pending"]
    assert calls == [[e["tx_hash"]]]
    second = {"findings": [{"chain": "ethereum", "evidence": [e]}]}
    dp.attach(second, report, NOW + 1, fetch=refused)
    assert len(calls) == 1 and second["findings"][0]["payment_check"] == "pending"


def test_two_direct_unpriced_payments_from_busy_sender_block_the_anchored_inquiry():
    from src.trace import counterparties

    docs = json.loads(FIXTURE.with_name("busy_sender.json").read_text())["payments"]
    edges = [dict(doc["event"], chain="ethereum", amount_usd=None) for doc in docs.values()]
    review = counterparties.find(edges, anchors={edges[0]["dst"]}, excluded=set(), tokens={},
                                  activity=lambda *_: None, now=NOW)
    stats = dp.attach(review, {}, NOW, fetch=lambda batch: {h: docs[h] for h in batch})
    row, = review["inquiries"]
    assert stats["high_nonce_senders"] == 1
    assert row["relation"] == "paid_anchor_eth" and row["payment_check"] == "direct"
    assert row["activity_conflicts"][0]["sender_nonce"] == 6_288_802
    assert row["ownership"] == "unverified"


def test_offline_report_does_not_invent_an_identity_or_source_coverage():
    from scripts import replay_counterparties as rp
    observations = payments()
    evidence = [d["event"] for d in observations.values()]
    report = {"findings": [{"chain": "ethereum", "evidence": evidence,
                            "ownership": "unverified", "research_only": True}]}
    rp.check_receipts(report, observations)
    row = report["findings"][0]
    assert row["payment_check"] == "direct" and row["ownership"] == "unverified"
    assert row["research_only"] and len(row["receipts"]) == len(evidence)
    partial = {"findings": [{"chain": "ethereum", "evidence": evidence}]}
    rp.check_receipts(partial, {})
    assert partial["findings"][0]["payment_check"] == "pending"


def test_one_batch_binds_responses_by_id_and_rejects_ambiguous_ids():
    docs = payments()
    hashes = list(docs)[:4]
    calls = []
    results = []

    class Batch:
        def raise_for_status(self):
            pass

        def json(self):
            return results[::-1]

    def post(url, *, json, **kwargs):
        assert url.startswith("https://") and kwargs["allow_redirects"] is False
        calls.append(json)
        return Batch()

    for i, h in enumerate(hashes):
        for n, key in enumerate(("tx", "receipt")):
            results.append({"id": i * 2 + n, "result": docs[h][key]})
    verified = dp.read(hashes, post=post)
    assert len(calls) == 1 and len(calls[0]) == 8
    for h in hashes:
        assert dp.verify(docs[h]["event"], verified[h])["status"] == "direct"
    with pytest.raises(ValueError):
        dp.read(list(docs), post=post)
    assert len(calls) == 1
    results[0]["id"] = 1
    with pytest.raises(ValueError):
        dp.read(hashes, post=post)
    results[0]["id"] = 9
    with pytest.raises(ValueError):
        dp.read(hashes, post=post)
    results.pop(0)
    result = dp.read(hashes, post=post)[hashes[0]]
    assert dp.verify(docs[hashes[0]]["event"], result)["status"] == "unavailable"
    assert dp.verify(docs[hashes[0]]["event"], [])["status"] == "unavailable"


def test_native_execution_requires_plain_value_transfer_and_consistent_position():
    native = {h: d for h, d in all_payments().items() if d["event"].get("kind") == "native"}
    assert len(native) == 5
    for doc in native.values():
        result = dp.verify(doc["event"], doc)
        assert result["status"] == "direct" and result["kind"] == "native"
        assert result["raw_value"] == str(int(doc["tx"]["value"], 16))
        assert "log_index" not in result
        for source, field, value in (
            ("tx", "chainId", "0x2"), ("receipt", "blockNumber", "0x5"), ("tx", "value", "0x0"),
            ("tx", "input", "0x01"), ("tx", "type", "0x4"), ("receipt", "status", "0x0"),
            ("receipt", "gasUsed", "0x5209"), ("receipt", "logs", [{}]), ("receipt", "to", "0x1"),
            ("event", "raw_value", "2"), ("event", "amount", 1), ("event", "token_address", "0x1"),
            ("event", "transaction_index", 9000), ("event", "asset", "WETH"), ("event", "kind", "internal"),
        ):
            altered = deepcopy(doc)
            altered[source][field] = value
            assert dp.verify(altered["event"], altered)["status"] != "direct", (source, field)
    report = {"findings": [{"chain": "ethereum", "evidence": [d["event"] for d in native.values()]}]}
    assert dp.attach(report, {}, NOW, fetch=lambda txs: native)["requested"] == 4
    assert report["findings"][0]["payment_check"] == "pending"
    prev = deepcopy(report)
    assert dp.attach(report, prev, NOW + 1, fetch=lambda txs: native)["requested"] == 1
    assert report["findings"][0]["payment_check"] == "direct"
