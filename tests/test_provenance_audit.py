"""A row is temporally contradicted only when every observed payment came later."""

from scripts.audit_provenance import audit


def test_bounded_audit_distinguishes_mixed_and_unresolvable_entries():
    account = {"resolver": 3, "complete": True, "unreadable": [{"error": "short read"}],
               "entries": [{"ref": "a", "ts": 10}, {"ref": "a", "ts": 10},
                           {"ref": "b", "ts": 20}, {"ref": "b", "ts": 25}],
               "sources": [{"hop": 2, "chain": "hyperliquid", "first_ts": 11, "last_ts": 12,
                            "entry": "a", "usd": 1_000},
                           {"hop": 2, "chain": "hyperliquid", "first_ts": 1, "last_ts": 12,
                            "entry": "a", "usd": 2_000},
                           {"hop": 2, "chain": "hyperliquid", "first_ts": 10, "last_ts": 10,
                            "entry": "a", "usd": 3_000},
                           {"hop": 1, "kind": "first_gas", "entry": "b", "first_ts": 35},
                           {"hop": 1, "kind": "first_gas", "entry": "a", "first_ts": 15,
                            "last_ts": 15, "unvalued": 1},
                           {"hop": 2, "chain": "arbitrum", "entry": None, "first_ts": 5}]}
    counts = audit({"foo": account})
    assert counts["accounts"] == counts["complete_despite_read_errors"] == 1
    assert counts["resolver_versions"] == {"3": 1}
    assert counts["source_rows"] == 6 and counts["unresolved_entry_time"] == 2
    assert counts["hyperliquid_hop2"] == {"rows": 3, "entirely_later": 1, "overlap_later": 1}
    assert counts["first_gas"]["entirely_later"] == counts["unpriced_only"] == 1
    assert counts["accounts_with_later_source"] == 1
    assert audit({})["source_rows"] == 0


def test_reuse_is_scoped_to_account_chain_and_distinct_credits():
    one = {"ref": "hl-1", "unit_ref": "source", "route": "unit", "source_chain": "ethereum"}
    two = {**one, "ref": "hl-2"}
    rows = {"a": {"entries": [one, one, two, dict(one, source_chain="bitcoin")]},
            "b": {"entries": [two]}}
    assert audit(rows)["unit"] == {"credits": 4, "unique_sources": 3, "reused_sources": 1,
                                   "accounts_with_reuse": 1, "missing_reference": 0}
