# tests/test_gcr_wallets.py
"""The one GCR vector that is flow rather than style.

Style checks compare habits and can only nudge a prior. These addresses either
transact with the target or they do not. The tests below pin the three ways this
could quietly go wrong: matching on shared exchange infrastructure, counting a
failed read as "clean", and mistaking inbound airdrop spam for the address
trading.
"""

from datetime import UTC, datetime, timedelta

from src.gcr_wallets import (
    ACTIONABLE_TIERS,
    POOL_MAX_AGE_HOURS,
    build_report,
    check_against_graph,
    check_bridge,
    check_hyperliquid,
    deposit_addresses,
    deposit_sharers,
    hl_accounts,
    hl_baselines,
    infrastructure,
    load_addresses,
    own_activity_ms,
    pool_reading,
    watched,
)

DATA = {
    "addresses": {
        "0xAAA": {"tier": "confirmed", "role": "GCR wallet"},
        "0xBBB": {"tier": "linked", "role": "treasury"},
        "0xCCC": {"tier": "exchange_deposit", "role": "Binance deposit"},
        "0xDDD": {"tier": "lead", "role": "weak"},
    },
    "not_gcr": {"0xHOT": "Binance hot wallet, 30M transactions"},
}

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def fresh_pool(deposits=None):
    return {"updated_at": (NOW - timedelta(hours=1)).isoformat(), "deposits": deposits or []}


def deposit(wallet, tx, amount=250_000.0):
    return {"wallet": wallet.lower(), "amount": amount, "ts": 1797000000, "hash": tx, "via": "bridge"}


def quiet_states(data=None):
    return {a: {"read_ok": True, "fills": 0, "outbound_ledger": 0, "account_value": "0"}
            for a in watched(data or DATA)}


def test_every_cluster_tier_is_watched():
    """Leads are watched too. They are weaker attributions and the tier travels
    with every hit so a human can weigh it — but watching four more addresses
    costs a few API calls, while missing the one he actually reuses costs the
    project."""
    got = watched(DATA)
    assert set(got) == {"0xaaa", "0xbbb", "0xccc", "0xddd"}
    assert all(got[a].get("tier") for a in got), "every hit must carry its tier"


def test_exchange_deposit_addresses_are_watched():
    """A CEX deposit address belongs to ONE account, so the target sending to
    GCR's deposit address is a direct link — the strongest signal available."""
    assert "exchange_deposit" in ACTIONABLE_TIERS


def test_a_shared_hot_wallet_is_never_a_link():
    """Two Binance hot wallets really are counterparties of both GCR and the
    target. Matching on them would manufacture a link out of infrastructure
    shared by millions of people."""
    assert infrastructure(DATA) == {"0xhot"}
    assert check_against_graph(["0xHOT"], DATA) == []


def test_a_watched_address_in_the_graph_is_reported():
    got = check_against_graph(["0xAAA", "0xirrelevant"], DATA)
    assert [h["address"] for h in got] == ["0xaaa"]
    assert got[0]["tier"] == "confirmed"


def test_graph_matching_is_case_insensitive():
    assert check_against_graph(["0xaaa"], DATA)
    assert check_against_graph(["0xAAA"], DATA)


def test_real_hyperliquid_activity_is_reported():
    states = {"0xaaa": {"read_ok": True, "fills": 12, "account_value": "50000"}}
    got = check_hyperliquid(states, DATA)
    assert got and got[0]["status"] == "ACTIVE"


def test_inbound_airdrop_spam_is_not_activity():
    """0x398d2824... has three unsolicited inbound spotTransfers and one
    automatic dust conversion. It has never traded. Counting that as GCR on
    Hyperliquid would be a false positive of exactly the kind chain/spam.py
    exists to prevent."""
    states = {a: {"read_ok": True, "fills": 0, "ledger": 0,
                  "outbound_ledger": 0, "account_value": "0"}
              for a in watched(DATA)}
    # Three inbound rows, nothing sent, nothing traded, no balance.
    states["0xaaa"] = {"read_ok": True, "fills": 0, "ledger": 3,
                       "outbound_ledger": 0, "account_value": "0"}
    assert check_hyperliquid(states, DATA) == []


