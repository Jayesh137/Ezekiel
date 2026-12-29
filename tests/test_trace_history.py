"""Historical evidence may arrive after an incremental cursor is already current."""

from src.trace import engine, hl_ledger

A = "0x" + "1" * 40
B = "0x" + "3" * 40   # 0x2222... is a HyperCore system prefix
SYSTEM = "0x2" + "0" * 39


def row(t, h, amount="500000", **overrides):
    return {"time": t, "hash": "0x" + h * 64,
            "delta": {"type": "send", "token": "USDC", "user": A,
                      "destination": SYSTEM, "amount": amount, **overrides}}


def test_reopen_the_last_millisecond_of_a_full_page(monkeypatch):
    monkeypatch.setattr(hl_ledger, "PAGE_ROWS", 3)
    ledger = [row(1, "1"), row(2, "2"), row(3, "3"), row(3, "4")]
    result, error, complete = hl_ledger.read(
        A, lambda body: [r for r in ledger if r["time"] >= body["startTime"]][:3])
    assert result == ledger and complete and not error


def test_partial_page_keeps_boundary_retryable_and_never_skips_a_saturated_ms(monkeypatch):
    monkeypatch.setattr(hl_ledger, "PAGE_ROWS", 2)
    first = row(1, "1")
    result, error, complete = hl_ledger.read(A, lambda body: [first, row(2, "2")], max_pages=1)
    assert result == [first] and not complete
    result, error, complete = hl_ledger.read(A, lambda body: [first, row(1, "2")])
    assert not result and not complete and error


def test_dirty_page_is_not_clean_end_of_history():
    for invalid in [None, {"time": None}, {"time": -1}, {"time": 4, "delta": "bad"},
                    {"time": 3, "delta": {}, "hash": []}]:
        _, error, complete = hl_ledger.read(A, lambda body, item=invalid: [item])
        assert error and not complete


class Activity:
    def cached(self, address, chain):
        return None


def run(reg, store, post, ts):
    return engine.run(cluster={A}, registry=reg, hl_store=store, previous=None,
                      l1_records_for=lambda addresses: {}, hl_post=post, activity=Activity(),
                      sweep=None, services={SYSTEM}, inferred=set(),
                      budgets={"hl_reads": 1, "classify_reads": 0, "l1_sweeps": 0}, now_ts=ts)


def test_new_anchor_replays_older_exits_once_with_no_double_count_and_preserves_failed_read():
    ledger = [row(1000, "1", "4000000"), row(2000, "2", "6000000"),
              row(3000, "3", token="HYPE"), row(4000, "4", user=B),
              row(5000, "5", destination=B),
              {"time": 6000, "hash": "0x" + "6" * 64,
               "delta": {"type": "withdraw", "usdc": "399999.250000001", "fee": "1"}}]
    reg = {A: {"hl": {"cursor_ms": 6001, "read_ok": True, "rows": 6,
                      "read_at": "2026-12-10T12:00:00+00:00"}}}
    store = {A: hl_ledger.normalise(ledger, A)}
    calls = []

    def post(body):
        calls.append(body["startTime"])
        return [x for x in ledger if x["time"] >= body["startTime"]]

    now = 1_796_904_100
    run(reg, store, post, now)
    hl = reg[A]["hl"]
    assert calls == [0] and hl["rows"] == 6
    assert [(r["ts"], r["amount"], r["via"]) for r in hl["exit_history"]] == [
        (1, 4000000.0, "system_send"), (2, 6000000.0, "system_send"),
        (6, 399999.25, "withdraw")]
    assert hl["exit_history"][0]["hash"] == ledger[0]["hash"]
    assert len(store[A]) == 5
    ledger.append(row(7000, "7", "100000"))
    run(reg, store, post, now + 1800)
    assert calls == [0, 6001] and len(hl["exit_history"]) == 4
    assert len(store[A]) == 6 and hl["rows"] == 7

    def failure(body):
        raise ConnectionError("unavailable")

    report = run(reg, store, failure, now + 3600)
    assert report["errors"] and hl["read_ok"] is False
    assert len(hl["exit_history"]) == 4 and hl["cursor_ms"] == 7001


