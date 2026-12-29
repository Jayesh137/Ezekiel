"""Position handover: he closes, a stranger opens from flat, in one trade.

Replays the real case of 2026-12-05 21:47:55 (tx 0x510cc97b…): GCR's
0x091159a8 (maker, Close Short) and 0x64b766b0 (taker, Open Short), 54,346.82
xyz:JPY at 160.95, the new account's first ever JPY trade.
"""

import pytest

from src import handover as ho

OLD = "0x091159a8106b077c13e89bc09701117e8b5f129a"
NEW = "0x64b766b07362405a9cc19c2226490f3015929da9"
MM = "0x34fb5ec7d4e939161946340ea2a1f29254b893de"
T = 1796852875038
TID = 987654321


def his_fill(**kw):
    row = {"coin": "xyz:JPY", "px": "160.95", "sz": "54346.82", "side": "B", "time": T,
           "dir": "Close Short", "tid": TID, "hash": "0x510cc97b", "crossed": False,
           "startPosition": "-54346.82"}
    row.update(kw)
    return row


def their_fill(**kw):
    row = {"coin": "xyz:JPY", "px": "160.95", "sz": "54346.82", "side": "A", "time": T,
           "dir": "Open Short", "tid": TID, "crossed": True, "startPosition": "0.0"}
    row.update(kw)
    return row


def sqd(user=NEW, tid=TID):
    return [{"user": OLD, "tid": tid, "coin": "xyz:JPY"}, {"user": user, "tid": tid, "coin": "xyz:JPY"},
            {"user": MM, "tid": tid + 1, "coin": "xyz:JPY"}]


def judge(sqd_rows, theirs, his_set=frozenset({OLD}), fill=None):
    calls = []

    def window(coin, t, blocks):
        calls.append(blocks)
        return sqd_rows

    out = ho.judge_fill(OLD, fill or his_fill(), his_set=set(his_set), sqd_window=window,
                        their_fills=lambda user, t: theirs, baseline=False)
    return out, calls


def test_the_real_handover_is_found():
    out, _ = judge(sqd(), [their_fill()])
    assert out["status"] == "handover"
    f = out["finding"]
    assert f["counterparty"] == NEW and f["coin"] == "xyz:JPY"
    assert f["usd"] == pytest.approx(54346.82 * 160.95)
    assert (f["his_dir"], f["their_dir"]) == ("Close Short", "Open Short")
    assert f["baseline"] is False


def test_a_market_maker_already_holding_the_coin_is_not_a_handover():
    out, _ = judge(sqd(user=MM), [their_fill(startPosition="-12.5")])
    assert out == {"status": "no", "counterparty": MM}


def test_a_stranger_closing_is_not_a_handover():
    out, _ = judge(sqd(), [their_fill(dir="Close Long", startPosition="0.0")])
    assert out["status"] == "no"


def test_a_partial_fill_of_his_order_is_not_his_size():
    """The stranger's fill in the trade must be his whole size."""
    out, _ = judge(sqd(), [their_fill(sz="100.0")])
    assert out["status"] == "no"


def test_the_trade_is_matched_by_tid_not_by_time():
    out, _ = judge(sqd(), [their_fill(tid=TID + 7)])
    assert out["status"] == "no"


def test_a_wallet_of_his_on_the_other_side_is_internal():
    out, _ = judge(sqd(), [their_fill()], his_set={OLD, NEW})
    assert out == {"status": "internal", "counterparty": NEW}


def test_an_unseen_trade_is_read_once_more_wider_then_left_unnamed():
    out, calls = judge(sqd(tid=TID + 1), [their_fill()])
    assert out == {"status": "unnamed"}
    assert calls == [ho.NARROW_BLOCKS, ho.WIDE_BLOCKS]


def test_a_failed_read_raises_so_the_fill_stays_pending():
    def boom(coin, t, blocks):
        raise RuntimeError("portal down")
    with pytest.raises(RuntimeError):
        ho.judge_fill(OLD, his_fill(), his_set={OLD}, sqd_window=boom,
                      their_fills=lambda u, t: [], baseline=False)


def test_only_large_closes_with_a_trade_id_are_read():
    fills = [his_fill(), his_fill(dir="Open Short"), his_fill(sz="10"), his_fill(tid=None)]
    assert ho.large_closes(fills) == [fills[0]]


def test_pending_rows_expire_after_their_attempts():
    rows = [{"key": "a", "fill": {"time": 1}, "attempts": ho.MAX_ATTEMPTS},
            {"key": "b", "fill": {"time": 2}, "attempts": 1}]
    assert [r["key"] for r in ho.merge_pending(rows, [])] == ["b"]


def test_findings_are_kept_once_per_trade():
    f = {"wallet": OLD, "tid": TID, "time": T}
    assert ho.merge_findings([f], [dict(f, baseline=True)]) == [f]


