"""Mirrored TWAPs (src/twap_mirror.py, scripts/check_twap_mirror.py).

Replays the 2026-12-05 pairs. 0x64b766b0 submitted BTC sell instructions while
0x5d2822d7 submitted buys of similar size 11-15 s apart. Also replays the one
"mirror" a 5% tolerance admitted by chance over 14 days of the venue."""

import json

from scripts import check_twap_mirror as ctm
from src import twap_mirror as tm

G = "0x64b766b07362405a9cc19c2226490f3015929da9"
N = "0x5d2822d7cf7f3aeefa3b92826645b5838b75caca"
S = "0x" + "5" * 40
T0 = 1796482216000   # 2026-12-05 14:50:16 UTC


def act(user, t, *, buy, size, minutes=15, asset=0, status="ok", block=None):
    return {"user": user, "type": "twapOrder", "status": status, "time": t, "block": block,
            "action": {"type": "twapOrder", "twap": {"a": asset, "b": buy, "s": str(size),
                                                     "r": False, "m": minutes, "t": False}}}


def real_afternoon():
    """The six BTC instructions in the frozen Dec 5 venue sample."""
    return [act(N, T0 + 252, buy=True, size="675.28368"),
            act(G, T0 + 13_253, buy=False, size="673.4708"),
            act(G, T0 + 1_002_494, buy=False, size="467.22203"),
            act(N, T0 + 1_013_675, buy=True, size="467.44262"),
            act(G, T0 + 2_785_828, buy=False, size="223.79796", minutes=10),
            act(N, T0 + 2_800_405, buy=True, size="223.88815", minutes=10)]


def test_reduce_only_and_randomization_have_different_wire_flags():
    a, b = real_afternoon()[:2]
    a["action"]["twap"]["r"] = True
    b["action"]["twap"]["t"] = True
    first, second = tm.twap_rows([a, b])
    assert first["reduce_only"] and not first["randomize"]
    assert second["randomize"] and not second["reduce_only"]


def test_the_real_handover_is_three_mirrors_and_internal_once_both_are_his():
    rows = tm.twap_rows(real_afternoon())
    found = tm.mirrors(rows, {G})
    assert [(m["his"]["size"], m["other"]["size"], m["internal"]) for m in found] == [
        (673.4708, 675.28368, False), (467.22203, 467.44262, False), (223.79796, 223.88815, False)]
    ruled = tm.mirrors(rows, {G, N})
    assert len(ruled) == 3 and all(m["internal"] for m in ruled)
    f = tm.finding(found[0], coin="BTC", px=43_000.0, baseline=False)
    assert (f["leader"], f["gap_s"], f["counterparty"], f["usd"]) == ("it", -13.001, N, 28959244.4)


def test_the_chance_mirror_is_refused_by_size_and_duration():
    """0x004edcd4's round 100-BTC buy, 28 s from a leg of 0x091159a8's own pair."""
    his = act(G, T0, buy=False, size="97.24315", minutes=10)
    other = act(S, T0 - 28_000, buy=True, size="99.99678", minutes=5)
    assert tm.mirrors(tm.twap_rows([his, other]), {G}) == []
    assert tm.mirrors(tm.twap_rows([his, {**other, "action": {"type": "twapOrder", "twap": {
        "a": 0, "b": True, "s": "99.99678", "r": False, "m": 10, "t": False}}}]), {G}) == []


def test_only_an_opposite_close_same_duration_twap_is_a_mirror():
    his = act(G, T0, buy=False, size=100)
    near = [act(S, T0 + 30_000, buy=True, size=101.9)]
    not_mirrors = [act(S, T0 + 30_000, buy=False, size=100),               # same side
                   act(S, T0 + 30_000, buy=True, size=100, minutes=30),    # other duration
                   act(S, T0 + 30_000, buy=True, size=102.5),              # 2.4% off
                   act(S, T0 + 61_000, buy=True, size=100),                # a minute late
                   act(S, T0 + 30_000, buy=True, size=100, asset=1),       # other coin
                   act(S, T0 + 30_000, buy=True, size=100, status="err"),  # refused
                   act(G, T0 + 30_000, buy=True, size=100)]                # his own reversal
    assert len(tm.mirrors(tm.twap_rows([his] + near), {G})) == 1
    for other in not_mirrors:
        assert tm.mirrors(tm.twap_rows([his, other]), {G}) == [], other


