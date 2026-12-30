"""The trace.yml provenance step, every reader injected."""

import json

import pytest

import scripts.run_provenance as rp
from src import utils
from src.boundary import bridge2

T = "0x45d26f28196d226497130c4bac709d808fed4029"
S = "0x8570c2aebf16ebe51690674cc7116dac6f0eb68e"
SINK = "0x" + "a" * 40
NEW, OTHER = "0x" + "5" * 40, "0x" + "6" * 40


def dep(depositor, usd, block, tx):
    return {"address": bridge2.USDC, "topics": [bridge2.TOPIC_TRANSFER, bridge2.topic_address(depositor),
                                                 bridge2.topic_address(bridge2.BRIDGE)],
            "data": "0x" + format(int(usd * 1e6), "064x"), "blockNumber": hex(block),
            "timeStamp": hex(1_790_000_000 + block), "logIndex": "0x0", "transactionHash": tx}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "DATA_DIR", tmp_path)
    monkeypatch.setattr(utils, "load_config", lambda: {"target_wallet": T, "known_self_wallets": []})
    (tmp_path / "perimeter").mkdir()
    (tmp_path / "perimeter" / "latest.json").write_text(json.dumps({"members": {
        T: {"address": T, "role": "core", "weight": 1.0, "why": "config"},
        SINK: {"address": SINK, "role": "sink", "weight": 0.6, "why": "holds his money"},
        S: {"address": S, "role": "deposit", "weight": 1.0, "why": "deposit"}}}))
    sent = {"prov": [], "boundary": []}
    monkeypatch.setattr("src.alerts.alert_provenance_hit", lambda row: sent["prov"].append(row) or True)
    monkeypatch.setattr("src.alerts.alert_boundary_finding", lambda row: sent["boundary"].append(row) or True)
    return tmp_path, sent


def readers(deposits=(), ledgers=None, inbound=None, head=1_000):
    def ledger(a):
        return (ledgers or {}).get(a, [])

    def read_inbound(chain, address, *, since_ts, until_ts):
        return [{"from": f, "usd": u, "ts": until_ts - 5, "chain": chain, "from_is_contract": False,
                 "from_is_scam": False, "token": "0xusdc", "symbol": "USDC", "tx_hash": "0x1"}
                for f, u in (inbound or {}).get(address, [])]
    return {"head": lambda: head,
            "deposits": lambda lo, hi: [d for d in deposits if lo <= int(d["blockNumber"], 16) <= hi],
            "ledger": ledger, "unit": lambda a: {"addresses": [], "operations": []},
            "inbound": read_inbound, "first_gas": lambda chain, a: None,
            "circle_source": lambda entry, account: None,
            "label_of": lambda a, chain: None}


def _deposit_row(usd, ts_ms):
    return [{"time": ts_ms, "hash": "0xh", "delta": {"type": "deposit", "usdc": str(usd)}}]


def test_a_new_large_deposit_funded_by_his_wallet_pages_critical(sandbox):
    tmp, sent = sandbox
    r = readers(deposits=[dep(NEW, 2e6, 900, "0xd1")],
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)}, inbound={NEW: [(T, 2e6)]})
    assert rp.main([], readers=r, now="2026-10-06T00:00:00+00:00") == 0
    st = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert st["resolved"] == 1 and st["findings"][0]["severity"] == "CRITICAL"
    assert sent["prov"] and sent["prov"][0]["account"] == NEW
    pool = json.loads((tmp / "provenance" / "bridge_deposits.json").read_text())
    assert pool["deposits"][0]["wallet"] == NEW and pool["cursor"] == 1_000


def test_a_fresh_pool_reports_a_failed_bridge_read_to_consumers(sandbox):
    tmp, sent = sandbox
    r = readers()
    def unavailable():
        raise RuntimeError("unavailable")
    r["head"] = unavailable
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    saved = json.loads((tmp / "provenance" / "bridge_deposits.json").read_text())
    assert saved["read_error"] and saved["cursor"] is None


def test_a_perimeter_member_depositing_into_hl_is_a_member_finding(sandbox):
    tmp, sent = sandbox
    rp.main([], readers=readers(deposits=[dep(SINK, 2e5, 800, "0xd2")]),
            now="2026-10-06T00:00:00+00:00")
    st = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert st["member_findings"][0]["kind"] == "perimeter_member_active_on_hl"
    assert sent["boundary"]


