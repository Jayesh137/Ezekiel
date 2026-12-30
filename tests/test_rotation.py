"""Observable capital rotation. No candidate list, future labels or transactions supplied."""

import math

import pytest

from src import rotation

A, B, C, D = ("0x" + c * 40 for c in "abcd")


def event(w, t, usd, h, via="cctp"):
    return {"wallet": w, "ts": t, "amount": usd, "hash": f"0x{h:064x}", "via": via}


def sample():
    # Same interleaving and values as the Dec 5 control. Each side of
    # the first balance has a different partition of the $10M.
    return ([event(A, 100, 4e6, 1, "system_send"), event(A, 416, 6e6, 2, "system_send"),
             event(A, 1794, 4.5e6, 3, "system_send")],
            [event(B, 321, 299999.8, 11), event(B, 833, 9699999.4, 12),
             event(B, 1995, 4499999.6, 13)])


def find(exits, deposits, cutoff=5000, **kwargs):
    return rotation.find(exits, deposits, cutoff_s=cutoff, **kwargs)


def test_deposit_span_uses_only_distinct_observations_before_cutoff_and_never_gates_a_match():
    exits, credits = sample()
    report = find(exits, credits, 833)
    assert report["findings"]
    limited = report["coverage"]["deposit_overlap"]
    assert limited["exits"] == 2 and limited["full_hour"] == 0
    assert limited["routes"]["bridge"] == {"events": 0, "first_s": None, "last_s": None}
    assert limited["routes"]["cctp"] == {"events": 2, "first_s": 321, "last_s": 833}
    assert limited["start_s"] is None and limited["end_s"] is None
    # Two ranges overlap from 100 through 4016. The second exit at 416
    # has exactly one hour. The last lies inside but lacks a full hour.
    credits += [event(C, 100, 200000, 20, "bridge"), event(C, 4016, 900000, 21, "bridge"),
                event(D, 75, 123456, 22), event(D, 4035, 400000, 23)]
    stats = find(exits * 2, credits * 2)["coverage"]["deposit_overlap"]
    assert stats["exits"] == stats["inside"] == 3
    assert stats["full_hour"] == stats["material_full_hour"] == 2
    assert stats["full_hour_senders"] == 1
    assert stats["start_s"] == 100 and stats["end_s"] == 4016
    assert stats["routes"]["bridge"]["events"] == 2
    assert find(exits, credits, 4015)["coverage"]["deposit_overlap"]["full_hour"] == 0


def test_causal_first_detection_and_repeated_prefix_is_only_one_piece_of_evidence():
    e, d = sample()
    assert not find(e, d, 832)["findings"]
    (f,) = find(e, d, 833)["findings"]
    assert f["wallet"] == B and f["anchor"] == A
    assert f["first_match_ts"] == 833 and f["residual_usd"] == 0.8
    assert f["elapsed_s"] == 733 and f["exit_usd"] == 10_000_000
    assert f["deposit_usd"] == 9_999_999.2
    assert f["relation"] == "amount_and_time" and f["ownership"] == "unverified"
    assert f["parent_event_ids"] == sorted([p["hash"] for p in e[:2] + d[:2]])
    (grown,) = find(e, d)["findings"]
    assert grown["first_match_ts"] == 833 and grown["exit_usd"] == 14_500_000
    assert grown["residual_usd"] == 1.2 and len(grown["parent_event_ids"]) == 6
    assert grown["competing_wallets"] == []


def test_inputs_are_idempotent_and_a_future_conflict_cannot_remove_an_earlier_match():
    e, d = sample()
    assert find(e[::-1] + e, d + d)["findings"] == find(e, d)["findings"]
    conflict = dict(d[0], ts=8888, amount=500_000)
    assert find(e, d + [conflict], 833)["findings"] == find(e, d, 833)["findings"]
    report = find(e, d + [conflict], 9999)
    assert report["coverage"]["conflicts"] and not report["findings"]


