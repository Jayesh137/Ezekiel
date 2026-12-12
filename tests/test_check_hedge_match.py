# tests/test_check_hedge_match.py
"""The hedge-match run: its reads, its pools and what it pages.

Network-free: every endpoint is a fake, and the data directory is tmp_path.
"""

import json
import time

import pytest

from scripts import check_hedge_match as chm

TARGET = "0x45d26f28196d226497130c4bac709d808fed4029"
F078 = "0xf078969e55cabf9ae3f26afeb5ec627b4430f19e"
A = "0x" + "a1" * 20
B = "0x" + "b2" * 20
C = "0x" + "c3" * 20
D = "0x" + "d4" * 20
E = "0x" + "e5" * 20
WBTC = "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599"
UBTC = {"coin": "BTC", "token": "UBTC", "index": 197, "token_id": "0x8f25"}


class Resp:
    def __init__(self, status, payload=None, text=None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


# --- reads --------------------------------------------------------------------

def test_a_spot_token_whose_index_moved_is_refused():
    meta = {"tokens": [{"name": "UBTC", "index": 198, "tokenId": "0x8f25"},
                       {"name": "UZEC", "index": 419, "tokenId": "0x1c99"}]}
    uzec = {"coin": "ZEC", "token": "UZEC", "index": 419, "token_id": "0x1c99"}
    ok, refused = chm.verify_spot_tokens([UBTC, uzec], meta)
    assert [t["token"] for t in ok] == ["UZEC"]
    assert [t["token"] for t in refused] == ["UBTC"]


def test_spot_holders_are_read_strictly():
    now = 1_800_000_000
    good = {"token": "UBTC", "lastUpdate": now - 60, "holders": {A.upper().replace("0X", "0x"): 400.4}}
    assert chm.read_spot_holders("UBTC", get=lambda url: Resp(200, good), now_s=now) == {A: 400.4}
    for bad in (Resp(500, {"error": "x"}), Resp(200, {"token": "UBTC", "lastUpdate": now}),
                Resp(200, {**good, "token": "UETH"}),
                Resp(200, {**good, "lastUpdate": now - 3 * 86_400}),
                Resp(200, text="<html>")):
        with pytest.raises(chm.ReadError):
            chm.read_spot_holders("UBTC", get=lambda url, r=bad: r, now_s=now)


def _page(rows, nxt):
    return {"items": [{"address": {"hash": a, "is_contract": c}, "value": str(int(v * 10 ** 8))}
                      for a, v, c in rows], "next_page_params": nxt}


def test_the_ethereum_walk_stops_below_its_floor():
    pages = [Resp(200, _page([(A, 900.0, False), (B, 401.0, True)], {"p": 2})),
             Resp(200, _page([(C, 150.0, False)], {"p": 3})),
             Resp(200, _page([(D, 1.0, False)], None))]
    calls = []

    def get(url, params=None):
        calls.append(params)
        return pages[len(calls) - 1]

    got = chm.walk_evm_holders(WBTC, 8, floor=200.0, get=get, sleep=lambda s: None)
    assert got["complete"] is True and got["pages"] == 2
    assert got["rows"] == [{"address": A, "amount": 900.0, "is_contract": False},
                           {"address": B, "amount": 401.0, "is_contract": True},
                           {"address": C, "amount": 150.0, "is_contract": False}]


def test_a_later_page_failing_leaves_the_walk_partial_and_a_first_page_failing_raises():
    pages = [Resp(200, _page([(A, 900.0, False)], {"p": 2})), Resp(502, text="bad gateway")]
    got = chm.walk_evm_holders(WBTC, 8, floor=1.0,
                               get=lambda url, params=None: pages.pop(0) if pages else Resp(502, text="x"),
                               sleep=lambda s: None)
    assert got["complete"] is False and got["error"] and got["rows"][0]["address"] == A
    with pytest.raises(chm.ReadError):
        chm.walk_evm_holders(WBTC, 8, floor=1.0, get=lambda url, params=None: Resp(403, text="no"),
                             sleep=lambda s: None)


def test_a_page_that_answers_500_four_times_in_a_row_is_still_read():
    """eth.blockscout answers 500 at random on deep holder pages (2026-12-12: the
    UNI page that completes the walk answered 2 of 5 probes). Three tries at that
    rate lose ~1 run in 5 on one page and most runs over LINK's ~20 pages, so the
    walk advanced one page a run and his UNI control stayed unread for days."""
    answers = [Resp(500, text="x")] * 4 + [Resp(200, _page([(A, 50.0, False)], None))]
    waits = []
    got = chm.walk_evm_holders(WBTC, 8, floor=100.0, get=lambda url, params=None: answers.pop(0),
                               sleep=waits.append, start={"p": 9}, rows=[], pages=8)
    assert got["complete"] is True and got["pages"] == 9 and got["rows"][0]["address"] == A
    assert sum(waits) <= 30, "bounded per page; the walk's deadline bounds the run"


def test_retries_stop_at_the_deadline_so_the_step_cap_is_never_reached():
    """Timeouts nest: five tries of a slow page must not carry the walk past its
    read budget and into the step's 6-minute cap."""
    now, calls = [0.0], []

    def get(url, params=None):
        calls.append(params)
        now[0] += 30.0
        if len(calls) == 1:
            return Resp(200, _page([(A, 900.0, False)], {"p": 2}))
        return Resp(500, text="x")

    got = chm.walk_evm_holders(WBTC, 8, floor=1.0, get=get, sleep=lambda s: None,
                               deadline=45.0, clock=lambda: now[0])
    assert got["complete"] is False and got["next"] == {"p": 2} and got["rows"][0]["address"] == A
    assert now[0] <= 60.0 and len(calls) == 2, "no retry once the deadline has passed"


def test_positions_are_signed_sizes_and_a_malformed_state_raises():
    state = {"assetPositions": [{"position": {"coin": "HYPE", "szi": "-270000.0"}},
                                {"position": {"coin": "BTC", "szi": "0.0"}},
                                {"position": {"coin": "SOL", "szi": "12.5"}}]}
    assert chm.parse_positions(state) == {"HYPE": -270_000.0, "SOL": 12.5}
    with pytest.raises(chm.ReadError):
        chm.parse_positions({"marginSummary": {}})


def test_the_perp_slice_reads_pinned_then_unread_by_size_then_stalest():
    state = {"read": {B: {"at": "2026-12-11T09:00:00+00:00"}, C: {"at": "2026-12-10T09:00:00+00:00"}}}
    by_value = [A, B, C, D]          # largest first
    assert chm.perp_slice(state, by_value, pinned=[E], n=4) == [E, A, D, C]


# --- one run, end to end ------------------------------------------------------

def _write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _data(tmp_path):
    _write(tmp_path / "watchlist" / "positions.json", {
        "computed_at": "2026-12-11T09:55:00+00:00",
        "aggregate": {"BTC": {"size": -400.0, "side": "short", "net_value": -18_800_000.0},
                      "HYPE": {"size": -433_080.0, "side": "short", "net_value": -25_984_800.0}}})
    _write(tmp_path / "connected" / "latest.json", {
        "computed_at": "2026-12-11T09:50:00+00:00",
        "hedges": [{"coin": "BTC", "spot": 2.0, "complete": True, "holdings": []},
                   {"coin": "HYPE", "spot": 703_080.0, "complete": True, "holdings": []}]})
    return tmp_path


def _fakes(now_s, sent):
    def get(url, params=None):
        if url.endswith("/holders/UBTC"):
            return Resp(200, {"token": "UBTC", "lastUpdate": now_s - 60,
                              "holders": {A: 400.4, B: 12.0, "0x20" + "0" * 34 + "00c5": 9_000.0}})
        if f"/tokens/{WBTC}/holders" in url:
            return Resp(200, _page([(D, 380.0, False)], None))
        if url == chm.LEADERBOARD_URL:
            return Resp(200, {"leaderboardRows": [{"ethAddress": C, "accountValue": "5000000"},
                                                  {"ethAddress": E, "accountValue": "10"}]})
        raise AssertionError(f"unexpected GET {url}")

    def post(body):
        if body["type"] == "spotMeta":
            return {"tokens": [{"name": "UBTC", "index": 197, "tokenId": "0x8f25"}]}
        if body["type"] == "clearinghouseState" and body["user"] == C:
            return {"assetPositions": [{"position": {"coin": "HYPE", "szi": "-270000.0"}}]}
        raise AssertionError(f"unexpected POST {body}")

    def send(match, state):
        sent.append(match["address"])
        return True

    return get, post, send


def _tokens():
    return {"hl_spot": [UBTC],
            "evm": [{"coin": "BTC", "chain": "ethereum", "token": "WBTC", "contract": WBTC, "decimals": 8}]}


def test_a_run_pages_each_rare_hyperliquid_match_once(tmp_path):
    data = _data(tmp_path)
    # A whole second: a read made this run is exactly 0.0 hours old, which a
    # freshness test written as `(age or 1e9) < limit` read as never made.
    now_s = float(int(time.time()))
    sent, observed = [], []
    get, post, send = _fakes(now_s, sent)
    config = {"target_wallet": TARGET, "known_self_wallets": [F078]}
    kwargs = dict(config=config, tokens=_tokens(), get=get, post=post, send=send,
                  observe=lambda a, ev: observed.append((a, ev["source"])), now_s=now_s)

    doc = chm.run(data, **kwargs)
    by_pool = {(m["pool"], m["address"]) for m in doc["matches"]}
    # UBTC 400.4 against his 400 BTC short; a 270,000 HYPE short against the
    # 270,000 HYPE he holds beyond his short. WBTC 380 is 5% off: no match.
    assert by_pool == {("hl_spot", A), ("hl_perp", C)}
    assert sorted(sent) == sorted([A, C])
    assert sorted(observed) == sorted([(A, "hedge_match"), (C, "hedge_match")])
    saved = json.loads((data / "hedge_match" / "latest.json").read_text(encoding="utf-8"))
    assert saved["counts"]["hl_rare"] == 2

    sent.clear()
    observed.clear()
    chm.run(data, **kwargs)
    assert sent == []                 # alerted once, never again for the same holding
    assert observed == []             # registered on first sight, not rewritten every run


def test_a_common_size_is_recorded_but_never_registered(tmp_path, monkeypatch):
    data = _data(tmp_path)
    now_s = float(int(time.time()))
    observed = []
    get, post, send = _fakes(now_s, [])
    monkeypatch.setattr(chm.hm, "chance_any", lambda searches, deviation: 0.3)
    doc = chm.run(data, config={"target_wallet": TARGET}, tokens=_tokens(), get=get, post=post,
                  send=send, observe=lambda a, ev: observed.append(a), now_s=now_s)
    assert doc["matches"] and observed == []


def test_an_undelivered_alert_is_retried_next_run(tmp_path):
    data = _data(tmp_path)
    now_s = time.time()
    sent = []
    get, post, _ = _fakes(now_s, sent)
    config = {"target_wallet": TARGET, "known_self_wallets": [F078]}
    tries = []

    def failing(match, state):
        tries.append(match["address"])
        return False

    chm.run(data, config=config, tokens=_tokens(), get=get, post=post, send=failing,
            observe=lambda a, ev: None, now_s=now_s)
    chm.run(data, config=config, tokens=_tokens(), get=get, post=post, send=failing,
            observe=lambda a, ev: None, now_s=now_s)
    assert sorted(tries) == sorted([A, C, A, C])


def test_no_book_is_recorded_as_unread_never_as_no_matches(tmp_path):
    now_s = time.time()
    get, post, send = _fakes(now_s, [])
    doc = chm.run(tmp_path, config={"target_wallet": TARGET}, tokens=_tokens(), get=get, post=post,
                  send=send, observe=lambda a, ev: None, now_s=now_s)
    assert doc["read_ok"] is False and "book" in doc["error"]
    assert doc["matches"] == []


def test_the_hedge_alert_routes_as_high_and_links_the_full_address(monkeypatch):
    from src import alerts

    captured = {}

    def fake(key, hours, subject, body):
        captured.update(key=key, subject=subject, body=body)
        return True

    monkeypatch.setattr(alerts, "_send_with_cooldown", fake)
    match = {"address": A, "pool": "hl_spot", "token": "UBTC", "coin": "BTC", "side": "long",
             "basis": "short", "size": 400.4, "want_size": 400.0, "deviation": 0.001,
             "chance_any": 0.013, "key": f"hl_spot:UBTC:BTC:long:short:{A}", "first_seen": "x"}
    assert alerts.alert_hedge_match(match, {"read_ok": True, "role": "user",
                                            "account_value": "1200000", "birth": "2026-11-30",
                                            "fills": 3}) is True
    assert alerts._severity_of(captured["subject"]) == "HIGH"
    assert f"https://hypurrscan.io/address/{A}" in captured["body"]
    assert "400.4" in captured["body"] and "400" in captured["body"]
    assert A in captured["key"]


def test_a_token_serving_only_a_control_is_walked_to_near_his_size():
    control = {"coin": "LINK", "side": "long", "basis": "control", "size": 195_500.0,
               "expect": [{"wallet": F078, "chain": "ethereum", "token": "LINK"}]}
    search = {"coin": "BTC", "side": "long", "basis": "short", "size": 400.0}
    link = {"coin": "LINK", "token": "LINK"}
    wbtc = {"coin": "BTC", "token": "WBTC"}
    assert chm.evm_floor(link, [control, search], rate=1.0) == pytest.approx(0.9 * 195_500.0)
    assert chm.evm_floor(wbtc, [control, search], rate=1.0) == pytest.approx(200.0)
    # A wrapped token converts at its rate: 1 wstETH is 1.2 ETH.
    eth = {"coin": "ETH", "side": "long", "basis": "short", "size": 1_200.0}
    assert chm.evm_floor({"coin": "ETH", "token": "wstETH"}, [eth], rate=1.2) == pytest.approx(500.0)


def test_hyperliquid_is_read_before_ethereum_and_a_skipped_walk_says_why(tmp_path):
    data = _data(tmp_path)
    now_s = float(int(time.time()))
    calls = []
    get, post, send = _fakes(now_s, [])

    def logged_get(url, params=None):
        calls.append("evm" if "blockscout" in url else "get")
        return get(url, params)

    def logged_post(body):
        calls.append(body["type"])
        return post(body)

    ticks = iter(range(0, 10_000, 1))
    doc = chm.run(data, config={"target_wallet": TARGET}, tokens=_tokens(), get=logged_get,
                  post=logged_post, send=send, observe=lambda a, ev: None, now_s=now_s,
                  clock=lambda: next(ticks), read_seconds=2.5)
    assert "clearinghouseState" in calls
    assert "evm" not in calls[:calls.index("clearinghouseState")]
    evm = [p for p in doc["pools"] if p["pool"] == "ethereum"]
    assert evm and all(p["read_ok"] is False and p["error"] == "read budget spent" for p in evm)


def test_a_partial_walk_carries_where_to_resume_and_resumes_there():
    pages = [Resp(200, _page([(A, 900.0, False)], {"p": 2}))]
    first = chm.walk_evm_holders(WBTC, 8, floor=100.0,
                                 get=lambda url, params=None: pages.pop(0) if pages else Resp(500, text="x"),
                                 sleep=lambda s: None)
    assert first["complete"] is False and first["next"] == {"p": 2}
    seen = []

    def get(url, params=None):
        seen.append(params)
        return Resp(200, _page([(B, 90.0, False)], None))

    second = chm.walk_evm_holders(WBTC, 8, floor=100.0, get=get, sleep=lambda s: None,
                                  start=first["next"], rows=first["rows"], pages=first["pages"])
    assert seen == [{"p": 2}]
    assert second["complete"] is True and second["next"] is None and second["pages"] == 2
    assert [r["address"] for r in second["rows"]] == [A, B]


def _evm_run(tmp_path, pages, *, cache=None, now_s):
    data = _data(tmp_path)
    if cache is not None:
        _write(data / "hedge_match" / "evm_holders.json", cache)
    get, post, send = _fakes(now_s, [])

    def evm_get(url, params=None):
        if "blockscout" in url:
            return pages.pop(0) if pages else Resp(500, text="x")
        return get(url, params)

    return chm.run(data, config={"target_wallet": TARGET}, tokens=_tokens(), get=evm_get, post=post,
                   send=send, observe=lambda a, ev: None, now_s=now_s, sleep=lambda s: None, perp=False)


def test_a_walk_that_never_reached_his_size_is_not_a_search(tmp_path):
    now_s = float(int(time.time()))
    doc = _evm_run(tmp_path, [Resp(200, _page([(A, 5_000.0, False)], {"p": 2}))], now_s=now_s)
    wbtc = next(p for p in doc["pools"] if p["token"] == "WBTC")
    assert wbtc["read_ok"] is False and "500" in wbtc["error"]


@pytest.mark.parametrize("pages", [
    [Resp(500, text="x")] * 3,                                         # first page fails
    [Resp(200, _page([(A, 5_000.0, False)], {"p": 2}))],               # stops above his size
])
def test_a_failed_rewalk_keeps_the_complete_walk_it_would_have_replaced(tmp_path, pages):
    now_s = float(int(time.time()))
    old = chm._iso(now_s - 8 * 3600)          # past the 6 h TTL, inside 4x it
    done = {"read_at": old, "started_at": old, "floor": 200.0, "complete": True, "pages": 1,
            "next": None, "error": None,
            "rows": [{"address": D, "amount": 400.2, "is_contract": False}]}
    doc = _evm_run(tmp_path, list(pages), cache={"WBTC": {"done": done, "pending": None}}, now_s=now_s)
    wbtc = next(p for p in doc["pools"] if p["token"] == "WBTC")
    assert wbtc["read_ok"] is True and wbtc["read_at"] == old
    assert any(m["address"] == D for m in doc["matches"])


def test_a_pending_walk_is_resumed_and_completes(tmp_path):
    now_s = float(int(time.time()))
    began = chm._iso(now_s - 3600)
    pending = {"started_at": began, "read_at": began, "floor": 200.0, "complete": False, "pages": 1,
               "next": {"p": 2}, "error": "holders page answered 500",
               "rows": [{"address": A, "amount": 900.0, "is_contract": False}]}
    doc = _evm_run(tmp_path, [Resp(200, _page([(D, 400.3, False), (B, 10.0, False)], None))],
                   cache={"WBTC": {"done": None, "pending": pending}}, now_s=now_s)
    wbtc = next(p for p in doc["pools"] if p["token"] == "WBTC")
    assert wbtc["read_ok"] is True and wbtc["pages"] == 2
    assert any(m["address"] == D for m in doc["matches"])
    saved = json.loads((tmp_path / "hedge_match" / "evm_holders.json").read_text(encoding="utf-8"))
    assert saved["WBTC"]["pending"] is None and saved["WBTC"]["done"]["started_at"] == began
