# tests/test_check_watchlist.py
"""The close watch must ask every endpoint that can name an agent.

A Hyperliquid account can hold an agent in two places and they are not the
same field. `webData2.agentAddress` is the UNNAMED frontend agent that signs
orders from the web UI; `extraAgents` is the list of NAMED agents, which is
what an API wallet appears in. The watch read the first and the explorer's
`approveAgent` actions, and never asked for the second.

Measured 2026-09-12 against the live API, on the one wallet under watch:

    0xdd53c529…  agentAddress=None
                 extraAgents=[{'name': 'agent-2026-08-17',
                               'address': '0x1e8695b7…',
                               'validUntil': 1796627644729}]

So `data/watchlist/latest.json` serialised `"agents": []` for a wallet that
has one. The explorer could not cover for it either: that window is the last
300 actions, unpageable, and on a wallet trading this hard the `approveAgent`
from its birth rolled out of it long ago — it is not in `data/actions/` at all.

That matters more here than anywhere else. A shared agent is the one vector in
this project strong enough to CONFIRM alone, and the watch's `new_agent` change
was dead for named agents on exactly the wallets busy enough to be worth
watching.
"""

import json

import scripts.check_watchlist as check

W = "0xdd53c5297309130ab5fe5623dc905752e3342b13"
AGENT = "0x1e8695b7261ff0b422ccf46f0ccf093fad308c3a"
FRONTEND = "0x98cf3fee01cb61905a79b63c4d7662cc638c72e2"


def _stub(monkeypatch, *, extra_agents, frontend_agent=None, signers=None,
          subaccounts=()):
    """Everything read_wallet touches, answered from memory. No network."""
    asked = []

    def fake_hl_post(body):
        asked.append(body.get("type"))
        if body.get("type") == "extraAgents":
            if isinstance(extra_agents, Exception):
                raise extra_agents
            return extra_agents
        if body.get("type") == "userToMultiSigSigners":
            return signers
        if body.get("type") == "clearinghouseState":
            return {"marginSummary": {"accountValue": "53616202.18"}, "assetPositions": []}
        if body.get("type") == "spotClearinghouseState":
            return {"balances": []}
        if body.get("type") == "userFills":
            return []
        if body.get("type") == "subAccounts":
            # utils.hl_post's failure answer for this request type is {}.
            return list(subaccounts) if subaccounts is not None else {}
        return {}

    monkeypatch.setattr(check, "hl_post", fake_hl_post)
    monkeypatch.setattr(check, "probe", lambda addr, fetch, **kw: {
        "read_ok": True, "errors": [], "role": "user", "master": None,
        "owner": None, "agent_address": frontend_agent, "leading_vaults": [],
        "staking_link": None})
    monkeypatch.setattr(check, "live_hip3_dexes", lambda: [])
    monkeypatch.setattr(check, "fetch_actions", lambda addr: ([], None))
    monkeypatch.setattr(check, "own_actions", lambda rows, addr: [])
    monkeypatch.setattr(check, "record", lambda addr, acts: None)
    monkeypatch.setattr(check, "account_activity", lambda addr: {"nonce": 0,
                                                                 "errors": []})
    monkeypatch.setattr(check, "records_for", lambda addr: [])
    monkeypatch.setattr(check, "records_by_wallet", lambda ws: {w: [] for w in ws})
    return asked


def test_a_named_extra_agent_is_seen_by_the_watch(monkeypatch):
    asked = _stub(monkeypatch, extra_agents=[
        {"name": "agent-2026-08-17", "address": AGENT.upper(),
         "validUntil": 1796627644729}])

    snap, _counterparties = check.read_wallet(W, {})

    assert "extraAgents" in asked, "the watch never asked for named agents"
    assert snap["agents"] == [AGENT]


