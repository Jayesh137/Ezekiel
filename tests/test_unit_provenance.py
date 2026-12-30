"""Resolve Unit operations by the ledger action. Crowded times are insufficient."""

from src.boundary import provenance, unit
from tests.test_boundary_provenance import INDEX, T, _fx, label_of

ACCT = "0x458d583dbfe5b0a143bf09f45acf29f0022aab3b"


def _resolve(ledger, operations):
    return provenance.resolve(ACCT, ledger=ledger, unit_events=unit.events({"operations": operations}),
                              index=INDEX, label_of=label_of, read_inbound=lambda *a, **k: [],
                              read_first_gas=lambda *a: None, read_ledger=lambda _: [],
                              circle_source=lambda *a: None, now_ts=1793032032)


def test_both_observed_bitcoin_credits_join_their_own_nonce_even_with_a_closer_operation():
    ops = _fx("unit_ops_btc_deposit.json")["operations"]
    ledger = _fx("hl_ledger_unit_btc.json")
    # Same sender and recipient. Another operation opens closer to the second
    # ledger entry. A time-only join incorrectly chooses the decoy.
    decoy = dict(ops[0], sourceAddress=T, sourceTxHash="another",
                 destinationTxHash=ops[0]["destinationTxHash"][:-1] + "0",
                 opCreatedAt="2026-09-21T23:07:10Z")
    rec = _resolve(ledger, [*ops, decoy])
    assert not provenance.findings(rec)
    assert len(rec["entries"]) == 2
    expected = {op["destinationTxHash"].lower(): op["sourceTxHash"] for op in ops}
    assert {e["unit_destination"]: e["unit_ref"] for e in rec["entries"]} == expected
    assert all(e["unit_basis"] == "sender_nonce" for e in rec["entries"])
    assert {tuple(s["source_refs"]) for s in rec["sources"]} == {(v,) for v in expected.values()}


def test_only_unique_completed_operations_can_explain_a_unit_credit():
    credit = _fx("hl_ledger_unit_btc.json")[1]
    op = dict(_fx("unit_ops_btc_deposit.json")["operations"][0], sourceAddress=T)
    hit, = provenance.findings(_resolve([credit], [op, op]))
    assert hit["source_refs"] == [op["sourceTxHash"]] and hit["entry_ref"] == credit["hash"]
    for group in [
        [dict(op, state="waitForSrcTxFinalization")],
        [dict(op, destinationTxHash="")],
        [dict(op, opCreatedAt="2026-09-22T23:07:10Z")],
        [dict(op, destinationTxHash=op["destinationTxHash"][:-1] + "0")],
        [dict(op, destinationTxHash=T + ":" + str(credit["delta"]["nonce"]))],
        [dict(op, asset="eth")],
        [op, dict(op, sourceTxHash="another")],
        [op, dict(op, sourceAddress=ACCT)]
    ]:
        rec = _resolve([credit], group)
        assert not provenance.findings(rec)
        assert not rec["complete"] and rec["verdict"] == "unresolved"
    no_nonce = {**credit, "delta": {**credit["delta"], "nonce": None}}
    assert not provenance.findings(_resolve([no_nonce], [op]))
    assert not provenance.findings(_resolve([credit, dict(credit, hash="conflict")], [op]))


def test_identical_page_repeats_are_one_credit_and_wrong_status_is_not_a_boundary_event():
    credit = _fx("hl_ledger_unit_btc.json")[1]
    op = dict(_fx("unit_ops_btc_deposit.json")["operations"][0], sourceAddress=T)
    assert len(_resolve([credit, credit], [op])["entries"]) == 1
    assert unit.normalise(dict(op, state="failure")) is None
