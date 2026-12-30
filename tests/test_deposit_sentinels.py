# tests/test_deposit_sentinels.py
"""His private deposit addresses, read from their own side.

`linkage.py` reads address reuse only from SWEPT wallets' outbound, so a wallet
never swept could pay his deposit address for ever and link to nothing — and the
one outsider that ever did, `0xda0932d2…` ($249,993.84 into `0x8570c2ae…` on
2024-07-31, with a same-day $6 Hyperliquid deposit), appeared nowhere. The
deposit address's own sweep holds every sender; these tests pin reading it.
"""

import json

from src import deposit_sentinels as ds
from src import roster

T = "0x45d26f28196d226497130c4bac709d808fed4029"
TREASURY = "0x1419e75330c71ce463102e6a1eb62fe80b412d5f"
DEPOSIT = "0x8570c2aebf16ebe51690674cc7116dac6f0eb68e"
STRANGER = "0xda0932d2a880bafa82bc2ac41ab0caafc5544f52"
POISONER = "0xf0775c88ea4e58154f434c0773d760a42479719e"
HOT = "0x25681ab599b4e2ceea31f8b498052c53fc2d74db"
CLUSTER = {T, TREASURY}

QUIET = {"is_contract": False, "txs": 9, "token_transfers": 142}
BUSY = {"is_contract": False, "txs": 2_818_016, "token_transfers": 2_042_752}


def rec(src, dst, usd, ts=1722428300, chain="arbitrum", asset="USDC", spam=False):
    return {"src": src, "dst": dst, "amount_usd": usd, "ts": ts, "chain": chain,
            "asset": asset, "tx_hash": f"0x{ts:x}", "spam": spam}


# --- classification ---------------------------------------------------------------

def test_busy_anywhere_is_busy_and_unmeasured_is_never_quiet():
    assert ds.classify([QUIET]) == ds.CLASS_QUIET
    assert ds.classify([QUIET, BUSY]) == ds.CLASS_BUSY
    assert ds.classify([{"is_contract": True, "txs": 3}]) == ds.CLASS_CONTRACT
    assert ds.classify([]) == ds.CLASS_UNMEASURED
    assert ds.classify(None) == ds.CLASS_UNMEASURED


# --- which addresses are his deposit addresses ----------------------------------------

def test_candidates_come_from_the_graphs_forwarding_grades_and_the_inference_file():
    nodes = [{"wallet": DEPOSIT, "evidence": {"service_reason": "conduit: forwards 100%"}},
             {"wallet": HOT, "evidence": {"service_reason": "global activity: 2,818,016 txs"}}]
    inferred = {"addresses": {"0x" + "ab" * 20: {"entity": "deposit address forwarding"}}}
    got = ds.forwarding_candidates(nodes, inferred)
    assert set(got) == {DEPOSIT, "0x" + "ab" * 20}


def test_a_sentinel_needs_real_cluster_money_and_a_quiet_reading():
    candidates = {DEPOSIT: "conduit", "0x" + "01" * 20: "conduit",
                  "0x" + "02" * 20: "conduit", "0x" + "03" * 20: "conduit"}
    paid = {DEPOSIT: {"usd": 58_337_940.0, "chains": {"arbitrum"}},
            "0x" + "01" * 20: {"usd": 999.0, "chains": set()},          # too little
            "0x" + "02" * 20: {"usd": 5_000.0, "chains": set()},        # busy
            "0x" + "03" * 20: {"usd": 5_000.0, "chains": set()}}        # unmeasured
    classes = {DEPOSIT: ds.CLASS_QUIET, "0x" + "01" * 20: ds.CLASS_QUIET,
               "0x" + "02" * 20: ds.CLASS_BUSY}
    sentinels, pending, excluded = ds.select_sentinels(candidates, paid, classes, None, [])
    assert set(sentinels) == {DEPOSIT}
    assert set(pending) == {"0x" + "03" * 20}, "rule 9: unmeasured waits, it is never a sentinel"
    assert set(excluded) == {"0x" + "02" * 20}


