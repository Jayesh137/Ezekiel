"""Structural searches use observed counterparties, without making a flow claim."""
from datetime import UTC, datetime

import pytest

from src.trace import counterparties as cp
from src.trace import engine

A, P, Q, B, C, T, U = ("0x" + x * 40 for x in "abcdef1")
DAY = 86400
NOW = 21 * DAY
TOKENS = {("ethereum", "USDC"): {T}, ("ethereum", "USDT"): {U}}


def tx(a, b, day, n, units=1_000_000, token=T):
    h = f"0x{n:064x}"
    return {"id": f"ethereum:{h}:erc20:1", "tx_hash": h, "block": n, "src": a, "dst": b,
            "asset": "USDC" if token == T else "USDT", "kind": "erc20", "token_address": token,
            "ts": day * DAY, "chain": "ethereum", "amount": units, "amount_usd": units}


def links():
    # Neither of these reciprocal relationships is a trace of A's funds to B.
    return [tx(B, P, 1, 1), tx(P, B, 3, 2), tx(P, A, 7, 3), tx(A, P, 10, 4)]


def reading(w, chain):
    return {"txs": 12, "token_transfers": 20, "is_contract": False,
            "checked_at": datetime.fromtimestamp(NOW, UTC).isoformat()}


def search(rows, *, blocked=(), cutoff=NOW, cached=reading):
    return cp.find(rows, anchors={A}, excluded=set(blocked), tokens=TOKENS,
                   activity=cached, now=cutoff)


def test_retroactive_relationship_has_distinct_dates_transactions_and_no_recursive_expansion():
    observations = links() + [tx(B, C, 12, 6), tx(C, B, 13, 7)]
    report = search(observations)
    assert report == search(list(reversed(observations)) * 2)
    row, = report["findings"]
    assert row["wallet"] == B and row["relation"] == "reciprocal"
    assert row["peers"] == [P] and row["anchors"] == [A]
    assert row["first_match_ts"] == 10 * DAY
    assert row["ownership"] == "unverified" and row["research_only"]
    assert len(row["evidence"]) == len(row["parent_event_ids"]) == 4
    assert all(e["asset"] == "USDC" and e.get("tx_hash") for e in row["evidence"])
    assert not search(observations, cutoff=10 * DAY - 1)["findings"]
    assert C not in str(report)


@pytest.mark.parametrize("reverse", [False, True])
def test_two_observed_associates_need_the_same_direction_and_asset(reverse):
    support = links()[2:] + [tx(A, Q, 8, 5), tx(Q, A, 10, 6)]
    first = tx(B, P, 2, 7) if reverse else tx(P, B, 2, 7)
    second = tx(B, Q, 5, 8) if reverse else tx(Q, B, 5, 8)
    leads = search(support + [first, second])["findings"]
    assert len(leads) == 1 and leads[0]["wallet"] == B
    assert leads[0]["relation"] == ("common_sender" if reverse else "common_recipient")
    assert leads[0]["peers"] == [P, Q]
    assert len(leads[0]["evidence"]) == 6
    assert not search(support + [first] * 4)["findings"]
    assert not search(support + [first, dict(second, src=second["dst"], dst=second["src"])])["findings"]
    assert not search(support + [first, dict(second, token_address=U, asset="USDT")])["findings"]


def test_a_quiet_current_or_historical_measurement_must_exist_for_this_chain():
    for addr in (P, B):
        for bad in (None, {}, {"txs": 0, "is_contract": False}, {"txs": 2, "is_contract": True},
                    {"txs": 25000, "is_contract": False}):
            def cached(w, c, addr=addr, bad=bad):
                return bad if addr == w else reading(w, c)
            assert not search(links(), cached=cached)["findings"]
        assert not search(links(), blocked=[addr])["findings"]
    # Stale readings are allowed only for the review queue. Refresh before follow-up.
    row, = search(links(), cutoff=NOW + 32 * DAY)["findings"]
    assert set(row["needs_refresh"]) == {P, B}


def test_conflicts_hubs_opaque_tokens_and_batches_cannot_create_evidence():
    rows = links()
    for change in ({"token_address": U}, {"kind": "internal"}, {"spam": True}, {"ts": 3 * DAY},
                   {"removed": True}, {"amount": 0}, {"amount_usd": float("nan")},
                   {"amount": 1, "amount_usd": 1}, {"chain": "base"}):
        assert not search([dict(rows[0], **change), *rows[1:]])["findings"]
    assert not search(rows + [dict(rows[0], amount=5)])["findings"]
    assert not search(rows + [dict(rows[0], id="another log", dst=C)])["findings"]
    crowded = [tx(P, f"0x{1000+i:040x}", 10, 1000+i) for i in range(30)]
    assert not search(rows + crowded)["findings"]


