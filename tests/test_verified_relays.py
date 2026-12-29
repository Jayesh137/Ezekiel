"""Historical observations after the search cut. These test payments, never identity."""

import json
from pathlib import Path

import pytest

from src import bridge_history, relay_watch, settlement_reader
from src.trace import hl_ledger
from tests.test_circle_history import Window

FIXTURES = Path(__file__).parent / "fixtures/rotation"
NOW = 1797984000


def sample(name="direct_burn"):
    return json.loads((FIXTURES / (name + ".json")).read_text(encoding="utf-8"))


def exit_row(doc):
    return {**doc["debit"], "wallet": doc["payer"], "units": round(doc["debit"]["amount"] * 1_000_000)}


def episode(doc):
    credit, = hl_ledger.circle_deposits([doc["credit"]], doc["wallet"])
    return dict(anchor=doc["payer"], wallet=doc["wallet"], exits=[doc["debit"]], deposits=[dict(credit, via="cctp")],
                priority="review", match_ts=credit["ts"])


@pytest.mark.parametrize("name,paid,capacity,credit,basis", [
    ("mixed_bridge", 2179999.007732, 2179999, 2179998.8, "forwarded_receipt"),
    ("direct_burn", 1079810, 1078759.8, 1079809.8, "mint_receipt"),
    ("two_payments", 4141364.887079, 4141364.88, 4141364.68, "mint_receipt"),
    ("forwarded_mint", 1455248.370806, 1454248.569596, 1455248.17, "forwarded_receipt"),
])
def test_discover_without_a_recipient_hint_and_independently_confirm_the_net_credit(name, paid, capacity, credit, basis):
    doc = sample(name)
    reader = Window(doc)
    outcome = bridge_history.read(exit_row(doc), request=reader)
    assert outcome["status"] == "complete" and outcome["requests"] == len(reader.calls) <= 11
    path, = outcome["routes"]
    assert path["wallet"] == doc["wallet"] and path["ownership"] == "unverified"
    assert len(path["payments"]) == 2 and path["paid_usd"] == paid
    assert path["ordered_capacity_usd"] == capacity
    assert path["deposit"]["core_amount"] == credit
    assert path["deposit"]["destination_basis"] == basis
    if name == "mixed_bridge":
        assert path["withdrawal"]["hash"] == doc["debit"]["hash"] and "destination_basis" not in path["withdrawal"]
    else:
        assert path["withdrawal"]["destination_basis"] == basis
    assert path["deposit"]["ingress"] == ("cctp_direct" if name == "direct_burn" else "cctp_extension")
    assert path["deposit"]["payment_event"] == path["deposit"]["event_id"]
    assert path["deposit"]["protocol_message_id"] != path["withdrawal"].get("protocol_message_id")
    peer = relay_watch.pad(doc["wallet"])
    arb = [rows for name, rows in reader.filters if name == "arbitrum"]
    assert peer not in str(arb[0]) and peer in str(arb[1])
    assert len(arb) == 3
    ledger = dict(read_at="2026-12-22T00:00:00+00:00", deposits_indexed=True, read_ok=True, circle_indexed=True)
    assert bridge_history.credit_status(path, ledger) == "missing"
    ledger["circle_deposits"] = list(hl_ledger.circle_deposits([doc["credit"]], doc["wallet"]))
    assert bridge_history.credit_status(path, ledger) == "credited"
    assert path["credit_hash"] == doc["credit"]["hash"]


def test_split_check_identifies_the_burn_but_declines_to_cover_the_opening_balance():
    doc = sample()
    result = settlement_reader.read(episode(doc), request=Window(doc))
    signed, = result["deposits"]
    assert signed["ingress"] == "cctp_direct" and signed["depositor"] == doc["wallet"]
    assert not result["unresolved"] and result["fees_usd"] == .4
    assert result["allocated_usd"] == 1079810
    assert result["other_payment_usd"] == 1050.2
    assert result["ordered_capacity_usd"] == 1078759.8 and result["status"] == "partial"


@pytest.mark.parametrize("change", [
    "missing_burn", "wrong_sender", "another_minter", "burn_before_payment",
    "wrong_block", "duplicate_payment", "duplicate_burn", "wrong_amount",
    "bad_digest", "wrong_hook", "no_issuer", "wrong_destination",
])
def test_direct_burn_requires_the_unique_same_transaction_and_full_circle_chain(change):
    doc = sample()
    logs = doc["arbitrum"]
    pay, burn = logs[-2:]
    if change == "missing_burn":
        logs.remove(burn)
    if change == "wrong_sender":
        burn["topics"][2] = relay_watch.pad(doc["payer"])
    if change == "another_minter":
        pay["topics"][2] = relay_watch.pad("0x" + "a"*40)
    if change == "burn_before_payment":
        burn["logIndex"] = "0x3"
    if change == "wrong_block":
        pay["blockNumber"] = logs[-3]["blockNumber"]
        pay["timeStamp"] = logs[-3]["timeStamp"]
    if change == "duplicate_payment":
        logs.append({**pay, "logIndex": "0x5"})
    if change == "duplicate_burn":
        logs.append({**burn, "logIndex": "0x9"})
    if change == "wrong_amount":
        pay["data"] = hex(int(pay["data"], 16) - 1)[2:].zfill(64)
        pay["data"] = "0x" + pay["data"]
    if change == "bad_digest":
        burn["topics"][3] = "0x" + "0"*63 + "1"
    if change == "wrong_hook":
        burn["data"] = burn["data"].replace(doc["wallet"][2:], doc["payer"][2:])
    if change == "no_issuer":
        doc["iris"].pop()
    if change == "wrong_destination":
        doc["iris"][-1]["messages"][0]["destinationMintTxHash"] = "0x" + "e"*64
    history = bridge_history.read(exit_row(doc), request=Window(doc))
    assert not history.get("routes")
    evidence = settlement_reader.read(episode(doc), request=Window(doc))
    assert not evidence.get("deposits") and evidence["status"] != "matched"


def test_pre_upgrade_closed_misses_do_not_permanently_hide_newly_supported_routes():
    doc = sample()
    debit = exit_row(doc)
    key = bridge_history.window_key(debit)
    cached = {"windows": {key: dict(status="complete", checked_at=NOW-1000, peers=1, routes=[])}}
    options = dict(now=NOW, blocked=lambda w: False, record=lambda w: {},
                   reader=lambda d, **kw: bridge_history.read(d, request=Window(doc), **kw))
    paths, updated, stats = bridge_history.follow([debit], cached, **options)
    assert stats["attempted"] == 1 and len(paths) == 1
    assert not cached["windows"][key]["routes"]
    again, _, stats = bridge_history.follow([debit], updated, **options)
    assert stats["attempted"] == 0 and again == paths
