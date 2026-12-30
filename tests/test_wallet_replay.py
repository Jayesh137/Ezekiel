"""Frozen real-world proxy. All wallets are retained as matching alternatives."""

import pytest

from scripts import replay_wallet_discovery as replay


def test_real_control_as_of_then_and_with_late_enrollment():
    report = replay.evaluate(replay.load_sample(), shifts=False)
    assert report["population"] == {"exits": 215, "deposits": 10368, "twap_actions": 1163}
    assert report["as_known"]["anchors"] == 3
    assert report["as_known"]["leads"] == 0
    overlap = report["coverage"]["deposit_overlap"]
    assert overlap["full_hour"] == overlap["inside"] == 14
    assert overlap["material_full_hour"] == 12 and overlap["full_hour_senders"] == 3
    assert overlap["exits"] == 215
    assert report["later_anchors"] == {
        "enrolled": 3, "exits": 169, "exits_full_hour": 7, "held_out": 13,
        "with_deposits": 2, "deposits": 7, "near_exit": 1, "leads": 0, "retrieved": 0,
    }
    assert report["pre_credit_leads"] == 0 and report["without_receiver"] == 0
    first = report["first_split"]
    assert first["match_ts"] == 1796482091 and first["deposit_usd"] == 9999999.2
    assert first["rank"] == 1 and first["recipients"] == 3013
    assert report["old_matcher_ts"] == 1796483253
    assert report["earlier_s"] == 1162
    assert report["leads"] == 1 and report["coverage"]["recipients"] == 3247
    assert report["residual_usd"] == 1.2
    trading = report["orders"]
    assert trading["raw_pairs"] == 1495 and trading["unique_pairs"] == 39
    assert trading["raw_accounts"] == 120 and trading["usable_orders"] == 1149
    assert trading["archived_no_prices"] == 37
    assert trading["late_matches"] == 3 and trading["unlinked_pairs"] == 1
    assert trading["seconds_before_order"] == 125
    assert trading["case_durations"] == [15, 15, 10]
    assert trading["matched_funding_pairs"] == 1
    assert trading["first_unlinked_watermark_ms"] == 1796483296396
    assert trading["previous_watermark_pairs"] == 0
    assert not report["validated_ownership"]
    proof = report["settlement"]
    assert proof["status"] == "matched" and proof["ownership"] == "unverified"
    assert proof["messages"] == 6 and proof["direct_payments"] == 4
    assert proof["seconds_before_split"] == 570 and proof["first_payment_ts"] == 1796481521
    assert proof["first_relay_ts"] == 1796481573
    assert proof["cumulative_payment_sum_usd"] == 24799999.007546
    assert proof["direct_payment_total_usd"] == 14499999.404288
    assert proof["allocated_usd"] == 14499999.4
    assert proof["ordered_capacity_usd"] == 14499999.4
    assert proof["fees_usd"] == 1.2 and proof["other_payment_usd"] == 0.004288
    assert proof["ledger_fees_usdc"] == 1.005594
    assert proof["unresolved"] == 0 and proof["iris_queries"] == 6
    assert "events" not in proof
    relay = report["bridge2"]
    assert relay["credit_status"] == "credited" and relay["wallet"].startswith("0x091159a8")
    assert relay["ordered_capacity_usd"] == 6999999.0 and relay["paid_usd"] == 6999999.009999
    assert relay["payment_shortfall_usd"] == 0.000001
    assert relay["seconds_until_deposit"] == 41 and relay["seconds_until_credit"] == 13
    assert relay["ownership"] == "unverified" and relay["direct_payments"] == 2
    assert "events" not in relay
    later = report["holdouts"]
    assert later["2026-12-06"]["actions"] == 1164
    assert later["2026-12-06"]["usable_orders"] == 1157
    assert later["2026-12-06"]["raw_pairs"] == 1514
    assert later["2026-12-06"]["unique_pairs"] == 29
    assert later["2026-12-06"]["unlinked_pairs"] == 0
    assert later["2026-12-07"]["actions"] == 1246
    assert later["2026-12-07"]["usable_orders"] == 1225
    assert later["2026-12-07"]["raw_pairs"] == 1501
    assert later["2026-12-07"]["unique_pairs"] == 38
    assert later["2026-12-07"]["unlinked_pairs"] == 0