def test_a_failed_read_is_unknown_not_clean():
    """The invariant that has already cost this project a false narrative:
    'we could not tell' must never serialise as 'there is nothing there'."""
    states = {"0xaaa": {"read_ok": False}, "0xbbb": {"read_ok": False},
              "0xccc": {"read_ok": False}}
    got = check_hyperliquid(states, DATA)
    assert all(h["status"] == "unknown" for h in got)
    report = build_report(graph_addresses=[], hl_states=states, data=DATA)
    assert report["unreadable"]
    assert "not a clean result" in report["reading"]


def test_a_missing_address_is_unknown_rather_than_absent():
    """With no states and no deposit pool supplied, every watched address is
    unknown on Hyperliquid and the bridge reading is unknown once — and none of
    it reads as clean."""
    report = build_report(graph_addresses=[], hl_states={}, data=DATA)
    assert len(report["unreadable"]) == len(watched(DATA)) + 1
    assert "not a clean result" in report["reading"]


def test_a_clean_sweep_says_so_without_claiming_evidence_against():
    """Absence of a connection is expected here — the confirmed wallet went
    quiet in 2022, the treasury in Dec 2024, and the target starts 2026-02-05.
    Reading that as evidence against the hypothesis would be wrong."""
    states = {a: {"read_ok": True, "fills": 0, "ledger": 0,
                  "outbound_ledger": 0, "account_value": "0"}
              for a in watched(DATA)}
    report = build_report(graph_addresses=["0xHOT"], hl_states=states,
                          bridge_pool=fresh_pool(), data=DATA, now=NOW)
    assert report["clean"]
    assert "not evidence for or against" in report["reading"]


def test_a_hit_reads_as_flow_not_resemblance():
    states = {a: {"read_ok": True, "fills": 0, "ledger": 0,
                  "outbound_ledger": 0, "account_value": "0"}
              for a in watched(DATA)}
    report = build_report(graph_addresses=["0xBBB"], hl_states=states,
                          bridge_pool=fresh_pool(), data=DATA, now=NOW)
    assert not report["clean"]
    assert "transfer graph" in report["reading"] and "third-party payment" in report["reading"]


def test_the_shipped_labels_parse_and_keep_their_provenance():
    """A typo here silently empties the watchlist."""
    data = load_addresses()
    assert data, "data/labels/gcr_addresses.json must load"
    confirmed = [a for a, r in (data["addresses"]).items()
                 if r.get("tier") == "confirmed"]
    assert confirmed == ["0x246ea68f4516f2d09de8754708255d567477ec21"]
    rec = data["addresses"][confirmed[0]]
    # The four independent claims are what make it confirmed; losing any one of
    # them would weaken the identification without anyone noticing.
    joined = " ".join(rec["evidence"])
    assert "15.6558675" in joined
    assert "2,000,000.0 USDC" in joined
    assert "3372" in joined
    assert "TwoDollaHotDoge" in data["provenance"]["claim"]


def test_the_known_infrastructure_list_covers_the_binance_hot_wallets():
    """These two are counterparties of BOTH GCR and the target. If they ever
    drop out of not_gcr they become a false link."""
    infra = infrastructure()
    assert "0x21a31ee1afc51d94c2efccaa2092ad1028285549" in infra
    assert "0x28c6c06298d514db089934071355e5743bf21d60" in infra


def test_unreadable_labels_do_not_crash_the_watch():
    assert watched({}) == {}
    assert check_against_graph(["0xAAA"], {}) == []
    report = build_report(graph_addresses=["0xAAA"], hl_states={}, data={})
    assert not report["clean"] and report["coverage"] == "partial"


def test_a_bridge_deposit_by_a_watched_address_is_reported():
    """The blind spot this closes: a Hyperliquid deposit credits whatever ACCOUNT
    it names, which need not be the address that funded it. So a GCR wallet could
    open a brand-new HL account and every HL endpoint for that wallet would still
    answer 'nothing here'. The deposit is the only place it shows. Read from the
    complete Bridge2 pool funding provenance owns, because the per-address
    Blockscout read answered 403 from 2026-10-06 and the half was blind."""
    got = check_bridge(fresh_pool([deposit("0xAAA", "0xh1")])["deposits"], DATA)
    assert [h["address"] for h in got] == ["0xaaa"]
    assert got[0]["status"] == "ACTIVE" and got[0]["chain"] == "arbitrum"
    assert got[0]["hash"] == "0xh1"


