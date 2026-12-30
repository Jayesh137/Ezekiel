"""Challenge HL forwarding detection with a measured six-sweep deposit route."""

import json
from pathlib import Path

import pytest

from src.trace import engine, hl_ledger, patterns
from tests.test_trace_history import Activity

ROWS = json.loads((Path(__file__).parent / "fixtures/rotation/hypercore_sweeps.json").read_text())
ADDR = ROWS[0]["delta"]["destination"]
SENDER = ROWS[1]["delta"]["user"]
HUB = ROWS[2]["delta"]["destination"]


def trace(rows, reg, store, *, now=1_797_983_999):
    def post(body):
        return [d for d in rows if body["user"] in (d["delta"]["user"], d["delta"]["destination"])
                and d["time"] >= body["startTime"]]
    return engine.run(cluster={SENDER}, registry=reg, hl_store=store, previous=None,
                      l1_records_for=lambda addresses: {}, hl_post=post, activity=Activity(),
                      sweep=None, services={HUB}, inferred=set(), research_ledgers=[ADDR],
                      budgets={"hl_reads": 2, "classify_reads": 0, "l1_sweeps": 0}, now_ts=now)


def test_unmatched_usdc_cannot_turn_a_six_payment_forwarder_into_a_successor():
    reg, store = {}, {}
    doc = trace(ROWS, reg, store)
    # The deposit detector must still reject a claim of exclusive forwarding.
    assert patterns.deposit_hub(ROWS, ADDR) is None
    assert patterns.deposit_hub(ROWS[1:], ADDR) == HUB
    assert not doc["reached_hl_accounts"] and not doc["new_reached"]
    assert not doc["deposit_addresses"] and not doc["links"]
    assert reg[ADDR]["class"] in engine.BOUNDARY_CLASSES
    assert not any(r["address"] == HUB for r in doc["boundaries"])
    review, = doc["forwarding_review"]
    assert review["address"] == ADDR and review["destination"] == HUB
    assert review["research_only"] and review["matched"] == 6
    assert review["unmatched_usd"] == 1.1 and review["matched_usd"] == 2_989_486.86
    assert review["unmatched_refs"] == [ROWS[0]["hash"]]
    assert {p["payment"] for p in review["examples"]} == {
        d["hash"] for d in ROWS if d["delta"]["user"] == SENDER}
    assert len({p["forward"] for p in review["examples"]}) == 6
    assert {p["asset"] for p in review["examples"]} == {"HYPE", "PURR", "HFUN"}


def test_a_new_outbound_to_another_destination_reopens_review_after_a_cursor_refresh():
    reg, store = {}, {}
    trace(ROWS, reg, store)
    extra = {**ROWS[-1], "hash": "0x" + "9" * 64, "time": ROWS[-1]["time"] + 500,
             "delta": {**ROWS[-1]["delta"], "destination": SENDER}}
    doc = trace([*ROWS, extra], reg, store, now=1_797_983_999 + 86400)
    assert not doc["forwarding_review"] and reg[ADDR]["class"] not in engine.BOUNDARY_CLASSES


@pytest.mark.parametrize("damage", ["spend", "wrong_token", "early", "material", "unpriced",
                                    "tiny_mismatch", "duplicate", "wrong_asset", "slow"])
def test_clashing_or_incomplete_transfers_cannot_get_the_forwarding_exception(damage):
    rows = json.loads(json.dumps(ROWS))
    if damage == "spend":
        rows[2]["delta"]["destination"] = SENDER
    elif damage == "wrong_token":
        rows[2]["delta"]["token"] = "PURR"
    elif damage == "early":
        rows[2]["time"] = rows[1]["time"]
    elif damage == "material":
        rows[0]["delta"].update(amount="100", usdcValue="100")
    elif damage == "unpriced":
        rows[0]["delta"].update(token="UNKNOWN", usdcValue="0")
    elif damage == "tiny_mismatch":
        rows[4]["delta"]["amount"] = "44724.00000000000001"
    elif damage == "duplicate":
        rows[4]["hash"] = rows[2]["hash"]
    elif damage == "wrong_asset":
        rows[0]["delta"].update(token="HYPE", usdcValue="0.0001")
    elif damage == "slow":
        rows[-1]["time"] += 601_000
    assert patterns.forwarding_review(hl_ledger.normalise(rows, ADDR), ADDR) is None


def test_one_match_or_duplicate_copies_do_not_establish_repetition():
    few = hl_ledger.normalise(ROWS[:3], ADDR)
    assert patterns.forwarding_review(few * 3, ADDR) is None
    assert patterns.forwarding_review(few, ADDR) is None
