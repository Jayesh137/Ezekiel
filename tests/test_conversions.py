"""Post-selected receipt witnesses for Ethereum asset changes and disbursements."""
import gzip
import json
from collections import Counter
from pathlib import Path

import pytest

from src.trace import conversions

FIXTURE = Path(__file__).parent / "fixtures/rotation/conversion.json"


@pytest.fixture
def case():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def search(case, cutoff=1_732_110_251):
    return conversions.nominate(case["archive"], set(case["focus"]), set(case["boundaries"]), cutoff)


def check(case):
    row, = search(case)["proposals"]
    return conversions.verify(row, case["payments"])


def test_archived_one_sided_swap_and_duplicate_send(case):
    result = search(case)
    assert result["coverage"]["duplicates"] == 1
    lead, = result["proposals"]
    assert lead["ownership"] == "unverified" and lead["research_only"]
    assert len(lead["payments"]) == 2
    assert len([r for r in case["archive"] if r["tx_hash"] == lead["debit"]["tx_hash"]]) == 1
    assert check(case)["status"] == "matched"
    match = check(case)
    assert match["input_units"] == "4093557680899271000000000"
    assert match["output_units"] == "4093557680899"
    assert match["input_log"] == 188 and match["output_log"] == 194
    assert match["nonce"] == 25
    assert [r["nonce"] for r in match["payments"]] == [26, 27]
    assert [r["raw_value"] for r in match["payments"]] == ["2000000000000", "2093557680899"]
    assert [r["destination"] for r in match["payments"]] == ["payment_only", "boundary_stop"]
    assert len(set(match["parent_event_ids"])) == 4
    case["archive"].reverse()
    assert check(case) == match


def test_causality_conflicts_and_service_exclusions(case):
    assert not search(case, 1_732_110_250)["proposals"]
    case["boundaries"].append(case["focus"][0])
    assert not search(case)["proposals"]
    case["boundaries"].pop()
    case["archive"][0]["amount"] += 1
    result = search(case)
    assert not result["proposals"]
    assert result["coverage"]["conflicts"] == 1


def controls():
    with gzip.open(FIXTURE.with_name("conversion_controls.json.gz")) as f:
        return json.load(f)


def test_receipt_controls_separate_observed_legs_from_decoded_swaps():
    sample = controls()
    results = {r["debit"]["tx_hash"][:10]: conversions.verify(r, sample["payments"]) for r in sample["proposals"]}
    assert Counter(x["status"] for x in results.values()) == {"unresolved": 12, "paired_transfers": 9, "matched": 1}
    assert results["0x5231a204"]["basis"] == "psm_purchase"
    assert results["0x5231a204"]["output_units"] == "5900000000000"
    assert results["0x621c5e81"]["status"] == "unresolved"  # 500 micro-USDC short
    assert results["0x49fdf2ff"]["basis"] == "receipt_legs_only"
    assert results["0x7f9ab05f"]["basis"] == "receipt_legs_only"
    assert results["0xa25d2ac0"]["status"] == "unresolved"  # separate dust refund
    assert results["0xbca34cf4"]["status"] == "unresolved"  # nonce gap
    assert results["0xf4c0a028"]["status"] == "unresolved"  # bridge contract


@pytest.mark.parametrize("issue", ["buyer", "data", "fee", "emitter", "second", "source", "receipt", "selector"])
def test_reject_contradictory_module_purchases_and_pairs(issue):
    sample = controls()
    docs = sample["payments"]
    prefix = "0x49fdf2ff" if issue in ("source", "selector") else "0x5231a204"
    row, = [r for r in sample["proposals"] if r["debit"]["tx_hash"].startswith(prefix)]
    d = docs[row["debit"]["tx_hash"]]
    logs = d["receipt"]["logs"]
    if issue == "buyer":
        logs[-1]["topics"][1] = "0x" + "0" * 64
    elif issue == "data":
        d["tx"]["input"] += "00"
    elif issue == "fee":
        logs[-1]["data"] = logs[-1]["data"][:-1] + "1"
    elif issue == "emitter":
        logs[-1]["address"] = conversions.PSM_WRAPPER
    elif issue == "second":
        logs.append(dict(logs[-1], logIndex=hex(int(logs[-1]["logIndex"], 16)+1)))
    elif issue == "source":
        wallet = row["wallet"][2:]
        leg, = [log for log in logs if log["topics"][0] == conversions.direct.TRANSFER
                and log["topics"][2].endswith(wallet)]
        leg["topics"][1] = "0x" + "0"*24 + "a"*40
    elif issue == "receipt":
        d["receipt"]["status"] = "0x0"
    elif issue == "selector":
        d["tx"]["input"] = "0xffffffff" + d["tx"]["input"][10:]
    assert conversions.verify(row, docs)["status"] == "unresolved"


