"""An August forward carried its mint witness under the forwarding field only."""

import json
from pathlib import Path

import pytest

from src import bridge_history, route_index, settlement

FIXTURE = Path(__file__).parent / "fixtures/rotation/forwarded_mint.json"


def fixture():
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    doc["iris"] = doc["iris"][0]
    return doc


def observe(doc):
    core = settlement.core_events(doc["hyperevm"])
    transfers = list(bridge_history._payments(doc["arbitrum"]))
    debit = {**doc["debit"], "wallet": doc["payer"]}
    return bridge_history._circle_payout(debit, doc["arbitrum"], transfers, core, lambda *_: doc["iris"])


def test_completed_older_forward_requires_independent_mint_and_matching_source_and_destination():
    doc = fixture()
    message, = route_index.decode_source_messages(doc["iris"], doc["iris"]["sourceTxHash"], 19)
    assert not message["credit_confirmed"]
    mint = observe(doc)
    assert mint and mint["ledger_hash"] == doc["debit"]["hash"]
    assert mint["destination_tx"] == doc["iris"]["messages"][0]["forwardTxHash"] == mint["hash"]
    assert mint["destination_basis"] == "forwarded_receipt"
    assert mint["gross"] == 1454248.769596 and mint["amount"] == 1454248.569596
    assert mint["fee_usd"] == .2


@pytest.mark.parametrize("change", [
    "missing_state", "pending", "valid_mint_wrong_forward", "two_hashes", "only_forward",
    "bad_hash", "no_receipt", "no_mint", "wrong_nonce", "wrong_domain", "wrong_sender", "duplicate",
])
def test_a_forward_cannot_override_a_contradiction_or_substitute_for_execution(change):
    doc = fixture()
    msg, = doc["iris"]["messages"]
    if change == "missing_state":
        msg.pop("forwardState")
    if change == "pending":
        msg["forwardState"] = "SENT"
    if change == "valid_mint_wrong_forward":
        msg["destinationMintTxHash"] = msg["forwardTxHash"]
        msg["forwardTxHash"] = "0x" + "8"*64
    if change == "two_hashes":
        msg["destinationMintTxHash"] = "0x" + "b"*64
    if change == "only_forward":
        doc["arbitrum"] = []
    if change == "bad_hash":
        msg["forwardTxHash"] = "0x00"
    if change == "no_receipt":
        doc["arbitrum"] = [r for r in doc["arbitrum"] if len(r["topics"]) == 3]
    if change == "no_mint":
        doc["arbitrum"] = [r for r in doc["arbitrum"] if len(r["topics"]) != 3]
    if change == "wrong_nonce":
        msg["eventNonce"] = "0x" + "c"*64
    if change == "wrong_domain":
        msg["message"] = msg["message"][:18] + "00000005" + msg["message"][26:]
    if change == "wrong_sender":
        doc["payer"] = "0x" + "4"*40
    if change == "duplicate":
        doc["iris"]["messages"].append(msg.copy())
    assert observe(doc) is None
