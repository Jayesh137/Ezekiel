# tests/test_check_base.py
"""The Base watch's reads and run: network-free, data under tmp_path."""

import json

import pytest

from scripts import check_base as cb
from src import relay_watch as rw

HIS = "0x45d26f28196d226497130c4bac709d808fed4029"
NEW = "0x41ba52ee0000000000000000000000000000beef"
X = "0x" + "ab" * 20
Y = "0x" + "cd" * 20
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
STABLES = {USDC: "USDC"}


@pytest.fixture(autouse=True)
def _short_chain(monkeypatch):
    """The fake chains here are a few hundred blocks long."""
    monkeypatch.setattr(cb, "START_BLOCK", 100)


def pad(a):
    return "0x" + "0" * 24 + a[2:]


class Resp:
    def __init__(self, status, blocks=None, headers=None, text=None):
        self.status_code = status
        self.headers = headers or {}
        self.text = text if text is not None else "\n".join(json.dumps(b) for b in blocks or [])


def usdc(src, dst, raw, *, tx, index=1):
    return {"address": USDC, "topics": [rw.TRANSFER, pad(src), pad(dst)], "data": hex(raw),
            "transactionHash": tx, "logIndex": index}


def burn(depositor, raw, account, *, tx, index=2):
    words = [raw, int(rw.CCTP_FORWARD_HOOK, 16), rw.HYPERCORE_DOMAIN, 0, 0, 0, 7 * 32]
    hook = b"cctp-forward" + bytes(12) + bytes(4) + (20).to_bytes(4, "big") + bytes.fromhex(account[2:])
    data = "".join(f"{w:064x}" for w in words) + f"{len(hook):064x}" + hook.hex().ljust(128, "0")
    return {"address": rw.TOKEN_MESSENGER_V2, "transactionHash": tx, "logIndex": index,
            "topics": [rw.DEPOSIT_FOR_BURN_V2, pad(USDC), pad(depositor), "0x" + "0" * 64],
            "data": "0x" + data}


def blk(n, ts, logs=(), txs=()):
    return {"header": {"number": n, "timestamp": ts}, "logs": list(logs), "transactions": list(txs)}


def test_the_query_reads_his_events_and_only_the_burns_it_needs():
    body = cb.query(100, 200, {HIS}, {X})
    selectors = body["logs"]
    assert {"topic0": [rw.TRANSFER], "topic1": [pad(HIS)]} in selectors
    assert {"topic0": [rw.TRANSFER], "topic2": [pad(HIS)]} in selectors
    burns = next(s for s in selectors if s.get("topic0") == [rw.DEPOSIT_FOR_BURN_V2])
    assert burns["address"] == [rw.TOKEN_MESSENGER_V2] and sorted(burns["topic2"]) == sorted([pad(HIS), pad(X)])
    assert body["transactions"] == [{"from": [HIS]}, {"to": [HIS]}]
    assert (body["fromBlock"], body["toBlock"]) == (100, 200)


def test_the_walk_moves_its_cursor_only_past_blocks_read_and_stops_at_head():
    pages = [Resp(200, [blk(105, 1_000, [usdc(X, HIS, 7_000_000, tx="0x01")]), blk(150, 1_090)]),
             Resp(200, [blk(200, 1_200)])]
    calls = []

    def post(url, body):
        calls.append((body["fromBlock"], body["toBlock"]))
        return pages.pop(0)

    got = cb.walk(100, 200, {HIS}, {}, post=post, stables=STABLES, sleep=lambda s: None,
                  clock=lambda: 0.0, deadline=10.0)
    assert calls == [(100, 200), (151, 200)]
    assert got["last_block"] == 200 and got["last_ts"] == 1_200 and got["error"] is None
    assert [r["amount_usd"] for r in got["records"]] == [7.0]


def test_an_overloaded_portal_is_retried_quickly_and_a_failure_holds_the_cursor():
    """Measured 2026-12-11: every 529 says retry-after 10, and a retry half a
    second later succeeds about half the time, at any query shape. The walk
    waits a second, backs off only when it lasts, and never narrows."""
    seq = [Resp(529), Resp(529, headers={"retry-after": "10"}), Resp(200, [blk(5_000, 1)]),
           Resp(529), Resp(500, text="boom")]
    calls, waits = [], []

    def post(url, body):
        calls.append((body["fromBlock"], body["toBlock"]))
        return seq.pop(0)

    got = cb.walk(1, 20_000, {HIS}, {}, post=post, stables=STABLES, sleep=waits.append,
                  clock=lambda: 0.0, deadline=10.0)
    assert calls == [(1, 20_000)] * 3 + [(5_001, 20_000)] * 2
    assert waits == [1, 1, 1]          # a momentary overload: a second's wait each
    assert got["last_block"] == 5_000 and "500" in got["error"] and got["overloads"] == 3




