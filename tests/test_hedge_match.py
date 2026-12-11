# tests/test_hedge_match.py
"""Hedge match: a wallet holding his size on the other side of his book.

He sizes hedges to his shorts (195,500 LINK short against 195,499.95 LINK in
0xf078969e, 2026-12-11), so a holding at his size is a fingerprint. These pin
what he is looked for at, how rare a match is, and when a match may page.
"""

import pytest

from src import hedge_match as hm

F078 = "0xf078969e55cabf9ae3f26afeb5ec627b4430f19e"
A = "0x" + "a1" * 20
B = "0x" + "b2" * 20


def _book():
    return {
        "BTC": {"size": -400.0, "side": "short", "net_value": -18_800_000.0},
        "ETH": {"size": -13_950.0, "side": "short", "net_value": -20_300_000.0},
        "LINK": {"size": -195_500.0, "side": "short", "net_value": -1_410_000.0},
        "HYPE": {"size": -433_080.0, "side": "short", "net_value": -25_984_800.0},
        "xyz:SP500": {"size": 1_000.0, "side": "long", "net_value": 7_000_000.0},
        "TINY": {"size": -10.0, "side": "short", "net_value": -1_000.0},
    }


def _hedges():
    return [
        {"coin": "BTC", "spot": 2.0, "complete": True},
        {"coin": "ETH", "spot": 10_000.0, "complete": True},
        {"coin": "LINK", "spot": 195_499.95, "complete": True},
        {"coin": "HYPE", "spot": 703_080.0, "complete": True},
    ]


def _by(rows):
    return {(r["coin"], r["side"], r["basis"]): r["size"] for r in rows}


def test_wants_follow_what_his_own_spot_leaves_open():
    got = _by(hm.wants(_book(), _hedges()))
    assert got == {
        # 2 BTC of spot leaves 398, inside the 2% band of 400: one search, not two
        ("BTC", "long", "short"): 400.0,
        # 10,000 ETH of spot leaves 3,950: both sizes are searched
        ("ETH", "long", "short"): 13_950.0,
        ("ETH", "long", "residual"): 3_950.0,
        # covered: his own wallets should be found there (the positive control)
        ("LINK", "long", "control"): 195_500.0,
        ("HYPE", "long", "control"): 433_080.0,
        # 270,000 HYPE of spot beyond the short: a short elsewhere squares it
        ("HYPE", "short", "excess"): 270_000.0,
        # a long of his: a short of its size
        ("xyz:SP500", "short", "long"): 1_000.0,
    }


def test_a_control_expects_only_his_single_holdings_at_its_size():
    hedges = [{"coin": "LINK", "spot": 195_499.95, "complete": True, "holdings": [
        {"wallet": F078, "chain": "ethereum", "token": "LINK", "underlying": 195_499.95},
        {"wallet": A, "chain": "ethereum", "token": "LINK", "underlying": 0.5},
    ]}, {"coin": "HYPE", "spot": 703_080.0, "complete": True, "holdings": [
        {"wallet": A, "chain": "hyperliquid", "token": "HYPE", "underlying": 600_000.0},
        {"wallet": B, "chain": "hyperliquid", "token": "HYPE", "underlying": 103_080.0},
    ]}]
    book = {"LINK": _book()["LINK"], "HYPE": _book()["HYPE"]}
    controls = {r["coin"]: r["expect"] for r in hm.wants(book, hedges) if r["basis"] == "control"}
    # LINK sits in one wallet at the short's size: findable. HYPE is split
    # across two wallets, neither near 433,080: no holding can be found.
    assert controls == {"LINK": [{"wallet": F078, "chain": "ethereum", "token": "LINK"}],
                        "HYPE": []}


def test_an_unread_spot_reading_never_makes_a_coin_a_control():
    hedges = [{"coin": "LINK", "spot": 195_499.95, "complete": False}]
    got = _by(hm.wants({"LINK": _book()["LINK"]}, hedges))
    # A failed balance read makes the spot a lower bound: still searched, and
    # its residual is not trusted.
    assert got == {("LINK", "long", "short"): 195_500.0}


def test_a_want_carries_its_price_and_dollar_size():
    row = next(r for r in hm.wants(_book(), _hedges()) if r["basis"] == "residual")
    assert row["price"] == pytest.approx(20_300_000.0 / 13_950.0)
    assert row["usd"] == pytest.approx(3_950.0 * 20_300_000.0 / 13_950.0)


@pytest.mark.parametrize("size, step", [
    (400.0, 200.0), (195_500.0, 500.0), (13_950.0, 50.0), (7_000_000.0, 1_000_000.0),
    (5_227.0, 1.0), (100.0, 100.0), (2.5, 0.5), (397.91, 0.01),
])
def test_round_step_is_the_coarsest_1_2_5_unit_the_size_is_a_multiple_of(size, step):
    assert hm.round_step(size) == pytest.approx(step)


