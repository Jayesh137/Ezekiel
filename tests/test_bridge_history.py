"""A February 5 Bridge2 relay reconstructed without naming the recipient."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import check_rotations
from src import bridge_history, candidate_registry, roster, utils
from src.boundary import bridge2
from src.trace import engine, hl_ledger, store

DATA = Path(__file__).parent / "fixtures" / "rotation" / "bridge2.json"
NOW = 1797613518


def sample():
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    a = raw["meta"]["anchor"]
    debit, = hl_ledger.exits(raw["ledger"], a)
    return raw, dict(debit, wallet=a)


class Reader:
    """Simulate only the two public filters that produced the fixture."""
    def __init__(self, raw):
        self.raw = raw
        self.requests = []

    def __call__(self, method, url, **kwargs):
        self.requests.append((method, url))
        assert "arbitrum-one" in url
        meta = self.raw["meta"]
        if method == "GET":
            stamp = int(url.split("/")[-2])
            block = {meta["start_ts"]: meta["lo"], meta["stop_ts"] + 1: meta["hi"] + 1}[stamp]
            content = json.dumps({"block_number": block})
        else:
            body = kwargs["json"]
            assert body["fromBlock"] == meta["lo"] and body["toBlock"] == meta["hi"]
            primary = any(bridge2.BRIDGE in s.get("address", []) for s in body["logs"])
            target = bridge2.topic_address(meta["anchor"])
            if primary:
                assert len(body["logs"]) == 3
                assert all(s.get("topic1", s.get("topic2")) == [target] for s in body["logs"])
                assert any("topic2" in s for s in body["logs"])
            else:
                assert body["logs"] == [{"address": [bridge2.USDC], "topic0": [bridge2.TOPIC_TRANSFER],
                                         "topic1": [self.raw["peers"][1]["logs"][0]["topics"][1]]}]
            content = "\n".join(map(json.dumps, self.raw["primary" if primary else "peers"]))
        return type("Reply", (), {"text": content, "status_code": 200, "json": lambda _: json.loads(content)})()


def test_real_window_starts_from_just_an_anchor_and_finds_a_test_payment_then_a_sweep():
    raw, debit = sample()
    reader = Reader(raw)
    result = bridge_history.read(debit, request=reader)
    assert result["status"] == "complete" and result["requests"] == 4
    row, = result["routes"]
    assert row["anchor"] == debit["wallet"] and row["wallet"].startswith("0x091159a8")
    assert row["ownership"] == "unverified"
    assert row["withdrawal"]["hash"] == debit["hash"] and row["withdrawal"]["nonce"] == debit["nonce"]
    assert row["withdrawal"]["ts"] == debit["ts"] - 19
    assert [p["amount"] for p in row["payments"]] == [1000, 6998999.009999]
    assert row["deposit"]["hash"] == raw["ledger"][1]["hash"]
    assert row["deposit"]["ts"] - row["payments"][-1]["ts"] == 41
    assert row["deposit"]["amount"] == 6999999.01
    assert row["paid_usd"] == 6999999.009999 and row["payment_shortfall_usd"] == 0.000001
    assert row["ordered_capacity_usd"] == 6999999.0
    assert len(row["parent_event_ids"]) >= 5


def test_late_ledger_record_only_extends_the_search_for_the_same_named_payout():
    raw, debit = sample()
    debit["ts"] += 44  # 63 s total lag, as measured on April 12, 2024.
    raw["meta"]["start_ts"] = debit["ts"] - bridge2.LEDGER_LAG_S
    raw["meta"]["stop_ts"] = debit["ts"] + bridge_history.HORIZON
    def read():
        return bridge_history.read(debit, request=Reader(raw), payout_lookback=bridge2.LEDGER_LAG_S)
    row, = read()["routes"]
    assert debit["ts"] - row["withdrawal"]["ts"] == 63
    debit["nonce"] += 1
    assert read()["status"] == "unresolved"


@pytest.mark.parametrize("bad", ["nonce", "amount", "hash", "wallet", "emitter", "removed", "no_payout",
                                 "ambiguous", "conflicting", "prepayment", "consumed", "forged_bridge"])
def test_bridge_proof_rejects_conflicts_and_cannot_reuse_spent_money(bad):
    raw, debit = sample()
    blocks = [b for b in raw["primary"] if b.get("logs")]
    payout, final = blocks[0]["logs"]
    if bad == "nonce":
        debit["nonce"] += 1
    if bad == "amount":
        debit["amount"] -= 1
    if bad == "hash":
        debit["hash"] = "0x" + "f" * 64
    if bad == "wallet":
        final["topics"][1] = "0x" + "0" * 24 + "a" * 40
    if bad == "emitter":
        final["address"] = debit["wallet"]
    if bad == "removed":
        payout["removed"] = True
    if bad == "no_payout":
        blocks[0]["logs"].remove(payout)
    if bad == "ambiguous":
        blocks[0]["logs"].append({**final, "logIndex": 19})
    if bad == "conflicting":
        blocks[0]["logs"].append({**payout, "data": "0x" + "0" * 64})
    if bad == "prepayment":
        # Pay the large leg away before the bridge payout is received.
        blocks[0]["logs"].append({**blocks[2]["logs"].pop(), "logIndex": 1})
    if bad == "consumed":
        p = raw["peers"][1]["logs"][0]
        raw["peers"][1]["logs"].append({**p, "logIndex": 0, "transactionHash": "0x" + "1" * 64,
                                        "topics": [*p["topics"][:2], "0x" + "0" * 24 + "c" * 40]})
    if bad == "forged_bridge":
        raw["peers"][1]["logs"][0]["address"] = debit["wallet"]
    result = bridge_history.read(debit, request=Reader(raw))
    assert not result.get("routes")


def test_outage_and_blocked_recipient_prevent_peer_lookup_and_budgets_are_shared():
    raw, debit = sample()
    for budget in (0, 1, 2, 3):
        result = bridge_history.read(debit, request=Reader(raw), max_calls=budget)
        assert result["status"] == "unavailable" and result["requests"] == budget
    result = bridge_history.read(debit, request=Reader(raw), blocked=lambda _: True)
    assert result["requests"] == 3 and not result["routes"] and result["suppressed"] >= 1


def ledger(root, a, updates, *, research=()):
    registry, storage = {}, {}
    def post(body):
        return [r for r in updates.get(body["user"], []) if r["time"] >= body["startTime"]]
    result = engine.run(cluster={a}, registry=registry, hl_store=storage, previous=None,
                        l1_records_for=lambda addresses: {}, hl_post=post, activity=None, sweep=None,
                        services=set(), inferred=set(), research_ledgers=research,
                        budgets={"hl_reads": 2, "classify_reads": 0, "l1_sweeps": 0}, now_ts=NOW)
    assert not result["errors"]
    store.save(root / "trace/registry", registry)


def test_peer_must_have_the_real_bridge_credit_before_case_review(tmp_path, monkeypatch):
    from src.casebook import extract, score
    raw, debit = sample()
    a = debit["wallet"]
    cfg = {"target_wallet": a}
    reader = Reader(raw)
    def follow(d, *, blocked):
        return bridge_history.read(d, request=reader, blocked=blocked)
    def run(cfg=cfg, now=NOW):
        return check_rotations.run(tmp_path, cfg, now, follow=follow)
    ledger(tmp_path, a, {a: raw["ledger"][:1]})
    first = run()
    assert len(first["ledger_queue"]) == 1 and len(reader.requests) == 4
    w, = first["ledger_queue"]
    assert first["bridge_routes"][0]["credit_status"] == "pending"
    assert first["coverage"]["bridge_history"]["complete"] == 1
    assert not candidate_registry.iter_candidates(tmp_path)
    for change in ({"hash": "0x" + "b" * 64}, {"delta": {"type": "deposit", "usdc": "6999999"}},
                   {"time": (debit["ts"] - 100) * 1000}):
        updates = {a: raw["ledger"][:1], w: [{**raw["ledger"][1], **change}]}
        ledger(tmp_path, a, updates, research=first["ledger_queue"])
        report = run()
        assert report["bridge_routes"][0]["credit_status"] in ("missing", "conflicting")
        assert not candidate_registry.iter_candidates(tmp_path)
    ledger(tmp_path, a, {a: raw["ledger"][:1], w: raw["ledger"][1:]}, research=[w])
    current = run()
    row, = current["bridge_routes"]
    assert row["credit_status"] == "credited" and row["credit_ts"] == raw["ledger"][1]["time"] // 1000
    assert len(reader.requests) == 4 and not current["ledger_queue"] and current["registered"] == 1
    assert run(now=NOW + 3600)["registered"] == 0
    registry, = candidate_registry.iter_candidates(tmp_path)
    assert registry["observations"][0]["research_only"]
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    monkeypatch.setattr(roster, "ROSTER_DIR", tmp_path / "roster")
    view = next(r for r in roster.build_roster(cfg)["wallets"] if r["wallet"] == w)
    assert view["vector_count"] == 0 and not view["identity_confirmed"]
    case = extract.classify_row(view, cfg)
    signal, = [i for i in case["items"] if i["kind"] == "bridge_history"]
    assert score.item_values({**signal, "status": "current"}) == (0, 0, 0)
    assert case["status"] == "admitted"
    for changed in ({"known_self_wallets": [w]}, {"casebook_rulings": {w: {"verdict": "not_him"}}},
                    {"known_service_addresses": [w]}):
        assert not run({**cfg, **changed})["bridge_routes"]


def test_wait_for_the_whole_observation_window_before_a_backfill(tmp_path):
    raw, debit = sample()
    a = debit["wallet"]
    cfg = {"target_wallet": a}
    ledger(tmp_path, a, {a: raw["ledger"][:1]})
    def never(*args, **kwargs):
        raise AssertionError("outside closed window")
    report = check_rotations.run(tmp_path, cfg, debit["ts"] + 3500, follow=never)
    assert not report["bridge_routes"]


def test_a_live_verification_spends_the_only_slot_before_history(tmp_path):
    from tests.test_settlement import inspect
    from tests.test_settlement import sample as messages
    from tests.test_settlement_reader import setup
    raw, debit = sample()
    a = debit["wallet"]
    ledger(tmp_path, a, {a: raw["ledger"][:1]})
    doc = messages()
    config = {**setup(tmp_path, doc), "known_self_wallets": [a]}
    def follow(*_, **kwargs):
        raise AssertionError("history spent a second slot")
    result = check_rotations.run(tmp_path, config, NOW, verify=lambda lead: inspect(doc, lead), follow=follow)
    assert result["coverage"]["verification"]["matched"] == 1
    assert result["coverage"]["bridge_history"]["pending"] == 1
    assert result["coverage"]["bridge_history"]["already_matched"] == 3
    # Even an executed payment need not account for the whole withdrawal.
    item = result["findings"][0]
    item["settlement"]["ordered_capacity_usd"] -= 100000
    assert not bridge_history.covered_exits([item])


def test_retry_overload_reuses_the_block_window_and_cannot_exceed_budget():
    raw, debit = sample()
    reader = Reader(raw)
    class Busy:
        status_code = 529
        text = ""
        headers = {}
    wait = []
    def overloaded(method, url, **kwargs):
        if not wait or (len(wait) == 1 and method == "POST"):
            return Busy()
        return reader(method, url, **kwargs)
    result = bridge_history.read(debit, request=overloaded, sleep=wait.append, max_calls=6)
    assert result["status"] == "complete" and len(wait) == 2 and result["requests"] == 6
    assert len(reader.requests) == 4


def test_unavailable_history_retries_with_backoff_and_yields_to_other_anchors(tmp_path):
    raw, debit = sample()
    a, b = debit["wallet"], "0x" + "c" * 40
    cfg = {"target_wallet": a, "known_self_wallets": [b]}
    stamp = datetime.fromtimestamp(NOW, UTC).isoformat()
    for i, w in enumerate((a, b)):
        d = {**debit, "hash": "0x" + str(i + 1) * 64, "ts": debit["ts"] - i}
        utils.atomic_write_json(tmp_path / "trace" / "registry" / (w[2:4] + ".json"),
                                {w: {"hl": {"exits_indexed": True, "read_at": stamp,
                                           "read_ok": True, "exit_history": [d]}}})
    attempts = []
    def fail(d, **kwargs):
        attempts.append(d["wallet"])
        return {"status": "unavailable", "error": "offline", "requests": 2}
    def run(now):
        return check_rotations.run(tmp_path, cfg, now, follow=fail)["coverage"]["bridge_history"]
    assert run(NOW)["unavailable"] == 1
    assert run(NOW + 120)["unavailable"] == 2
    assert run(NOW + 240)["attempted"] == 0 and set(attempts) == {a, b}
    assert run(NOW + 3700)["attempted"] == 1 and len(attempts) == 3