def test_membership_survives_the_graph_forgetting_the_address():
    """A deposit address is a permanent fact; the graph that inferred it is not."""
    previous = {"sentinels": {DEPOSIT: {"reason": "conduit", "since": "2026-09-16T00:00:00+00:00"}}}
    sentinels, _, _ = ds.select_sentinels({}, {}, {DEPOSIT: ds.CLASS_QUIET}, previous, [])
    assert DEPOSIT in sentinels
    assert sentinels[DEPOSIT]["since"] == "2026-09-16T00:00:00+00:00"


def test_a_kept_sentinel_later_measured_busy_is_dropped():
    previous = {"sentinels": {DEPOSIT: {"reason": "conduit"}}}
    sentinels, _, excluded = ds.select_sentinels({}, {}, {DEPOSIT: ds.CLASS_BUSY}, previous, [])
    assert DEPOSIT not in sentinels and DEPOSIT in excluded


def test_an_operator_configured_sentinel_needs_no_inference():
    sentinels, _, _ = ds.select_sentinels({}, {}, {}, None, [DEPOSIT.upper()])
    assert DEPOSIT in sentinels


# --- who pays them ---------------------------------------------------------------------

def test_senders_ignore_the_cluster_dust_spam_and_the_address_itself():
    rows = [rec(T, DEPOSIT, 1_000_000.0), rec(TREASURY, DEPOSIT, 5_000_000.0),
            rec(STRANGER, DEPOSIT, 249_993.84),
            rec(POISONER, DEPOSIT, 0.0), rec("0x" + "77" * 20, DEPOSIT, 5.0, spam=True),
            rec(DEPOSIT, DEPOSIT, 10.0), rec("0x" + "88" * 20, DEPOSIT, None, asset="ETH"),
            rec(STRANGER, "0x" + "99" * 20, 1_000.0)]
    valued, unvalued = ds.senders(rows, DEPOSIT, CLUSTER)
    assert set(valued) == {STRANGER}
    assert round(valued[STRANGER]["usd"], 2) == 249_993.84
    assert unvalued == {"0x" + "88" * 20}


def test_a_test_payment_below_dust_does_not_become_a_known_sender():
    """A $10 test first, the real money later: the later payment must still be news."""
    valued, _ = ds.senders([rec(STRANGER, DEPOSIT, 10.0)], DEPOSIT, CLUSTER)
    assert valued == {}


# --- what is news ------------------------------------------------------------------------

def _rows(cls):
    found = {DEPOSIT: ds.senders([rec(STRANGER, DEPOSIT, 249_993.84)], DEPOSIT, CLUSTER)[0]}
    return found, ds.sharers(found, {STRANGER: cls})


def test_a_sentinels_first_reading_is_a_baseline():
    """2024-07-31 is history that made the address worth watching, not breaking news."""
    _, rows = _rows(ds.CLASS_QUIET)
    assert ds.news(None, rows) == []
    assert ds.news({"known_senders": {}}, rows) == []


def test_a_new_quiet_sender_is_critical_and_an_unmeasured_one_is_high():
    previous = {"known_senders": {DEPOSIT: []}}
    _, quiet = _rows(ds.CLASS_QUIET)
    _, unmeasured = _rows(ds.CLASS_UNMEASURED)
    assert [ds.severity(r) for r in ds.news(previous, quiet)] == ["CRITICAL"]
    assert [ds.severity(r) for r in ds.news(previous, unmeasured)] == ["HIGH"]


def test_a_busy_or_contract_sender_is_recorded_but_never_news():
    previous = {"known_senders": {DEPOSIT: []}}
    for cls in (ds.CLASS_BUSY, ds.CLASS_CONTRACT):
        _, rows = _rows(cls)
        assert rows and ds.news(previous, rows) == []


def test_a_known_sender_is_not_news_again():
    _, rows = _rows(ds.CLASS_QUIET)
    assert ds.news({"known_senders": {DEPOSIT: [STRANGER]}}, rows) == []


def test_an_undelivered_alert_is_kept_out_of_the_seen_set_for_retry():
    found, rows = _rows(ds.CLASS_QUIET)
    known = ds.known_senders({"known_senders": {DEPOSIT: []}}, found, pending_alerts=rows)
    assert STRANGER not in known[DEPOSIT]
    known = ds.known_senders({"known_senders": {DEPOSIT: []}}, found, pending_alerts=[])
    assert STRANGER in known[DEPOSIT]


