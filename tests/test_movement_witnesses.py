"""Challenge putative returns with independently named credits and payments."""

from copy import deepcopy

import pytest

from src import correlator
from src.boundary import bridge2 as b
from src.boundary import gaps, perimeter
from src.movements import reconcile_movements

A, B, C = ["0x" + k * 40 for k in "abc"]
TX, OTHER = "0x" + "1" * 64, "0x" + "2" * 64
TRANSFER = {"id": "arb:payment", "chain": "arbitrum", "kind": "erc20", "tx_hash": TX,
            "src": A, "dst": b.BRIDGE, "token_address": b.USDC, "amount": "1000000.004201",
            "amount_usd": 1_000_000.00, "ts": 1000}
CREDIT = {"hash": TX, "time": 1_011_298, "delta": {"type": "deposit", "usdc": "1000000.004201"}}


def reconcile(transfers, credits):
    return reconcile_movements(transfers, credits, {A, B}, {}, ledger_owner=A)


def test_one_link_is_exact_and_cannot_be_stolen_by_a_coincidental_return():
    separate = dict(TRANSFER, id="arb:exit", tx_hash=OTHER, dst=C, ts=900)
    for rows in ([separate, TRANSFER], [TRANSFER, separate]):
        result = reconcile(rows, [CREDIT, deepcopy(CREDIT)])
        paid, = result["resolved"]
        assert paid["ref"] == TX and paid["known_self"]
        assert paid["return_deposit_ts"] == 1011 and paid["return_deposit_ref"] == TX
        assert set(paid["event_ids"]) == {"arb:payment", "hl:" + TX}
        assert paid["resolution"] == "bridge_to_cluster"
        assert result["coverage"]["bridge_credit_pairs"] == 1
        exit_row, = result["unresolved_exits"]
        assert exit_row["ref"] == OTHER and not exit_row["known_self"]
        assert exit_row["possible_return"]["ref"] == TX
        assert exit_row["possible_return"]["observed_payer"] == A


@pytest.mark.parametrize("changed", [
    {"tx_hash": OTHER}, {"chain": "base"}, {"dst": C}, {"src": B}, {"token_address": C},
    {"kind": "native"}, {"amount": "1000000.004202"}, {"amount": "1000000.0042019"},
    {"ts": 1012}, {"amount": "NaN"}, {"removed": True}, {"is_error": True}
])
def test_wrong_or_impossible_transfer_never_claims_a_return(changed):
    assert reconcile([{**TRANSFER, **changed}], [CREDIT])["resolved"] == []


def test_conflicting_rows_with_same_witness_are_not_first_wins():
    for other in (dict(TRANSFER, id="different-leg"), dict(TRANSFER, dst=C)):
        for rows in ([TRANSFER, other], [other, TRANSFER]):
            assert not reconcile(rows, [CREDIT])["resolved"]
    conflicting = {**CREDIT, "delta": {**CREDIT["delta"], "usdc": "2"}}
    for credits in ([CREDIT, conflicting], [conflicting, CREDIT]):
        assert not reconcile([TRANSFER], credits)["resolved"]


def test_only_the_ledger_can_have_the_observed_sub_nanodollar_representation_tail():
    def check(quoted, wire="1067366.57"):
        tx = dict(TRANSFER, amount=wire, amount_usd=1_067_366.57)
        credit = {**CREDIT, "delta": {"type": "deposit", "usdc": quoted}}
        return reconcile([tx], [credit])["resolved"]
    assert check("1067366.5700000001")
    assert check("1067366.5699999996")
    assert not check("1067366.5700001")
    assert not check("1067366.570001")
    assert not check("1067366.57", "1067366.5700000001")


def test_ambiguous_nonce_requires_the_named_payout_and_its_ledger_owner():
    debit = {"time": 1_000_000, "hash": TX, "delta": {"type": "withdraw", "nonce": 9, "usdc": "1000000"}}
    pay = {"user": A, "destination": A, "tx_hash": TX, "usd": 1e6, "ts": 937}
    other = {**pay, "user": B, "destination": C, "tx_hash": OTHER}
    def decide(*rows):
        return reconcile_movements([], [debit], {A, B}, {}, ledger_owner=A,
                                   withdrawal_destinations={"9": {"observations": list(rows)}})
    assert decide(pay, other)["resolved"] and decide(other, pay)["resolved"]
    assert not decide(other)["resolved"]
    assert not decide(pay, {**pay, "destination": C})["resolved"]