def test_an_unavailable_perimeter_holds_old_notices_and_rechecks_their_role(sandbox, monkeypatch):
    tmp, sent = sandbox
    with monkeypatch.context() as m:
        m.setattr("src.alerts.alert_boundary_finding", lambda row: False)
        rp.main([], readers=readers(deposits=[dep(S, 2e5, 800, "0xlegacy")]),
                now="2026-10-06T00:00:00+00:00")
    saved, membership = tmp / "provenance/latest.json", tmp / "perimeter/latest.json"
    assert len(json.loads(saved.read_text())["undelivered"]) == 1
    doc = json.loads(membership.read_text())
    membership.write_text("{}")
    rp.main([], readers=readers(), now="2026-10-06T00:15:00+00:00")
    waiting = json.loads(saved.read_text())
    assert not sent["boundary"] and waiting["undelivered"] and not waiting["member_findings"]
    doc["members"][S]["sources"] = ["gcr_labels"]
    membership.write_text(json.dumps(doc))
    rp.main([], readers=readers(), now="2026-10-06T00:30:00+00:00")
    after = json.loads(saved.read_text())
    assert not sent["boundary"] and not after["undelivered"]
    row, = after["member_findings"]
    assert row["research_only"] and not row["severity"] and row["ref"] == "0xlegacy"


def test_a_queued_account_is_not_re_resolved_inside_its_ttl(sandbox):
    tmp, sent = sandbox
    r = readers(deposits=[dep(OTHER, 5e5, 900, "0xd3")],
                ledgers={OTHER: _deposit_row(5e5, 1_790_000_900_000)}, inbound={OTHER: []})
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    (tmp / "roster").mkdir()
    (tmp / "roster" / "latest.json").write_text(json.dumps({"wallets": [
        {"wallet": OTHER, "tier": "POSSIBLE"}]}))
    calls = []
    r2 = readers(head=1_100)
    r2["ledger"] = lambda a: calls.append(a) or []
    rp.main([], readers=r2, now="2026-10-06T01:00:00+00:00")
    assert calls == []
    rp.main([], readers=r2, now="2026-10-14T01:00:00+00:00")
    assert calls == [OTHER]


def test_dry_run_writes_only_its_directory(sandbox, tmp_path_factory):
    tmp, sent = sandbox
    out = tmp_path_factory.mktemp("dry")
    rp.main(["--dry-run", str(out)],
            readers=readers(deposits=[dep(NEW, 2e6, 900, "0xd1")],
                            ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)},
                            inbound={NEW: [(T, 2e6)]}), now="2026-10-06T00:00:00+00:00")
    assert (out / "latest.json").exists() and not (tmp / "provenance").exists()
    assert not sent["prov"]


def test_a_dry_run_can_read_a_perimeter_from_anywhere(sandbox, tmp_path_factory):
    tmp, sent = sandbox
    other = tmp_path_factory.mktemp("per") / "latest.json"
    other.write_text(json.dumps({"members": {
        OTHER: {"address": OTHER, "role": "core", "weight": 1.0, "why": "test"}}}))
    out = tmp_path_factory.mktemp("dry")
    r = readers(deposits=[dep(NEW, 2e6, 900, "0xd1")],
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)}, inbound={NEW: [(OTHER, 2e6)]})
    rp.main(["--dry-run", str(out), "--perimeter", str(other)], readers=r,
            now="2026-10-06T00:00:00+00:00")
    st = json.loads((out / "latest.json").read_text())
    assert st["findings"] and st["findings"][0]["member"] == OTHER


def test_an_account_that_hit_a_transient_failure_is_retried_inside_its_ttl(sandbox):
    tmp, sent = sandbox
    r = readers(deposits=[dep(OTHER, 5e5, 900, "0xd3")],
                ledgers={OTHER: _deposit_row(5e5, 1_790_000_900_000)})

    def throttled(chain, address, *, since_ts, until_ts):
        from src.boundary.readers import ReadError
        raise ReadError("429")
    r["inbound"] = throttled
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    (tmp / "roster").mkdir()
    (tmp / "roster" / "latest.json").write_text(json.dumps({"wallets": [
        {"wallet": OTHER, "tier": "POSSIBLE"}]}))
    calls = []
    r2 = readers(head=1_100, ledgers={OTHER: _deposit_row(5e5, 1_790_000_900_000)},
                 inbound={OTHER: []})
    r2["ledger"] = lambda a: calls.append(a) or _deposit_row(5e5, 1_790_000_900_000)
    rp.main([], readers=r2, now="2026-10-06T01:00:00+00:00")
    assert calls == [OTHER]