def test_the_severity_domain_is_routable():
    from src.alerts import ESCALATING_SEVERITIES
    for cls in (ds.CLASS_QUIET, ds.CLASS_UNMEASURED, ds.CLASS_BUSY, ds.CLASS_CONTRACT):
        assert ds.severity({"class": cls}) in ESCALATING_SEVERITIES


# --- the roster reads it from this detector's own file -----------------------------------

def test_a_quiet_sharer_carries_linkage_in_the_roster(tmp_path, monkeypatch):
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    (tmp_path.parent / "profile").mkdir(parents=True, exist_ok=True)
    (tmp_path.parent / "profile" / "backtest.json").write_text(json.dumps({"passed": False}))
    (tmp_path / "deposit_sentinels").mkdir(parents=True)
    (tmp_path / "deposit_sentinels" / "latest.json").write_text(json.dumps({"sharers": [
        {"sentinel": DEPOSIT, "address": STRANGER, "class": "quiet", "usd": 249_993.84,
         "first_ts": 1722428300},
        {"sentinel": DEPOSIT, "address": HOT, "class": "busy", "usd": 1_000_000.0},
    ]}))
    rows = {r["wallet"]: r for r in roster.build_roster({"target_wallet": T})["wallets"]}
    assert rows[STRANGER]["vectors"] == ["linkage"]
    assert rows[STRANGER]["evidence"]["shared_private_deposit_address"]["sentinel"] == DEPOSIT
    assert rows[STRANGER]["tier"] == roster.TIER_POSSIBLE
    assert HOT not in rows or "linkage" not in rows[HOT]["vectors"]


# --- the script -----------------------------------------------------------------------------

def test_readings_prefer_what_is_stored_and_bound_live_calls(tmp_path):
    import scripts.check_deposit_sentinels as script

    calls = []

    def fetch(address, chain):
        calls.append((address, chain))
        return QUIET

    r = script.Readings({STRANGER: {"arbitrum": QUIET}}, fetch, max_live=1, seconds=60)
    assert r.for_address(STRANGER, {"arbitrum"}) == [QUIET]
    assert calls == [], "a stored reading was taken again"
    r.for_address("0x" + "aa" * 20, {"arbitrum", "ethereum"})
    assert len(calls) == 1, "the live-reading bound was not honoured"


def test_hl_state_never_reports_a_failed_read_as_an_empty_account():
    import scripts.check_deposit_sentinels as script

    def boom(body):
        raise TimeoutError("read timed out")

    state = script.hl_state(STRANGER, post=boom)
    assert state["read_ok"] is False and "TimeoutError" in state["error"]


def test_main_baselines_then_alerts_a_new_sender(tmp_path, monkeypatch):
    """End to end over one sentinel: run one records the 2024 sender silently,
    run two sees a new quiet sender and alerts once."""
    import scripts.check_deposit_sentinels as script
    import scripts.check_watchlist as watch
    import src.alerts as alerts
    import src.chain.collect as collect
    from src import utils

    (utils.DATA_DIR / "transfer_graph").mkdir(parents=True)
    (utils.DATA_DIR / "transfer_graph" / "latest.json").write_text(json.dumps({"nodes": [
        {"wallet": DEPOSIT, "evidence": {"service_reason": "conduit: forwards 100%"}}]}))
    new_wallet = "0x" + "5e" * 20
    substrate = {"rows": [rec(T, DEPOSIT, 58_000_000.0), rec(STRANGER, DEPOSIT, 249_993.84)]}

    def by_wallet(wallets, **kw):
        return {w: [r for r in substrate["rows"] if w in (r["src"], r["dst"])] for w in wallets}

    sent = []
    monkeypatch.setattr(collect, "records_by_wallet", by_wallet)
    monkeypatch.setattr(watch, "sweep", lambda address, config, plan_refused=None, seconds=None: None)
    monkeypatch.setattr(alerts, "alert_deposit_address_shared",
                        lambda row, state=None: sent.append(row) or True)
    monkeypatch.setattr(script, "hl_state", lambda address, post=None: {"read_ok": True})
    monkeypatch.setattr(script, "load_config",
                        lambda: {"target_wallet": T, "known_self_wallets": [TREASURY]})
    fetched = {DEPOSIT: QUIET, STRANGER: QUIET, new_wallet: QUIET}
    monkeypatch.setattr("src.chain.activity.fetch_activity",
                        lambda address, chain, **kw: fetched.get(address))

    script.main()
    first = json.loads((utils.DATA_DIR / "deposit_sentinels" / "latest.json").read_text())
    assert DEPOSIT in first["sentinels"]
    assert [s["address"] for s in first["sharers"]] == [STRANGER]
    assert sent == [], "a baseline alerted"

    substrate["rows"].append(rec(new_wallet, DEPOSIT, 500_000.0, ts=1789600000))
    script.main()
    assert [r["address"] for r in sent] == [new_wallet]
    assert sent[0]["class"] == ds.CLASS_QUIET

    script.main()
    assert len(sent) == 1, "the same sender alerted twice"