def test_a_burn_in_the_same_page_as_his_payment_is_read_again_for_that_payee():
    page = [blk(110, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]),
            blk(140, 1_045), blk(300, 1_300)]
    reread = [blk(140, 1_045, [burn(X, 4_990_000_000, Y, tx="0x0b")]), blk(300, 1_300)]
    bodies = []

    def post(url, body):
        bodies.append(body)
        return Resp(200, page if len(bodies) == 1 else reread)

    got = cb.walk(100, 300, {HIS}, {}, post=post, stables=STABLES, sleep=lambda s: None,
                  clock=lambda: 0.0, deadline=10.0)
    assert len(bodies) == 2
    assert bodies[1]["logs"] == [{"address": [rw.TOKEN_MESSENGER_V2], "topic0": [rw.DEPOSIT_FOR_BURN_V2],
                                  "topic2": [pad(X)]}]
    assert (bodies[1]["fromBlock"], bodies[1]["toBlock"]) == (110, 300)
    assert [b["ts"] for b in got["burns"]] == [1_045]
    assert got["windows"] == {X: 1_000 + 86_400}


def _matches(log, selector):
    if "address" in selector and log["address"] not in selector["address"]:
        return False
    return all(log["topics"][i] in selector[f"topic{i}"]
               for i in range(4) if f"topic{i}" in selector)


def _serve(pages):
    """A fake portal that honours the range and the selectors, as SQD does."""
    def post(url, body):
        rows = []
        for n in sorted(pages):
            if body["fromBlock"] <= n <= body["toBlock"]:
                b = pages[n]
                logs = [lg for lg in b["logs"] if any(_matches(lg, sel) for sel in body["logs"])]
                txs = [t for t in b["transactions"]
                       if any(t.get(k) in v for sel in body.get("transactions") or [] for k, v in sel.items())]
                rows.append({**b, "logs": logs, "transactions": txs})
        rows.append(blk(body["toBlock"], 2_000))
        return Resp(200, rows)
    return post


def test_a_failed_burn_reread_keeps_neither_the_page_nor_the_cursor():
    page = [blk(110, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]), blk(300, 1_300)]
    seq = [Resp(200, page), Resp(503, text="busy")]
    got = cb.walk(100, 300, {HIS}, {}, post=lambda url, body: seq.pop(0), stables=STABLES,
                  sleep=lambda s: None, clock=lambda: 0.0, deadline=10.0)
    assert got["last_block"] == 99 and got["records"] == [] and "503" in got["error"]
    assert got["windows"] == {}


def test_a_lasting_overload_backs_off_then_holds_the_cursor():
    waits = []
    got = cb.walk(1, 20_000, {HIS}, {}, post=lambda url, body: Resp(529), stables=STABLES,
                  sleep=waits.append, clock=lambda: 0.0, deadline=10.0, max_overloads=8)
    assert got["last_block"] == 0 and "overloaded" in got["error"]
    assert waits == [1, 1, 1, 1, 1, 2, 4, 8]


@pytest.mark.parametrize("deadline,cap,complete", [(40, 4, True), (5, 4, False), (40, 3, False)])
def test_overloaded_burn_continuation_shares_page_deadline_and_request_budget(deadline, cap, complete):
    first = [blk(110, 1000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]), blk(300, 1300)]
    seq = [Resp(200, first), Resp(200, [blk(150, 1120)]), Resp(529, headers={"retry-after": "10"}),
           Resp(200, [blk(190, 1140, [burn(X, 4_990_000_000, Y, tx="0x0b")]), blk(300, 1300)])]
    calls, waits = [], []

    def post(url, body):
        calls.append(body["fromBlock"])
        return seq.pop(0)

    got = cb.walk(100, 300, {HIS}, {}, post=post, stables=STABLES, sleep=waits.append,
                  clock=lambda: 0.0, deadline=deadline, max_requests=cap)
    assert got["overloads"] == 1 and got["requests"] == len(calls) <= cap
    if complete:
        assert calls == [100, 110, 151, 151] and waits == [10]
        assert got["last_block"] == 300 and len(got["burns"]) == 1 and not got["error"]
    else:
        assert not waits and "529" in got["error"]
        assert got["last_block"] == 99 and not got["burns"] and not got["records"]


def _tip(tmp_path, post, *, config=None, sent=None, head=400):
    sent = [] if sent is None else sent
    return cb.run_tip(tmp_path, config=config or {"target_wallet": HIS}, perimeter=None,
                      stables=STABLES, post=post, head=lambda: head,
                      send=lambda row, level, state: sent.append((row["kind"], level)) or True,
                      hl=lambda a: {"read_ok": True, "role": "user"}, observe=lambda a, ev: None,
                      sleep=lambda s: None, clock=lambda: 0.0, seconds=10.0, is_contract=lambda a: False,
                      now_ts=2_000)