def test_the_frontend_agent_and_a_named_agent_are_both_kept(monkeypatch):
    _stub(monkeypatch,
          extra_agents=[{"name": "agent-2026-08-17", "address": AGENT}],
          frontend_agent=FRONTEND)

    snap, _ = check.read_wallet(W, {})

    assert snap["agents"] == sorted([AGENT, FRONTEND])


def test_an_unreadable_agent_endpoint_never_serialises_as_no_agents(monkeypatch):
    """Rule 5: 'we could not tell' must not look like 'there is nothing there'."""
    _stub(monkeypatch, extra_agents=RuntimeError("503"))

    snap, _ = check.read_wallet(W, {})

    assert snap["agents"] == []
    assert snap["read_ok"] is False
    assert any("extraAgents" in e for e in snap["errors"])


def test_a_failed_agent_read_is_not_no_agents_even_when_it_does_not_raise(monkeypatch):
    """`utils.hl_post` never raises: when every retry fails it answers {} for
    this request type, and normalise_agents({}) is []."""
    _stub(monkeypatch, extra_agents={})

    snap, _ = check.read_wallet(W, {})

    assert snap["read_ok"] is False
    assert any("extraAgents" in e for e in snap["errors"])


def test_a_failed_subaccount_read_is_not_no_subaccounts(monkeypatch):
    _stub(monkeypatch, extra_agents=[], subaccounts=None)

    snap, _ = check.read_wallet(W, {})

    assert snap["read_ok"] is False
    assert any("subAccounts" in e for e in snap["errors"])


def test_multisig_signers_are_control_handed_out_and_reported_as_agents(monkeypatch):
    """A signer can act for the account, exactly as an agent can."""
    signer = "0x" + "ab" * 20
    asked = _stub(monkeypatch, extra_agents=[],
                  signers={"authorizedUsers": ["0x" + "AB" * 20, W], "threshold": 1})

    snap, _ = check.read_wallet(W, {})

    assert "userToMultiSigSigners" in asked
    assert signer in snap["agents"]
    assert snap["read_ok"] is True


def test_an_unreadable_multisig_answer_is_an_error_not_no_signers(monkeypatch):
    """`hl_post` answers [] for this request type when every retry fails."""
    _stub(monkeypatch, extra_agents=[], signers=[])

    snap, _ = check.read_wallet(W, {})

    assert snap["read_ok"] is False
    assert any("userToMultiSigSigners" in e for e in snap["errors"])


def test_an_account_with_no_agents_reads_clean(monkeypatch):
    """The target's own answer. An empty list is a real 'none', not an outage."""
    _stub(monkeypatch, extra_agents=[])

    snap, _ = check.read_wallet(W, {})

    assert snap["agents"] == []
    assert snap["read_ok"] is True
    assert snap["errors"] == []


# --- the target's own size, for comparison -------------------------------------
#
# A watched wallet is only interesting relative to the account it is a
# candidate for, and nothing read both. Measured 2026-09-11: the watched wallet
# $53.2M, the target $24.1M across perp, xyz and spot.

T = "0x45d26f28196d226497130c4bac709d808fed4029"


def test_the_targets_value_is_read_the_same_way_the_watched_wallet_is(monkeypatch):
    """Apples to apples, or the ratio is meaningless.

    `data/account/latest.json` holds only the CONFIGURED dexes (xyz) and is
    written by a best-effort cron, so comparing it against a watched wallet
    read across every LIVE dex would divide two different quantities and could
    manufacture a crossing out of a stale file.
    """
    seen = []

    def fake_hl_post(body):
        seen.append((body["type"], body["user"], body.get("dex")))
        if body["type"] == "spotClearinghouseState":
            return {"balances": [{"coin": "USDC", "total": "45013138.0"}]}
        margin = {None: "14607066.0", "xyz": "6670839.0", "flx": "0.0"}[body.get("dex")]
        return {"marginSummary": {"accountValue": margin}, "assetPositions": []}

    monkeypatch.setattr(check, "live_hip3_dexes", lambda: ["xyz", "flx"])
    monkeypatch.setattr(check, "hl_post", fake_hl_post)

    value = check.target_account_value({"target_wallet": T.upper()})

    assert {dex for kind, _user, dex in seen if kind == "clearinghouseState"} == {
        None, "xyz", "flx"}, "the target was not read across the live dexes"
    assert {user for _kind, user, _dex in seen} == {T}
    assert value == 14607066.0 + 6670839.0 + 45013138.0