def test_rival_credit_on_an_earlier_visit_does_not_hide_a_later_clean_rotation():
    e, d = sample()
    first = find(e, d)["findings"][0]
    rival = event(C, 730, 9999999.8, 44)
    later = event(A, 9100, 800000, 41, "system_send")
    credits = [event(B, 9200, 200000, 42), event(B, 9250, 599999.8, 43)]
    rows = find(e + [later], d + [rival] + credits, 10000)["findings"]
    latest, old = [r for r in rows if r["wallet"] == B]
    assert old["priority"] == "ambiguous" and old["competing_wallets"] == [C]
    assert old["matching_windows"] == first["matching_windows"] == 2
    assert latest["priority"] == "review" and latest["first_match_ts"] == 9250
    assert not latest["competing_wallets"]
    assert set(latest["parent_event_ids"]).isdisjoint(old["parent_event_ids"])
    assert rows == find([later] + e[::-1], credits + [rival] + d[::-1], 10000)["findings"]


def test_a_hash_sort_must_not_select_an_arbitrary_subset_of_same_second_credits():
    exits = [event(A, 100, 10e6, 11, "withdraw")]
    # 7 + 3 happens to match the exit, but another $5M has the same timestamp.
    for hashes in [(2, 3), (3, 2)]:
        deps = [event(B, 140, 7e6, 1), event(B, 160, 3e6, hashes[0]), event(B, 160, 5e6, hashes[1])]
        assert not find(exits, deps)["findings"]
    complete = [event(B, 140, 7e6, 1), event(B, 140, 3e6, 2)]
    assert find(exits, complete)["findings"][0]["deposit_usd"] == 10e6


def test_background_amount_frequency_uses_only_deposits_available_by_the_cutoff():
    e, d = sample()
    d += [event(C, 30, 9999998.8, 14), event(C, 40, 9999999.0, 15), event(D, 4900, 9999999.9, 16)]
    row, = find(e[:2], d, 833)["findings"]
    assert row["other_amount_recipients"] == 1 and row["interleaved"]
    later, = find(e[:2], d)["findings"]
    assert later["other_amount_recipients"] == 2


def test_avoid_false_conservation_through_future_funding_or_skipped_spend():
    e, d = sample()
    assert not find(e[:2], [dict(d[0], amount=8e6), dict(d[1], amount=2e6)])["findings"]
    assert not find(e[:2], [dict(d[0], ts=100), d[1]])["findings"]
    assert not find(e[:2], d[:2] + [event(B, 400, 100_000, 20)])["findings"]
    assert not find(e[:2] + [event(A, 300, 200_000, 20, "withdraw")], d[:2])["findings"]
    assert not find(e[:2], [d[0], dict(d[1], ts=4900)])["findings"]


def test_no_single_pair_or_percent_tolerance_or_unrelated_anchor_concatenation():
    e, d = sample()
    assert not find(e[2:], d[2:])["findings"]
    assert not find(e[:2], [d[0], dict(d[1], amount=9699900)])["findings"]
    assert not find(e[:2], [d[0], dict(d[1], amount=9700001)])["findings"]
    assert not find([e[0], dict(e[1], wallet=C)], d[:2])["findings"]
    assert not find(e, [dict(p, wallet=A) for p in d])["findings"]


def test_split_and_merge_can_cross_observed_deposit_feeds_and_ambiguity_stays_visible():
    e = [event(A, 1, 850_000, 1, "withdraw")]
    d = [event(B, 55, 400_000, 2, "bridge"), event(B, 60, 449999.9, 3)]
    coins = [event(C, 100, 500_000, 4), event(C, 200, 350_000, 5)]
    early = find(e, d + coins, 80)
    assert len(early["findings"]) == 1 and not early["findings"][0]["competing_wallets"]
    by = {f["wallet"]: f for f in find(e, d + coins)["findings"]}
    assert by[B]["competing_wallets"] == [C] and by[C]["competing_wallets"] == [B]
    assert all(f["priority"] == "ambiguous" for f in by.values())
    assert not find(e, d, exclude={B})["findings"]
    assert find([event(A, 10, 700_000, 1, "withdraw"), event(A, 13, 150_000, 2, "withdraw")],
                [event(D, 60, 849999, 3)])["findings"][0]["wallet"] == D


@pytest.mark.parametrize("bad", [{"amount": math.inf}, {"amount": math.nan}, {"amount": -1},
                                  {"hash": None}, {"hash": "0x" + "0" * 64}, {"ts": 0},
                                  {"wallet": "bad"}, {"via": "unverified"}])
def test_missing_or_invalid_events_are_counted_and_never_accepted(bad):
    e, d = sample()
    report = find(e[:2], [dict(d[0], **bad), d[1]])
    assert not report["findings"] and report["coverage"]["invalid"] == 1
