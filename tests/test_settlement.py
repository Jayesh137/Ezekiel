"""Assemble six CCTP settlements from public logs without relying on amount alone."""

from copy import deepcopy

import pytest

from src import circle_flows as cf
from src import relay_watch as rw
from src import rotation
from src.trace import hl_ledger
from tests.test_core_routes import sample


def case(doc):
    anchor, wallet = doc["meta"]["a"], doc["meta"]["b"]
    debits = [dict(row, wallet=anchor) for row in hl_ledger.exits(doc["ledger"], anchor)]
    credits = [dict(wallet=wallet, ts=r["time"] // 1000, amount=r["delta"]["amount"],
                    hash=r["hash"], via="cctp") for r in doc["ledger"]
               if r["delta"].get("destination") == wallet]
    return rotation.find(debits, credits, cutoff_s=1796483400)["findings"][0]


def inspect(doc, row=None, **kwargs):
    from src import settlement
    evidence = {x["sourceTxHash"]: x for x in doc["iris"]}
    return settlement.verify(row or case(doc), doc["hyperevm"], doc["arbitrum"],
                             lambda domain, tx: evidence.get(tx), **kwargs)


def test_the_real_flow_has_two_independent_ledgers_and_six_distinct_messages():
    doc = sample()
    lead = case(doc)
    assert [e["nonce"] for e in lead["exits"]] == [1796481295610, 1796481657020, 1796483031329]
    report = inspect(doc)
    assert report["status"] == "matched" and report["ownership"] == "unverified"
    assert len(report["withdrawals"]) == 3 and len(report["deposits"]) == 3
    assert [p["amount"] for p in report["payments"]] == [300000, 3699999.802228, 5999999.80103, 4499999.80103]
    assert report["payments"][0]["ts"] == 1796481521
    assert report["allocated_usd"] == 14499999.4
    assert report["ordered_capacity_usd"] == 14499999.4
    assert report["other_payment_usd"] == 0.004288
    assert report["fees_usd"] == 1.2
    assert all(p["recipient"] == lead["anchor"] for p in report["withdrawals"])
    assert all(p["depositor"] == lead["wallet"] for p in report["deposits"])
    bridges = report["withdrawals"] + report["deposits"]
    assert {p["source_tx"] for p in bridges} == {d["sourceTxHash"] for d in doc["iris"]}
    assert len({p["protocol_message_id"] for p in bridges}) == 6
    assert all(p["source_tx"] != p["destination_tx"] and p["event_ids"] for p in bridges)
    assert {p["ledger_hash"] for p in bridges} == set(lead["parent_event_ids"])
    assert len(report["parent_event_ids"]) >= 6 * 4 + 4


@pytest.mark.parametrize("problem", ["wrong_transaction", "different_body", "different_header",
                                      "wrong_nonce", "pending", "wrong_mint", "double_message"])
def test_a_bad_message_does_not_break_unrelated_transfers_or_confirm_this_leg(problem):
    doc = sample()
    d = doc["iris"][0]
    m = d["messages"][0]
    if problem == "wrong_transaction":
        d["sourceTxHash"] = "0x" + "a" * 64
    if problem == "different_body":
        raw = m["message"]
        m["message"] = raw[:-2] + "42"
    if problem == "different_header":
        raw = m["message"]
        m["message"] = raw[:98] + "ab" + raw[100:]
    if problem == "wrong_nonce":
        m["eventNonce"] = "0x" + "0" * 64
    if problem == "pending":
        m["status"] = "pending"
    if problem == "wrong_mint":
        m["destinationMintTxHash"] = "0x" + "1" * 64
    if problem == "double_message":
        d["messages"].append(deepcopy(m))
    report = inspect(doc)
    assert report["status"] == "partial"
    assert len(report["payments"]) == 4
    assert len(report["withdrawals"]) + len(report["deposits"]) == 5
    assert report["unresolved"]


def test_nonces_and_time_are_checked_before_binding_public_ledger_rows():
    doc = sample()
    row = case(doc)
    row["exits"][0]["nonce"] = 42
    row["deposits"][0]["ts"] -= 30
    report = inspect(doc, row)
    assert report["status"] == "partial"
    assert len(report["withdrawals"]) == len(report["deposits"]) == 2


def test_burn_for_the_same_amount_in_a_batch_is_not_an_exact_payment():
    doc = sample()
    burn = next(x for x in doc["arbitrum"] if x["topics"][0] == rw.DEPOSIT_FOR_BURN_V2)
    doc["arbitrum"].append({**burn, "logIndex": "0xaaa"})
    report = inspect(doc)
    assert report["status"] == "partial" and len(report["deposits"]) == 2