def test_the_alert_renders_and_routes(monkeypatch):
    import src.alerts as alerts

    sent = []
    monkeypatch.setattr(alerts, "_send_with_cooldown",
                        lambda key, hours, subject, body: sent.append((key, subject, body)) or True)
    row = {"sentinel": DEPOSIT, "address": STRANGER, "class": ds.CLASS_QUIET,
           "usd": 249_993.84, "count": 1, "last_ts": 1722428300,
           "chains": ["arbitrum"], "assets": ["USDC"]}
    assert alerts.alert_deposit_address_shared(row, {"read_ok": True, "role": "user",
                                                     "account_value": "6.0",
                                                     "birth": "2024-07-31", "fills": 0})
    key, subject, body = sent[0]
    assert alerts._severity_of(subject) == "CRITICAL"
    assert STRANGER in body and DEPOSIT in body and "2024-07-31" in body
    assert alerts.alert_deposit_address_shared({**row, "class": ds.CLASS_UNMEASURED}, None)
    assert alerts._severity_of(sent[1][1]) == "HIGH"
    assert "could not be read" in sent[1][2]


def test_the_reading_budget_starts_at_the_first_live_reading():
    """The watch builds its readings before the wallet loop and reaches the
    payee check a minute later. A deadline set at construction had always
    expired, so no live reading was ever taken (2026-09-16)."""
    import scripts.check_deposit_sentinels as script

    now = [0.0]
    r = script.Readings({}, lambda address, chain: QUIET, max_live=5, seconds=45,
                        clock=lambda: now[0])
    now[0] = 90.0                      # the watch loop ran for a minute and a half
    got = r.for_address(STRANGER, {"arbitrum"})
    assert len(got) == 1 and got[0]["txs"] == QUIET["txs"], "budget spent before it began"
    assert "checked_at" in got[0], "a live reading records when it was taken"
    now[0] = 200.0                     # and the bound still holds once it has started
    assert r.for_address("0x" + "ab" * 20, {"arbitrum"}) == []


def test_a_zero_reading_for_a_sender_is_unmeasured_not_quiet():
    # A sender PAID the sentinel, so zero activity is a counter Blockscout never
    # computed (0x153e996e, a Circle relayer, read 0 txs on 2026-10-04). Called
    # quiet it would page CRITICAL.
    zero = {"is_contract": False, "txs": 0, "token_transfers": 0}
    assert ds.classify([zero], sender=True) == ds.CLASS_UNMEASURED
    assert ds.classify([zero]) == ds.CLASS_QUIET


# --- one sweep budget for all sentinels (2026-11-14: 14 of 30 watch runs failed) ---

def test_sentinels_are_swept_least_recently_swept_first_until_the_budget_is_spent():
    from scripts import check_deposit_sentinels as cds
    clock = [0.0]
    sentinels = {"0xa": {"swept_at": "2026-11-14T10:00"}, "0xb": {},
                 "0xc": {"swept_at": "2026-11-14T09:00"}}
    calls = []

    def sweep_one(addr, seconds):
        calls.append((addr, seconds))
        clock[0] += 50.0                                  # each sweep takes 50 s

    out = cds.sweep_in_budget(sentinels, sweep_one, "NOW", budget=90.0, clock=lambda: clock[0])
    assert [a for a, _ in calls] == ["0xb", "0xc"]        # never swept, then the oldest
    assert calls[0][1] == 45.0 and calls[1][1] == 40.0    # capped by what is left
    assert out == {"swept": ["0xb", "0xc"], "deferred": ["0xa"]}
    assert sentinels["0xb"]["swept_at"] == "NOW" and sentinels["0xa"]["swept_at"] == "2026-11-14T10:00"