def test_a_slow_run_stops_starting_accounts_at_its_deadline(sandbox):
    # trace.yml gives the step 360s; the 2026-10-06 dry run spent 216s on one
    # account. Accounts not reached stay queued for the next run.
    tmp, sent = sandbox
    now = [0.0]
    accounts = ["0x" + c * 40 for c in "789bcdef"]
    r = readers(deposits=[dep(a, 5e5, 900 + i, f"0xd{i}") for i, a in enumerate(accounts)],
                inbound={a: [] for a in accounts})

    def slow_ledger(a):
        now[0] += 60.0
        return _deposit_row(5e5, 1_790_000_900_000)
    r["ledger"] = slow_ledger
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00", clock=lambda: now[0])
    st = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert 0 < st["attempted"] < len(accounts)
    assert now[0] <= rp.RUN_SECONDS + 60.0
    assert st["deferred_accounts"] == len(accounts) - st["attempted"]


def test_the_circle_reader_follows_an_extension_message_to_the_depositor():
    # A Circle message from Hyperliquid's Arbitrum extension names the extension;
    # the depositor is the extension's own USDC transfer of the message's amount.
    from src.boundary.readers import Budget, ReadError
    msg = {"address": rp.EXTENSION, "chain": "arbitrum", "domain": 3, "kind": "circle_message",
           "message_usd": 29_942.24}
    seen = {}

    def extension(entry, usd):
        seen["usd"] = usd
        return {"address": T, "chain": "arbitrum"}
    read = rp.circle_source_reader(Budget(10), source=lambda a, u, t: msg, extension=extension)
    assert read({"usd": 29_942.04, "ts": 1_790_000_000}, NEW) == {"address": T, "chain": "arbitrum"}
    assert seen["usd"] == 29_942.24

    holder = {"address": NEW, "chain": "hyperevm", "kind": "hyperevm_payer"}
    read = rp.circle_source_reader(Budget(10), source=lambda a, u, t: holder, extension=extension)
    assert read({"usd": 5e5, "ts": 1_790_000_000}, NEW) == holder

    def down(a, u, t):
        from src.boundary.hyperevm import EvmReadError
        raise EvmReadError("rate limited")
    read = rp.circle_source_reader(Budget(10), source=down, extension=extension)
    with pytest.raises(ReadError):
        read({"usd": 5e5, "ts": 1_790_000_000}, NEW)


def test_extension_payer_needs_a_matching_burn_and_recipient_in_that_transaction(monkeypatch):
    from src import relay_watch as rw
    from src.boundary import logs
    from src.boundary.readers import Budget
    from tests.test_core_routes import sample
    doc = sample()
    records = doc["arbitrum"]
    entry = {"ts": 1796481579, "account": doc["meta"]["b"]}
    monkeypatch.setattr(logs, "block_at", lambda *a, **k: 1)
    monkeypatch.setattr(logs, "read_logs", lambda chain, contract, *a, **kw:
                        [e for e in records if e["address"] == contract])
    def lookup(e, amount):
        return rp.extension_payer(e, amount, Budget(10))
    assert lookup(entry, 300000)["address"] == doc["meta"]["b"]
    assert lookup({**entry, "account": OTHER}, 300000) is None
    assert lookup(entry, 300001) is None
    records = [r for r in records if r["topics"][0] != rw.DEPOSIT_FOR_BURN_V2]
    assert lookup(entry, 300000) is None


def test_hyperevm_inbound_is_read_keyless_from_sqd_and_a_failed_read_is_retried():
    # Etherscan refused chain 999 from 2026-12-01; provenance asked it anyway
    # and every HyperEVM read failed. The read is now SQD's, with no key.
    from src.boundary import hyperevm
    from src.boundary.readers import Budget, NoReader, ReadError
    recipient, funder = "0x" + "c3" * 20, "0x" + "d4" * 20
    head, head_ts = 1_000_000, 2_000_000_000

    def call(method, params):
        if method == "eth_blockNumber":
            return hex(head)
        n = int(params[0], 16)
        return {"timestamp": hex(head_ts - round((head - n) * hyperevm.SECONDS_PER_BLOCK))}

    def post(url, body):
        class R:
            status_code = 200
            n = body["toBlock"]
            text = json.dumps({"header": {"number": n, "timestamp": head_ts - 60}, "logs": [{
                "address": hyperevm.USDC, "data": hex(250_000 * 10**6), "transactionHash": "0x" + "1" * 64,
                "topics": [hyperevm.TOPIC_TRANSFER, "0x" + "0" * 24 + funder[2:],
                           "0x" + "0" * 24 + recipient[2:]]}]})
        return R()
    read = rp.make_inbound(Budget(10), call=call, post=post)
    rows = read("hyperevm", recipient, since_ts=head_ts - 86400, until_ts=head_ts)
    assert [(r["from"], r["usd"]) for r in rows] == [(funder, 250_000.0)]

    def overloaded(url, body):
        raise ConnectionError("reset")
    read = rp.make_inbound(Budget(10), call=call, post=overloaded)
    with pytest.raises(ReadError) as caught:
        read("hyperevm", recipient, since_ts=head_ts - 86400, until_ts=head_ts)
    assert not isinstance(caught.value, NoReader)    # this run's problem: retried


