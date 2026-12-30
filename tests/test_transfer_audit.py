from scripts.audit_transfer_identity import audit
from src.chain.collect import write_records


def test_audit_distinguishes_true_repeats_from_archive_and_page_overlap(tmp_path):
    a, b, c = ("0x" + letter * 40 for letter in "abc")
    tx = "0x" + "a" * 64

    def log(i, **updates):
        return {"chain": "base", "chain_id": 8453, "id": f"base:{tx}:erc20:{i}",
                "kind": "erc20", "tx_hash": tx, "src": a, "dst": b,
                "token_address": "0x" + "d" * 40, "amount": 99.25, **updates}

    # Two true identical transfers, one different amount, one more payee.
    # The old zero position is ambiguous and the second file is a re-read.
    first = [log(0), log(1), log(2), log(3, amount=9925), log(4, dst=c)]
    for key in ("01", "02"):
        write_records(tmp_path / f"2026-10-{key}.json", first)
    result = audit(tmp_path)
    assert result["indexed_events"] == 4 and result["unknown_index_rows"] == 2
    assert result["repeated_rows"] == 4
    assert result["wallet_transactions"] == 2
    assert result["observations"] == 7 and result["old_retained"] == 2
    assert result["new_retained"] == 5 and result["identical_repeats"] == 2
    assert result["order_and_overlap_stable"] is True
    assert result["lost_distinguishable"] == 0