def test_chance_scales_the_local_density_to_the_deviation():
    values = [90, 91, 92, 93, 94, 106, 107, 108, 109, 110, 100.05]
    got = hm.chance(values, 100.0, 0.001)
    # (10 holders 2-25% away + 0.5) / (2 x 0.23) per unit, times 2 x 0.001;
    # the holder inside the 2% core is the match's own band and is not density
    assert got["local"] == pytest.approx(10.5 / 0.46 * 0.002)
    assert got["round"] == 0.0           # nobody at 200, the one round neighbour in range
    assert got["chance"] == pytest.approx(got["local"])


def test_chance_counts_holders_crowding_equally_round_sizes():
    values = [200.0, 600.0, 600.1, 800.0]
    got = hm.chance(values, 400.0, 0.0)
    # 400 steps by 200: neighbours 200, 600, 800 hold 1, 2, 1 within 0.05%
    assert got["round"] == pytest.approx(4 / 3)
    assert got["chance"] == pytest.approx(4 / 3)


def test_an_unround_size_has_no_round_neighbours():
    assert hm.chance([5_223.0, 5_231.0], 5_227.0, 0.0)["round"] == 0.0


def test_an_empty_pool_still_carries_a_half_count_of_chance():
    got = hm.chance([], 1_000.0, 0.0)
    assert got["chance"] == pytest.approx(0.5 / 0.46 * 2 * hm.DELTA_MIN)


def test_matches_keep_holdings_within_two_percent_and_set_his_wallets_apart():
    want = {"coin": "BTC", "side": "long", "basis": "short", "size": 400.0}
    rows = [{"address": A, "size": 400.5}, {"address": B, "size": 420.0},
            {"address": F078, "size": 401.0}]
    found, controls = hm.find_matches(want, rows, his={F078})
    assert [(m["address"], m["deviation"]) for m in found] == [(A, pytest.approx(0.00125))]
    assert [c["address"] for c in controls] == [F078]


def test_his_own_holding_is_left_out_of_the_strangers_density():
    want = {"coin": "LINK", "side": "long", "basis": "control", "size": 100.0}
    rows = [{"address": F078, "size": 110.0}, {"address": A, "size": 100.0}]
    found, _ = hm.find_matches(want, rows, his={F078})
    # Only A counts toward chance; F078 at 110 would otherwise be density.
    assert found[0]["chance"] == pytest.approx(0.5 / 0.46 * 2 * hm.DELTA_MIN)


def test_chance_any_sums_every_search_at_the_same_deviation():
    searches = [([90.0, 110.0], 100.0), ([], 5_227.0)]
    one = hm.chance([90.0, 110.0], 100.0, 0.001)["chance"]
    two = hm.chance([], 5_227.0, 0.001)["chance"]
    assert hm.chance_any(searches, 0.001) == pytest.approx(one + two)


def test_only_a_rare_match_on_a_hyperliquid_account_pages():
    rare_hl = {"on_hl": True, "chance_any": 0.04, "known": False, "is_contract": False}
    assert hm.severity(rare_hl) == "HIGH"
    assert hm.severity({**rare_hl, "chance_any": 0.2}) is None
    assert hm.severity({**rare_hl, "on_hl": False}) is None
    assert hm.severity({**rare_hl, "on_hl": None}) is None       # unread is not on HL
    assert hm.severity({**rare_hl, "known": True}) is None
    assert hm.severity({**rare_hl, "is_contract": True}) is None


@pytest.mark.parametrize("his_before, his_after, held_before, held_after, want", [
    (400.0, 500.0, 400.5, 500.4, True),     # he added 100, the holding added ~100
    (400.0, 500.0, 400.5, 400.5, False),    # he moved, the holding did not
    (400.0, 500.0, 400.5, 450.0, False),    # it moved, but not by his amount
    (400.0, 300.0, 400.5, 300.6, True),     # he cut 100, the holding cut ~100
    (400.0, 401.0, 400.5, 470.0, None),     # he did not move (inside 2%): nothing to follow
])
def test_a_holding_tracks_him_when_it_moves_by_his_amount(his_before, his_after, held_before,
                                                           held_after, want):
    assert hm.tracks(his_before, his_after, held_before, held_after) is want


# --- one run: wants served by pools ------------------------------------------

NOW = "2026-12-11T10:00:00+00:00"
LATER = "2026-12-11T11:00:00+00:00"


def _pool(pool, token, coin, side, rows, read_ok=True):
    return {"pool": pool, "token": token, "coin": coin, "side": side, "read_ok": read_ok,
            "rows": [{"address": a, "size": s} for a, s in rows]}


