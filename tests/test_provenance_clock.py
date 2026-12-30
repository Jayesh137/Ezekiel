"""When the deposit time is observable, a later payment cannot fund it."""

from scripts import run_provenance as rp
from src.boundary import logs, provenance, readers
from tests.test_boundary_provenance import INDEX, NEW, T, label_of
from tests.test_core_routes import sample
from tests.test_provenance_evidence import NOW, deposit, payment, send


def resolve(rows, inbound, **kwargs):
    return provenance.resolve(NEW, ledger=rows, unit_events=[], index=INDEX, label_of=label_of,
                              read_inbound=lambda *a, **k: inbound,
                              read_first_gas=lambda *a: None, read_ledger=lambda *a: [],
                              now_ts=NOW+100, **kwargs)


def test_hyperliquid_delay_cannot_turn_later_funds_into_deposit_provenance():
    before = NOW - 10
    for route in ("circle", "bridge2"):
        if route == "circle":
            ledger = [send(provenance.FORWARDER, NEW, NOW)]
            kwargs = {"circle_source": lambda *_: {"address": NEW, "chain": "arbitrum",
                                                     "tx_hash": "0xdeposit", "ts": before}}
        else:
            ledger = [deposit()]
            kwargs = {"circle_source": lambda *_: None,
                      "focus": {"route": route, "ts": before, "usd": 1e6}}
        for when in [before, NOW - 2]:
            assert not provenance.findings(resolve(ledger, [payment(when)], **kwargs))
        assert provenance.findings(resolve(ledger, [payment(before-1)], **kwargs))


def test_matching_hook_in_a_later_transaction_does_not_resolve_an_earlier_credit(monkeypatch):
    doc = sample()
    records = doc["arbitrum"]
    monkeypatch.setattr(logs, "block_at", lambda *a, **k: 1)
    monkeypatch.setattr(logs, "read_logs", lambda chain, contract, *a, **kw:
                        [e for e in records if e["address"] == contract])

    def lookup(ts):
        return rp.extension_payer({"ts": ts, "account": doc["meta"]["b"]}, 300000, readers.Budget(4))

    assert lookup(1796481579)["ts"] == 1796481573
    assert not lookup(1796481572)
    assert not lookup(1796481573 + 1801)


def test_hyperevm_receipt_does_not_become_a_source_chain_explorer_link():
    row = send(provenance.FORWARDER, NEW, NOW)
    src = {"address": T, "chain": "ethereum", "kind": "circle_message", "tx_hash": "0xevm"}
    hit, = provenance.findings(resolve([row], [], circle_source=lambda *_: src))
    assert hit["source_ref_chain"] == "hyperevm" and hit["source_chain"] == "ethereum"