def test_malformed_twaps_are_dropped_never_guessed():
    bad = [act(G, T0, buy="yes", size=1), act(G, T0, buy=True, size="x"),
           act(G, T0, buy=True, size=0), {"user": G, "type": "order", "time": T0}]
    assert tm.twap_rows(bad) == []


def test_the_cursor_never_passes_a_hole():
    assert tm.contiguous_end(0, [(0, 9), (10, 19), (30, 39)], [(20, 29)]) == 19
    assert tm.contiguous_end(0, [(10, 19)], [(0, 9)]) is None
    assert tm.contiguous_end(0, [(0, 9), (10, 19)], []) == 19


class Fake:
    def __init__(self, actions, *, head=1_000_000, incomplete=None, px=43_000.0):
        self.actions, self.top, self.incomplete, self.px = actions, head, incomplete or [], px
        self.observed, self.alerts, self.calls = [], [], []

    def head(self):
        return self.top

    def sweep(self, a, b, **kw):
        self.calls.append((a, b))
        segs = [(s, min(b, s + 9_999)) for s in range(a, b + 1, 10_000)]
        bad = [s for s in segs if s in self.incomplete]
        return {"actions": [x for x in self.actions if x.get("block") is None or a <= x["block"] <= b],
                "done": [s for s in segs if s not in bad], "incomplete": bad,
                "requests": len(segs), "overloads": 0}

    def lookup(self, asset):
        return ("BTC", self.px)

    def observe(self, wallet, obs):
        self.observed.append((wallet, obs))

    def alert(self, row):
        self.alerts.append(row)


def run(fake, tmp_path, config, argv=()):
    return ctm.main(list(argv), head=fake.head, sweep=fake.sweep, prices=fake, observe=fake.observe,
                    alert=fake.alert, out_dir=tmp_path, config=config)


def doc(tmp_path):
    return json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))


def test_a_first_reading_is_a_baseline_then_a_new_mirror_pages_once(tmp_path):
    config = {"target_wallet": G, "known_self_wallets": []}
    first = Fake(real_afternoon()[:2], head=200_000)
    run(first, tmp_path, config)
    assert first.alerts == [] and [w for w, _ in first.observed] == [N]
    state = doc(tmp_path)
    assert state["cursor_block"] == 200_000 and state["findings"][0]["baseline"] is True
    later = [act(G, T0 + 1_002_000, buy=False, size="467.22203", block=200_100),
             act(S, T0 + 1_013_000, buy=True, size="467.44262", block=200_200)]
    second = Fake(later, head=201_000)
    run(second, tmp_path, config)
    assert [a["counterparty"] for a in second.alerts] == [S] and second.calls == [(200_001, 201_000)]
    third = Fake([], head=202_000)
    run(third, tmp_path, config)          # the pair is still in the tail: never paged twice
    assert third.alerts == [] and len(doc(tmp_path)["findings"]) == 2


