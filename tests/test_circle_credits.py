"""End-to-end credit witnesses and adversarial cases for the route index."""
from datetime import UTC, datetime

import pytest

from scripts import check_circle_flows, index_discovery_routes
from scripts.replay_circle_credits import cases, inputs, replay
from src import circle_credits as cc
from src import route_index
from src.discovery_store import DiscoveryStore
from src.route_binding import transfer_binding

OTHER = "0x" + "cd" * 20
SENDER = "0x" + "af" * 20
HASH = "0x" + "eb" * 32


def example():
    return inputs(next(cases()))


def test_recorded_payments_have_independent_witnesses():
    result = replay()
    assert result["cases"] == result["coverage"]["source_links"] == 12
    assert result["forward_hash_only"] == 8 and not result["ownership_validated"]
    target = result["credits_by_recipient"]["0x45d26f28196d226497130c4bac709d808fed4029"]
    assert target == {"credits": 8, "core_units": 3350366173000000}


@pytest.mark.parametrize("mutation", [
    {"removed": True}, {"core_units": 0}, {"core_fee_units": 1}, {"core_event_id": None},
    {"protocol_id_verified": False}, {"block": 0}, {"hook_account": OTHER},
    {"hl_account_basis": "core_conflict"}, {"message_body_sha256": None}, {"tx_hash": HASH},
])
def test_an_unbound_or_contradicted_execution_cannot_become_a_credit(mutation):
    _, event, send = example()
    result, _ = cc.reconcile([{**event, **mutation, "credit_confirmed": True}], [send], send["time_ms"])
    assert not result