@pytest.mark.parametrize("change", [
    "unavailable", "removed", "different_block", "second_return", "unknown_token",
    "other_beneficiary", "partial_fill", "bad_dynamic_offset", "wrong_minimum", "wrong_signer",
    "missing_log", "foreign_log", "failed", "wrong_chain", "alternate_router", "nonce_gap",
    "raw_disagreement", "no_time", "fake_receipt", "payment_removed", "payment_delegated",
    "wrong_order", "short_by_one", "malformed", "position_mismatch",
])
def test_no_ambiguous_or_contradicted_match(case, change):
    lead, = search(case)["proposals"]
    h = lead["debit"]["tx_hash"]
    tx, receipt = (case["payments"][h][k] for k in ("tx", "receipt"))
    logs = receipt["logs"]
    payment = case["payments"][lead["payments"][0]["tx_hash"]]
    if change == "unavailable":
        del case["payments"][h]
    elif change == "removed":
        logs[0]["removed"] = True
    elif change == "different_block":
        logs[-1]["blockHash"] = "0x" + "1" * 64
    elif change == "second_return":
        logs.append(dict(logs[-1], logIndex=hex(int(logs[-1]["logIndex"], 16) + 1)))
    elif change == "unknown_token":
        logs[-1]["address"] = "0x" + "b" * 40
    elif change in {"other_beneficiary", "partial_fill", "bad_dynamic_offset", "wrong_minimum"}:
        index, value = {"other_beneficiary": (4, 17), "partial_fill": (7, 1),
                        "bad_dynamic_offset": (9, 0), "wrong_minimum": (6, 2**200)}[change]
        start = 10 + 64 * index
        tx["input"] = tx["input"][:start] + f"{value:064x}" + tx["input"][start + 64:]
    elif change == "wrong_signer":
        tx["from"] = receipt["from"] = "0x" + "a" * 40
    elif change == "missing_log":
        logs.pop(2)
    elif change == "foreign_log":
        logs[1]["transactionHash"] = "0x" + "1" * 64
    elif change == "failed":
        receipt["status"] = "0x0"
    elif change == "wrong_chain":
        tx["chainId"] = "0xa"
    elif change == "alternate_router":
        tx["to"] = receipt["to"] = "0x" + "a" * 40
    elif change == "nonce_gap":
        payment["tx"]["nonce"] = "0x1f"
    elif change == "raw_disagreement":
        lead["debit"]["raw_value"] = "10"
    elif change == "no_time":
        tx.pop("blockTimestamp")
    elif change == "fake_receipt":
        receipt["transactionHash"] = "0x" + "3" * 64
    elif change == "payment_removed":
        payment["receipt"]["logs"][0]["removed"] = True
    elif change == "payment_delegated":
        payment["tx"]["input"] = "0x23b872dd" + payment["tx"]["input"][10:]
    elif change == "wrong_order":
        lead["payments"].reverse()
    elif change == "short_by_one":
        logs[-1]["data"] = f"0x{int(logs[-1]['data'], 16) - 1:064x}"
    elif change == "malformed":
        logs[1]["topics"] = []
    elif change == "position_mismatch":
        lead["debit"]["log_index"] = 0
    assert conversions.verify(lead, case["payments"])["status"] != "matched"
