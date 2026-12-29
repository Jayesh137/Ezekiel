"""Event order must come from the chain. A missing position cannot be treated as zero."""
import pytest

from src.chain.collect import normalise_row
from src.trace import engine, value

A, B, C, D, TOKEN = ["0x" + x * 40 for x in "abcde"]
TX, OTHER = ("0x" + c * 64 for c in "12")


def leg(src, dst, *, log=None, position=None, tx=TX, amount=100):
    return normalise_row({
        "hash": tx, "from": src, "to": dst, "timeStamp": "500", "blockNumber": "81",
        "tokenSymbol": "USDC", "contractAddress": TOKEN, "tokenDecimal": "6",
        "value": str(amount * 10**6), "logIndex": log, "transactionIndex": position,
    }, {"name": "base", "chain_id": 8453, "native": "ETH"}, "erc20", lambda *_: None)


def trace(*rows, reverse=False, stats=None):
    return value.his_money(engine.l1_edges(rows), seeds={C if reverse else A}, boundaries=set(),
                           upstream=reverse, diagnostics=stats)


@pytest.mark.parametrize("reverse", [False, True])
def test_exact_log_order_can_explain_one_transaction_without_reusing_its_balance(reverse):
    rows = [leg(A, B, log=0), leg(B, C, log="0x2", amount=60), leg(B, D, log=3, amount=70)]
    stats = {}
    answer = trace(*reversed(rows), reverse=reverse, stats=stats)
    found = answer[A if reverse else C]
    # Reverse allocation shares the earlier $100 across $130 of later
    # payments. Forward replay can pay the first $60 in full.
    assert found["path_usd"] == (round(60 * 100 / 130, 2) if reverse else 60)
    assert trace(*rows[:2], reverse=reverse)[A if reverse else C]["path_usd"] == 60
    assert [r["log_index"] for r in found["path"]] == [0, 2]
    assert [r["tx_hash"] for r in found["path"]] == [TX, TX]
    assert stats["ordered_logs"] == 3
    if not reverse:
        assert answer[D]["in_usd"] == 40
    # Reversing the chain's ordering, rather than file order, disqualifies the leg.
    rows[0] = leg(A, B, log=4)
    assert (A if reverse else C) not in trace(*rows, reverse=reverse)


def test_order_distinct_transactions_by_their_position_without_sorting_legs_by_hash():
    first = leg(A, B, position=0, tx=OTHER)
    second = leg(B, C, position="0x1")
    stats = {}
    answer = trace(second, first, stats=stats)
    assert stats["ordered_transactions"] == 2
    assert [r["transaction_index"] for r in answer[C]["path"]] == [0, 1]
    assert A in trace(second, first, reverse=True)
    assert C not in trace(leg(A, B, position=2, tx=OTHER), second)
    assert C not in trace(leg(A, B, position=1), second)


def test_no_assumed_order_for_partial_evidence_or_conflicting_positions():
    first, second = leg(A, B, log=1), leg(B, C, log=2)
    assert C not in trace(first, leg(B, C))
    assert C not in trace(first, dict(second, block=0))
    assert C not in trace(first, leg(B, C, log=1, tx=OTHER))
    assert C not in trace(dict(first, transaction_index=2), leg(B, C, log=2, position=1, tx=OTHER))
    assert C not in trace(dict(first, block_hash=TX), dict(second, block_hash=OTHER))
    # An unrelated token doesn't supply or invalidate order in this balance.
    assert C in trace(first, second, dict(leg(B, D), token_address=A))


def test_historical_zero_is_ambiguous_but_other_legacy_log_positions_are_recoverable():
    def old(index, src=A, dst=B):
        rec = leg(src, dst, log=index)
        for k in ("raw_value", "transaction_index", "log_index"):
            rec.pop(k, None)
        return rec

    assert C in trace(old(1), old(2, B, C))
    assert C not in trace(old(0), old(2, B, C))
    assert C not in trace(dict(old(1), id="unknown:123"), old(2, B, C))


def test_conflicting_observations_of_the_same_position_do_not_pass_through():
    first, second = leg(A, B, log=1), leg(B, C, log=2)
    stats = {}
    assert C not in trace(first, second, dict(first, transaction_index=3), stats=stats)
    assert stats["conflicts"] == 1