def test_the_deferred_sentinel_goes_first_next_run():
    from scripts import check_deposit_sentinels as cds
    sentinels = {"0xa": {"swept_at": "2026-11-14T10:00"}, "0xb": {"swept_at": "NOW"},
                 "0xc": {"swept_at": "NOW"}}
    calls = []
    cds.sweep_in_budget(sentinels, lambda a, s: calls.append(a), "LATER", budget=90.0, clock=lambda: 0.0)
    assert calls[0] == "0xa"


def test_the_rotation_cursor_survives_selection_for_every_kind_of_sentinel():
    """`select_sentinels` rebuilds configured and candidate entries from scratch.
    Without carrying `swept_at`, every run swept in address order and a slow day
    deferred the same sentinel every time."""
    other = "0x" + "04" * 20
    previous = {"sentinels": {DEPOSIT: {"reason": "conduit", "swept_at": "T1"},
                              other: {"reason": "configured by the operator", "swept_at": "T2"}}}
    sentinels, _, _ = ds.select_sentinels(
        {DEPOSIT: "conduit"}, {DEPOSIT: {"usd": 5_000.0, "chains": {"arbitrum"}}},
        {DEPOSIT: ds.CLASS_QUIET}, previous, [other])
    assert sentinels[DEPOSIT]["swept_at"] == "T1"         # a candidate, rebuilt
    assert sentinels[other]["swept_at"] == "T2"           # configured, rebuilt
    fresh, _, _ = ds.select_sentinels({}, {}, {}, None, [other])
    assert "swept_at" not in fresh[other]                 # never swept: swept first


def test_the_sweeps_must_end_by_the_step_wide_deadline():
    """A fixed 90 s was one budget per PHASE: slow readings before the sweeps
    plus slow sweeps stacked past the step's 300 s cap."""
    from scripts import check_deposit_sentinels as cds
    assert cds.sweep_budget(60.0) == cds.SWEEP_BUDGET_SECONDS          # a normal run: unchanged
    assert cds.sweep_budget(cds.SWEEP_DEADLINE_SECONDS - 30.0) == 30.0  # slow start: cut short
    assert cds.sweep_budget(cds.SWEEP_DEADLINE_SECONDS + 5.0) == 0.0    # past it: none
    swept = []
    out = cds.sweep_in_budget({"0xa": {}, "0xb": {}}, lambda a, s: swept.append(a), "NOW",
                              budget=cds.sweep_budget(200.0), clock=lambda: 0.0)
    assert swept == [] and out["deferred"] == ["0xa", "0xb"]            # read from the substrate as stored


def test_main_hands_the_sweeps_the_time_left_in_the_step(monkeypatch):
    from scripts import check_deposit_sentinels as cds
    seen = []

    def fake_sweep_in_budget(sentinels, sweep_one, now, *, budget=None, clock=None):
        seen.append(budget)
        raise SystemExit(0)                                             # stop after the sweeps
    monkeypatch.setattr(cds, "sweep_in_budget", fake_sweep_in_budget)
    monkeypatch.setattr(cds, "sweep_budget", lambda elapsed: ("budget-for", round(elapsed) >= 0))
    monkeypatch.setattr(cds, "load_config", lambda: {"target_wallet": T})
    monkeypatch.setattr(cds, "_load", lambda path: {})
    monkeypatch.setattr(ds, "save", lambda report, directory=None: None)
    from src.chain import collect
    monkeypatch.setattr(collect, "records_by_wallet", lambda wallets, **k: {})
    try:
        cds.main()
    except SystemExit:
        pass
    assert seen == [("budget-for", True)]


def test_a_mint_is_not_a_sender():
    """The zero address 'paid' 0x236f...777c $22M (DAI and USDC.e mints, 2023)
    and was listed as a wallet linked to him on the Connected page."""
    zero = "0x" + "0" * 40
    valued, unvalued = ds.senders([rec(zero, DEPOSIT, 22_063_050.91), rec(zero, DEPOSIT, None)],
                                  DEPOSIT, CLUSTER)
    assert valued == {} and unvalued == set()