def test_unpriced_or_unconfirmed_relationships_do_not_reach_the_money_model_or_alerts():
    class Activity:
        cached = staticmethod(reading)

    rows = links()
    def run(excluded=(), extra=None):
        return engine.run(cluster={A}, registry={}, previous={}, hl_store={},
                          l1_records_for=lambda ws: {w: [e for e in rows if w in (e["src"], e["dst"])] for w in ws},
                          hl_post=None, activity=Activity(), sweep=None, services=set(), inferred=set(),
                          already_swept={P}, now_ts=NOW, review_tokens=TOKENS,
                          review_excluded=set(excluded), code=extra,
                          budgets={"hl_reads": 0, "classify_reads": 0, "l1_sweeps": 0})

    report = run()
    assert report["counterparty_review"]["findings"][0]["wallet"] == B
    assert not report["new_reached"] and not report["new_links"]
    assert not run([B])["counterparty_review"]["findings"]
    assert not run(extra={f"ethereum:{P}": True})["counterparty_review"]["findings"]


def test_disputed_payment_cannot_earn_a_ledger_read_or_activity_refresh():
    observations = links()
    observations[0].update(log_index=1, raw_value="1000000000000", transaction_index=5)
    report = search(observations)
    first = report["findings"][0]["evidence"][0]
    for k in ("log_index", "raw_value", "block", "transaction_index"):
        assert first[k] == observations[0][k]
    previous = {"computed_at": datetime.fromtimestamp(NOW, UTC).isoformat(),
                "counterparty_review": report}

    def follow():
        return cp.followups(previous, anchors={A}, blocked=lambda *_: False, activity=reading, now=NOW)

    assert follow() == ([B], [])
    report["findings"][0]["payment_check"] = "disputed"
    assert follow() == ([], [])


def native(a, b, day, n, amount=100):
    h = f"0x{n:064x}"
    return dict(tx(a, b, day, n), kind="native", asset="ETH", token_address=None,
                id=f"ethereum:{h}:native:0", amount=amount, amount_usd=None,
                value_basis="price_unavailable")


def test_native_review_can_recover_a_peer_without_a_quote_or_a_later_token_label():
    rel = [*links()[2:], native(P, B, 2, 5), native(B, P, 12, 6)]
    report = search(rel)
    row, = report["findings"]
    assert row["wallet"] == B and row["relation"] == "native_reciprocal"
    assert row["ownership"] == "unverified" and row["first_match_ts"] == 12 * DAY
    assert report["coverage"]["native_payments"] == 2
    assert sum(e["kind"] == "native" for e in row["evidence"]) == 2
    assert report == search(list(reversed(rel)) * 2)
    assert not search(rel, cutoff=12 * DAY - 1)["findings"]
    assert not cp.find(rel, anchors={A}, excluded=set(), tokens=TOKENS,
                       activity=reading, now=NOW, include_native=False)["findings"]
    assert not search(rel[2:] + [native(P, A, 4, 7), native(A, P, 8, 8)])["findings"]
    assert not search(rel, blocked={P})["findings"]
    assert not search(rel, blocked={B})["findings"]


def test_native_reciprocity_requires_two_dates_material_value_and_only_plain_top_level_eth():
    base = [*links()[2:], native(P, B, 2, 5)]
    leg = native(B, P, 12, 6)
    for changes in ({"asset": "USDC"}, {"amount": 99.99}, {"amount": float("nan")},
                    {"kind": "internal"}, {"kind": "erc20"}, {"token_address": T},
                    {"chain": "base"}, {"ts": 2 * DAY + 3}, {"id": "bogus"}, {"removed": True},
                    {"amount": 0}, {"src": P, "dst": B}, {"raw_value": "1"}):
        assert not search([*base, dict(leg, **changes)])["findings"]
    assert not search([*base, leg, dict(leg, dst=C, id="second")])["findings"]
    assert not search([*base, tx(B, P, 12, 6)])["findings"]


def test_overlap_is_one_queue_item_with_shared_legs_counted_once():
    observations = [*links(), native(P, B, 1, 6), native(B, P, 2, 7)]
    row, = search(observations)["findings"]
    assert row["relation"] == "reciprocal"
    assert {p["relation"] for p in row["proofs"]} == {"reciprocal", "native_reciprocal"}
    assert len(set(row["parent_event_ids"])) == len(row["evidence"]) == 6
    assert all(len(p["parent_event_ids"]) == 4 for p in row["proofs"])
    assert search(observations) == search(observations[::-1])