def test_margin_held_on_a_hip3_dex_is_part_of_the_account(monkeypatch):
    """Measured 2026-09-17: $6.67M of the target's $66.3M sat on `xyz`.

    A HIP-3 dex keeps its own margin, so reading the main dex's margin plus
    spot put him at $59.6M and inflated every watched wallet's ratio ~11%
    towards the band.
    """
    def fake_hl_post(body):
        if body["type"] == "spotClearinghouseState":
            return {"balances": []}
        if body.get("dex"):
            return {"marginSummary": {"accountValue": "100.0"},
                    "assetPositions": [{"position": {"coin": f"{body['dex']}:SP500"}}]}
        return {"marginSummary": {"accountValue": "0.0"}, "assetPositions": []}

    monkeypatch.setattr(check, "hl_post", fake_hl_post)

    value, state = check.account_value(T, ["xyz"])

    assert value == 100.0
    assert [p["position"]["coin"] for p in state["assetPositions"]] == ["xyz:SP500"]


def test_a_failed_read_anywhere_in_the_account_is_no_value_not_a_smaller_one(monkeypatch):
    """`hl_post` answers {} when every retry fails. Read as an empty dex, that
    dropped part of the account silently; now it is a failure."""
    for broken in (None, "xyz", "spot"):
        def fake(body, broken=broken):
            if body["type"] == "spotClearinghouseState":
                return {} if broken == "spot" else {"balances": []}
            if body.get("dex") == broken:
                return {}
            return {"marginSummary": {"accountValue": "1.0"}, "assetPositions": []}

        monkeypatch.setattr(check, "hl_post", fake)
        try:
            check.account_value(T, ["xyz"])
        except RuntimeError:
            continue
        raise AssertionError(f"a failed {broken or 'perp'} read produced a value")


def test_an_unreadable_target_is_none_not_zero(monkeypatch):
    """Rule 6. A target priced at 0.0 makes every watched wallet infinitely
    larger than him, which would fire the crossing on an outage."""
    # utils.hl_post's own failure answer, which is not an exception.
    monkeypatch.setattr(check, "hl_post", lambda body: {})
    monkeypatch.setattr(check, "live_hip3_dexes", lambda: [])

    assert check.target_account_value({"target_wallet": T}) is None


def test_the_reading_carries_the_targets_value_and_the_ratio(monkeypatch):
    _stub(monkeypatch, extra_agents=[])

    snap, _ = check.read_wallet(W, {}, target_value=24_105_539.0)

    assert snap["target_value"] == 24_105_539.0
    assert snap["size_ratio"] == round(53616202.18 / 24_105_539.0, 4)


def test_a_reading_with_no_target_value_still_records_the_wallet(monkeypatch):
    """The watch must not stop working because his own account was unreadable."""
    _stub(monkeypatch, extra_agents=[])

    snap, _ = check.read_wallet(W, {})

    assert snap["account_value"] == 53616202.18
    assert snap["target_value"] is None and snap["size_ratio"] is None
    assert snap["read_ok"] is True


