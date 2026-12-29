"""Exercise run-to-run scheduling, late deposit discovery and bounded ledger reads."""

import json

from scripts import run_provenance as rp
from src.boundary import provenance as p
from src.trace import hl_ledger, store
from tests.test_run_provenance import NEW, OTHER, T, dep, readers, sandbox  # noqa: F401

START = "2026-10-06T00:00:00+00:00"
LATER = "2026-10-06T01:00:00+00:00"
LAST = "2026-10-06T02:00:00+00:00"
TS = 1_790_000_900


def deposit(ts, usd=2e5):
    return {"time": ts * 1000, "hash": f"hl-{ts}", "delta": {"type": "deposit", "usdc": str(usd)}}


def test_deferred_refresh_of_a_previously_cached_wallet_survives_the_pool_cursor(sandbox, monkeypatch):  # noqa: F811
    tmp, _ = sandbox
    rp.main([], readers=readers([dep(NEW, 2e5, 900, "old")]), now=START)
    monkeypatch.setattr(rp, "ACCOUNTS_PER_RUN", 0)
    rp.main([], readers=readers([dep(NEW, 2e5, 1050, "recent")], head=1100), now=LATER)
    seen = []
    r = readers(head=1200)
    r["ledger"] = lambda a: seen.append(a) or []
    monkeypatch.setattr(rp, "ACCOUNTS_PER_RUN", 30)
    rp.main([], readers=r, now=LAST)
    assert seen == [NEW]
    assert json.loads((tmp / "provenance" / "latest.json").read_text())["deferred_accounts"] == 0


def test_a_late_cctp_row_with_an_older_timestamp_reopens_only_the_changed_account(sandbox):  # noqa: F811
    tmp, _ = sandbox
    path = tmp / "correlations" / "cctp_pool.json"
    path.parent.mkdir()
    one = {"wallet": NEW, "ts": TS, "amount": 1e6, "hash": "tx1", "via": "cctp"}
    two = {**one, "wallet": OTHER, "hash": "tx2"}
    path.write_text(json.dumps({"deposits": [one, two]}))
    rp.main([], readers=readers(), now=START)
    path.write_text(json.dumps({"deposits": [two, one, dict(one, hash="tx3", ts=TS-10)]}))
    calls = []
    r = readers()
    r["ledger"] = lambda a: calls.append(a) or []
    rp.main([], readers=r, now=LATER)
    rp.main([], readers=r, now=LAST)
    assert calls == [NEW]


def test_errors_do_not_take_every_slot_or_disappear_when_the_ledger_cannot_be_read(sandbox, monkeypatch):  # noqa: F811
    tmp, _ = sandbox
    monkeypatch.setattr(rp, "ACCOUNTS_PER_RUN", 8)
    many = ["0x" + format(i, "040x") for i in range(1, 41)]
    r = readers([dep(a, 2e5+i, 900, f"0xd{i}") for i, a in enumerate(many)])
    seen = []

    def fails(a):
        seen.append(a)
        raise RuntimeError("no answer")

    r["ledger"] = fails
    rp.main([], readers=r, now=START)
    rp.main([], readers=r, now=LATER)
    assert len(seen) == 16 and len(set(seen)) == 14
    state = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert state["retry_attempts"] == 2 and len(state["retries"]) == 14
    rp.main([], readers=r, now="2026-10-06T01:05:00+00:00")
    assert not set(seen[-8:]).intersection(seen[8:16])
    assert len(set(seen)) == 20


def test_a_new_credit_has_a_slot_even_when_six_older_payments_are_larger(sandbox):  # noqa: F811
    tmp, sent = sandbox
    history = [deposit(TS-10_000-i, 4e6+i) for i in range(6)]
    r = readers([dep(NEW, 2e5, 900, "pool")], ledgers={NEW: [*history, deposit(TS+10)]})
    r["inbound"] = lambda c, a, **kw: ([{"from": T, "chain": c, "ts": TS-5, "usd": 2e5,
                                        "tx_hash": "paid"}] if kw["until_ts"] >= TS else [])
    rp.main([], readers=r, now=START)
    record = store.load(tmp / "provenance" / "accounts")[NEW]
    assert [f["entry_ref"] for f in sent["prov"]] == [f"hl-{TS+10}"]
    assert len(record["entries"]) == p.MAX_ENTRIES
    assert record["selection"]["eligible"] == 7 and record["selection"]["focused"]


def test_the_named_bridge_credit_wins_over_a_nearer_amount_twin(sandbox):  # noqa: F811
    tmp, _ = sandbox
    tx = "0x" + "a" * 64
    twin = "0x" + "b" * 64
    history = [deposit(TS-10_000-i, 4e6+i) for i in range(5)]
    right = dict(deposit(TS+37), hash=tx)
    wrong = dict(deposit(TS+2), hash=twin)
    r = readers([dep(NEW, 2e5, 900, tx)], ledgers={NEW: [*history, wrong, right]})
    rp.main([], readers=r, now=START)
    record = store.load(tmp / "provenance" / "accounts")[NEW]
    assert record["selection"]["requested"]["ref"] == tx
    assert record["entries"][0]["ref"] == tx
    assert record["entries"][0]["payment_cutoff"] == TS
    assert not any(e.get("payment_cutoff") for e in record["entries"] if e["ref"] == twin)


def test_a_named_credit_cannot_fall_back_to_a_similar_payment(sandbox):  # noqa: F811
    tmp, _ = sandbox
    tx = "0x" + "a" * 64
    wrong = dict(deposit(TS+2), hash="0x" + "b" * 64)
    r = readers([dep(NEW, 2e5, 900, tx)], ledgers={NEW: [wrong]})
    rp.main([], readers=r, now=START)
    record = store.load(tmp / "provenance" / "accounts")[NEW]
    assert not record["selection"]["focused"]
    assert "payment_cutoff" not in record["entries"][0]
    assert any(i["hop"] == 0 for i in record["unreadable"])


def test_seek_to_the_trigger_uses_the_second_call_and_keeps_the_gap_explicit(monkeypatch):
    calls = []
    old = [deposit(TS - 10_000), deposit(TS - 9_900)]
    monkeypatch.setattr(hl_ledger, "PAGE_ROWS", 2)

    def post(body):
        calls.append(body["startTime"])
        return old if body["startTime"] < (TS - 3600) * 1000 else [deposit(TS+10)]

    result = rp.focused_ledger(NEW, post, TS)
    assert isinstance(result, p.LedgerRows) and not result.transient
    assert len(calls) == 2 and calls[0] == 0 and calls[1] <= TS * 1000
    assert "gap" in result.reason
    assert result == [old[0], deposit(TS+10)]


def test_missing_recent_credit_waits_for_indexing_and_clears_on_read(sandbox):  # noqa: F811
    tmp, _ = sandbox
    r = readers([dep(NEW, 2e5, 900, "new")])
    from datetime import UTC, datetime
    rp.main([], readers=r, now=datetime.fromtimestamp(TS + 2, UTC).isoformat())
    cached = store.load(tmp / "provenance" / "accounts")[NEW]
    assert cached["retry"] and not cached["complete"]
    r = readers(head=1100, ledgers={NEW: [deposit(TS+15)]}, inbound={NEW: [(T, 2e5)]})
    rp.main([], readers=r, now=datetime.fromtimestamp(TS + 1900, UTC).isoformat())
    state = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert state["attempted"] == 1 and not state["retries"]
    assert state["findings"][0]["source_usd"] == 2e5