def test_a_stranger_depositing_is_not_a_bridge_hit():
    assert check_bridge(fresh_pool([deposit("0xstranger", "0xh2")])["deposits"], DATA) == []


def test_a_bridge_deposit_pages_once():
    """The pool keeps 30 days; without a seen set one deposit would page for a month."""
    pool = fresh_pool([deposit("0xAAA", "0xh1")])
    first = build_report(hl_states=quiet_states(), bridge_pool=pool, data=DATA, now=NOW)
    assert first["bridge_hits"] and "0xh1" in first["bridge_seen"]
    again = build_report(hl_states=quiet_states(), bridge_pool=pool, data=DATA,
                         previous=first, now=NOW)
    assert again["bridge_hits"] == [] and again["clean"]
    assert "0xh1" in again["bridge_seen"], "the seen set must carry forward"


def test_a_missing_or_stale_pool_is_unknown_not_clean():
    """A pool trace stopped writing two days ago is not a reading of today."""
    deps, why = pool_reading(None, NOW)
    assert deps == [] and "missing" in why
    stale = {**fresh_pool([deposit("0xAAA", "0xh1")]),
             "updated_at": (NOW - timedelta(hours=POOL_MAX_AGE_HOURS + 1)).isoformat()}
    deps, why = pool_reading(stale, NOW)
    assert deps == [] and "old" in why
    report = build_report(hl_states=quiet_states(), bridge_pool=stale, data=DATA, now=NOW)
    assert report["bridge_hits"] == [], "a stale pool must not be read"
    assert "not a clean result" in report["reading"]


def test_a_bridge_hit_alone_breaks_the_clean_flag():
    """It must not need a graph or HL hit to raise the alarm."""
    report = build_report(graph_addresses=[], hl_states=quiet_states(),
                          bridge_pool=fresh_pool([deposit("0xAAA", "0xh1")]),
                          data=DATA, now=NOW)
    assert report["bridge_hits"]
    assert not report["clean"]
    assert "Hyperliquid" in report["reading"] and "unverified" in report["reading"]


def test_the_bridge_address_is_the_real_one():
    """A typo here silently disarms the tripwire."""
    from src.gcr_wallets import HL_BRIDGE
    from src.utils import load_config
    assert HL_BRIDGE == (load_config().get("hl_bridge_contract") or "").lower()


def test_a_spot_only_or_vault_account_still_counts_as_presence():
    """An account can exist without a perp position — spot only, in a vault,
    under a subaccount, or having authorised an agent. A check that asked only
    for perp state, fills and ledger would miss every one of those."""
    for key in ("vaults", "subaccounts", "agents", "open_orders",
                "historical_orders"):
        states = {a: {"read_ok": True, "fills": 0, "outbound_ledger": 0,
                      "account_value": "0"} for a in watched(DATA)}
        states["0xaaa"] = {"read_ok": True, "fills": 0, "outbound_ledger": 0,
                           "account_value": "0", key: 1}
        live = [h for h in check_hyperliquid(states, DATA)
                if h["status"] == "ACTIVE"]
        assert live and live[0]["address"] == "0xaaa", f"{key} was ignored"


def test_traded_volume_alone_counts_as_presence():
    """A wallet that traded and withdrew everything has value 0 and no open
    positions, but its volume is not zero."""
    states = {a: {"read_ok": True, "fills": 0, "outbound_ledger": 0,
                  "account_value": "0"} for a in watched(DATA)}
    states["0xbbb"] = {"read_ok": True, "fills": 0, "outbound_ledger": 0,
                       "account_value": "0", "user_volume": 12345.6}
    live = [h for h in check_hyperliquid(states, DATA) if h["status"] == "ACTIVE"]
    assert live and live[0]["address"] == "0xbbb"