def test_the_target_is_priced_once_a_run_not_once_a_wallet(monkeypatch):
    """Every watched wallet is compared against the SAME reading of him.

    Pricing him per wallet would spend a call set each time and, worse, compare
    wallets against different moments of a book that moved 42% in a day.
    """
    calls, given = [], []
    second = "0x1419e75330c71ce463102e6a1eb62fe80b412d5f"

    def fake_target_value(config):
        calls.append(config)
        return 24_105_539.0

    def fake_read_wallet(address, config, target_value=None, **kw):
        given.append((address, target_value))
        return check.snapshot(address, account_value=1.0,
                              target_value=target_value), []

    monkeypatch.setattr(check, "load_config", lambda: {
        "target_wallet": T, "watch_wallets": [W, second]})
    monkeypatch.setattr(check, "_roster", lambda: {})
    monkeypatch.setattr(check, "target_account_value", fake_target_value)
    monkeypatch.setattr(check, "read_wallet", fake_read_wallet)
    monkeypatch.setattr(check, "sweep", lambda addr, cfg, **kw: None)
    monkeypatch.setattr(check, "target_world", lambda cfg: {})
    monkeypatch.setattr(check, "_previous", lambda: {})
    monkeypatch.setattr(check, "_previous_doc", lambda: {})
    monkeypatch.setattr(check, "records_for", lambda addr: [])
    monkeypatch.setattr(check, "records_by_wallet", lambda ws: {w: [] for w in ws})
    monkeypatch.setattr(check, "busy_flags", lambda hits: {})
    monkeypatch.setattr(check, "save", lambda report: None)

    assert check.main() == 0
    assert len(calls) == 1, "the target was priced more than once"
    assert given == [(W, 24_105_539.0), (second, 24_105_539.0)]


def test_a_cctp_withdrawal_counts_as_a_withdrawal_destination(monkeypatch):
    """`sendToEvmWithData` is the native Circle withdrawal. The ledger shows
    it only as a send to 0x2000…0000; the explorer payload names the real
    recipient, and the watch must treat that recipient exactly as it treats a
    `withdraw3` destination — as a counterparty and a withdrawal."""
    _stub(monkeypatch, extra_agents=[])
    recipient = "0xabcdefabcdefabcdefabcdefabcdefabcdefabcd"
    monkeypatch.setattr(check, "own_actions", lambda rows, addr: [
        {"hash": "0x1", "time": 1, "type": "sendToEvmWithData", "destination": recipient,
         "destination_chain": "base", "destination_domain": 6, "amount": "2500000",
         "token": "USDC", "error": None, "action": {}}])

    snap, counterparties = check.read_wallet(W, {})

    assert snap["withdrawal_destinations"] == [recipient]
    assert recipient in counterparties


def test_the_roster_feeds_the_watch_and_a_broken_one_never_shrinks_it(monkeypatch, tmp_path):
    """A CONFIRMED wallet of his must be read per-wallet without anyone editing
    config.json — `0xf078969e…` sat CONFIRMED at 0.84 with nothing watching it.
    And an unreadable roster must leave the operator's own list intact."""
    from src import utils

    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    assert check._roster() == {}                      # no file: not a crash

    (tmp_path / "roster").mkdir()
    (tmp_path / "roster" / "latest.json").write_text(
        '{"wallets": [{"wallet": "0xF078969E55CABF9AE3F26AFEB5EC627B4430F19E",'
        ' "tier": "CONFIRMED", "confidence": 0.84, "is_service": false,'
        ' "reasons": ["Sends to the same deposit address as the target"]}]}')
    seen = check.watched({"target_wallet": T, "watch_wallets": [W]},
                         roster=check._roster())
    addrs = [x["address"] for x in seen]
    assert addrs == [W, "0xf078969e55cabf9ae3f26afeb5ec627b4430f19e"]
    assert seen[1]["source"] == "roster" and "CONFIRMED" in seen[1]["why"]

    (tmp_path / "roster" / "latest.json").write_text("{ not json")
    assert check._roster() == {}


# --- what counts as "his world" ---------------------------------------------