def test_work_not_reached_this_run_stays_queued_for_the_next(sandbox):
    # The 2026-10-06 dry run queued 1,529 accounts and reached 2; a deposit was
    # queued only in the run that first read it, so the other 1,527 were gone
    # once the cursor moved. The pool persists 30 days, and so does the work.
    tmp, sent = sandbox
    many = ["0x" + f"{i + 1:040x}" for i in range(rp.ACCOUNTS_PER_RUN + 5)]
    r = readers(deposits=[dep(a, 2e5 + i, 900, f"0xd{i}") for i, a in enumerate(many)],
                inbound={a: [] for a in many})
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    first = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert first["attempted"] == rp.ACCOUNTS_PER_RUN
    r2 = readers(head=1_100, inbound={a: [] for a in many})
    rp.main([], readers=r2, now="2026-10-06T01:00:00+00:00")
    second = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert second["attempted"] == 5 and second["counts"]["accounts_cached"] == len(many)


def test_a_backlog_of_deposits_does_not_starve_the_newborns(sandbox):
    tmp, sent = sandbox
    many = ["0x" + f"{i + 1:040x}" for i in range(rp.ACCOUNTS_PER_RUN + 5)]
    born = "0x" + "e" * 40
    (tmp / "newborn").mkdir()
    (tmp / "newborn" / "latest.json").write_text(json.dumps({"newborn": [
        {"wallet": born, "account_value": 3e6}]}))
    r = readers(deposits=[dep(a, 9e6, 900, f"0xd{i}") for i, a in enumerate(many)],
                inbound={a: [] for a in [*many, born]})
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    cached = json.loads((tmp / "provenance" / "latest.json").read_text())["recent"]
    assert born in {row["account"] for row in cached}


def test_a_perimeter_member_finding_outlives_the_run_that_saw_it(sandbox):
    tmp, sent = sandbox
    rp.main([], readers=readers(deposits=[dep(SINK, 2e5, 800, "0xd2")]),
            now="2026-10-06T00:00:00+00:00")
    rp.main([], readers=readers(head=1_100), now="2026-10-06T01:00:00+00:00")
    st = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert [f["hl_account"] for f in st["member_findings"]] == [SINK]
    assert len(sent["boundary"]) == 1


def test_a_record_resolved_by_an_older_resolver_is_resolved_again(sandbox):
    # Records cached before a resolver fix kept their wrong verdicts for the
    # 7-day TTL (2026-10-06: a mint read as 'same_exchange').
    tmp, sent = sandbox
    from src.trace import store
    store.save(tmp / "provenance" / "accounts", {OTHER: {
        "account": OTHER, "resolved_at": 1_791_200_000, "entries": [], "sources": [],
        "unreadable": [], "complete": True, "verdict": "same_exchange"}})
    (tmp / "roster").mkdir()
    (tmp / "roster" / "latest.json").write_text(json.dumps({"wallets": [
        {"wallet": OTHER, "tier": "POSSIBLE"}]}))
    calls = []
    r = readers(head=1_100)
    r["ledger"] = lambda a: calls.append(a) or []
    rp.main([], readers=r, now="2026-10-06T01:00:00+00:00")
    assert calls == [OTHER]
    cached = store.load(tmp / "provenance" / "accounts")[OTHER]
    assert cached["resolver"] == rp.RESOLVER_VERSION


def _send(token, usd, ts_ms, src):
    return {"time": ts_ms, "hash": f"0x{token.lower()}", "delta": {
        "type": "spotTransfer", "token": token, "usdcValue": str(usd), "user": src,
        "destination": NEW, "amount": "1"}}