def repeated():
    return links()[2:] + [native(B, P, 1, 11, 500), native(B, P, 4, 12, 1000)]


def zero(w, chain):
    return dict(reading(w, chain), txs=0, token_transfers=0) if w == B else reading(w, chain)


def test_unpriced_repeated_sender_is_an_inquiry_even_with_contradictory_counters():
    rows = repeated()
    report = search(rows, cached=zero)
    assert report == search(list(reversed(rows)) * 2, cached=zero)
    assert not report["findings"]
    item, = report["inquiries"]
    assert item["relation"] == "repeated_sender" and item["wallet"] == B
    assert item["unmeasured"] == [B] and item["needs_refresh"] == [B]
    assert item["first_match_ts"] == 10 * DAY
    assert len(item["parent_event_ids"]) == 4
    assert item["research_only"] and item["ownership"] == "unverified"
    assert not search(rows, cutoff=10 * DAY - 1)["inquiries"]
    assert not search(rows, blocked=[B])["inquiries"]
    assert not search(rows, blocked=[P])["inquiries"]
    assert not search(rows, cached=lambda *_: None)["inquiries"]  # intermediary unmeasured
    # A dated, measured lead still belongs in its own queue.
    measured, = search(rows)["inquiries"]
    assert not measured["unmeasured"] and not measured["needs_refresh"]
    for state in (dict(is_contract=True, txs=0), dict(is_contract=False, txs=20000)):
        assert not search(rows, cached=lambda w, c, s=state: s if w == B else reading(w, c))["inquiries"]


def test_only_spaced_one_way_single_asset_payments_may_prompt_an_inquiry():
    base = links()[2:] + [tx(P, B, 3, 5, 500_000)]
    last = tx(P, B, 4, 6, 500_000)
    row, = search([*base, last])["inquiries"]
    assert row["relation"] == "repeated_recipient" and row["wallet"] == B
    for change in ({"ts": 4 * DAY - 1}, {"amount": 499999, "amount_usd": 499999},
                   {"token_address": U, "asset": "USDT"}, {"tx_hash": base[-1]["tx_hash"]},
                   {"removed": True}, {"isError": "1"}, {"txreceipt_status": "0"}):
        assert not search([*base, dict(last, **change)])["inquiries"]
    assert not search([*base, base[-1]])["inquiries"]
    assert not search([*base, last, dict(last, amount=98)])["inquiries"]
    assert not search([*base, last, dict(last, id="batch", dst=C)])["inquiries"]
    assert not search([*base, last, tx(A, B, 3, 55)])["inquiries"]
    assert not search(repeated() + [native(P, B, 6, 13)])["inquiries"]
    assert not search(repeated() + [tx(B, C, 3, 51), tx(B, C, 9, 52)])["findings"]


def test_recheck_never_skips_measurement_or_reuses_disputed_or_revoked_leads():
    report = search(repeated(), cached=zero)
    previous = {"computed_at": datetime.fromtimestamp(NOW, UTC).isoformat(),
                "counterparty_review": report}

    def follow(cached=zero, blocked=lambda *_: False, now=NOW):
        return cp.followups(previous, anchors={A}, blocked=blocked, activity=cached, now=now)

    assert follow() == ([], [(B, "ethereum")])
    assert follow(reading) == ([], [])  # previous measurement still unresolved
    assert follow(blocked=lambda w, _: w == B) == ([], [])
    assert follow(now=NOW + DAY + 1) == ([], [])
    assert follow(lambda w, c: {"is_contract": True} if w == B else reading(w, c)) == ([], [])
    report["inquiries"][0]["payment_check"] = "disputed"
    assert follow() == ([], [])
    previous["counterparty_review"] = search(repeated())
    assert follow(reading) == ([], [])
    previous["counterparty_review"]["inquiries"][0]["payment_check"] = "direct"
    assert follow(reading) == ([B], [])


def test_enrolling_intermediary_preserves_unpriced_direct_payments_without_inventing_a_peer():
    def run(rows, **kw):
        return cp.find(rows, anchors={A, P}, excluded=set(), tokens=TOKENS,
                       activity=zero, now=NOW, **kw)["inquiries"]

    item, = run(repeated())
    assert item["relation"] == "paid_anchor_eth"
    assert item["peers"] == [] and item["anchors"] == [P] and item["unmeasured"] == [B]
    assert len(item["evidence"]) == 2
    assert not run(repeated(), include_native=False)
    assert not run([dict(e, amount_usd=2e6) for e in repeated()])
    assert not run([native(P, B, 1, 10), native(P, B, 1, 11)])
    receipt, = run([native(P, B, 1, 10), native(P, B, 3, 11)])
    assert receipt["relation"] == "received_anchor_eth"