def test_a_possible_roster_wallet_is_not_part_of_his_world(monkeypatch, tmp_path):
    """29 of the 39 alerts on 2026-09-12 named a `roster: POSSIBLE` wallet.

    POSSIBLE is 140 wallets carrying ONE weak vector each, which is precisely
    why `watchlist.WATCHED_TIERS` already refuses to spend the fast job reading
    them. Treating the same tier as evidence of his world on the way back in
    contradicts that judgement and supplies almost all of the noise.
    """
    from src import utils
    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    monkeypatch.setattr(check, "DATA_DIR", tmp_path)
    (tmp_path / "roster").mkdir()
    (tmp_path / "roster" / "latest.json").write_text(json.dumps({"wallets": [
        {"wallet": "0x" + "a" * 40, "tier": "CONFIRMED"},
        {"wallet": "0x" + "b" * 40, "tier": "PROBABLE"},
        {"wallet": "0x" + "c" * 40, "tier": "POSSIBLE"},
    ]}))
    # Keep the deposit-address lookup off the network for this test.
    monkeypatch.setattr(check, "_deposit_addresses", lambda config: set())

    world = check.target_world({"target_wallet": T, "known_self_wallets": []})
    assert world["0x" + "a" * 40] == "roster: CONFIRMED"
    assert world["0x" + "b" * 40] == "roster: PROBABLE"
    assert "0x" + "c" * 40 not in world, "POSSIBLE is one weak vector, not his world"
    assert world[T] == "the target"


# --- the storm itself: what actually reaches the operator --------------------

def _silent_loop(monkeypatch, tmp_path, entries, counterparties):
    """Drive check_watchlist.main() with every network call stubbed out."""
    from src import utils
    from src import watchlist as wl

    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    monkeypatch.setattr(check, "DATA_DIR", tmp_path)
    monkeypatch.setattr(wl, "WATCHLIST_DIR", tmp_path / "watchlist")
    # check_watchlist imports WATCHLIST_DIR by name, and records_for derives the
    # substrate path at import: without these the loop read the real watch
    # report and walked the real substrate.
    monkeypatch.setattr(check, "WATCHLIST_DIR", tmp_path / "watchlist")
    monkeypatch.setattr(check, "records_for", lambda addr: [])
    monkeypatch.setattr(check, "records_by_wallet", lambda ws: {w: [] for w in ws})
    monkeypatch.setattr(check, "load_config", lambda: {"target_wallet": T})
    monkeypatch.setattr(check, "_roster", lambda: {})
    monkeypatch.setattr(check, "watched", lambda cfg, roster=None: entries)
    # The watched wallet is itself in his world — that is usually WHY it is
    # watched — so this is the shape that produced the self-contacts.
    monkeypatch.setattr(check, "target_world", lambda cfg: {
        T: "the target", "0x" + "d" * 40: "a private deposit address of his",
        "0x" + "a" * 40: "roster: CONFIRMED"})
    monkeypatch.setattr(check, "sweep", lambda a, c, **kw: None)
    monkeypatch.setattr(check, "target_account_value", lambda c: 1.0)
    monkeypatch.setattr(check, "busy_flags", lambda hits: {})
    monkeypatch.setattr(check, "read_wallet",
                        lambda a, c, target_value=None, **kw: (
                            wl.snapshot(a, account_value=1.0), counterparties))
    fired = []
    monkeypatch.setattr(check, "alert_watchlist_contact",
                        lambda *a, **k: fired.append(a) or True)
    monkeypatch.setattr(check, "alert_watchlist_change", lambda *a, **k: True)
    monkeypatch.setattr(check, "alert_explicit_link", lambda *a, **k: True)
    check.main()
    saved = json.loads((tmp_path / "watchlist" / "latest.json").read_text())
    return fired, saved