def test_a_reused_nonce_or_different_withdrawal_cannot_hide_an_exit():
    withdraw = {"time": 1_000_000, "hash": TX, "delta": {"type": "withdraw", "nonce": 9,
                                                         "usdc": "1000000", "user": A}}
    correct = {"user": A, "destination": A, "tx_hash": TX, "usd": 1e6, "ts": 999}
    def check(entry):
        return reconcile_movements([], [withdraw], {A, B}, {}, withdrawal_destinations={"9": entry})
    assert check(correct)["resolved"]
    for contradictory in (dict(user=B), dict(tx_hash=OTHER), dict(usd=999999.99), dict(ts=2000)):
        row, = check({**correct, **contradictory})["unresolved_exits"]
        assert row["destination"] is None and not row["known_self"]


def test_review_label_never_hides_a_real_exit_and_custody_is_explicit():
    def projected(label):
        m = dict(role="associate", label_role=label, weight=.3, address=B, research_only=True)
        index = perimeter.Index({"members": {B: m}})
        movements = [{"amount": 3e5, "ts": 100, "source": "l1_outbound", "destination": B},
                     {"amount": 4e5, "ts": 101, "source": "hl_withdraw", "destination": B}]
        return gaps.exits(movements, index=index, classify_destination=lambda *_: "eoa", min_amount=1e5)
    assert [r["gap"] for r in projected("identity")] == [gaps.PERSON, gaps.HL_WITHDRAWAL]
    assert [r["gap"] for r in projected("deposit")] == [gaps.EXCHANGE_DEPOSIT] * 2


def test_single_walk_including_possible_circle_mints(tmp_path, monkeypatch):
    calls = []
    def read(cluster):
        calls.append(cluster)
        return {A: []}
    monkeypatch.setattr(correlator, "records_by_wallet", read)
    from src.withdrawals import SYSTEM_USDC
    send = {"time": 1_700_000_000_000, "hash": TX,
            "delta": {"type": "send", "token": "USDC", "user": A, "destination": SYSTEM_USDC,
                      "amount": "500000", "usdcValue": "500000"}}
    monkeypatch.setattr(correlator, "load_all_records", lambda _: [send])
    result = correlator.collect_target_movements(A, config={"target_wallet": A}, data_dir=tmp_path)
    assert any(r["ref"] == TX for r in result["unresolved_exits"])
    assert len(calls) == 1


def test_contextual_or_wrong_episode_cannot_confirm_an_exchange_route():
    match = {"exit_gap": gaps.EXCHANGE_DEPOSIT, "deposit_ts": 1111, "deposit_ref": TX,
             "gap_hours": 1, "exit_destination": A}
    source = {"address": B, "entry": TX, "class": "exchange", "hop": 1,
              "family": ["deposit:" + A], "last_ts": 1100}
    record = {"resolver": 5, "complete": True, "entries": [{"ref": TX, "ts": 1111}], "sources": [source]}
    assert gaps.route_consistent(match, record) == (True, "same_exchange")
    assert gaps.route_consistent(match, {**record, "resolver": 3}) == (True, "route_unknown")
    assert gaps.route_consistent(match, {**record, "entries": []}) == (True, "route_unknown")
    for bad in ({"entry": OTHER}, {"context_only": True}, {"via_blocked": True},
                {"research_only": True}, {"last_ts": 1200}):
        permitted, reason = gaps.route_consistent(match, {**record, "sources": [{**source, **bad}]})
        assert permitted and reason == "route_unknown"
    unrelated = {**source, "family": ["deposit:" + C]}
    assert gaps.route_consistent(match, {**record, "sources": [unrelated]}) == (True, "exchange")


