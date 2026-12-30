"""An unchanged count can hide two wrong payment assignments."""

from scripts import audit_movements
from tests.test_movement_witnesses import CREDIT, OTHER, TRANSFER, TX, A, B, C


def test_greedy_return_hides_a_different_payment_and_misses_the_real_bridge_credit():
    separate = dict(TRANSFER, src=B, dst=C, id="eth:out", tx_hash=OTHER, ts=920)
    report = audit_movements.compare([separate, TRANSFER], [CREDIT], {A, B}, A)
    assert report["old"]["assigned"] == report["exact"]["assigned"] == 1
    assert report["old"]["correct_reference"] == 0
    assert report["old"]["other_destination"] == 1
    assert report["exact"]["only_observed_credit"] == 1
    assert report["exact"]["previously_missed"] == 1
    assert report["reopened"][0]["exit_ref"] == OTHER
    assert report["reopened"][0]["exit_id"] == "eth:out"
    assert report["reopened"][0]["alternative_deposit"] == TX
    assert report["provider_calls"] == 0 and not report["validated_ownership"]


def test_a_second_credit_cannot_let_a_wrong_pair_claim_the_right_count():
    earlier = {**CREDIT, "time": CREDIT["time"] - 4_000, "hash": OTHER}
    result = audit_movements.compare([TRANSFER], [earlier, CREDIT], {A}, A)
    assert result["old"]["different_reference"] == 1
    assert result["exact"]["assigned"] == 1
    assert result["exact"]["previously_missed"] == 0
    assert result["exact"]["unpaired_deposits"] == 1