def test_a_settled_wallet_records_its_contacts_but_does_not_buzz(monkeypatch, tmp_path):
    """The 2026-09-12 storm, reproduced: a CONFIRMED wallet of his whose
    counterparties are — necessarily — his own world."""
    w = "0x" + "a" * 40
    fired, saved = _silent_loop(
        monkeypatch, tmp_path,
        [{"address": w, "why": "roster CONFIRMED", "source": "roster",
          "tier": "CONFIRMED", "settled": True}],
        [T, "0x" + "d" * 40, w])

    assert fired == [], "a wallet already known to be his settles nothing"
    assert [c["address"] for c in saved["contacts"][w]] == [T, "0x" + "d" * 40], (
        "the contacts are still recorded, and the wallet is not its own contact")


def test_an_unsettled_wallet_still_wakes_the_operator(monkeypatch, tmp_path):
    """The vector must keep working for the case it was built for."""
    fired, saved = _silent_loop(
        monkeypatch, tmp_path,
        [{"address": W, "why": "born in his silence", "settled": False}],
        [T])
    assert [f[1] for f in fired] == [T]
    assert saved["contacts"][W][0]["is"] == "the target"


def test_the_watch_learns_a_plan_refusal_once_not_once_per_wallet(monkeypatch, tmp_path):
    """The watch sweeps up to six wallets across six chains every ~11 minutes,
    and three of those chains are permanently refused by the free tier."""
    monkeypatch.setenv("ETHERSCAN_API_KEY", "test-key-not-a-secret")
    monkeypatch.setattr(check, "DATA_DIR", tmp_path)
    seen = []

    def fake_sweep(address, chains, budget, **kw):
        seen.append(kw.get("plan_refused"))
        return {"status": "ok", "chains": {}, "degraded_sources": [],
                "unsupported_sources": []}

    monkeypatch.setattr(check, "sweep_wallet", fake_sweep)
    monkeypatch.setattr(check, "enabled_chains", lambda c: [])
    monkeypatch.setattr(check, "load_config", lambda: {"target_wallet": T})

    shared = {}
    check.sweep("0x" + "a" * 40, {"target_wallet": T}, plan_refused=shared)
    check.sweep("0x" + "b" * 40, {"target_wallet": T}, plan_refused=shared)
    assert seen == [shared, shared], "both wallets share one refusal record"


def test_main_walks_the_substrate_once_for_every_wallet(monkeypatch, tmp_path):
    """2026-10-27: eight `records_for` calls per run each re-parsed a substrate
    that had outgrown its file cache, and the step overran its cap after the
    last wallet had printed. The sweeps run first, then ONE walk serves every
    wallet read, every payee check and the seen-payee seed."""
    walks, singles = [], []
    A, B = "0x" + "a" * 40, "0x" + "b" * 40
    monkeypatch.setattr(check, "WATCHLIST_DIR", tmp_path)
    monkeypatch.setattr(check, "load_config", lambda: {
        "target_wallet": T, "known_self_wallets": [A], "watch_wallets": [{"address": B, "why": "x"}],
        "hip3_dexes": []})
    monkeypatch.setattr(check, "_roster", lambda: {})
    monkeypatch.setattr(check, "target_world", lambda c: {})
    monkeypatch.setattr(check, "target_account_value", lambda c: 1.0)
    monkeypatch.setattr(check, "sweep", lambda a, c, **kw: None)
    monkeypatch.setattr(check, "records_by_wallet", lambda ws: walks.append(set(ws)) or {w: [] for w in ws})
    monkeypatch.setattr(check, "records_for", lambda a: singles.append(a) or [])
    monkeypatch.setattr(check, "read_wallet", lambda a, c, target_value=None, records=None:
                        (check.snapshot(a, account_value=1.0), []))
    monkeypatch.setattr(check, "notify_positions", lambda books, config: None)
    monkeypatch.setattr(check, "save", lambda report: None)
    assert check.main() == 0
    assert walks == [{T, A, B}] and singles == []


# --- 2026-12-09: a wallet new to his set is a payee baseline, not news --------

