# tests/test_watchlist.py
"""Close watch on a wallet that is probably his and is not confirmed.

A watched wallet is not a `known_self_wallet`: that list is operator ground
truth, this one is a question under observation. The distinction is what stops
a lead promoting itself into the cluster it is being compared against.
"""

from src import watchlist as wl

W = "0xdd53c5297309130ab5fe5623dc905752e3342b13"
T = "0x45d26f28196d226497130c4bac709d808fed4029"
DAY = 86_400_000


def test_watched_accepts_addresses_or_objects_and_lowercases():
    got = wl.watched({"watch_wallets": [
        "0xABC", {"address": "0xDEF", "why": "born in his silence"}, {"nope": 1}, 7]})
    assert [w["address"] for w in got] == ["0xabc", "0xdef"]
    assert got[1]["why"] == "born in his silence"
    assert wl.watched({}) == []


def test_the_first_reading_is_a_baseline_and_alerts_nothing():
    current = wl.snapshot(W, account_value=51_310_835.0, hyperevm_nonce=0)
    assert wl.changes(None, current) == []


def test_a_big_move_in_either_direction_is_reported():
    before = wl.snapshot(W, account_value=51_000_000.0)
    grew = wl.changes(before, wl.snapshot(W, account_value=80_000_000.0))
    fell = wl.changes(before, wl.snapshot(W, account_value=20_000_000.0))
    steady = wl.changes(before, wl.snapshot(W, account_value=49_000_000.0))
    assert [c["kind"] for c in grew] == ["value_move"] and "grew" in grew[0]["detail"]
    assert [c["kind"] for c in fell] == ["value_move"] and "fell" in fell[0]["detail"]
    assert steady == []


def test_emptying_is_its_own_finding():
    got = wl.changes(wl.snapshot(W, account_value=51_000_000.0),
                     wl.snapshot(W, account_value=12.0))
    assert [c["kind"] for c in got] == ["emptied"]


def test_new_agents_subaccounts_and_withdrawal_destinations_are_each_reported():
    before = wl.snapshot(W, agents=["0xa1"], subaccounts=[], withdrawal_destinations=[])
    after = wl.snapshot(W, agents=["0xa1", "0xA2"], subaccounts=["0xs1"],
                        withdrawal_destinations=["0xd1"])
    kinds = {(c["kind"], c.get("address")) for c in wl.changes(before, after)}
    assert kinds == {("new_agent", "0xa2"), ("new_subaccount", "0xs1"),
                     ("new_withdrawal_destination", "0xd1")}


def test_hyperevm_activation_is_only_the_confirmed_transition():
    zero = wl.snapshot(W, hyperevm_nonce=0)
    assert [c["kind"] for c in wl.changes(zero, wl.snapshot(W, hyperevm_nonce=3))] \
        == ["hyperevm_activated"]
    # Unknown before, or unreadable now, is not a transition.
    assert wl.changes(wl.snapshot(W, hyperevm_nonce=None),
                      wl.snapshot(W, hyperevm_nonce=3)) == []
    assert wl.changes(zero, wl.snapshot(W, hyperevm_nonce=None)) == []


