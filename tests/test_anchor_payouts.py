"""Offline checks against public Arbitrum log excerpts and conflicting copies."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import audit_anchor_payouts as audit


def observations():
    return json.loads((Path(__file__).parent / "fixtures/rotation/payout_samples.json").read_text())


def test_distinct_legacy_and_modern_endpoints_match_in_the_named_transactions():
    modern, old = observations()
    for sample, kind in ((modern, "bridge2"), (old, "legacy_usdc_e")):
        result = audit.observed(sample["debit"], sample["receipt"])
        assert result["kind"] == kind
        assert result["destination"] == sample["debit"]["wallet"]
        assert result["payment_log"] < result["event_log"]
        assert 0 <= result["delay_seconds"] <= 300


@pytest.mark.parametrize("damage", ["hash", "log", "removed", "reverted", "token", "amount",
                                   "recipient", "missing", "conflict", "time", "nonce", "fork"])
def test_conflicts_cannot_support_a_payment(damage):
    for sample in observations():
        receipt, debit = sample["receipt"], sample["debit"]
        payment, event = receipt["logs"]
        other = "0x" + "f" * 64
        if damage == "hash":
            receipt["transactionHash"] = other
        elif damage == "log":
            event["transactionHash"] = other
        elif damage == "removed":
            event["removed"] = True
        elif damage == "reverted":
            receipt["status"] = "0x0"
        elif damage == "token":
            payment["address"] = "0x" + "a" * 40
        elif damage == "amount":
            debit["amount"] += .000001
        elif damage == "recipient":
            payment["topics"][2] = "0x" + "0" * 24 + "b" * 40
        elif damage == "missing":
            receipt["logs"] = [payment]
        elif damage == "conflict":
            receipt["logs"].append({**deepcopy(event), "logIndex": "0xfff"})
        elif damage == "time":
            debit["ts"] += 400
        elif damage == "nonce":
            debit["nonce"] += 1
        elif damage == "fork":
            payment["blockHash"] = other
        assert audit.observed(debit, receipt) is None


def test_rpc_zero_log_timestamp_requires_a_hash_matched_block_header():
    sample, _ = observations()
    receipt, debit = sample["receipt"], sample["debit"]
    header = {"number": receipt["blockNumber"], "hash": receipt["blockHash"],
              "timestamp": receipt["logs"][0]["blockTimestamp"]}
    for log in receipt["logs"]:
        log["blockTimestamp"] = "0x0"
    assert audit.observed(debit, receipt) is None
    assert audit.observed(debit, receipt, header=header)["destination"] == debit["wallet"]
    assert audit.observed(debit, receipt, header=dict(header, hash="0x" + "f" * 64)) is None
    receipt["logs"][0]["blockTimestamp"] = "0x123"
    assert audit.observed(debit, receipt, header=header) is None


def test_credit_controls_expose_lag_and_wrong_references():
    from scripts.audit_provenance import credit_controls
    tx, other = ["0x" + c * 64 for c in "bd"]
    records = {"account": {"entries": [{"route": "bridge2", "usd": 200000, "ts": 1011, "ref": tx},
                                       {"route": "bridge2", "usd": 200000, "ts": 1015, "ref": other}]}}
    deposits = [{"wallet": "account", "hash": ref, "amount": 200000, "ts": 1000} for ref in [tx, other]]
    stats = credit_controls(records, deposits)
    assert stats["matched"] == stats["cross_tests"] == 2
    assert stats["lag_range_s"] == [11, 15]
    assert stats["same_second"] == stats["cross_pass"] == stats["late_pass"] == stats["one_micro_more_pass"] == 0