def test_payees_seeded_reads_the_record_or_migrates_from_the_last_reading():
    A = "0x" + "a" * 40
    assert check.payees_seeded({"l1_seeded": [A.upper().replace("0X", "0x")]}, T) == {A}
    assert check.payees_seeded({"l1_seen": [], "wallets": [{"address": A}]}, T) == {T, A}
    assert check.payees_seeded({}, T) == {T}


def test_a_newly_settled_wallet_is_a_payee_baseline_then_checked(monkeypatch, tmp_path):
    """Three rulings on 2026-12-09 made P160F and two others settled watched
    wallets. Checked against `l1_seen` on their first run, every address they
    ever paid would have paged as a payee never seen before."""
    from src import utils
    from src import watchlist as wl

    A = "0x" + "a" * 40
    (tmp_path / "watchlist").mkdir()
    (tmp_path / "watchlist" / "latest.json").write_text(json.dumps(
        {"wallets": [], "l1_seen": ["0x" + "e" * 40], "l1_seeded": [T]}))
    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    monkeypatch.setattr(check, "DATA_DIR", tmp_path)
    monkeypatch.setattr(wl, "WATCHLIST_DIR", tmp_path / "watchlist")
    monkeypatch.setattr(check, "WATCHLIST_DIR", tmp_path / "watchlist")
    monkeypatch.setattr(check, "records_by_wallet", lambda ws: {w: [] for w in ws})
    monkeypatch.setattr(check, "load_config", lambda: {"target_wallet": T, "known_self_wallets": [A]})
    monkeypatch.setattr(check, "_roster", lambda: {})
    monkeypatch.setattr(check, "target_world", lambda cfg: {})
    monkeypatch.setattr(check, "sweep", lambda a, c, **kw: None)
    monkeypatch.setattr(check, "target_account_value", lambda c: 1.0)
    monkeypatch.setattr(check, "busy_flags", lambda hits: {})
    monkeypatch.setattr(check, "notify_positions", lambda books, config: None)
    monkeypatch.setattr(check, "read_wallet", lambda a, c, target_value=None, **kw: (
        wl.snapshot(a, account_value=1.0), []))
    checked = []
    monkeypatch.setattr(check, "check_new_payees",
                        lambda address, *a, **k: checked.append(address) or set())

    check.main()
    saved = json.loads((tmp_path / "watchlist" / "latest.json").read_text())
    assert checked == [], "its first run is a baseline"
    assert saved["l1_seeded"] == sorted({A, T})

    check.main()
    assert checked == [A], "from its second run it is checked like any wallet of his"


def _base_row(tx, src, dst, usd=5_000.0):
    return {"id": f"base:{tx}:erc20:1", "chain": "base", "src": src, "dst": dst, "kind": "erc20",
            "amount_usd": usd, "value_basis": "par_contract", "spam": False, "ts": 1_000}


def test_base_rows_are_read_by_every_wallet_they_touch_once_each():
    me, you, them = "0x" + "11" * 20, "0x" + "22" * 20, "0x" + "33" * 20
    substrate = {me: [_base_row("0xold", me, them)]}        # the substrate holds this id too
    tip = [_base_row("0xold", me, them), _base_row("0xnew", me, you)]
    history = [_base_row("0xpast", you, me)]
    reading, novelty = check.merge_base(substrate, {me, you}, tip, history, covered=set())
    assert sorted(r["id"] for r in reading[me]) == ["base:0xnew:erc20:1", "base:0xold:erc20:1",
                                                     "base:0xpast:erc20:1"]
    assert sorted(r["id"] for r in reading[you]) == ["base:0xnew:erc20:1", "base:0xpast:erc20:1"]
    # Until a wallet's Base history is complete, no Base row is put to the
    # new-payee check: an old payee would read as new.
    assert [r["id"] for r in novelty[me]] == ["base:0xold:erc20:1"]