def test_the_venues_own_volume_is_not_the_users():
    """userFees returns a 16-entry array whose `exchange` field is the WHOLE
    venue's volume. Measuring that flagged every address in the cluster as
    active, including ones that have plainly never touched Hyperliquid."""
    states = {a: {"read_ok": True, "fills": 0, "outbound_ledger": 0,
                  "account_value": "0", "user_volume": 0.0}
              for a in watched(DATA)}
    assert check_hyperliquid(states, DATA) == []


# --- GCR's own Hyperliquid accounts (found 2026-12-12) ---------------------

KNOWN = {
    "addresses": {
        **DATA["addresses"],
        "0xEEE": {"tier": "linked", "role": "GCR HL account", "hl_known": True,
                  "hl_baseline_ms": 1_000, "hl_peak_usd": 51_000_000},
        "0xFFF": {"tier": "linked", "role": "smaller GCR HL account", "hl_known": True,
                  "hl_baseline_ms": 1_000, "hl_peak_usd": 4_000_000},
    },
    "not_gcr": DATA["not_gcr"],
}


def known_states(last_eee=1_000, last_fff=1_000):
    states = quiet_states(KNOWN)
    states["0xeee"] = {"read_ok": True, "fills": 2000, "account_value": "10",
                       "last_activity_ms": last_eee}
    states["0xfff"] = {"read_ok": True, "fills": 40, "account_value": "0",
                       "last_activity_ms": last_fff}
    return states


def test_a_known_gcr_account_with_old_history_is_quiet():
    """GCR's own accounts have years of fills. That history is the reason they
    are labelled, not news: reading it as 'live on Hyperliquid' would page every
    day for ever."""
    assert check_hyperliquid(known_states(), KNOWN) == []


def test_a_known_gcr_account_acting_after_its_baseline_wakes():
    got = check_hyperliquid(known_states(last_eee=5_000), KNOWN)
    assert [h["address"] for h in got] == ["0xeee"]
    assert got[0]["status"] == "ACTIVE" and got[0]["woke"]
    assert got[0]["baseline_ms"] == 1_000 and got[0]["last_activity_ms"] == 5_000


def test_the_stored_reading_raises_the_bar_and_the_label_floors_it():
    """After a wake the stored baseline moves forward, so the same action does
    not page twice; a lost reading can never lower the bar below the label."""
    previous = {"hl_baselines": {"0xeee": {"last_activity_ms": 5_000}}}
    assert check_hyperliquid(known_states(last_eee=5_000), KNOWN, previous) == []
    assert check_hyperliquid(known_states(last_eee=900), KNOWN, {"hl_baselines": {}}) == []


def test_a_known_account_read_with_no_history_is_unknown():
    """A known account always has history; an answer with none is a read we
    cannot trust, never a quiet one."""
    states = known_states()
    states["0xeee"] = {"read_ok": True, "fills": 0, "last_activity_ms": None}
    got = [h for h in check_hyperliquid(states, KNOWN) if h["address"] == "0xeee"]
    assert got and got[0]["status"] == "unknown"


def test_baselines_only_move_forward():
    previous = {"hl_baselines": {"0xeee": {"last_activity_ms": 7_000}}}
    states = known_states(last_eee=6_000, last_fff=9_000)
    states["0xeee"]["read_ok"] = False
    got = hl_baselines(states, KNOWN, previous)
    assert got["0xeee"]["last_activity_ms"] == 7_000, "a failed read lowered the bar"
    assert got["0xfff"]["last_activity_ms"] == 9_000
    assert "0xaaa" not in got, "only known accounts carry a baseline"


def test_hl_accounts_list_largest_first():
    rows = hl_accounts(KNOWN)
    assert [r["address"] for r in rows] == ["0xeee", "0xfff"]
    assert rows[0]["peak_usd"] == 51_000_000 and rows[0]["last_activity"]


def test_a_watched_address_that_is_an_agent_is_presence():
    """An address with no account of its own can still sign for one."""
    states = quiet_states()
    states["0xddd"] = {"read_ok": True, "role": "agent", "agent_of": "0xowner"}
    got = check_hyperliquid(states, DATA)
    assert [h["address"] for h in got] == ["0xddd"] and "0xowner" in got[0]["why"]