BTC_WANT = {"coin": "BTC", "side": "long", "basis": "short", "size": 400.0, "price": 47_000.0}
LINK_CONTROL = {"coin": "LINK", "side": "long", "basis": "control", "size": 195_500.0,
                "price": 7.2, "expect": [{"wallet": F078, "chain": "ethereum", "token": "LINK"}]}


def test_evaluate_finds_strangers_at_his_size_and_his_wallets_at_controls():
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4), (B, 300.0)]),
             _pool("ethereum", "LINK", "LINK", "long", [(F078, 195_499.95), (B, 195_500.0)])]
    run = hm.evaluate([BTC_WANT, LINK_CONTROL], pools, his={F078}, now=NOW)
    assert [(m["address"], m["pool"], m["token"]) for m in run["matches"]] == [(A, "hl_spot", "UBTC")]
    # A stranger at a covered short's size explains nothing: B at 195,500 LINK is not a match.
    assert run["controls"] == [{"coin": "LINK", "wallet": F078, "chain": "ethereum", "token": "LINK",
                                "pool_read": True, "found": True,
                                "deviation": pytest.approx(0.05 / 195_500)}]
    assert run["searches"] == 1


def test_evaluate_sums_chance_over_real_searches_only():
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)]),
             _pool("ethereum", "WBTC", "BTC", "long", [(B, 370.0)]),
             _pool("ethereum", "LINK", "LINK", "long", [(F078, 195_499.95)])]
    run = hm.evaluate([BTC_WANT, LINK_CONTROL], pools, his={F078}, now=NOW)
    m = run["matches"][0]
    expected = (hm.chance([400.4], 400.0, m["deviation"])["chance"]
                + hm.chance([370.0], 400.0, m["deviation"])["chance"])
    assert m["chance_any"] == pytest.approx(expected)


def test_evaluate_names_wants_no_pool_could_serve():
    want = {"coin": "NEAR", "side": "long", "basis": "short", "size": 909_400.0, "price": 2.6}
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)]),
             _pool("hl_spot", "UZEC", "NEAR", "long", [], read_ok=False)]
    run = hm.evaluate([want], pools, his=set(), now=NOW)
    assert [(u["coin"], u["basis"]) for u in run["unsearched"]] == [("NEAR", "short")]
    assert run["matches"] == []


def test_a_control_whose_pool_was_not_read_is_not_counted_as_missed():
    pools = [_pool("ethereum", "LINK", "LINK", "long", [], read_ok=False)]
    run = hm.evaluate([LINK_CONTROL], pools, his={F078}, now=NOW)
    assert run["controls"] == [{"coin": "LINK", "wallet": F078, "chain": "ethereum", "token": "LINK",
                                "pool_read": False, "found": False, "deviation": None}]


def test_evaluate_keeps_first_seen_and_counts_a_holding_that_follows_his_resize():
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)])]
    first = hm.evaluate([BTC_WANT], pools, his=set(), now=NOW)
    resized = {**BTC_WANT, "size": 500.0}
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 500.3)])]
    second = hm.evaluate([resized], pools, his=set(), previous=first, now=LATER)
    m = second["matches"][0]
    assert m["first_seen"] == NOW and m["last_seen"] == LATER
    assert (m["tracked"], m["untracked"]) == (1, 0)
    assert [s[1] for s in m["sizes"]] == [400.4, 500.3]


def test_a_match_that_leaves_his_size_is_kept_as_lapsed():
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)])]
    first = hm.evaluate([BTC_WANT], pools, his=set(), now=NOW)
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 250.0)])]
    second = hm.evaluate([BTC_WANT], pools, his=set(), previous=first, now=LATER)
    assert second["matches"] == []
    assert [(p["address"], p["lapsed_at"]) for p in second["past"]] == [(A, LATER)]


def test_one_address_matching_two_coins_carries_a_joint_chance():
    zec = {"coin": "ZEC", "side": "long", "basis": "short", "size": 5_227.0, "price": 750.0}
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)]),
             _pool("hl_spot", "UZEC", "ZEC", "long", [(A, 5_227.0)])]
    run = hm.evaluate([BTC_WANT, zec], pools, his=set(), now=NOW)
    joint = run["by_address"][A]
    assert joint["coins"] == ["BTC", "ZEC"]
    product = 1.0
    for m in run["matches"]:
        product *= min(1.0, m["chance_any"])
    assert joint["joint_chance"] == pytest.approx(product)


def test_a_match_is_new_only_on_the_run_that_first_holds_it():
    pools = [_pool("hl_spot", "UBTC", "BTC", "long", [(A, 400.4)])]
    first = hm.evaluate([BTC_WANT], pools, his=set(), now=NOW)
    again = hm.evaluate([BTC_WANT], pools, his=set(), previous=first, now=NOW)
    assert first["matches"][0]["new"] is True and again["matches"][0]["new"] is False