def test_observed_contract_code_overrides_zero_transaction_counts_for_sender():
    code = {"is_contract": True, "txs": 0, "token_transfers": 0}
    assert ds.classify([code], sender=True) == ds.CLASS_CONTRACT
    assert ds.classify([QUIET, code], sender=True) == ds.CLASS_CONTRACT


def test_pending_sender_retry_uses_the_current_finding_and_activity_class():
    _, old = _rows(ds.CLASS_UNMEASURED)
    previous = {"undelivered_alerts": old, "known_senders": {DEPOSIT: [STRANGER]}}
    _, current = _rows(ds.CLASS_QUIET)
    assert ds.news(previous, current) == current
    for cls in (ds.CLASS_CONTRACT, ds.CLASS_BUSY):
        assert not ds.news(previous, _rows(cls)[1])
    assert not ds.news(previous, [])


def test_sentinel_refresh_skips_unchanged_files_and_rechecks_sweep_writes(tmp_path, monkeypatch):
    from src.chain import collect
    from src.trace.substrate import AddressFiles
    monkeypatch.setattr(collect, "TRANSFERS_DIR", tmp_path)
    folder = tmp_path / "arbitrum"
    folder.mkdir()
    other = folder / "2026-11-28.json"
    changed = folder / "2026-11-29.json"
    collect.write_records(other, [rec(T, TREASURY, 1800)])
    collect.write_records(changed, [rec(T, TREASURY, 1900)])
    files = AddressFiles()
    assert collect.records_by_wallet([T], read_file=files) == collect.records_by_wallet([T])
    collect.write_records(changed, [rec(STRANGER, DEPOSIT.upper(), 2000)])
    collect.write_records(folder / "2026-11-30.json", [rec(T, DEPOSIT, 3000), rec(HOT, DEPOSIT, 22, spam=True)])
    rows = collect.records_by_wallet([DEPOSIT], read_file=files)
    assert rows == collect.records_by_wallet([DEPOSIT])
    assert len(rows[DEPOSIT]) == 2 and files.report()["skipped"] == 1
    assert not files.report()["unreadable"]


def test_unreadable_sentinel_files_report_degraded_coverage():
    from src import feed_health
    check = feed_health.BLIND_CHECKS["deposit-address sentinels"]
    assert not check({})
    assert not check({"substrate_files": {"unreadable": []}})
    assert "1 unreadable" in check({"substrate_files": {"unreadable": ["base/x.json"]}})


def test_live_sentinel_rechecks_new_transfer_but_never_retries_a_contract_alert(monkeypatch, tmp_path):
    from scripts import check_deposit_sentinels as script
    from scripts import check_watchlist
    from src import alerts, utils
    from src.chain import collect
    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", tmp_path / "transfers")
    folder = collect.TRANSFERS_DIR / "arbitrum"
    folder.mkdir(parents=True)
    day = folder / "2026-11-29.json"
    collect.write_records(day, [rec(T, TREASURY, 3000)])
    _, pending = _rows(ds.CLASS_UNMEASURED)
    ds.save({"undelivered_alerts": pending, "known_senders": {DEPOSIT: []}})
    monkeypatch.setattr(script, "load_config", lambda: {"target_wallet": T, "sentinel_addresses": [DEPOSIT]})
    monkeypatch.setattr(script.Readings, "for_address", lambda *a: [{"is_contract": True, "txs": 0}])
    monkeypatch.setattr(check_watchlist, "sweep", lambda *a, **kw:
                        collect.write_records(day, [rec(STRANGER, DEPOSIT, 150000)]))
    calls = []
    monkeypatch.setattr(script, "hl_state", lambda addr: calls.append(addr))
    monkeypatch.setattr(alerts, "alert_deposit_address_shared", lambda *a: calls.append(a))
    assert script.main() == 0
    report = json.loads((ds.sentinel_dir() / "latest.json").read_text())
    assert not calls and not report["undelivered_alerts"]
    assert report["sharers"][0]["class"] == ds.CLASS_CONTRACT
    assert report["sweeps"] == {"attempted": 1, "deferred": 0}
    assert report["substrate_files"]["read"] == 2
    assert not ds.roster_sharers(report)