@pytest.mark.parametrize("change", [
    {"time": T + 1}, {"coin": "BTC"}, {"side": "B"}, {"px": "100"},
    {"px": "NaN"}, {"sz": "inf"}, {"hash": "0xother"}, {"dir": "Open Long"},
])
def test_same_tid_with_conflicting_trade_details_cannot_name_a_successor(change):
    verdict, _ = judge(sqd(), [their_fill(**change)])
    assert verdict["status"] != "handover"


def test_conflicting_or_missing_counterparties_are_never_resolved_by_input_order():
    noise = [{**sqd(user=MM)[1], "time": T - 1}, {**sqd(user=MM)[1], "coin": "JUP"}]
    verdict, _ = judge(noise + sqd(), [their_fill(time=T - 1), their_fill()])
    assert verdict["finding"]["counterparty"] == NEW
    for records in [sqd() + sqd(user=MM), [sqd()[1]]]:
        verdict, _ = judge(records, [their_fill()])
        assert verdict["status"] == "unnamed"


def test_different_markets_or_times_must_not_collide_in_storage():
    rows = [his_fill(), his_fill(coin="BTC"), his_fill(time=T + 1)]
    assert len({ho.pending_key(OLD, f) for f in rows}) == 3
    assert len(ho.merge_findings([], [dict(f, wallet=OLD) for f in rows])) == 3
    assert not ho.large_closes([his_fill(sz="inf"), his_fill(px="inf"), his_fill(time=None)])


# --- the runner ---------------------------------------------------------------

def test_fills_are_paged_without_losing_a_split_millisecond():
    from scripts import check_handover as ch
    page1 = [{"time": 100 + i} for i in range(ch.PAGE - 1)] + [{"time": 5000}]
    page2 = [{"time": 5000}, {"time": 5000}, {"time": 6000}]
    asked = []

    def post(body):
        asked.append(body["startTime"])
        return page1 if len(asked) == 1 else page2

    fills, last, complete = ch.read_fills_since("0xabc", 1, 9999, post)
    assert asked == [1, 5000]
    assert complete and last == 9999
    assert sum(1 for f in fills if f["time"] == 5000) == 2


def test_a_failed_later_page_stops_the_cursor_before_it():
    from scripts import check_handover as ch
    page1 = [{"time": 100 + i} for i in range(ch.PAGE)]

    def post(body):
        if body["startTime"] == 1:
            return page1
        raise RuntimeError("429")

    fills, last, complete = ch.read_fills_since("0xabc", 1, 9999, post)
    assert not complete
    assert last == max(f["time"] for f in page1) - 1


def run_main(monkeypatch, tmp_path, previous=None):
    import json

    from scripts import check_handover as ch
    from src import alerts, candidate_registry, cctp_feed

    out_dir = tmp_path / "handover"
    if previous is not None:
        out_dir.mkdir(parents=True)
        (out_dir / "latest.json").write_text(json.dumps(previous), encoding="utf-8")
    monkeypatch.setattr(ch, "OUT_DIR", out_dir)
    monkeypatch.setattr(ch, "INDEX_FILE", tmp_path / "index.json")
    monkeypatch.setattr(ch, "load_config", lambda: {"target_wallet": OLD, "known_self_wallets": []})

    class Index:
        points = []

        def block_at(self, t):
            return 1_000

    monkeypatch.setattr(ch, "load_index", lambda path=None: Index())
    monkeypatch.setattr(ch.ff, "stream", lambda a, b, coins=None, max_requests=20: {
        "fills": sqd(), "complete": True})

    def post(body):
        if body["user"] == OLD:
            return [his_fill()]
        return [their_fill()]

    monkeypatch.setattr(cctp_feed, "strict_post", post)
    seen, paged = [], []
    monkeypatch.setattr(candidate_registry, "observe_candidate",
                        lambda wallet, ev, data_dir=None: seen.append((wallet, ev)))
    monkeypatch.setattr(alerts, "alert_position_handover", lambda f: paged.append(f) or True)
    assert ch.main(["--time-budget", "60"]) == 0
    report = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
    return report, seen, paged


def test_a_first_reading_registers_but_never_pages(monkeypatch, tmp_path):
    report, seen, paged = run_main(monkeypatch, tmp_path)
    assert [w for w, _ in seen] == [NEW]
    assert seen[0][1]["source"] == "position_handover"
    assert paged == []
    assert report["findings"][0]["baseline"] is True
    assert report["run"]["handovers"] == 1
    assert OLD in report["wallets"]


def test_a_later_reading_pages(monkeypatch, tmp_path):
    previous = {"wallets": {OLD: {"cursor_ms": T - 60_000}}, "findings": [], "pending": []}
    report, seen, paged = run_main(monkeypatch, tmp_path, previous)
    assert [f["counterparty"] for f in paged] == [NEW]
    assert report["findings"][0]["baseline"] is False


def test_the_alert_routes_as_high(monkeypatch):
    from src import alerts
    sent = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda key, hours, subject, body: sent.append(subject) or True)
    out, _ = judge(sqd(), [their_fill()])
    assert alerts.alert_position_handover(out["finding"]) is True
    assert alerts._severity_of(sent[0]) == "HIGH"