def test_own_activity_counts_what_the_account_did_and_nothing_sent_to_it():
    addr = "0xeee"
    fills = [{"time": 100, "dir": "Open Long"},
             {"time": 900, "dir": "Spot Dust Conversion"}]
    ledger = [
        {"time": 200, "delta": {"type": "withdraw", "usdc": "5"}},
        {"time": 300, "delta": {"type": "spotTransfer", "user": addr, "destination": "0xb"}},
        {"time": 800, "delta": {"type": "spotTransfer", "user": "0xspam", "destination": addr}},
        {"time": 850, "delta": {"type": "spotGenesis", "token": "AIRDROP"}},
    ]
    assert own_activity_ms(fills, ledger, addr) == 300
    actions = [{"time": 400, "user": addr, "action": {"type": "approveAgent"}},
               {"time": 700, "user": addr, "action": {"type": "sendAsset"}, "error": "insufficient"},
               {"time": 990, "user": "0xvalidator", "action": {"type": "VoteEthDepositAction"}}]
    assert own_activity_ms(fills, ledger, addr, actions) == 700, \
        "a signed action is the account acting, even one that failed; a validator's vote is not"
    assert own_activity_ms([], [{"time": 5, "delta": {"type": "spotGenesis"}}], addr) is None


# --- New wallets behind GCR's exchange deposit addresses --------------------


def test_deposit_sharers_keep_only_outside_senders_of_measured_value():
    inflows = {"0xccc": [
        {"src": "0xNEW", "usd": 1_111.0, "ts": 10, "chain": "ethereum", "tx_hash": "0xt1"},
        {"src": "0xnew", "usd": 5_000_000.0, "ts": 20, "chain": "arbitrum", "tx_hash": "0xt2"},
        {"src": "0xpoison", "usd": 0.0, "ts": 30, "chain": "ethereum"},
        {"src": "0xforged", "usd": None, "ts": 31, "chain": "ethereum"},
        {"src": "0xAAA", "usd": 9_000.0, "ts": 40, "chain": "ethereum"},
        {"src": "0xhot", "usd": 9_000.0, "ts": 41, "chain": "ethereum"},
        {"src": "0x" + "0" * 40, "usd": 9_000.0, "ts": 42, "chain": "ethereum"},
    ]}
    got = deposit_sharers(inflows, DATA)
    assert [s["address"] for s in got] == ["0xnew"]
    s = got[0]
    assert s["usd"] == 5_001_111.0 and s["count"] == 2
    assert s["chains"] == ["arbitrum", "ethereum"] and s["first_ts"] == 10
    assert s["tx_hash"] == "0xt1" and s["deposit"] == "0xccc"


def test_deposit_addresses_are_the_l1_exchange_tier():
    assert set(deposit_addresses(DATA)) == {"0xccc"}
    data = {"addresses": {**DATA["addresses"],
                          "0xCORE": {"tier": "exchange_deposit", "venue": "hyperliquid"}}}
    assert set(deposit_addresses(data)) == {"0xccc"}
    assert set(deposit_addresses(data, venue="hyperliquid")) == {"0xcore"}


def test_a_native_eth_sender_counts_in_eth_never_in_guessed_dollars():
    """His 2025-01-19 consolidations into the Kraken deposit address were 197
    and 166.2 ETH; a stablecoin-only reading would not see them. The quantity
    is kept in ETH (rule 11), and dust is not a sender."""
    inflows = {"0xccc": [
        {"src": "0xwhale", "usd": None, "eth": 197.0, "ts": 5, "chain": "ethereum", "tx_hash": "0xe"},
        {"src": "0xdust", "usd": None, "eth": 0.001, "ts": 6, "chain": "ethereum"},
    ]}
    got = deposit_sharers(inflows, DATA)
    assert [s["address"] for s in got] == ["0xwhale"]
    assert got[0]["eth"] == 197.0 and got[0]["usd"] == 0.0