def test_ledger_precision_fee_and_clock():
    _, event, send = example()
    now = send["time_ms"]
    assert cc.reconcile([event], [send], now)[0]
    assert not cc.reconcile([event], [send], now - 1)[0]
    assert not cc.reconcile([event], [], now)[0]
    for change in [{"forwarder": OTHER}, {"wallet": OTHER}, {"hash": None}, {"via": "bridge2"},
                   {"raw_amount": "5999999.79999999", "raw_value": "5999999.79999999"},
                   {"raw_value": "nan"}, {"raw_amount": None}, {"raw_amount": "5999999.799999995"}]:
        assert not cc.reconcile([event], [{**send, **change}], now)[0]
    for delay in [-5001, -5000, 5000, 5001]:
        t = event["hyperevm_ts_ms"] + delay
        row = dict(send, time_ms=t, ts=t // 1000)
        assert bool(cc.reconcile([event], [row], now+6000)[0]) == (abs(delay) <= 5000)
    fee = dict(event, core_units=event["core_units"] - cc.SCALE, core_fee_units=cc.SCALE)
    reduced = dict(send, raw_value="5999998.8", raw_amount="5999998.8")
    assert not cc.reconcile([fee], [reduced], now)[0]
    fee["core_fee_event_id"] = f"hyperevm:{event['tx_hash']}:0xff"
    assert cc.reconcile([fee], [reduced], now)[0]


def test_two_way_ambiguity_and_alert_replays():
    _, e, s = example()
    now = s["time_ms"]
    assert len(cc.reconcile([e, dict(e, kind="alert")], [s, s], now)[0]) == 1
    assert not cc.reconcile([e], [s, dict(s, hash=HASH)], now)[0]
    assert not cc.reconcile([e], [s, dict(s, wallet=OTHER)], now)[0]
    assert not cc.reconcile([e, dict(e, hook_account=OTHER)], [s], now)[0]
    duplicate = dict(e, protocol_message_id=f"3:{HASH}")
    assert not cc.reconcile([e, duplicate], [s], now)[0]
    for field in ("core_event_id", "event_id", "forward_event_id"):
        duplicate[field] = e[field].replace(e["tx_hash"], HASH)
    duplicate["tx_hash"] = HASH
    proofs, stats = cc.reconcile([e, duplicate], [s], now)
    assert not proofs and stats["reused_evidence"] == 2


def test_failed_transfer_bad_issuer_and_duplicate_source_never_confirm_payer():
    r, e, s = example()
    def count(records):
        result = route_index.index_routes(records, {}, [e], {r["src"]}, ledger_sends=[s], now_ms=s["time_ms"])
        return result["circle_review"]["coverage"]["source_links"]

    assert count([r]) == 1
    assert count([dict(r, removed=True)]) == 0
    assert count([dict(r, ts=e["ts"] + 1)]) == 0
    for k, v in (("event_id", None), ("message_body_sha256", None), ("protocol_id_verified", False),
                 ("source_tx_hash", HASH), ("fee_units", 1), ("forward_tx", HASH)):
        assert count([dict(r, route_decode={**r["route_decode"], k: v})]) == 0
    second = dict(r, id="duplicate")
    second["route_decode"] = dict(r["route_decode"], transfer_binding=transfer_binding(second))
    assert count([r, second]) == 0


def test_index_joins_checkpoint_and_emits_review_without_autovote(tmp_path):
    r, e, s = example()
    # Synthetic third-party extension payment. No assumption about the owner.
    r.update(src=OTHER)
    r["route_decode"]["transfer_binding"] = transfer_binding(r)
    with DiscoveryStore(tmp_path / ".local" / "discovery.sqlite3") as store:
        store.ingest_observations("circle", [e], s["time_ms"])
        store.ingest_observations("cctp_deposits", [s], s["time_ms"])
    out = index_discovery_routes.run({"target_wallet": OTHER}, data_dir=tmp_path,
                                      route_input={"records": [r]})
    [row] = out["circle_review"]["leads"]
    assert row["relation"] == "anchor_payment" and row["research_only"] is True
    assert row["wallet"] == e["hl_account"] and row["ownership"] == "unverified"
    assert out["routes"][0]["credit_confirmed"] and not out["routes"][0]["confirms_owner"]
    assert "hypercore:" + s["hash"] in row["parent_event_ids"]


def test_sender_must_be_measured_quiet_repeated_and_not_shared_infrastructure():
    r, e, s = example()
    now = s["time_ms"] + 4 * cc.DAY_MS
    p = next(iter(cc.reconcile([e], [s], now)[0].values()))
    def search(sender=SENDER, blocked=(), contract=False, destinations=(), days=1):
        docs = {i: dict(p, wallet=w, message_sender=sender, credit_ms=s["time_ms"] + i * days * cc.DAY_MS)
                for i, w in enumerate([r["src"], r["src"], OTHER, *destinations])}
        measured = {"is_contract": contract, "txs": 12, "checked_at": datetime.fromtimestamp(now/1000, UTC).isoformat()}
        return cc.review(docs, {}, {r["src"]}, blocked, {"arbitrum:" + sender: measured}, now)["leads"]

    assert search()[0]["relation"] == "shared_sender"
    assert not search(sender=cc.rw.EXTENSION)
    assert not search(contract=True) and not search(contract=None)
    assert not search(blocked={OTHER}) and not search(blocked={SENDER})
    assert not search(days=0)
    assert not search(destinations=["0x" + c*40 for c in "ab"])


def test_sqd_uses_inclusive_bounds_when_narrowing():
    from tests.test_circle_flows import _sqd, _sqd_block, _SqdResp
    get, post, asked = _sqd(4000, [_SqdResp(529), _SqdResp(529, headers={"retry-after": "3"}),
                                  _SqdResp(200, [_sqd_block(2000)])])
    waits = []
    _, report = check_circle_flows.walk_sqd({"last_block": 1}, get=get, post=post,
                                            max_requests=3, sleep=waits.append)
    assert asked == [(2, 4000), (2, 2001), (2, 2001)]
    assert waits == [3] and report["last_block"] == 2000


def test_checkpoint_retains_both_ends_of_a_repeated_credit(tmp_path, monkeypatch):
    from src import discovery_state as state
    _, event, send = example()
    now = send["time_ms"] + 3 * cc.DAY_MS
    shard, db = tmp_path / "shard", tmp_path / "main"
    monkeypatch.setattr(state, "CCTP_OBSERVATION_ROWS", 4)
    with DiscoveryStore(shard) as store:
        store.ingest_observations("circle", [event], send["time_ms"])
        store.ingest_observations("cctp_deposits", [send], send["time_ms"])
        for i in range(1, 8):
            ms = now - 10 + i
            row = dict(send, hash=f"0x{i:064x}", time_ms=ms, ts=ms//1000, amount=10,
                       raw_amount="10", raw_value="10")
            store.ingest_observations("cctp_deposits", [row], ms)
    state.import_observations(shard, db, "test:1")
    state.compact(db, now)
    with DiscoveryStore(db) as store:
        retained = store.observations("cctp_deposits")
        assert len(retained) == 4 and [int(s["hash"], 16) for s in retained[:2]] == [7, 6]
        assert cc.reconcile(store.observations("circle"), retained, now)[0]
        assert store.meta("storage_retention")["cctp_observations_dropped"] == 4