def test_a_unit_outage_costs_an_account_only_its_unit_credits(sandbox):
    # 2026-12-17: Unit's API answered 403 (Cloudflare) to every client. It was read
    # for every USDC send, and its failure threw the whole account away: 0 of 30
    # accounts resolved in one run.
    from src.boundary import unit
    tmp, sent = sandbox
    hot = "0x" + "e7" * 20
    r = readers(deposits=[dep(NEW, 2e6, 900, "0xd1")], inbound={NEW: [(T, 2e6)]},
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)
                         + [_send("UBTC", 900_000, 1_790_000_950_000, hot)]})
    asked = []

    def refused(a):
        asked.append(a)
        raise unit.UnitReadError("HTTPError: 403 Client Error: Forbidden")
    r["unit"] = refused
    assert rp.main([], readers=r, now="2026-10-06T00:00:00+00:00") == 0
    st = json.loads((tmp / "provenance" / "latest.json").read_text())
    assert asked == [NEW] and st["resolved"] == 1 and st["unreadable_accounts"] == []
    assert st["findings"][0]["severity"] == "CRITICAL"          # the Bridge2 side still resolved
    rec = next(v for v in json.loads(next((tmp / "provenance" / "accounts").glob("*.json")).read_text()).values())
    assert rec["retry"] is True and [u["transient"] for u in rec["unreadable"]] == [True]
    assert hot not in {s["address"] for s in rec["sources"]}    # Unit's hot wallet is no funder


def test_unit_is_never_asked_about_an_account_that_only_holds_usd_stables(sandbox):
    tmp, sent = sandbox
    r = readers(deposits=[dep(NEW, 2e6, 900, "0xd1")], inbound={NEW: [(T, 2e6)]},
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)
                         + [_send(t, 50_000, 1_790_000_950_000, OTHER) for t in ("USDC", "USDT0", "USDE")]})
    r["unit"] = lambda a: pytest.fail("Unit read for USD stables")
    assert rp.main([], readers=r, now="2026-10-06T00:00:00+00:00") == 0


def test_legacy_cache_and_obsolete_pending_alerts_wait_for_new_evidence(sandbox):
    from src.boundary import provenance
    from src.trace import store
    tmp, sent = sandbox
    path = tmp / "provenance"
    old = {"account": NEW, "resolver": rp.RESOLVER_VERSION - 1, "resolved_at": 1_791_200_000,
           "verdict": "touches_his_world", "entries": [{"ref": "old", "route": "bridge2", "usd": 1e6}],
           "sources": [{"hop": 1, "class": "perimeter", "role": "core", "weight": 1.0,
                        "address": T, "entry": "old", "kind": "first_gas"}]}
    store.save(path / "accounts", {NEW: old})
    pending = provenance.findings(old)
    (path / "latest.json").write_text(json.dumps({"undelivered": [
        *pending, {"key": "other", "kind": "boundary", "severity": "HIGH"}]}))
    rp.main([], readers=readers(), now="2026-10-06T01:00:00+00:00")
    doc = json.loads((path / "latest.json").read_text())
    assert sent["prov"] == [] and len(sent["boundary"]) == 1
    assert doc["findings"] == doc["recent"] == []
    assert doc["counts"]["accounts_cached"] == doc["counts"]["legacy_pending"] == 1
    assert store.load(path / "accounts")[NEW] == old


def test_retries_use_the_current_evidence_and_show_partial_scope(sandbox, monkeypatch):
    tmp, sent = sandbox
    r = readers(deposits=[dep(NEW, 2e6, 900, "0xd1")],
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)}, inbound={NEW: [(T, 2e6)]})
    with monkeypatch.context() as m:
        m.setattr("src.alerts.alert_provenance_hit", lambda row: False)
        rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    path = tmp / "provenance" / "latest.json"
    assert len(json.loads(path.read_text())["undelivered"]) == 1
    r = readers(deposits=[dep(NEW, 1e6, 1050, "0xd2")], head=1_100,
                ledgers={NEW: _deposit_row(2e6, 1_790_000_900_000)}, inbound={NEW: [(T, 100)]})
    rp.main([], readers=r, now="2026-10-06T01:00:00+00:00")
    doc = json.loads(path.read_text())
    assert doc["findings"] == sent["prov"] == []
    assert doc["counts"]["partial"] == doc["counts"]["context_only"] == 1
    assert doc["recent"][0]["hop1"][0]["context_only"] is True