def test_a_single_exit_can_find_a_payee_without_the_order_or_deposit_population():
    sample = replay.load_sample()
    raw = sample["settlement"]
    view = replay.circle_from_exit(raw, sample["meta"]["snapshot"], details=True)
    assert view["wallet"] == sample["meta"]["receiver"]
    assert view["ownership"] == "unverified" and view["credit_status"] == "credited"
    assert view["ordered_capacity_usd"] == view["paid_usd"] == 300000
    assert view["net_credit_usd"] == 299999.8 and view["seconds_until_credit"] == 6
    assert view["seconds_until_deposit"] == 52
    assert len(view["events"]["parent_event_ids"]) == 14
    # Withhold the payee's entire ledger. The address must still be found.
    raw["ledger"] = raw["ledger"][:1]
    limited = replay.circle_from_exit(raw, sample["meta"]["snapshot"], details=False)
    assert limited["wallet"] == view["wallet"] and limited["credit_status"] == "missing"
    assert limited["net_credit_usd"] is None and "events" not in limited


def test_replay_binds_every_ledger_leg_before_checking_the_selected_receipts():
    sample = replay.load_sample()
    proof = replay.evaluate(sample, shifts=False, details=True)["settlement"]
    assert proof["events"]["payments"][0]["event_id"].startswith("arbitrum:0x44bc12cc")
    assert len(proof["events"]["parent_event_ids"]) == proof["references"]
    assert not any("nonce" in r for r in sample["exits"])
    sample["settlement"]["ledger"][-1]["delta"]["amount"] = "4499999.61"
    with pytest.raises(ValueError, match="ledger"):
        replay.evaluate(sample, shifts=False)


def test_time_shifts_preserve_withdrawal_sizes_and_clock_gaps_and_exclude_the_observed_day():
    stamps = [100, 416, 1794]
    exits = [{"ts": 2 * 86400 + ts, "amount": 7} for ts in stamps]
    runs = list(replay.shifted(exits, 0, 4 * 86400))
    assert [d for d, _ in runs] == [-2, -1, 1]
    assert all([r["amount"] for r in rows] == [7, 7, 7] for _, rows in runs)
    assert all([r["ts"] % 86400 for r in rows] == stamps for _, rows in runs)


def test_phase_controls_preserve_whole_schedules_and_have_no_real_references():
    from random import Random
    rows = [{"user": a, "time": t, "size": t, "ref": "real", "block": 10}
            for a in ("a", "b") for t in (110000, 130000)]
    shifted = replay.shift_orders(rows, 100000, 175000, Random(5))
    assert all(row["time"] >= 100000 and row["time"] < 175000 for row in shifted)
    assert [r["size"] for r in shifted] == [r["size"] for r in rows]
    assert (shifted[1]["time"] - shifted[0]["time"]) % 75000 == 20000
    assert shifted[2]["time"] != shifted[0]["time"]
    assert all(r["ref"].startswith("simulation:") and r["block"] is None for r in shifted)
    assert rows[0]["time"] == 110000 and rows[0]["ref"] == "real"


def test_shifted_order_experiments_use_all_accounts_and_report_any_match_before_the_selected_pair():
    sample = replay.load_sample()
    first = replay.schedule_controls(sample, 2)
    assert first == replay.schedule_controls(sample, 2)
    assert len(first) == 3
    assert [x["observed"] for x in first.values()] == [1, 0, 0]
    assert [x["deposits"] for x in first.values()] == [64, 25, 30]
    for window in first.values():
        for name in ["local", "full_window"]:
            sim = window[name]
            assert sim["trials"] == 2 and sim["with_any"] >= sim["with_control"]