def sharer_report(sharers, reads, previous=None):
    return build_report(hl_states=quiet_states(), bridge_pool=fresh_pool(), data=DATA,
                        previous=previous, sharers=sharers, sharer_reads=reads, now=NOW)


SHARER = {"deposit": "0xccc", "address": "0xnew", "usd": 4_494_802.68, "count": 2,
          "first_ts": 1, "last_ts": 2, "chains": ["ethereum"], "tx_hash": "0xt"}


def test_the_first_sharer_reading_is_a_baseline():
    """GCR's deposit addresses already have years of senders, three of them
    Hyperliquid accounts found by hand. Announcing them on the first run would
    be news to nobody."""
    report = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": "user"}})
    assert report["new_hl_accounts"] == [] and report["clean"]
    assert report["sharers_seen"] == ["0xnew"]
    assert [s["address"] for s in report["sharer_hl_accounts"]] == ["0xnew"]


def test_a_new_quiet_sharer_on_hyperliquid_is_reported_once():
    base = sharer_report([], {})
    first = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": "user"}}, base)
    assert [s["address"] for s in first["new_hl_accounts"]] == ["0xnew"]
    assert not first["clean"] and "Ownership remains unverified" in first["reading"]
    again = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": "user"}}, first)
    assert again["new_hl_accounts"] == []


def test_a_known_sharer_opening_an_account_is_reported():
    """A sharer seen before with no account that later appears on Hyperliquid
    is the same news as a new one: his exchange account's wallet started trading."""
    base = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": "missing"}})
    later = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": "user"}}, base)
    assert [s["address"] for s in later["new_hl_accounts"]] == ["0xnew"]


def test_a_busy_or_unmeasured_sharer_is_never_an_account_of_his():
    """Rule 9: an exchange sweeper or relayer pays everyone's deposit address."""
    base = sharer_report([], {})
    for cls in ("busy", "contract", "unmeasured"):
        got = sharer_report([dict(SHARER)], {"0xnew": {"class": cls, "hl_role": "user"}}, base)
        assert got["new_hl_accounts"] == [] and got["sharer_hl_accounts"] == [], cls


def test_unreadable_deposit_inflows_are_unknown_not_clean():
    report = build_report(hl_states=quiet_states(), bridge_pool=fresh_pool(), data=DATA,
                          sharers_unreadable=["0xccc"], now=NOW)
    assert any(u["address"] == "0xccc" for u in report["unreadable"])
    assert "not a clean result" in report["reading"]


# --- What pages -------------------------------------------------------------


def test_a_standing_graph_hit_pages_once():
    """A GCR address in the target's graph stays there for ever; the page is
    the day it arrives, not every day after."""
    first = build_report(graph_addresses=["0xBBB"], hl_states=quiet_states(),
                         bridge_pool=fresh_pool(), data=DATA, now=NOW)
    assert [h["address"] for h in first["due"]["graph"]] == ["0xbbb"]
    again = build_report(graph_addresses=["0xBBB"], hl_states=quiet_states(),
                         bridge_pool=fresh_pool(), data=DATA, previous=first, now=NOW)
    assert again["due"]["graph"] == [] and again["graph_hits"], \
        "the hit stays on the record; only the page is spent"


def test_presence_pages_once_and_a_wake_pages_every_time():
    states = known_states(last_eee=5_000)
    states["0xaaa"] = {"read_ok": True, "fills": 3, "account_value": "1"}
    first = build_report(hl_states=states, bridge_pool=fresh_pool(), data=KNOWN, now=NOW)
    assert {h["address"] for h in first["due"]["hyperliquid"]} == {"0xaaa", "0xeee"}
    states = known_states(last_eee=9_000)
    states["0xaaa"] = {"read_ok": True, "fills": 3, "account_value": "1"}
    again = build_report(hl_states=states, bridge_pool=fresh_pool(), data=KNOWN,
                         previous=first, now=NOW)
    assert [h["address"] for h in again["due"]["hyperliquid"]] == ["0xeee"]


