"""Alert retries survive read failures. Rejected or superseded leads cannot page."""

import json

import pytest

from scripts import check_gcr_wallets as job
from src import gcr_wallets as gw
from tests.test_gcr_wallets import DATA, NOW, SHARER, deposit, fresh_pool, quiet_states


@pytest.fixture
def watch(tmp_path, monkeypatch):
    config = {"target_wallet": "0xtarget", "known_self_wallets": ["0xbbb"], "casebook_rulings": {}}
    monkeypatch.setattr(gw, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(job, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(job, "load_addresses", lambda: DATA)
    monkeypatch.setattr(job, "load_config", lambda: config)
    calls = []

    def run(*, live=True, fail=False, unread=False, busy=False, bridge=False):
        def deliver(kind, hit):
            calls.append((kind, hit["address"]))
            saved = json.loads((tmp_path / "latest.json").read_text(encoding="utf8"))
            assert saved["undelivered"], "observation and pending notification must persist together"
            if fail == "raise":
                raise OSError("temporary")
            return not fail
        rows = [SHARER] if live and not unread else []
        reads = {"0xnew": {"class": "busy" if busy else "quiet", "hl_role": "user"}} if rows else {}
        pool = fresh_pool([deposit("0xaaa", "0xdb")]) if bridge else fresh_pool()
        assert job.main(now=NOW, graph=set(), states=quiet_states(), pool=pool,
                        sharer_reader=lambda: (rows, reads, ["0xccc"] if unread else []), alert=deliver) == 0
        return json.loads((tmp_path / "latest.json").read_text(encoding="utf8"))

    run(live=False)
    return run, calls, config


@pytest.mark.parametrize("failure", [True, "raise"])
def test_hold_and_retry_a_failed_notice_without_repeating_success(watch, failure):
    run, calls, _ = watch
    notice = ("new_hl_accounts", "0xnew")
    report = run(fail=failure)
    assert calls == [notice] and len(report["undelivered"]) == 1
    assert report["delivery"]["failed"] == 1
    missing = run(unread=True)
    assert calls == [notice] and missing["undelivered"] and not missing["clean"]
    assert not run()["undelivered"] and calls == [notice, notice]
    run()
    assert calls == [notice, notice]


@pytest.mark.parametrize("change", ["busy", "enrolled", "rejected"])
def test_no_retry_after_eligibility_changes(watch, change):
    run, calls, cfg = watch
    run(fail=True)
    if change == "enrolled":
        cfg["known_self_wallets"].append("0xnew")
    if change == "rejected":
        cfg["casebook_rulings"]["0xnew"] = {"verdict": "not_him"}
    assert not run(busy=change == "busy")["undelivered"]
    assert len(calls) == 1


def test_bridge_retry_is_keyed_by_transaction_and_independent_of_first_observation(watch):
    run, calls, _ = watch
    report = run(live=False, bridge=True, fail=True)
    assert report["bridge_seen"] == ["0xdb"] and len(report["undelivered"]) == 1
    delivered = run(live=False, bridge=True)
    assert not delivered["undelivered"] and not delivered["bridge_hits"]
    run(live=False, bridge=True)
    assert calls == [("bridge", "0xaaa")] * 2


def test_an_unreadable_graph_cannot_be_reported_as_clean(watch, monkeypatch):
    run, _, _ = watch
    run(live=False)
    def broken(*_):
        raise OSError("bad snapshot")
    monkeypatch.setattr(job, "cluster_graph", broken)
    job.main(now=NOW, states=quiet_states(), pool=fresh_pool(), sharer_reader=lambda: ([], {}, []),
             alert=lambda *_: pytest.fail("no delivery expected"))
    report = json.loads((job.WATCH_DIR / "latest.json").read_text(encoding="utf8"))
    assert not report["clean"] and any("graph" in r["why"] for r in report["unreadable"])


def test_one_activity_check_combines_every_chain_and_reconsiders_a_new_payment():
    data = {"addresses": {"0xdep": {"tier": "exchange_deposit"}, "0xother": {"tier": "exchange_deposit"}}}
    seen = []
    def reader(deposit):
        return [dict(src="0xnew", chain="ethereum" if deposit=="0xdep" else "arbitrum", ts=1000, usd=500)]
    def classify(hit):
        seen.append(hit)
        return {"class": "busy", "hl_role": None}
    prev = {"sharer_reads": {"0xnew": {"class": "quiet", "hl_role": "user", "last_payment_ts": 900}}}
    _, reads, _ = job.read_sharers(data, prev, l1=reader, classify=classify)
    assert len(seen) == 1 and seen[0]["chains"] == ["arbitrum", "ethereum"]
    assert reads["0xnew"]["class"] == "busy" and reads["0xnew"]["last_payment_ts"] == 1000
    assert prev["sharer_reads"]["0xnew"]["class"] == "quiet"