def test_explicit_enrollment_resumes_incremental_reads_after_a_hub_summary():
    reg = {A: {"class": engine.HUB, "hl": {"hub": True, "read_ok": True,
                                            "cursor_ms": 1001, "read_at": "2026-12-10T12:00:00Z"}}}
    now, store, calls = 1_796_904_100, {}, []
    def post(body):
        cursor = body["startTime"]
        calls.append(cursor)
        return [row(1000, "1")] if not cursor else [row(2000, "2")]
    run(reg, store, post, now)
    run(reg, store, post, now + 1800)
    assert calls == [0, 1001]
    assert len(reg[A]["hl"]["exit_history"]) == 2
    assert not reg[A]["hl"].get("hub")


def test_distinct_versions_of_one_exit_reach_the_conflict_checker():
    from src import rotation
    reg, store = {}, {}
    rows = [row(1000, "1"), row(1000, "1", amount="600000")]
    run(reg, store, lambda _: rows, 1_796_904_100)
    exits = [dict(r, wallet=A) for r in reg[A]["hl"]["exit_history"]]
    assert len(exits) == 2
    assert rotation.find(exits, [], cutoff_s=10)["coverage"]["conflicts"] == 1


def test_unfinished_backfill_does_not_erase_the_old_cursor_or_double_count(monkeypatch):
    monkeypatch.setattr(hl_ledger, "PAGE_ROWS", 2)
    reg = {A: {"hl": {"cursor_ms": 5001, "rows": 5, "read_ok": True}}}
    rows = [row(n * 1000, str(n)) for n in range(1, 6)]
    store = {A: hl_ledger.normalise(rows, A)}

    def post(body):
        return [x for x in rows if x["time"] >= body["startTime"]][:2]

    now = 1_796_904_100
    run(reg, store, post, now)
    hl = reg[A]["hl"]
    assert hl["cursor_ms"] == 5001 and hl["incomplete"]
    for n in (1, 2):
        run(reg, store, post, now + n * 1800)
    assert not hl.get("incomplete")
    assert hl["rows"] == 5 and len(hl["exit_history"]) == 5 and len(store[A]) == 5


def test_incremental_ledger_checks_the_entire_observed_history_for_forwarding_and_hubs():
    # An inbound and its sweep arrive in different pages. A subsequent spend
    # must invalidate the sweep hypothesis instead of leaving a stale vote.
    peer = "0x" + "5" * 40
    reg, store = {}, {}
    rows = [row(1000, "1", destination=B)]
    now = 1_796_904_100

    def process():
        return engine.run(cluster={A}, registry=reg, hl_store=store, previous=None,
                          l1_records_for=lambda addrs: {}, activity=Activity(),
                          hl_post=lambda body: [r for r in rows if r["time"] >= body["startTime"]
                                                and body["user"] in (r["delta"]["user"],
                                                                      r["delta"]["destination"])],
                          sweep=None, services={peer}, inferred=set(), research_ledgers=[B],
                          budgets={"hl_reads": 2, "classify_reads": 0, "l1_sweeps": 0}, now_ts=now)

    process()
    rows.append(row(2000, "2", user=B, destination=peer))
    now += 86400
    process()
    assert reg[B]["hl"]["deposit_hub"] == peer
    rows.append(row(3000, "3", user=B, destination=A))
    now += 86400
    process()
    assert not reg[B]["hl"].get("deposit_hub")
    for n in (0, 30):
        rows.extend(row((i + 4) * 1000, "4", user=B, destination=f"0x{i+100:040x}")
                    for i in range(n, n + 30))
        now += 86400
        process()
    assert reg[B]["hl"]["hub"] and B not in store
