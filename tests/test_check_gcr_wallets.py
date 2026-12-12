# tests/test_check_gcr_wallets.py
"""The GCR tripwire's readers: strict, paced, and never clean on a failed read."""

import json

import pytest

import scripts.check_gcr_wallets as script
import src.gcr_wallets as gw

DATA = {
    "addresses": {
        "0xaaa": {"tier": "confirmed", "role": "GCR wallet"},
        "0xeee": {"tier": "linked", "role": "GCR HL account", "hl_known": True,
                  "hl_baseline_ms": 10_000_000_000},
        "0xdep": {"tier": "exchange_deposit", "role": "Kraken deposit"},
        "0xcore": {"tier": "exchange_deposit", "venue": "hyperliquid", "role": "HyperCore deposit"},
    },
    "not_gcr": {"0xhot": "exchange hot wallet"},
}

NO_PACE = lambda kind: None  # noqa: E731


class Post:
    """A fake info endpoint answering by request type, recording each call."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, body):
        self.calls.append(body)
        answer = self.answers[body["type"]]
        if isinstance(answer, Exception):
            raise answer
        return answer(body) if callable(answer) else answer


def test_an_address_with_no_account_costs_one_request():
    post = Post({"userRole": {"role": "missing"}})
    st = script.hl_state("0xaaa", DATA["addresses"]["0xaaa"], post=post, pace=NO_PACE)
    assert st["read_ok"] and st["role"] == "missing"
    assert [c["type"] for c in post.calls] == ["userRole"]
    assert gw.check_hyperliquid({"0xaaa": st}, {"addresses": {"0xaaa": DATA["addresses"]["0xaaa"]}}) == []


def test_an_agent_reads_as_presence_with_its_owner():
    post = Post({"userRole": {"role": "agent", "data": {"user": "0xOWNER"}}})
    st = script.hl_state("0xaaa", DATA["addresses"]["0xaaa"], post=post, pace=NO_PACE)
    assert st["role"] == "agent" and st["agent_of"] == "0xowner"


def test_a_known_account_is_read_for_when_it_last_acted():
    """Fills, the ledger since a day before the baseline (never from zero: a
    busy account's oldest page is years old), and the explorer's signed actions."""
    floor = 10_000_000_000
    post = Post({
        "userRole": {"role": "user"},
        "clearinghouseState": {"marginSummary": {"accountValue": "10338.0"}},
        "userFills": [{"time": floor - 5, "dir": "Close Short"}],
        "userNonFundingLedgerUpdates": [{"time": floor - 3, "delta": {"type": "withdraw"}}],
    })
    actions = [{"time": floor + 7, "user": "0xeee", "action": {"type": "approveAgent"}}]
    st = script.hl_state("0xeee", DATA["addresses"]["0xeee"], floor, post=post,
                         explorer=lambda a: (actions, None), pace=NO_PACE)
    assert st["read_ok"] and st["last_activity_ms"] == floor + 7
    ledger_call = [c for c in post.calls if c["type"] == "userNonFundingLedgerUpdates"][0]
    assert ledger_call["startTime"] == floor - script.DAY_MS
    assert st["account_value"] == "10338.0"


def test_a_known_account_whose_explorer_fails_is_unknown():
    """The explorer is where his frontend logins show; without it a wake can be missed."""
    post = Post({"userRole": {"role": "user"}, "clearinghouseState": {},
                 "userFills": [], "userNonFundingLedgerUpdates": []})
    st = script.hl_state("0xeee", DATA["addresses"]["0xeee"], 1, post=post,
                         explorer=lambda a: ([], "HTTP 502"), pace=NO_PACE)
    assert st["read_ok"] is False and "explorer" in st["error"]


@pytest.mark.parametrize("answers", [
    {"userRole": RuntimeError("info endpoint unavailable")},
    {"userRole": []},                                   # a list where a dict belongs
    {"userRole": {"role": "user"}, "clearinghouseState": {}, "userFills": {}},
])
def test_a_failed_or_misshapen_read_is_never_clean(answers):
    st = script.hl_state("0xaaa", DATA["addresses"]["0xaaa"], post=Post(answers), pace=NO_PACE)
    assert st["read_ok"] is False


def test_the_whole_surface_is_asked_of_an_unknown_account():
    post = Post({
        "userRole": {"role": "user"}, "clearinghouseState": {"marginSummary": {"accountValue": "0"}},
        "userFills": [{"time": 1, "dir": "Spot Dust Conversion"}],
        "userNonFundingLedgerUpdates": [{"time": 1, "delta": {"type": "spotTransfer", "user": "0xspam",
                                                              "destination": "0xaaa"}}],
        "userVaultEquities": [], "extraAgents": [], "openOrders": [], "historicalOrders": [],
        "subAccounts": None,
        "userFees": {"dailyUserVlm": [{"exchange": "9e9", "userCross": "0", "userAdd": "0"}]},
    })
    st = script.hl_state("0xaaa", DATA["addresses"]["0xaaa"], post=post, pace=NO_PACE)
    assert st["read_ok"]
    assert st["fills"] == 0, "a dust conversion is the venue, not the account"
    assert st["outbound_ledger"] == 0, "an airdrop is not the account acting"
    assert st["user_volume"] == 0.0, "the venue's volume is not the user's"
    assert {"userVaultEquities", "extraAgents", "openOrders", "historicalOrders",
            "subAccounts", "userFees"} <= {c["type"] for c in post.calls}


def test_the_pacer_spends_by_request_weight():
    slept = []
    pace = script.Pacer(per_minute=1200, sleep=slept.append)
    pace("userRole")
    pace("clearinghouseState")
    pace("userFills")
    assert slept == [3.0, 0.1, 1.0]


# --- deposit address inflows -------------------------------------------------

USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"


def etherscan(pages):
    def get(params, chain_id=None):
        return pages.get((chain_id, params["action"]), {"status": "0", "message": "No transactions found",
                                                        "result": []})
    return get


def test_l1_inflows_value_stables_by_contract_and_keep_native_eth_in_eth():
    canonical = {("ethereum", "USDC"): {USDC}}
    pages = {
        (1, "tokentx"): {"status": "1", "result": [
            {"from": "0xA", "to": "0xDEP", "value": "1111000000", "tokenDecimal": "6",
             "contractAddress": USDC, "timeStamp": "100", "hash": "0xT1"},
            {"from": "0xB", "to": "0xdep", "value": "5000000000000000000", "tokenDecimal": "18",
             "contractAddress": "0xforged", "timeStamp": "101", "hash": "0xT2"},
            {"from": "0xdep", "to": "0xC", "value": "1", "tokenDecimal": "0",
             "contractAddress": USDC, "timeStamp": "102", "hash": "0xT3"},
        ]},
        (1, "txlist"): {"status": "1", "result": [
            {"from": "0xD", "to": "0xdep", "value": str(197 * 10 ** 18), "isError": "0",
             "timeStamp": "103", "hash": "0xT4"},
            {"from": "0xE", "to": "0xdep", "value": str(10 ** 18), "isError": "1",
             "timeStamp": "104", "hash": "0xT5"},
        ]},
    }
    rows = script.l1_inflows("0xDEP", get=etherscan(pages), canonical=canonical)
    by = {r["src"]: r for r in rows}
    assert set(by) == {"0xa", "0xb", "0xd"}, "outbound and failed transactions are not inflows"
    assert by["0xa"]["usd"] == 1111.0
    assert by["0xb"]["usd"] is None, "a token that is not a registered stablecoin is unvalued"
    assert by["0xd"]["eth"] == 197.0 and by["0xd"]["usd"] is None


def test_l1_inflows_raise_on_a_refusal_or_a_truncated_page():
    with pytest.raises(RuntimeError):
        script.l1_inflows("0xdep", get=lambda p, chain_id=None: {"status": "0", "message": "NOTOK",
                                                                  "result": "Max rate limit reached"},
                          canonical={})
    full = {"status": "1", "result": [{"from": "0xa", "to": "0xdep", "value": "1", "isError": "0",
                                       "timeStamp": "1", "hash": "0x"}] * script.ETHERSCAN_PAGE}
    with pytest.raises(RuntimeError, match="truncated"):
        script.l1_inflows("0xdep", get=lambda p, chain_id=None: full, canonical={})


def test_core_inflows_read_the_deposit_addresses_own_ledger():
    post = Post({"userNonFundingLedgerUpdates": [
        {"time": 1_744_500_000_000, "hash": "0xH", "delta": {"type": "spotTransfer", "user": "0xGCR",
                                                             "destination": "0xcore", "usdcValue": "2400000.5"}},
        {"time": 1_744_500_100_000, "hash": "0xS", "delta": {"type": "spotTransfer", "user": "0xcore",
                                                             "destination": "0xhub", "usdcValue": "2400000.5"}},
    ]})
    rows = script.core_inflows("0xcore", post=post, pace=NO_PACE)
    assert rows == [{"src": "0xgcr", "usd": 2400000.5, "eth": None, "ts": 1_744_500_000,
                     "chain": "hyperliquid", "tx_hash": "0xh"}]


def test_read_sharers_classifies_new_ones_and_reprobes_stored_quiet_ones():
    l1 = lambda dep: [{"src": "0xnew", "usd": 5000.0, "eth": None, "ts": 1, "chain": "ethereum"},  # noqa: E731
                      {"src": "0xold", "usd": 5000.0, "eth": None, "ts": 1, "chain": "ethereum"},
                      {"src": "0xbusy", "usd": 5000.0, "eth": None, "ts": 1, "chain": "ethereum"}]
    core = lambda dep: (_ for _ in ()).throw(RuntimeError("down"))  # noqa: E731
    asked = []
    previous = {"sharer_reads": {"0xold": {"class": "quiet", "hl_role": "missing", "checked_at": "x"},
                                 "0xbusy": {"class": "busy", "hl_role": "missing", "checked_at": "x"}}}

    def classify(s):
        asked.append(s["address"])
        return {"class": "quiet", "hl_role": "user"}

    sharers, reads, unreadable = script.read_sharers(DATA, previous, l1=l1, core=core, classify=classify)
    assert sorted(asked) == ["0xnew", "0xold"], "a busy sender is never re-asked"
    assert reads["0xold"]["hl_role"] == "user" and reads["0xbusy"]["class"] == "busy"
    assert unreadable == ["0xcore"], "a deposit that could not be read is named"
    assert {s["address"] for s in sharers} == {"0xnew", "0xold", "0xbusy"}


def test_read_sharers_stops_at_its_deadline():
    l1 = lambda dep: [{"src": "0xnew", "usd": 5000.0, "eth": None, "ts": 1, "chain": "ethereum"}]  # noqa: E731
    sharers, reads, _ = script.read_sharers(DATA, None, l1=l1, core=lambda d: [],
                                            classify=lambda s: {"class": "quiet", "hl_role": "user"},
                                            deadline=0.0, clock=lambda: 1.0)
    assert sharers and reads == {}, "past the deadline nothing is read; the next run reads it"


# --- end to end --------------------------------------------------------------


def test_main_pages_only_what_is_new(tmp_path, monkeypatch):
    monkeypatch.setattr(gw, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(script, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(script, "load_addresses", lambda: DATA)
    from datetime import UTC, datetime, timedelta
    now = datetime(2026, 12, 12, tzinfo=UTC)
    pool = {"updated_at": (now - timedelta(hours=1)).isoformat(), "deposits": []}
    quiet = {"0xaaa": {"read_ok": True, "role": "missing"},
             "0xeee": {"read_ok": True, "last_activity_ms": 10_000_000_000},
             "0xdep": {"read_ok": True, "role": "missing"},
             "0xcore": {"read_ok": True, "role": "missing"}}
    sharer = {"deposit": "0xdep", "address": "0xnew", "usd": 4_494_802.68, "eth": 0.0, "count": 2,
              "first_ts": 1, "last_ts": 2, "chains": ["ethereum"], "tx_hash": "0xt"}
    paged = []

    def run(sharers, reads):
        return script.main(now=now, graph=set(), states=quiet, pool=pool,
                           sharer_reader=lambda: (sharers, reads, []),
                           alert=lambda kind, hit: paged.append((kind, hit["address"])))

    assert run([], {}) == 0
    assert paged == [], "the first reading is a baseline"
    run([dict(sharer)], {"0xnew": {"class": "quiet", "hl_role": "user"}})
    assert paged == [("new_hl_accounts", "0xnew")]
    run([dict(sharer)], {"0xnew": {"class": "quiet", "hl_role": "user"}})
    assert paged == [("new_hl_accounts", "0xnew")], "the same account paged twice"
    saved = json.loads((tmp_path / "latest.json").read_text())
    assert saved["sharer_reads"]["0xnew"]["hl_role"] == "user"
    assert saved["hl_baselines"]["0xeee"]["last_activity_ms"] == 10_000_000_000


def test_hl_reads_go_known_accounts_first_and_stop_at_their_deadline():
    """When the budget runs out, what was not read is unknown, never clean, and
    what was read first is what matters most: GCR's own accounts."""
    order, now = [], [0.0]

    def reader(addr, rec, floor):
        order.append(addr)
        now[0] += 10.0
        return {"read_ok": True, "role": "missing", "last_activity_ms": floor or None}

    states = script.read_states(DATA, {"hl_baselines": {"0xeee": {"last_activity_ms": 2 * 10 ** 10}}},
                                reader=reader, deadline=15.0, clock=lambda: now[0])
    assert order[0] == "0xeee", "known accounts are read first"
    assert states["0xeee"]["last_activity_ms"] == 2 * 10 ** 10, "the floor is the later baseline"
    unread = [a for a, st in states.items() if not st["read_ok"]]
    assert unread and all("budget" in states[a]["error"] for a in unread)
    assert set(states) == set(gw.watched(DATA))


def test_a_sender_blockscout_reads_as_zero_is_measured_by_its_nonce():
    """Blockscout's counters read 0 for many old senders, which the project
    rightly refuses to call quiet. An EOA's nonce counts what it sent: a person
    a handful, an exchange hot wallet millions."""
    zero = lambda a, c: {"is_contract": False, "txs": 0, "token_transfers": 0}  # noqa: E731
    post = Post({"userRole": {"role": "user"}})
    got = script.classify_sharer({"address": "0xs", "chains": ["ethereum"]}, activity=zero,
                                 rpc=lambda a, c: {"is_contract": False, "txs": 38, "token_transfers": 0,
                                                   "source": "rpc"},
                                 post=post, pace=NO_PACE)
    assert got == {"class": "quiet", "hl_role": "user"}
    hot = script.classify_sharer({"address": "0xs", "chains": ["ethereum"]}, activity=zero,
                                 rpc=lambda a, c: {"is_contract": False, "txs": 1_492_051,
                                                   "token_transfers": 0, "source": "rpc"},
                                 post=Post({}), pace=NO_PACE)
    assert hot == {"class": "busy", "hl_role": None}, "a busy sender's account cannot matter, so it is not asked"


def test_read_sharers_reads_recent_senders_first_and_rereads_unmeasured_ones():
    l1 = lambda dep: [  # noqa: E731
        {"src": "0xold2021", "usd": 9e6, "eth": None, "ts": 1_620_000_000, "chain": "ethereum"},
        {"src": "0xnew2025", "usd": 5e3, "eth": None, "ts": 1_760_000_000, "chain": "arbitrum"},
        {"src": "0xunsure", "usd": 5e3, "eth": None, "ts": 1_700_000_000, "chain": "ethereum"},
    ]
    asked = []
    previous = {"sharer_reads": {"0xunsure": {"class": "unmeasured", "hl_role": None, "checked_at": "x"}}}
    script.read_sharers(DATA, previous, l1=l1, core=lambda d: [],
                        classify=lambda s: asked.append(s["address"]) or {"class": "busy", "hl_role": None})
    assert asked == ["0xnew2025", "0xold2021", "0xunsure"]


def test_main_in_ruled_mode_pages_new_wallets_of_his_and_not_the_graph(tmp_path, monkeypatch):
    """Once a GCR address is his (the operator ruled the target GCR), the graph
    hit is the cluster itself and every page is about him."""
    monkeypatch.setattr(gw, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(script, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(script, "load_addresses", lambda: DATA)
    monkeypatch.setattr(script, "load_config", lambda: {
        "target_wallet": "0xtarget", "known_self_wallets": ["0xeee"],
        "casebook_rulings": {"0xeee": {"verdict": "him", "at": "2026-12-12T00:00:00+00:00"}}})
    paged = []
    monkeypatch.setattr("src.alerts.alert_gcr",
                        lambda kind, hit, ruled=False: paged.append((kind, hit["address"], ruled)))
    from datetime import UTC, datetime, timedelta
    now = datetime(2026, 12, 12, tzinfo=UTC)
    pool = {"updated_at": (now - timedelta(hours=1)).isoformat(), "deposits": []}
    states = {"0xaaa": {"read_ok": True, "role": "missing"},
              "0xeee": {"read_ok": True, "last_activity_ms": 10_000_000_000}}
    sharer = {"deposit": "0xdep", "address": "0xnew", "usd": 4_494_802.68, "eth": 0.0, "count": 2,
              "first_ts": 1, "last_ts": 2, "chains": ["ethereum"], "tx_hash": "0xt"}

    def run(sharers, reads):
        return script.main(now=now, graph={"0xaaa"}, states=states, pool=pool,
                           sharer_reader=lambda: (sharers, reads, []))

    run([], {})
    assert paged == [], "the graph hit is his own cluster once GCR is ruled his"
    run([dict(sharer)], {"0xnew": {"class": "quiet", "hl_role": "user"}})
    assert paged == [("new_hl_accounts", "0xnew", True)]
    assert json.loads((tmp_path / "latest.json").read_text())["ruled"] == ["0xeee"]