def _history(tmp_path, post, *, config=None, sent=None, head=400):
    sent = [] if sent is None else sent
    return cb.run_history(tmp_path, config=config or {"target_wallet": HIS}, perimeter=None,
                          stables=STABLES, post=post, head=lambda: head,
                          send=lambda row, level, state: sent.append((row["kind"], level)) or True,
                          hl=lambda a: {"read_ok": True, "role": "user"}, observe=lambda a, ev: None,
                          sleep=lambda s: None, clock=lambda: 0.0, seconds=10.0,
                          is_contract=lambda a: False)


def _write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _quiet(url, body):
    return Resp(200, [blk(body["toBlock"], 2_000)])


def test_the_tip_starts_an_hour_back_and_records_when_it_took_each_wallet(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    calls = []

    def post(url, body):
        calls.append((body["fromBlock"], body["toBlock"]))
        return _quiet(url, body)

    doc = _tip(tmp_path, post)
    assert calls == [(350, 400)]
    assert doc["last_block"] == 400 and doc["joined"] == {HIS: 350} and doc["read_ok"] is True


def test_the_tip_judges_a_relay_and_pages_it_once(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 300)
    pages = {110: blk(110, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]),
             140: blk(140, 1_045, [burn(X, 4_990_000_000, Y, tx="0x0b")])}
    sent = []
    doc = _tip(tmp_path, _serve(pages), sent=sent)
    assert sent == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")]
    assert doc["findings"][0]["chain"] == "base" and doc["findings"][0]["hl_account"] == Y
    stored = json.loads((tmp_path / "base" / "records.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in stored["records"]] == ["base:0x0a:erc20:1"]
    sent.clear()
    again = _tip(tmp_path, _serve(pages), sent=sent, head=450)
    assert sent == [] and again["last_block"] == 450


def test_the_tip_reads_the_burns_of_a_payee_the_history_found(tmp_path, monkeypatch):
    """His payment sits in the history's records; the payee burns on the tip."""
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    _tip(tmp_path, _quiet)
    pay = cb.bw.records(blk(380, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]), {HIS}, STABLES)
    _write(tmp_path / "base_history" / "records.json", {"records": pay})
    pages = {420: blk(420, 1_300, [burn(X, 4_990_000_000, Y, tx="0x0b")])}
    sent = []
    _tip(tmp_path, _serve(pages), sent=sent, head=450)
    assert sent == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")]


def test_a_wallet_that_joins_his_set_is_on_the_tip_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    _tip(tmp_path, _quiet)
    seen = []

    def post(url, body):
        seen.append((body["fromBlock"], body["transactions"]))
        return _quiet(url, body)

    doc = _tip(tmp_path, post, config={"target_wallet": HIS, "known_self_wallets": [NEW]}, head=450)
    assert seen == [(401, [{"from": sorted([HIS, NEW])}, {"to": sorted([HIS, NEW])}])]
    assert doc["joined"] == {HIS: 350, NEW: 401}


def test_an_unreadable_head_keeps_the_tip_cursor_and_says_so(tmp_path):
    def no_head():
        raise cb.ReadError("head answered 503")

    doc = cb.run_tip(tmp_path, config={"target_wallet": HIS}, perimeter=None, stables=STABLES,
                     post=None, head=no_head, send=None, hl=None, observe=None)
    assert doc["read_ok"] is False and "503" in doc["error"]


def test_the_history_waits_for_the_tip(tmp_path):
    doc = _history(tmp_path, _quiet)
    assert doc["read_ok"] is False and "tip" in doc["error"] and doc["complete"] is False


def test_the_history_reads_each_wallet_up_to_where_the_tip_took_it(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    _tip(tmp_path, _quiet)
    calls = []

    def post(url, body):
        calls.append((body["fromBlock"], body["toBlock"], body["transactions"]))
        return _quiet(url, body)

    doc = _history(tmp_path, post)
    assert calls == [(100, 349, [{"from": [HIS]}, {"to": [HIS]}])]
    assert doc["covered"] == {HIS: 349} and doc["segments"] == [] and doc["complete"] is True
    assert doc["complete_wallets"] == [HIS]
    # A wallet that joins later gets its own segment, from the start.
    _tip(tmp_path, _quiet, config={"target_wallet": HIS, "known_self_wallets": [NEW]}, head=450)
    calls.clear()
    doc = _history(tmp_path, post, config={"target_wallet": HIS, "known_self_wallets": [NEW]}, head=450)
    assert calls == [(100, 400, [{"from": [NEW]}, {"to": [NEW]}])]
    assert doc["covered"] == {HIS: 349, NEW: 400} and doc["complete"] is True
    assert doc["complete_wallets"] == sorted([HIS, NEW])


def test_an_unfinished_segment_is_resumed_and_the_history_is_not_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    _tip(tmp_path, _quiet)
    doc = _history(tmp_path, lambda url, body: Resp(200, [blk(200, 1_500)]) if body["fromBlock"] == 100
                   else Resp(503, text="down"))
    assert doc["segments"] == [{"addresses": [HIS], "last_block": 200, "last_ts": 1_500, "until": 349}]
    assert doc["complete"] is False and doc["read_ok"] is False and doc["covered"] == {}
    assert doc["complete_wallets"] == [] and doc["through_day"] == cb.bw.day(1_500)
    calls = []

    def post(url, body):
        calls.append(body["fromBlock"])
        return _quiet(url, body)

    doc = _history(tmp_path, post)
    assert calls == [201] and doc["complete"] is True


def test_a_burn_the_tip_passed_before_the_history_found_the_payment_is_re_read(tmp_path, monkeypatch):
    """The tip (350..400) ran before anyone knew X was a payee; the history
    finds his payment to X at 340, and X's burn at 360 is on the tip's ground."""
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    pages = {340: blk(340, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]),
             360: blk(360, 1_030, [burn(X, 4_990_000_000, Y, tx="0x0b")])}
    _tip(tmp_path, _serve(pages))
    sent = []
    doc = _history(tmp_path, _serve(pages), sent=sent)
    assert sent == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")]
    assert doc["burns_read"] == 1 and doc["complete"] is True and doc["read_ok"] is True


def test_history_retries_only_the_failed_boundary_and_counts_each_request(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    read = _serve({340: blk(340, 1000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]),
                   360: blk(360, 1030, [burn(X, 4_990_000_000, Y, tx="0x0b")])})
    _tip(tmp_path, read)
    posts, sent = [], []

    def post(url, body):
        posts.append(body["fromBlock"])
        if posts[-1] == 350 and posts.count(350) == 1:
            return Resp(529)
        return read(url, body)

    result = _history(tmp_path, post, sent=sent)
    assert result["complete"] and result["read_ok"] and result["overloads"] == 1
    assert result["requests"] == len(posts) and posts[-2:] == [350, 350]
    assert sent == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")]


def test_the_history_does_not_page_what_the_tip_already_paged(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    pages = {380: blk(380, 1_000, [usdc(HIS, X, 5_000_000_000, tx="0x0a")]),
             390: blk(390, 1_030, [burn(X, 4_990_000_000, Y, tx="0x0b")])}
    sent = []
    _tip(tmp_path, _serve(pages), sent=sent)
    monkeypatch.setattr(cb, "BOUNDARY_BLOCKS", 100)
    _write(tmp_path / "base_history" / "records.json", {"records": cb.bw.records(
        blk(345, 990, [usdc(HIS, X, 5_000_000_000, tx="0x09")]), {HIS}, STABLES)})
    doc = _history(tmp_path, _serve(pages), sent=sent)
    assert sent == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")] and doc["burns_read"] == 1


def test_the_history_holds_while_the_portal_is_failing(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "START_BLOCK", 100)
    monkeypatch.setattr(cb, "FIRST_RUN_BLOCKS", 50)
    _tip(tmp_path, _quiet)
    doc = _history(tmp_path, lambda url, body: Resp(503, text="down"))
    assert doc["read_ok"] is False and doc["covered"] == {}
    assert doc["segments"] == [{"addresses": [HIS], "last_block": 99, "until": 349}]


def test_the_relay_alert_names_the_chain_it_was_read_on(monkeypatch):
    from src import alerts

    captured = []
    monkeypatch.setattr(alerts, "_send_with_cooldown",
                        lambda key, hours, subject, body: captured.append(body) or True)
    row = {"kind": rw.KIND_RELAY_OUTSIDE, "route": rw.ROUTE_DIRECT, "hl_account": Y, "depositor": X,
           "amount_usd": 4_990.0, "funders": [HIS], "funded_usd": 5_000.0, "delay_seconds": 45,
           "tx_hash": "0x0b", "block": 140, "log_index": 2, "funding_txs": ["0x0a"]}
    alerts.alert_relay_deposit({**row, "chain": "base"}, "CRITICAL", None)
    alerts.alert_relay_deposit(row, "CRITICAL", None)
    assert "on Base" in captured[0] and "Arbitrum" not in captured[0]
    assert "on Arbitrum" in captured[1]