def test_going_quiet_is_reported_once_not_every_half_hour():
    now = 100 * DAY
    trading = wl.snapshot(W, last_fill_ms=now - DAY // 2)
    quiet = wl.snapshot(W, last_fill_ms=now - 4 * DAY)
    first = wl.changes(trading, quiet, now_ms=now)
    assert [c["kind"] for c in first] == ["went_quiet"]
    # Still quiet on the next run: already reported, so nothing new.
    assert wl.changes(quiet, quiet, now_ms=now) == []


def test_an_unreadable_run_never_manufactures_a_change():
    before = wl.snapshot(W, account_value=51_000_000.0, hyperevm_nonce=0)
    broken = wl.snapshot(W, read_ok=False, errors=["timeout"])
    assert wl.changes(before, broken) == []


def test_contacts_name_what_the_counterparty_is():
    world = {T: "the target",
             "0xdeposit": "a private deposit address of his",
             "0xprob": "roster: PROBABLE"}
    got = wl.contacts(["0xstranger", T.upper(), "0xdeposit", None, ""], world)
    # Sorted by address, so the target's 0x45… precedes the fixture's 0xd….
    assert got == [{"address": T, "is": "the target"},
                   {"address": "0xdeposit", "is": "a private deposit address of his"}]
    assert wl.contacts([], world) == []


def test_the_report_names_what_could_not_be_read():
    snaps = [wl.snapshot(W, account_value=1.0),
             wl.snapshot("0xbad", read_ok=False, errors=["boom"])]
    report = wl.build_report(snaps, {"changes": {}, "contacts": {}})
    assert report["watched"] == 2 and report["unreadable"] == ["0xbad"]


def test_a_busy_contact_is_shared_infrastructure_not_a_connection():
    hits = [{"address": "0xbusy", "is": "roster: POSSIBLE"},
            {"address": "0xquiet", "is": "a private deposit address of his"},
            {"address": "0xunknown", "is": "roster: POSSIBLE"}]
    people, infra = wl.shared_infrastructure(
        hits, {"0xbusy": True, "0xquiet": False, "0xunknown": None})
    # Unmeasured still alerts: "we could not tell" is not "it is an exchange".
    assert [h["address"] for h in people] == ["0xquiet", "0xunknown"]
    assert [h["address"] for h in infra] == ["0xbusy"]
    assert wl.shared_infrastructure([], {}) == ([], [])


def test_only_his_own_addresses_are_critical():
    assert wl.contact_severity("the target") == "CRITICAL"
    assert wl.contact_severity("a known wallet of his") == "CRITICAL"
    assert wl.contact_severity("a private deposit address of his") == "CRITICAL"
    assert wl.contact_severity("roster: POSSIBLE") == "HIGH"
    assert wl.contact_severity(None) == "CRITICAL"


def test_hyperliquid_naming_an_owner_is_reported_and_confirms_alone():
    before = wl.snapshot(W, role="user")
    after = wl.snapshot(W, role="agent", owner="0xOWNER")
    got = wl.changes(before, after)
    kinds = {c["kind"] for c in got}
    assert kinds == {"explicit_link_owner", "role_change"}
    link = wl.explicit_links(got)
    assert [c["address"] for c in link] == ["0xowner"]
    # A staking link and a master are the same class of evidence.
    assert wl.explicit_links(wl.changes(
        wl.snapshot(W), wl.snapshot(W, staking_link="0xSTAKE")))[0]["address"] == "0xstake"
    assert wl.explicit_links(wl.changes(
        wl.snapshot(W), wl.snapshot(W, master="0xMASTER")))[0]["kind"] == \
        "explicit_link_master"
    assert wl.explicit_links([]) == []


def test_an_unchanged_link_is_not_re_reported():
    steady = wl.snapshot(W, role="agent", owner="0xowner")
    assert wl.changes(steady, steady) == []


def test_a_book_on_a_new_dex_is_a_migration_inside_hyperliquid():
    before = wl.snapshot(W, dexes=["perp", "xyz"])
    after = wl.snapshot(W, dexes=["perp", "xyz", "FLX"])
    assert [(c["kind"], c["address"]) for c in wl.changes(before, after)] == \
        [("new_dex", "flx")]
    # The first time the field is read at all is a baseline, not an event.
    assert wl.changes(wl.snapshot(W, account_value=1.0), after) == []
    assert wl.snapshot(W)["dexes"] is None and wl.snapshot(W)["vaults_led"] is None


def test_leading_a_vault_is_reported():
    got = wl.changes(wl.snapshot(W, vaults_led=[]), wl.snapshot(W, vaults_led=["0xV1"]))
    assert [(c["kind"], c["address"]) for c in got] == [("new_vault_led", "0xv1")]


# --- relative size -------------------------------------------------------------
#
# Nothing compared a watched wallet's size with the target's until 2026-09-12,
# so the fact that `0xdd53c529…` held $53.2M against his $24.1M — more than
# twice the account it is a candidate FOR — was only ever found by hand.


def test_the_ratio_to_the_target_is_recorded_and_is_none_when_he_is_unreadable():
    known = wl.snapshot(W, account_value=53_211_991.0, target_value=24_105_539.0)
    assert known["target_value"] == 24_105_539.0
    assert known["size_ratio"] == round(53_211_991.0 / 24_105_539.0, 4)
    # Rule 6: never price a missing value as 0.0 — zero is invisible to every
    # threshold, and a ratio against an unread target is not "he has nothing".
    blind = wl.snapshot(W, account_value=53_211_991.0, target_value=None)
    assert blind["target_value"] is None and blind["size_ratio"] is None
    assert wl.snapshot(W, account_value=None, target_value=24_105_539.0)["size_ratio"] is None
    assert wl.snapshot(W, account_value=53_211_991.0, target_value=0.0)["size_ratio"] is None


def test_outgrowing_the_target_is_reported_on_the_crossing():
    before = wl.snapshot(W, account_value=20_000_000.0, target_value=24_000_000.0)
    after = wl.snapshot(W, account_value=53_000_000.0, target_value=24_000_000.0)
    got = wl.changes(before, after)
    assert [c["kind"] for c in got if c["kind"] == "outgrew_target"] == ["outgrew_target"]
    assert "2.21x" in [c for c in got if c["kind"] == "outgrew_target"][0]["detail"]


def test_outgrowing_the_target_is_reported_once_not_every_run():
    already = wl.snapshot(W, account_value=53_000_000.0, target_value=24_000_000.0)
    later = wl.snapshot(W, account_value=54_000_000.0, target_value=24_000_000.0)
    assert [c["kind"] for c in wl.changes(already, later)] == []


def test_a_wallet_merely_near_his_size_has_not_outgrown_him():
    before = wl.snapshot(W, account_value=20_000_000.0, target_value=24_000_000.0)
    after = wl.snapshot(W, account_value=25_000_000.0, target_value=24_000_000.0)
    assert [c["kind"] for c in wl.changes(before, after)] == []


def _crossings(before, after):
    """Only the size finding — a big move also fires `value_move`, separately."""
    return [c for c in wl.changes(before, after) if c["kind"] == "outgrew_target"]


def test_falling_back_below_re_arms_the_crossing():
    above = wl.snapshot(W, account_value=53_000_000.0, target_value=24_000_000.0)
    below = wl.snapshot(W, account_value=20_000_000.0, target_value=24_000_000.0)
    assert _crossings(above, below) == []
    assert [c["kind"] for c in _crossings(below, above)] == ["outgrew_target"]


def test_an_unreadable_side_never_manufactures_a_crossing():
    below = wl.snapshot(W, account_value=20_000_000.0, target_value=24_000_000.0)
    no_target = wl.snapshot(W, account_value=53_000_000.0, target_value=None)
    assert _crossings(below, no_target) == []


def test_a_stored_record_from_before_this_existed_still_reports_the_crossing():
    """An absent previous ratio must not read as "already above".

    The wallet crossed weeks ago and no record carries the field, so skipping
    it the way `vaults_led` skips a first reading would mean the operator is
    never told. A duplicate after an outage costs one alert a day against the
    24h cooldown; a missed crossing costs the mission.
    """
    before = wl.snapshot(W, account_value=20_000_000.0)
    before.pop("size_ratio", None)
    after = wl.snapshot(W, account_value=53_000_000.0, target_value=24_000_000.0)
    assert [c["kind"] for c in _crossings(before, after)] == ["outgrew_target"]


# --- the roster feeds the watch ---------------------------------------------
#
# Found 2026-09-12: `0xf078969e…` is CONFIRMED as his (0.84 — two-way
# $155M/$135M, sharing his Binance deposit address) and NOTHING watched it
# per-wallet. The close watch is the only instrument that reads a wallet's
# named agents, sub-accounts, withdrawal destinations, HyperEVM nonce and
# size against his, and it was pointed at one hand-picked address out of 348.

ROSTER = {"wallets": [
    {"wallet": "0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFf078", "tier": "CONFIRMED",
     "confidence": 0.84, "is_service": False,
     "reasons": ["Sends to the same deposit address as the target (address reuse)"]},
    {"wallet": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa111", "tier": "PROBABLE",
     "confidence": 0.51, "is_service": False, "reasons": ["Repeated transfers"]},
    {"wallet": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb222", "tier": "POSSIBLE",
     "confidence": 0.40, "is_service": False, "reasons": []},
    {"wallet": "0xcccccccccccccccccccccccccccccccccccccc33", "tier": "CONFIRMED",
     "confidence": 0.90, "is_service": True, "reasons": []},
]}
CFG = {"target_wallet": "0x45d26f28196d226497130c4bac709d808fed4029",
       "watch_wallets": [{"address": "0xdd53c5297309130ab5fe5623dc905752e3342b13",
                          "why": "hand-picked"}]}


def test_confirmed_and_probable_roster_wallets_join_the_watch():
    got = wl.watched(CFG, roster=ROSTER)
    addrs = [w["address"] for w in got]
    assert "0xfffffffffffffffffffffffffffffffffffff078" in addrs, "a CONFIRMED wallet of his is unwatched"
    assert "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa111" in addrs
    # POSSIBLE is an inference too weak to spend a per-run read on; a service
    # is infrastructure and never his.
    assert "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb222" not in addrs
    assert "0xcccccccccccccccccccccccccccccccccccccc33" not in addrs


def test_the_hand_picked_list_comes_first_and_keeps_its_reason():
    got = wl.watched(CFG, roster=ROSTER)
    assert got[0]["address"] == "0xdd53c5297309130ab5fe5623dc905752e3342b13"
    assert got[0]["why"] == "hand-picked"
    assert got[0].get("source") != "roster"
    auto = [w for w in got if w["address"] == "0xfffffffffffffffffffffffffffffffffffff078"][0]
    assert auto["source"] == "roster"
    assert "CONFIRMED" in auto["why"] and "address reuse" in auto["why"]


def test_a_wallet_on_both_lists_is_watched_once_as_the_operators_entry():
    cfg = {**CFG, "watch_wallets": [{"address": "0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFf078",
                                     "why": "operator note"}]}
    got = wl.watched(cfg, roster=ROSTER)
    hits = [w for w in got if w["address"] == "0xfffffffffffffffffffffffffffffffffffff078"]
    assert len(hits) == 1 and hits[0]["why"] == "operator note"


def test_the_target_himself_is_never_watched_here():
    """The collector reads him every run; watching him too would double-write
    data/actions and spend the fast job's budget on a covered wallet."""
    roster = {"wallets": [{"wallet": CFG["target_wallet"].upper(), "tier": "CONFIRMED",
                           "confidence": 1.0, "is_service": False, "reasons": []}]}
    assert CFG["target_wallet"] not in [w["address"] for w in wl.watched(CFG, roster=roster)]


def test_the_watch_is_bounded_so_the_fast_job_stays_fast():
    big = {"wallets": [{"wallet": f"0x{i:040x}", "tier": "PROBABLE", "confidence": 0.5,
                        "is_service": False, "reasons": []} for i in range(1, 60)]}
    got = wl.watched(CFG, roster=big)
    assert len(got) == wl.MAX_WATCHED
    assert got[0]["address"] == "0xdd53c5297309130ab5fe5623dc905752e3342b13"


def test_confirmed_outranks_probable_when_the_cap_bites():
    many = {"wallets": (
        [{"wallet": f"0x{i:040x}", "tier": "PROBABLE", "confidence": 0.99,
          "is_service": False, "reasons": []} for i in range(1, 40)]
        + [{"wallet": "0x" + "e" * 40, "tier": "CONFIRMED", "confidence": 0.61,
            "is_service": False, "reasons": []}])}
    addrs = [w["address"] for w in wl.watched(CFG, roster=many)]
    assert "0x" + "e" * 40 in addrs, "a CONFIRMED wallet must not be crowded out by PROBABLEs"


def test_a_missing_or_broken_roster_leaves_the_operator_list_intact():
    for bad in (None, {}, {"wallets": "nonsense"}, {"wallets": [None, 3, {}]}):
        got = wl.watched(CFG, roster=bad)
        assert [w["address"] for w in got] == ["0xdd53c5297309130ab5fe5623dc905752e3342b13"]


def test_watched_without_a_roster_is_unchanged():
    assert [w["address"] for w in wl.watched(CFG)] == [
        "0xdd53c5297309130ab5fe5623dc905752e3342b13"]


# --- the contact vector must only fire where there is something to settle ----
#
# Live on 2026-09-12 the close watch pushed 39 contact alerts to the operator's
# phone inside six seconds, burying that day's four real CRITICALs (a six-day
# silence, a CCTP recipient outside the cluster, a Socket destination outside
# the cluster, and an 84% migration candidate). Every one of the 39 came from a
# wallet already CONFIRMED as his — for which touching his world is not news,
# it is the definition of the wallet. See CLAUDE.md on how an operator learns
# to swipe the channel away.

def test_a_wallet_is_never_its_own_contact():
    """Two of the 39 were a wallet reporting contact with itself."""
    world = {W: "a known wallet of his", T: "the target"}
    got = wl.contacts([W, T], world, wallet=W)
    assert [c["address"] for c in got] == [T]


def test_a_settled_wallet_is_not_news_when_it_touches_his_world():
    """A wallet we already believe is his has nothing left for a contact to
    settle. It is still READ and still recorded — only the buzz stops."""
    assert wl.contacts_are_news({"address": W, "settled": True}) is False
    assert wl.contacts_are_news({"address": W, "settled": False}) is True
    # Absent means unsettled: a question is the conservative reading, and the
    # operator's own watch_wallets entries carry no tier at all.
    assert wl.contacts_are_news({"address": W}) is True


def test_the_operators_own_watch_entry_is_always_a_question():
    """`0xdd53c529…` is deliberately NOT a known_self_wallet — CLAUDE.md is
    explicit that the list is ground truth and the watch is a question."""
    got = wl.watched({"target_wallet": T, "watch_wallets": [W]})
    assert got[0]["settled"] is False


def test_a_roster_confirmed_wallet_is_settled_and_a_probable_one_is_not():
    roster = {"wallets": [
        {"wallet": "0x" + "a" * 40, "tier": "CONFIRMED", "confidence": 0.9},
        {"wallet": "0x" + "b" * 40, "tier": "PROBABLE", "confidence": 0.7},
    ]}
    got = {w["address"]: w for w in wl.watched({"target_wallet": T}, roster=roster)}
    assert got["0x" + "a" * 40]["settled"] is True
    assert got["0x" + "b" * 40]["settled"] is False, (
        "PROBABLE is still a question, and a contact is what would settle it")


def test_a_known_self_wallet_on_the_operators_list_is_settled():
    got = wl.watched({"target_wallet": T, "watch_wallets": [W],
                      "known_self_wallets": [W.upper()]})
    assert got[0]["settled"] is True


def test_a_wallet_that_ARRIVES_already_bigger_than_him_reports_it():
    """A first reading is a baseline for every field except this one.

    `changes` returns [] when there is no previous record, which is right for
    agents, sub-accounts and dexes — reporting a three-week-old approval as a
    transition is the `extraAgents` seeding mistake. The size ratio is the
    documented exception: an ABSENT previous ratio counts as below the band,
    because a missed crossing costs the mission and a duplicate costs one alert
    a day against the 24h cooldown.

    That exception was defeated by the earlier guard. It was written for an
    absent FIELD on a known wallet, and since the roster began feeding the watch
    a wallet can now ARRIVE already above the band — the absent thing is the
    whole record, not the field. Measured live 2026-09-12: `0x5b5d5120…` was
    promoted to PROBABLE, entered the watch on its first read holding
    $230,394,643 against his $61,084,699 — a ratio of 3.77 against a band of
    1.15 — and `changes` was empty. A wallet worth nearly four times his
    appearing in his world is the plainest migration shape there is, and the
    tripwire built for exactly that said nothing.
    """
    first = wl.snapshot(W, account_value=230_394_643.0, target_value=61_084_699.0)
    got = wl.changes(None, first)
    assert [c["kind"] for c in got] == ["outgrew_target"]
    assert "3.77x" in got[0]["detail"]


def test_a_wallet_arriving_below_the_band_still_reports_nothing():
    first = wl.snapshot(W, account_value=20_000_000.0, target_value=61_000_000.0)
    assert wl.changes(None, first) == []


def test_a_first_reading_still_seeds_every_other_field_silently():
    """Only the size ratio is exempt; agents and the rest stay a baseline."""
    first = wl.snapshot(W, account_value=1_000.0, target_value=61_000_000.0,
                        agents=["0xagent"], subaccounts=["0xsub"],
                        withdrawal_destinations=["0xdest"], dexes=["perp", "xyz"],
                        vaults_led=["0xvault"], hyperevm_nonce=18)
    assert wl.changes(None, first) == []


def test_an_unreadable_first_reading_reports_nothing():
    first = wl.snapshot(W, account_value=230_394_643.0, target_value=61_084_699.0)
    first["read_ok"] = False
    assert wl.changes(None, first) == []


def test_the_cap_ranks_on_the_rosters_evidence_not_graph_confidence():
    """Graph confidence is 0.0 by construction for a wallet found by any other
    vector. Two vectors must outrank one, whatever the graph thought of it."""
    weak = "0x" + "a1" * 20
    strong = "0x" + "b2" * 20
    roster = {"wallets": (
        # Enough strong rows that the cap bites on exactly one of the last two.
        [{"wallet": f"0x{i:040x}", "tier": "PROBABLE", "confidence": 0.9, "vector_count": 2,
          "is_service": False, "reasons": [], "evidence": {}} for i in range(1, wl.MAX_WATCHED - 1)]
        + [{"wallet": weak, "tier": "PROBABLE", "confidence": 0.17, "vector_count": 2,
            "is_service": False, "reasons": [], "evidence": {}},
           {"wallet": strong, "tier": "PROBABLE", "confidence": 0.0, "vector_count": 3,
            "is_service": False, "reasons": [],
            "evidence": {"correlation_confidence": 0.99}}])}
    addrs = [w["address"] for w in wl.watched(CFG, roster=roster)]
    assert strong in addrs, "three agreeing vectors were cut for graph confidence 0.0"
    assert weak not in addrs


def test_one_operator_takes_one_slot():
    """2026-09-16: a PROBABLE master and its four sub-accounts filled five of
    six slots. The watch reads a master's sub-accounts itself."""
    master = "0x" + "c3" * 20
    subs = [f"0x{i:040x}" for i in range(101, 105)]
    group = {"master": master, "subaccounts": subs}
    other = "0x" + "d4" * 20
    roster = {"wallets": (
        [{"wallet": master, "tier": "PROBABLE", "confidence": 0.0, "vector_count": 2,
          "is_service": False, "reasons": [], "evidence": {"operator_group": group}}]
        + [{"wallet": s, "tier": "PROBABLE", "confidence": 0.0, "vector_count": 2,
            "is_service": False, "reasons": [],
            "evidence": {"operator_group": group, "subaccount_of": master}} for s in subs]
        + [{"wallet": other, "tier": "PROBABLE", "confidence": 0.0, "vector_count": 2,
            "is_service": False, "reasons": [], "evidence": {}}])}
    addrs = [w["address"] for w in wl.watched(CFG, roster=roster)]
    assert master in addrs and other in addrs
    assert not set(subs) & set(addrs)


def test_a_sub_account_whose_master_is_not_a_candidate_keeps_its_slot():
    sub = "0x" + "e5" * 20
    roster = {"wallets": [{"wallet": sub, "tier": "PROBABLE", "confidence": 0.0,
                           "vector_count": 2, "is_service": False, "reasons": [],
                           "evidence": {"operator_group": {"master": "0x" + "f6" * 20}}}]}
    assert sub in [w["address"] for w in wl.watched(CFG, roster=roster)]


# --- 2026-12-09: a ruling puts a wallet under watch by itself ----------------

K1, K2 = "0x" + "1" * 40, "0x" + "2" * 40


def test_wallets_config_calls_his_are_watched_as_settled_after_the_operators_list():
    cfg = {**CFG, "known_self_wallets": [K2.upper().replace("0X", "0x"), K1],
           "casebook_rulings": {K1: {"verdict": "him", "note": "relays into his account"}}}
    got = wl.watched(cfg)
    assert [w["address"] for w in got] == [
        "0xdd53c5297309130ab5fe5623dc905752e3342b13", K1, K2]
    k1 = got[1]
    assert k1["settled"] is True and k1["source"] == "config:known_self"
    assert "relays into his account" in k1["why"]


def test_the_roster_keeps_its_question_slots_when_config_fills_the_watch():
    """Five known wallets and the operator's question used to leave the roster
    nothing under a cap of six: its open questions keep ROSTER_QUESTION_SLOTS."""
    known = [f"0x{i:040x}" for i in range(100, 100 + wl.MAX_WATCHED)]
    roster = {"wallets": [{"wallet": f"0x{i:040x}", "tier": "PROBABLE", "confidence": 0.5,
                           "is_service": False, "reasons": []} for i in range(1, 9)]}
    got = wl.watched({**CFG, "known_self_wallets": known}, roster=roster)
    sources = [w.get("source") for w in got]
    assert sources.count("config:known_self") == len(known), "config is never capped"
    assert sources.count("roster") == wl.ROSTER_QUESTION_SLOTS


def test_a_known_wallet_on_the_roster_is_watched_once_as_config():
    roster = {"wallets": [{"wallet": K1, "tier": "CONFIRMED", "confidence": 0.9,
                           "is_service": False, "reasons": []}]}
    got = wl.watched({**CFG, "known_self_wallets": [K1]}, roster=roster)
    hits = [w for w in got if w["address"] == K1]
    assert len(hits) == 1 and hits[0]["source"] == "config:known_self"


def test_the_target_in_known_self_is_still_never_watched():
    got = wl.watched({**CFG, "known_self_wallets": [CFG["target_wallet"], K1]})
    assert CFG["target_wallet"] not in [w["address"] for w in got]


# --- withdrawal destinations from the complete action history ---------------
# The explorer answers the last 300 actions, so on a wallet trading hard a
# withdrawal rolls out of it within hours: 0xdd53c529 sent $81M through Circle
# to one address from 2026-10-31 to 12-09 and the watch read [] every run. The
# replica sweep's store (data/actions/<wallet>/) holds every action.

def snap(destinations_history=None, **kw):
    s = wl.snapshot("0xw", account_value=1_000_000.0, **kw)
    if destinations_history:
        s["destinations_history"] = True
    return s


def _stored(*rows):
    return [{"user": "0xw", "type": t, "destination": d, "time": 1} for t, d in rows]


def test_withdrawal_destinations_come_from_every_kind_that_moves_money_out():
    rows = _stored(("sendToEvmWithData", "0xA"), ("withdraw3", "0xb"), ("spotSend", "0xc"),
                   ("usdSend", "0xd"), ("sendAsset", "0xe"), ("approveAgent", "0xagent"),
                   ("withdraw3", None), ("spotSend", "0xw"))
    assert set(wl.stored_withdrawal_destinations(rows)) == {"0xa", "0xb", "0xc", "0xd", "0xe", "0xw"}


def test_each_stored_destination_carries_its_earliest_action_time():
    rows = [{"type": "withdraw3", "destination": "0xA", "time": 50},
            {"type": "spotSend", "destination": "0xa", "time": 20},
            {"type": "spotSend", "destination": "0xa"},
            {"type": "usdSend", "destination": "0xb"}]
    assert wl.stored_withdrawal_destinations(rows) == {"0xa": 20, "0xb": None}


def test_history_already_in_the_store_is_adopted_silently_once():
    previous = snap(withdrawal_destinations=["0xold"])
    current = snap(withdrawal_destinations=[])
    before, after = wl.fold_destinations(previous, current, {"0xold", "0xhistory"})
    assert after["withdrawal_destinations"] == ["0xhistory", "0xold"]
    assert after["destinations_history"] is True
    assert wl.changes(before, after) == [], "history the watch never had is a baseline, not news"


def test_a_destination_only_the_store_saw_is_reported_once():
    previous = snap(withdrawal_destinations=["0xold"], destinations_history=True)
    before, after = wl.fold_destinations(previous, snap(withdrawal_destinations=[]),
                                         {"0xold", "0xnew"})
    got = wl.changes(before, after)
    assert [(c["kind"], c["address"]) for c in got] == [("new_withdrawal_destination", "0xnew")]
    again_before, again = wl.fold_destinations(after, snap(withdrawal_destinations=[]),
                                               {"0xold", "0xnew"})
    assert wl.changes(again_before, again) == []


def test_a_destination_rolling_out_of_the_window_is_kept_not_re_announced():
    previous = snap(withdrawal_destinations=["0xa"], destinations_history=True)
    _, out_of_window = wl.fold_destinations(previous, snap(withdrawal_destinations=[]), set())
    assert out_of_window["withdrawal_destinations"] == ["0xa"]
    before, back = wl.fold_destinations(out_of_window, snap(withdrawal_destinations=["0xa"]),
                                        set())
    assert wl.changes(before, back) == []


def test_a_first_reading_records_the_history_as_its_baseline():
    before, after = wl.fold_destinations(None, snap(withdrawal_destinations=["0xa"]), {"0xb"})
    assert before is None
    assert after["withdrawal_destinations"] == ["0xa", "0xb"]
    assert wl.changes(before, after) == []


# History reaching the store after the watch first held it (the replica
# catch-up of a wallet newly added to his world reads back to January).

def _at(iso):
    from datetime import datetime
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def test_a_late_arriving_past_destination_is_adopted_silently():
    previous = snap(withdrawal_destinations=["0xold"], destinations_history=True)
    previous["history_since"] = "2026-12-12T23:41:00+00:00"
    stored = {"0xold": _at("2026-03-01T00:00:00+00:00"),
              "0xjune": _at("2026-06-15T00:00:00+00:00")}
    before, after = wl.fold_destinations(previous, snap(withdrawal_destinations=[]), stored)
    assert wl.changes(before, after) == [], "a June withdrawal read in December is the past"
    assert "0xjune" in after["withdrawal_destinations"]
    assert after["history_since"] == "2026-12-12T23:41:00+00:00", "the moment is kept, never moved"


def test_a_destination_dated_after_the_watch_held_the_history_still_pages():
    previous = snap(withdrawal_destinations=[], destinations_history=True)
    previous["history_since"] = "2026-12-12T23:41:00+00:00"
    stored = {"0xlate": _at("2026-12-13T02:00:00+00:00")}   # the replica tip, hours behind
    before, after = wl.fold_destinations(previous, snap(withdrawal_destinations=[]), stored)
    assert [(c["kind"], c["address"]) for c in wl.changes(before, after)] == [
        ("new_withdrawal_destination", "0xlate")]


def test_a_reading_from_before_history_since_existed_holds_history_as_of_its_own_time():
    previous = snap(withdrawal_destinations=[], destinations_history=True)
    previous["checked_at"] = "2026-12-12T23:41:00+00:00"
    stored = {"0xpast": _at("2026-07-01T00:00:00+00:00"),
              "0xnew": _at("2026-12-13T00:30:00+00:00")}
    before, after = wl.fold_destinations(previous, snap(withdrawal_destinations=[]), stored)
    assert [c["address"] for c in wl.changes(before, after)] == ["0xnew"]
    assert after["history_since"] == "2026-12-12T23:41:00+00:00"


def test_a_first_reading_starts_history_since_at_its_own_time():
    _, after = wl.fold_destinations(None, snap(withdrawal_destinations=[]), {"0xb": 1})
    assert after["history_since"] == after["checked_at"]