def test_every_due_kind_routes_with_a_severity(monkeypatch):
    """The old subject carried no severity token, so the alert never reached a
    channel and recorded a delivery failure every time it fired. A GCR address
    in the target's graph is about HIM (CRITICAL); GCR moving on Hyperliquid
    is about GCR, not yet the target (HIGH)."""
    import src.alerts as alerts

    sent = []
    monkeypatch.setattr(alerts, "_send_with_cooldown",
                        lambda key, hours, subject, body: sent.append((key, subject, body)) or True)
    hits = {"graph": {"address": "0xbbb", "tier": "linked", "why": "appears in the target's transfer graph"},
            "hyperliquid": {"address": "0xeee", "tier": "linked", "woke": True,
                            "last_activity_ms": 1797000000000, "why": "acted again"},
            "bridge": {"address": "0xaaa", "tier": "confirmed", "amount": 250000.0,
                       "hash": "0xh1", "why": "deposited"},
            "new_hl_accounts": {"address": "0xnew", "deposit": "0xccc", "usd": 4_494_802.68,
                                "hl_role": "user", "class": "quiet"}}
    for kind, hit in hits.items():
        assert alerts.alert_gcr(kind, hit)
    levels = [alerts._severity_of(subject) for _, subject, _ in sent]
    assert levels == ["CRITICAL", "HIGH", "HIGH", "HIGH"]
    assert all(hit["address"] in body for (_, _, body), hit in zip(sent, hits.values(), strict=False))
    assert len({key for key, _, _ in sent}) == 4, "each hit needs its own cooldown key"
    assert alerts.alert_gcr("something new", {"address": "0xabc"})
    assert alerts._severity_of(sent[-1][1]) == "HIGH", "an unknown kind must still route"


# --- The shipped labels -----------------------------------------------------


def test_the_shipped_gcr_hyperliquid_accounts_carry_a_baseline():
    """A known account without a floor would page its whole history on the
    first run after a lost reading."""
    data = load_addresses()
    known = {a: r for a, r in data["addresses"].items() if r.get("hl_known")}
    for addr in ("0xffbd3e51ae0e2c4407434e157965c064f2a11628",
                 "0x54d796f92c566372ca09d8d22868d675935b4b98",
                 "0x317fc9cc1c09024f56fcad506affb2a176cab186",
                 "0x37cbd9eb9c9ef1ec23fdc27686e44cf557e8a4f8",
                 "0x51396d7fae25d68bda9f0d004c44dcd696ee5d19"):
        assert addr in known, addr
        assert known[addr]["tier"] in ACTIONABLE_TIERS
        assert int(known[addr]["hl_baseline_ms"]) > 1_700_000_000_000
        assert known[addr].get("evidence"), "every attribution carries its evidence"
    assert "0x7502aafc50fb35d44f885500c50852c5bb36051d" in deposit_addresses(data)
    assert data.get("hyperliquid_operation"), "the separation measurement must ship with the labels"


def test_a_quiet_sharer_in_the_targets_graph_is_a_graph_hit():
    """A wallet behind GCR's exchange account paying the target's world is the
    same news as a labelled GCR address doing it. A busy sharer is not: an
    exchange sweeper touches everyone."""
    quiet = build_report(graph_addresses=["0xnew"], hl_states=quiet_states(),
                         bridge_pool=fresh_pool(), data=DATA, sharers=[dict(SHARER)],
                         sharer_reads={"0xnew": {"class": "quiet", "hl_role": "missing"}}, now=NOW)
    assert [(h["address"], h["tier"]) for h in quiet["graph_hits"]] == [("0xnew", "sharer")]
    assert quiet["due"]["graph"] and not quiet["clean"]
    busy = build_report(graph_addresses=["0xnew"], hl_states=quiet_states(),
                        bridge_pool=fresh_pool(), data=DATA, sharers=[dict(SHARER)],
                        sharer_reads={"0xnew": {"class": "busy", "hl_role": "user"}}, now=NOW)
    assert busy["graph_hits"] == []