def test_a_pair_of_his_own_wallets_is_recorded_and_never_paged(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    fake = Fake(real_afternoon(), head=5_000)
    run(fake, tmp_path, {"target_wallet": G, "known_self_wallets": [N]})
    found = doc(tmp_path)["findings"]
    assert len(found) == 3 and all(f["internal"] for f in found)
    assert fake.observed == [] and fake.alerts == []


def test_a_twap_before_its_wallets_ruling_is_a_baseline(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    config = {"target_wallet": "0x" + "1" * 40, "known_self_wallets": [G],
              "casebook_rulings": {G: {"verdict": "him", "at": "2026-12-16T17:57:50+00:00"}}}
    fake = Fake(real_afternoon()[:2], head=5_000)
    run(fake, tmp_path, config)
    assert fake.alerts == [] and doc(tmp_path)["findings"][0]["baseline"] is True


def test_rows_past_a_hole_wait_for_the_next_run(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    pair = [act(G, T0, buy=False, size=100, block=25_000), act(S, T0 + 5_000, buy=True, size=100, block=25_001)]
    fake = Fake(pair, head=30_000, incomplete=[(10_001, 20_000)])
    run(fake, tmp_path, {"target_wallet": G})
    state = doc(tmp_path)
    assert state["cursor_block"] == 10_000 and state["findings"] == [] and state["status"] == "partial"
    again = Fake(pair, head=30_000)
    run(again, tmp_path, {"target_wallet": G})
    assert again.calls == [(10_001, 30_000)] and [a["counterparty"] for a in again.alerts] == [S]


def test_an_unpriced_mirror_pages_and_a_small_one_is_not_a_finding(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    pair = [act(G, T0, buy=False, size=2, block=1), act(S, T0 + 5_000, buy=True, size=2, block=2)]
    small = Fake(pair, head=5_000, px=43_000.0)        # $86K: under the $100K floor
    run(small, tmp_path, {"target_wallet": G})
    assert small.observed == [] and doc(tmp_path)["run"]["small"] == 1
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    unpriced = Fake(pair, head=5_000, px=None)
    run(unpriced, tmp_path, {"target_wallet": G})
    assert [a["usd"] for a in unpriced.alerts] == [None]


def test_half_an_hour_of_chain_with_no_twap_is_blind(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    run(Fake([], head=40_000), tmp_path, {"target_wallet": G})
    assert doc(tmp_path)["blind"] is True and doc(tmp_path)["status"] == "partial"


def test_feed_health_calls_a_mirror_read_with_no_twaps_or_far_behind_blind():
    from src import feed_health as fh
    check = fh.BLIND_CHECKS["TWAP mirror"]
    assert check({"blind": True, "run": {"blocks_read": 30_000}}) == "0 twapOrders in 30,000 replica blocks"
    assert "behind" in check({"blind": False, "behind_blocks": fh.TWAP_MIRROR_MAX_BEHIND_BLOCKS + 1})
    assert check({"blind": False, "behind_blocks": 1_000}) is None
    assert fh.OTHER_FEEDS["TWAP mirror"][0] == "twap_mirror/latest.json"


PX = {0: 43_000.0, 1: 1_250.0}


def test_his_btc_eth_pair_is_found_and_unlike_shapes_are_not():
    """0x091159a8 on 11-27: ETH BUY 3,452.64 then BTC SELL 97.24, 18 s later."""
    his = [act(G, T0, buy=True, size="3452.6412", minutes=10, asset=1),
           act(G, T0 + 18_000, buy=False, size="97.24315", minutes=10, asset=0)]
    found = tm.pairs(tm.twap_rows(his), PX.get)
    assert len(found) == 1 and found[0]["wallet"] == G and found[0]["gap_s"] == 18.0
    assert [leg["side"] for leg in found[0]["legs"]] == ["BUY", "SELL"]
    unlike = [[act(S, T0, buy=True, size=100, asset=0), act(S, T0 + 5_000, buy=False, size=3440, asset=1)],
              [act(S, T0, buy=True, size=100, asset=0), act(S, T0 + 5_000, buy=True, size=3440, asset=1)],
              [act(S, T0, buy=True, size=100, asset=0), act(S, T0 + 61_000, buy=False, size=3440, asset=1)],
              [act(S, T0, buy=True, size=100, asset=0), act(S, T0 + 5_000, buy=False, size=2000, asset=1)],
              [act(S, T0, buy=True, size=2, asset=0), act(S, T0 + 5_000, buy=False, size=69, asset=1)],
              [act(S, T0, buy=True, size=100, asset=0), act(N, T0 + 5_000, buy=False, size=3440, asset=1)]]
    assert len(tm.pairs(tm.twap_rows(unlike[0]), PX.get)) == 1
    for rows in unlike[1:]:
        assert tm.pairs(tm.twap_rows(rows), PX.get) == [], rows
    assert tm.pairs(tm.twap_rows(unlike[0]), {0: None, 1: 1_250.0}.get) == []


def test_a_strangers_pair_is_a_candidate_never_a_page_and_his_is_the_control(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 0}), encoding="utf-8")
    # The stranger's legs run 10 minutes against his 15, so they mirror nothing.
    rows = [act(S, T0, buy=True, size=100, asset=0, minutes=10, block=1),
            act(S, T0 + 9_000, buy=False, size=3440, asset=1, minutes=10, block=2),
            act(G, T0, buy=True, size=3452.6412, asset=1, block=3), act(G, T0 + 18_000, buy=False, size=97.24315, block=4)]

    class Priced(Fake):
        def lookup(self, asset):
            return ("BTC" if asset == 0 else "ETH", PX[asset])

    fake = Priced(rows, head=5_000)
    run(fake, tmp_path, {"target_wallet": G})
    state = doc(tmp_path)
    assert [w for w, o in fake.observed if o["source"] == "twap_pair"] == [S] and fake.alerts == []
    assert (state["run"]["his_pairs"], state["run"]["stranger_pairs"]) == (1, 1)
    again = Priced([], head=6_000)
    run(again, tmp_path, {"target_wallet": G})      # still in the tail: never registered twice
    assert again.observed == [] and len(doc(tmp_path)["pairs"]) == 2


def test_a_replica_head_that_has_not_moved_is_up_to_date_not_partial(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 5_000}), encoding="utf-8")
    fake = Fake([], head=5_000)
    run(fake, tmp_path, {"target_wallet": G})
    state = doc(tmp_path)
    assert fake.calls == [] and state["status"] == "ok" and state["cursor_block"] == 5_000
    assert state["blind"] is False and state["behind_blocks"] == 0


def _clock(t):
    return act(S, t, buy=True, size=1, asset=7)


def test_new_anchor_replays_historical_mirrors_even_with_no_new_blocks(tmp_path):
    actions = [_clock(T0 - 120_000)] + real_afternoon() + [_clock(T0 + 3_100_000)]
    for i, row in enumerate(actions):
        row.update(index=i, block=999_000 + i)
    first = Fake(actions)
    run(first, tmp_path, {"target_wallet": S})
    assert first.observed == [] and doc(tmp_path)["findings"] == []
    assert len(doc(tmp_path)["archive"]) == 3
    late = Fake([], px=0.001)  # historical orders keep the original estimate
    cfg = {"target_wallet": S, "known_self_wallets": [G]}
    run(late, tmp_path, cfg)
    assert late.alerts == [] and late.calls == []
    assert [w for w, _ in late.observed] == [N, N, N]
    findings = doc(tmp_path)["findings"]
    assert all(r["baseline"] and r["retrospective"] and r["usd"] > 1e6 for r in findings)
    assert findings[0]["refs"] == ["replica:999002:2", "replica:999001:1"]
    run(late, tmp_path, cfg)
    assert len(late.observed) == 3 and not late.alerts
    run(late, tmp_path, {"target_wallet": S, "known_self_wallets": [G, N]})
    assert len(doc(tmp_path)["findings"]) == 3
    assert all(r["internal"] for r in doc(tmp_path)["findings"])


def test_opposite_side_must_be_unique_in_both_directions_across_reads(tmp_path):
    first = Fake([_clock(T0 - 120_000)] + real_afternoon()[:2])
    run(first, tmp_path, {"target_wallet": S})
    assert doc(tmp_path)["archive"] == []  # second leg has an open window
    late = Fake([act(G, T0 + 55_000, buy=False, size=674), _clock(T0 + 200_000)],
                head=1_001_000)
    run(late, tmp_path, {"target_wallet": S})
    assert doc(tmp_path)["archive"] == []
    assert doc(tmp_path)["run"]["ambiguous_pairs"] == 2
    newly_known = Fake([], head=1_001_000)
    run(newly_known, tmp_path, {"target_wallet": G})
    assert not newly_known.observed and not newly_known.alerts


def test_replay_handles_a_pair_across_reads_and_does_not_page_old_tail(tmp_path):
    run(Fake([_clock(T0 - 120_000), real_afternoon()[0]]), tmp_path, {"target_wallet": S})
    run(Fake(real_afternoon()[1:2], head=1_000_500), tmp_path, {"target_wallet": S})
    closing = Fake([_clock(T0 + 80_000)], head=1_001_000)
    run(closing, tmp_path, {"target_wallet": G})
    assert [w for w, _ in closing.observed] == [N] and closing.alerts == []
    assert doc(tmp_path)["findings"][0]["baseline"]


def test_malformed_delegated_or_non_finite_orders_are_not_owner_evidence():
    a, b = real_afternoon()[:2]
    unsafe = [{**a, "vault_address": G}, {**b, "status": None},
              act(G, T0, buy=True, size="NaN"), act(N, T0, buy=False, size="inf"),
              act(N, T0, buy=False, size=2, minutes=0), {**b, "action": "bad"}]
    assert tm.twap_rows(unsafe) == []
    assert tm.finding(tm.mirrors(tm.twap_rows([a, b]), {G})[0],
                      coin="BTC", px=float("inf"), baseline=True)["usd"] is None


def test_distinct_replica_actions_in_same_block_survive_deduplication():
    a, b = real_afternoon()[:2]
    a1, a2 = [{**a, "block": 8, "index": i} for i in (0, 1)]
    rows = tm.twap_rows([a1, a1, a2, {**b, "block": 9, "index": 0}])
    assert len(tm.dedupe(rows)) == 3
    assert len(tm.mirrors(rows, {G})) == 2
    matched, counts = tm.unique_mirrors(rows)
    assert matched == [] and counts["ambiguous_pairs"] == 2


def test_archive_respects_both_the_observation_horizon_and_size_cap(monkeypatch):
    monkeypatch.setattr(tm, "KEEP_ARCHIVE", 2)
    pairs, counts = tm.unique_mirrors(tm.twap_rows(real_afternoon()))
    assert counts["raw_pairs"] == 3 and len(pairs) == 3
    kept, dropped = tm.retain([], pairs, T0 + 4_000_000)
    assert len(kept) == 2 and dropped == 1
    assert tm.retain(kept, [], T0 + 181 * 86_400_000)[0] == []


def test_open_mirrors_do_not_become_standing_evidence_before_competitors_can_arrive(tmp_path):
    cfg = {"target_wallet": G}
    run(Fake([_clock(T0 - 100_000)] + real_afternoon()[:2]), tmp_path, cfg)
    initial, = doc(tmp_path)["findings"]
    assert initial["match_state"] == "provisional"
    new = Fake([act(S, T0 + 53_000, buy=False, size=675), _clock(T0 + 190_000)], head=1_002_000)
    run(new, tmp_path, cfg)
    assert doc(tmp_path)["findings"][0]["match_state"] == "competing"
    assert not new.alerts and not doc(tmp_path)["archive"]


def test_blind_reading_does_not_claim_those_blocks_or_close_a_pair(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"cursor_block": 100}), encoding="utf-8")
    run(Fake([], head=40_000), tmp_path, {"target_wallet": G})
    assert doc(tmp_path)["cursor_block"] == 100
    new = Fake([_clock(T0 - 100_000)] + real_afternoon()[:2] + [_clock(T0 + 190_000)], head=40_000)
    run(new, tmp_path, {"target_wallet": G})
    assert new.calls == [(101, 40_000)]
    assert doc(tmp_path)["findings"][0]["match_state"] == "closed"