def test_payer_requires_the_actual_matching_payment_inside_the_credit_window():
    separate = dict(TRANSFER, id="eth:exit", tx_hash=OTHER, dst=C, ts=900)
    late = dict(TRANSFER, ts=1012)
    result = reconcile([separate, late], [CREDIT])
    assert not result["resolved"]
    assert "observed_payer" not in result["unresolved_exits"][0]["possible_return"]


def test_unusable_nonce_and_index_rows_cannot_claim_payouts():
    pay = {"user": A, "destination": A, "tx_hash": TX, "usd": 1e6, "ts": 937}
    def decide(nonce, row):
        debit = {"time": 1_000_000, "hash": TX, "delta": {"type": "withdraw", "nonce": nonce, "usdc": "1000000"}}
        return reconcile_movements([], [debit], {A, B}, {}, ledger_owner=A,
                                   withdrawal_destinations={str(nonce): row})
    for nonce in (0, "²", "0" * 5000 + "1", 2**64, "10.0", True):
        assert not decide(nonce, pay)["resolved"]
    for row in ({"nonce": 123}, {"tx_hash": None}, {"user": ""}, {"removed": True}, {"ts": 1301}):
        assert not decide(9, {**pay, **row})["resolved"]
    assert not decide(9, {"destination": A})["resolved"]
    assert not decide(9, {"observations": [{"destination": A}, {"destination": B, "user": B}]})["resolved"]


def test_bridge_credit_is_matched_by_reference_and_actual_payment_time():
    from src.boundary.provenance import RESOLVER_VERSION
    match = {"wallet": C, "exit_gap": gaps.EXCHANGE_DEPOSIT, "exit_ts": 1000, "deposit_ts": 1100,
             "deposit_ref": TX, "deposit_amount": 1_000_000.004201, "via": "bridge", "exit_destination": A}
    source = {"hop": 1, "entry": TX, "class": "exchange", "family": ["deposit:" + A],
              "address": B, "funding_ts": 1098, "last_ts": 1112}
    entry = {"ref": TX.upper(), "ts": 1111, "route": "bridge2", "payment_cutoff": 1100,
             "usd": 1_000_000.004201}
    def check(entry_delta=None, source_delta=None, **overrides):
        record = {"resolver": RESOLVER_VERSION, "complete": True, "account": C,
                  "entries": [{**entry, **(entry_delta or {})}], "sources": [{**source, **(source_delta or {})}]}
        return gaps.route_consistent({**match, **overrides}, record)
    assert check() == (True, "same_exchange")
    for change in ({"ts": 1099}, {"ts": 4701}, {"payment_cutoff": 1101},
                   {"usd": 1_000_000.004202}, {"route": "circle"}):
        assert check(change) == (True, "route_unknown")
    for change in ({"funding_ts": 999}, {"funding_ts": 1101}, {"funding_ts": 1100},
                   {"class": "busy", "family": []}, {"funding_ts": "bad"}):
        assert check(source_delta=change) == (True, "route_unknown")
    assert check(wallet=B) == check(via="cctp") == (True, "route_unknown")


def test_circle_funding_must_precede_the_source_chain_payment():
    from src.boundary.provenance import RESOLVER_VERSION
    match = {"wallet": C, "exit_gap": gaps.EXCHANGE_DEPOSIT, "exit_ts": 1000, "deposit_ts": 1111,
             "deposit_ref": TX, "deposit_amount": 1_000_000, "via": "cctp", "exit_destination": A}
    src = {"hop": 1, "entry": TX, "class": "exchange", "family": ["deposit:" + A], "address": B}
    record = {"resolver": RESOLVER_VERSION, "complete": True, "account": C,
              "entries": [{"ref": TX, "route": "circle", "usd": 1_000_000, "ts": 1111, "payment_cutoff": 1100}]}
    def check(ts, **changes):
        return gaps.route_consistent(match, {**record, "sources": [{**src, "last_ts": ts, **changes}]})
    assert check(1101) == (True, "route_unknown")
    assert check(1100, kind="circle_sender") == (True, "same_exchange")
    assert check(1099) == (True, "same_exchange")