def test_payments_are_never_inferred_from_bridge_messages_or_lookalike_dust():
    doc = sample()
    doc["arbitrum"] = [r for r in doc["arbitrum"]
                       if not (r["topics"][0] == rw.TRANSFER and r["topics"][2] == rw.pad(doc["meta"]["b"]))]
    report = inspect(doc)
    assert len(report["withdrawals"]) == len(report["deposits"]) == 3
    assert not report["payments"] and report["allocated_usd"] == 0
    assert report["status"] != "matched"


def test_altered_mint_log_cannot_be_joined_using_only_a_matching_nonce():
    doc = sample()
    event = next(x for x in doc["arbitrum"] if x["topics"][0] == cf.TOPIC_MESSAGE_RECEIVED)
    raw = event["data"]
    event["data"] = raw[:277] + "ab" + raw[279:]
    report = inspect(doc)
    assert report["status"] == "partial" and len(report["withdrawals"]) == 2


def test_while_time_is_passing_future_events_stay_out():
    doc = sample()
    report = inspect(doc, cutoff_s=1796482090)
    assert len(report["withdrawals"]) == 2 and len(report["deposits"]) == 1
    assert len(report["payments"]) == 3
    assert report["status"] == "partial"


def test_later_mints_and_intervening_spends_cannot_explain_earlier_deposits():
    doc = sample()
    anchor, receiver = doc["meta"]["a"], doc["meta"]["b"]
    p = next(x for x in doc["arbitrum"] if x["topics"][:3] == [
        rw.TRANSFER, rw.pad(anchor), rw.pad(receiver)])
    # Earlier log in the block spends one USDC of the available principal.
    other = {**p, "data": f"0x{1000000:064x}", "logIndex": "0xa",
             "transactionHash": "0x" + "8" * 64,
             "topics": [rw.TRANSFER, rw.pad(anchor), rw.pad("0x" + "7" * 40)]}
    doc["arbitrum"].append(other)
    result = inspect(doc)
    assert result["status"] == "partial" and result["ordered_capacity_usd"] == 14499998.4
    assert result["allocated_usd"] == 14499999.4
    other["topics"][1] = rw.pad(receiver)
    other["blockNumber"] = hex(int(p["blockNumber"], 16) + 1)
    result = inspect(doc)
    assert result["status"] == "partial" and result["ordered_capacity_usd"] == 14499998.4


def test_no_claim_of_an_end_to_end_flow_if_one_verified_mint_arrives_late():
    doc = sample()
    tx = next(e for e in doc["arbitrum"] if e["topics"][0] == cf.TOPIC_MESSAGE_RECEIVED)
    for row in doc["arbitrum"]:
        if row["transactionHash"] == tx["transactionHash"]:
            row["blockNumber"] = hex(int(row["blockNumber"], 16) + 1500)
            row["timeStamp"] = hex(int(row["timeStamp"], 16) + 375)
    result = inspect(doc)
    assert len(result["withdrawals"]) == len(result["deposits"]) == 3
    assert result["status"] == "partial" and result["ordered_capacity_usd"] < result["allocated_usd"]


@pytest.mark.parametrize("problem", ["conflict", "removed", "malformed", "missing_index"])
def test_an_uncertain_debit_prevents_reconstructing_an_unspent_balance(problem):
    doc = sample()
    a, b = doc["meta"]["a"], doc["meta"]["b"]
    first = next(x for x in doc["arbitrum"] if x["topics"] == [rw.TRANSFER, rw.pad(a), rw.pad(b)])
    spend = {**first, "transactionHash": "0x" + "8" * 64, "logIndex": "0xa",
             "topics": [rw.TRANSFER, rw.pad(a), rw.pad("0x" + "7" * 40)]}
    if problem == "conflict":
        doc["arbitrum"].append({**spend, "data": f"0x{3000000:064x}"})
    elif problem == "removed":
        spend["removed"] = True
    elif problem == "malformed":
        spend["data"] = "0x0"
    else:
        del spend["logIndex"]
    doc["arbitrum"].append(spend)
    result = inspect(doc)
    assert result["status"] == "partial"
    assert result["ordered_capacity_usd"] is None
    assert result["log_issues"]["arbitrum"] >= 1
    assert len(result["payments"]) == 4  # retain independent observations


def test_identical_repeated_logs_are_idempotent():
    doc = sample()
    before = inspect(doc)
    for chain in ("arbitrum", "hyperevm"):
        doc[chain].extend(deepcopy(doc[chain]))
    assert inspect(doc) == before