def test_a_sharer_lost_to_an_unreadable_run_does_not_page_again():
    """A deposit address unreadable for one run drops its sharers from that
    reading; the account must not be announced a second time when it returns."""
    reads = {"0xnew": {"class": "quiet", "hl_role": "user"}}
    base = sharer_report([], {})
    first = sharer_report([dict(SHARER)], reads, base)
    assert first["new_hl_accounts"]
    gap = build_report(hl_states=quiet_states(), bridge_pool=fresh_pool(), data=DATA, previous=first,
                       sharers=[], sharer_reads=reads, sharers_unreadable=["0xccc"], now=NOW)
    back = sharer_report([dict(SHARER)], reads, gap)
    assert back["new_hl_accounts"] == []


# --- After the operator's ruling (2026-12-12: the target is GCR) -------------

RULED_CONFIG = {"target_wallet": "0xtarget", "known_self_wallets": ["0xBBB"],
                "casebook_rulings": {"0xbbb": {"verdict": "him", "at": "2026-12-12T00:00:00+00:00"}}}


def test_a_gcr_address_ruled_his_puts_the_tripwire_in_ruled_mode():
    from src.gcr_wallets import ruled_his
    assert ruled_his(RULED_CONFIG, DATA) == {"0xbbb"}
    assert ruled_his({"known_self_wallets": ["0xfff"]}, DATA) == set()
    # A ruling of anything but him is no ruling that the target is GCR.
    assert ruled_his({"casebook_rulings": {"0xaaa": {"verdict": "not_him"}}}, DATA) == set()


def test_ruled_his_the_graph_is_recorded_and_his_known_accounts_are_the_watchs():
    """With GCR's wallets in the cluster, every one of their counterparties is
    in the target's graph: the question that hit answered is settled. A known
    account of his acting is the close watch's to report (and his book the
    position notices'); a GCR address NOT yet known appearing on Hyperliquid,
    a deposit from one, or a new account behind his exchange account is a
    new wallet of his."""
    states = quiet_states()
    states["0xbbb"] = {**states["0xbbb"], "fills": 3, "last_activity_ms": 1797000000000}
    states["0xaaa"] = {**states["0xaaa"], "fills": 1, "last_activity_ms": 1797000000000}
    report = build_report(graph_addresses=["0xBBB", "0xCCC"], hl_states=states, data=DATA,
                          previous={"sharers_seen": []}, now=NOW,
                          bridge_pool=fresh_pool([deposit("0xBBB", "0xown"), deposit("0xAAA", "0xd")]),
                          ruled={"0xbbb"})
    assert report["ruled"] == ["0xbbb"]
    assert report["graph_hits"] and report["due"]["graph"] == []
    assert [h["address"] for h in report["due"]["hyperliquid"]] == ["0xaaa"]
    assert [h["hash"] for h in report["due"]["bridge"]] == ["0xd"]
    assert "ruled" in report["reading"]


def test_ruled_alerts_preserve_urgency_without_claiming_control(monkeypatch):
    import src.alerts as alerts
    sent = []
    monkeypatch.setattr(alerts, "_send_with_cooldown",
                        lambda key, hours, subject, body: sent.append(subject) or True)
    for kind in ("hyperliquid", "bridge", "new_hl_accounts"):
        assert alerts.alert_gcr(kind, {"address": "0xnew"}, ruled=True)
    assert [alerts._severity_of(s) for s in sent] == ["CRITICAL"] * 3
    assert all("watchlist" in s.lower() and "of his" not in s.lower() for s in sent)


def test_gcr_perimeter_rows_exist_only_once_ruled_his():
    from src.gcr_wallets import perimeter_rows
    data = {"addresses": {
        "0xAAA": {"tier": "confirmed"}, "0xBBB": {"tier": "linked"},
        "0xCCC": {"tier": "exchange_deposit"},
        "0xC0C": {"tier": "exchange_deposit", "venue": "hyperliquid"},
        "0xDDD": {"tier": "lead"}}}
    assert perimeter_rows({"known_self_wallets": []}, data) == {}
    rows = perimeter_rows(RULED_CONFIG, data)
    assert {a: r["role"] for a, r in rows.items()} == {
        "0xaaa": "identity", "0xbbb": "identity", "0xccc": "deposit", "0xc0c": "deposit"}
    assert rows["0xc0c"]["hl_native"] and not rows["0xccc"].get("hl_native")