def test_only_the_tip_s_base_rows_are_new_payee_candidates_once_history_is_complete():
    me, you, them = "0x" + "11" * 20, "0x" + "22" * 20, "0x" + "33" * 20
    tip = [_base_row("0xnew", me, you)]
    history = [_base_row("0xpast", me, them)]
    _, novelty = check.merge_base({}, {me}, tip, history, covered={me})
    assert [r["id"] for r in novelty[me]] == ["base:0xnew:erc20:1"]


def test_base_history_complete_wallets_are_read_from_the_history_file(tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "base_history").mkdir()
    (tmp_path / "base_history" / "latest.json").write_text(
        json.dumps({"complete_wallets": ["0xAB", "0xcd"]}), encoding="utf-8")
    (tmp_path / "base" / "records.json").write_text(json.dumps({"records": [{"id": "base:1"}]}),
                                                    encoding="utf-8")
    tip, history, complete = check.load_base(tmp_path)
    assert tip == [{"id": "base:1"}] and history == [] and complete == {"0xab", "0xcd"}
    assert check.load_base(tmp_path / "nowhere") == ([], [], set())


# --- withdrawal destinations from the stored history (2026-12-12) ------------
# The explorer's 300-action window: 0xdd53c529 withdrew $81M through Circle
# from 2026-10-31 to 12-09 and every watch reading said "no withdrawals".

def _store(tmp_path, wallet, rows):
    d = tmp_path / "actions" / wallet
    d.mkdir(parents=True)
    (d / "2026-12-12-backfill.json").write_text(json.dumps(
        [{**r, "user": wallet, "_key": f"k{i}"} for i, r in enumerate(rows)]))


def test_a_withdrawal_to_his_world_found_only_in_the_history_wakes_the_operator(monkeypatch, tmp_path):
    _store(tmp_path, W, [{"type": "sendToEvmWithData", "destination": "0x" + "d" * 40, "time": 1}])
    fired, saved = _silent_loop(monkeypatch, tmp_path,
                                [{"address": W, "why": "born in his silence", "settled": False}], [])
    assert [f[1] for f in fired] == ["0x" + "d" * 40]
    row = next(w for w in saved["wallets"] if w["address"] == W)
    assert row["withdrawal_destinations"] == ["0x" + "d" * 40]


def test_a_destination_only_the_history_holds_is_a_change(monkeypatch, tmp_path):
    from src import watchlist as wl
    prev = {**wl.snapshot(W, account_value=1.0), "destinations_history": True}
    (tmp_path / "watchlist").mkdir()
    (tmp_path / "watchlist" / "latest.json").write_text(json.dumps({"wallets": [prev]}))
    import time as _time
    later = int(_time.time() * 1000) + 60_000          # after the previous reading
    _store(tmp_path, W, [{"type": "sendToEvmWithData", "destination": "0x" + "e" * 40, "time": later}])
    _, saved = _silent_loop(monkeypatch, tmp_path,
                            [{"address": W, "why": "born in his silence", "settled": False}], [])
    assert [(c["kind"], c["address"]) for c in saved["changes"][W]] == [
        ("new_withdrawal_destination", "0x" + "e" * 40)]


def test_a_past_destination_the_history_learns_late_is_no_change(monkeypatch, tmp_path):
    from src import watchlist as wl
    prev = {**wl.snapshot(W, account_value=1.0), "destinations_history": True}
    (tmp_path / "watchlist").mkdir()
    (tmp_path / "watchlist" / "latest.json").write_text(json.dumps({"wallets": [prev]}))
    # A replica catch-up row from months before the watch held this history.
    _store(tmp_path, W, [{"type": "sendToEvmWithData", "destination": "0x" + "e" * 40,
                          "time": 1_780_000_000_000}])
    _, saved = _silent_loop(monkeypatch, tmp_path,
                            [{"address": W, "why": "born in his silence", "settled": False}], [])
    assert not saved["changes"].get(W)
