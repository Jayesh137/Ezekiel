"""Reverse search begins at a cached credit, before either end is enrolled."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from scripts import check_rotations
from src import bridge_history, candidate_registry, venue_relays
from src.boundary.provenance import aggregate
from src.trace import hl_ledger, store
from tests.test_bridge_history import NOW, Reader, sample

S = "0x" + "83" * 20
RAW, DEBIT = sample()
A = DEBIT["wallet"]
B = RAW["meta"]["credit_ledger_owner"]
REF = RAW["ledger"][1]["hash"]
TS = RAW["ledger"][1]["time"] // 1000
OBS = 1791363738
SEEN = dict.fromkeys((A, B), "2026-09-10T17:38:18.311447+00:00")


def archive():
    return {B: {"account": B, "resolver": 3, "resolved_at": OBS,
                "entries": [{"ref": REF, "route": "bridge2", "ts": TS, "usd": 6999999.01}],
                "sources": [{"hop": 1, "entry": REF, "address": A, "chain": "arbitrum",
                             "route": "bridge2", "is_contract": False, "class": "unmeasured",
                             "first_ts": TS - 124, "last_ts": TS - 54, "usd": 6999999.01,
                             "count": 2, "unvalued": 0}]}}


def nominate(cache=None, *, seen=SEEN, now=NOW, anchors=None, blocked=()):
    return venue_relays.nominate(cache or archive(), seen, now=now, anchors=anchors or {S},
                                 blocked=blocked.__contains__)


def test_nomination_is_bounded_research_from_an_older_format():
    rows, stats = nominate()
    row, = rows
    assert row["payer"] == A and row["wallet"] == B and row["credit_ref"] == REF
    assert row["research_only"] and row["legacy"] and row["available_ts"] == OBS
    assert stats["multiple_payments"] == 1
    assert not nominate(now=OBS-1)[0]
    assert not nominate(seen={B: SEEN[B]})[0]
    assert not nominate(seen={**SEEN, A: "2027-01-01T00:00:00Z"})[0]
    assert not nominate(blocked={A})[0] and not nominate(blocked={B})[0]
    assert not nominate(anchors={A, B})[0]
    assert nominate(anchors={A}, blocked={A})[0][0]["payer_enrolled"]


@pytest.mark.parametrize("change", [
    {"first_ts": TS-3601}, {"last_ts": TS}, {"hop": 2}, {"route": "unit"},
    {"class": "exchange"}, {"class": "busy"}, {"is_contract": True}, {"address": B},
    {"unvalued": 1}, {"usd": 6100000}, {"usd": float("nan")}, {"chain": "ethereum"},
    {"count": 1}, {"context_only": True}, {"last_ts": None},
])
def test_singletons_services_bad_data_and_impossible_time_order_do_not_queue(change):
    data = archive()
    data[B]["sources"][0].update(change)
    assert not nominate(data)[0]


def test_conflicts_and_competing_payers_are_withheld():
    data = archive()
    data[B]["entries"].append({**data[B]["entries"][0], "usd": 6000000})
    assert not nominate(data)[0]
    data = archive()
    c = "0x" + "e6" * 20
    data[B]["sources"].append({**data[B]["sources"][0], "address": c})
    rows, coverage = nominate(data, seen={**SEEN, c: SEEN[A]})
    assert not rows and coverage["contested"] == 1
    assert not nominate(data)[0]  # A competing payer outside the observed venue still competes.


def test_current_records_require_two_material_payment_transactions():
    def tx(i, lag, usd):
        return {"from": A, "chain": "arbitrum", "usd": usd, "funding_usd": usd, "ts": TS - lag,
                "tx_hash": "0x" + str(i)*64, "log_index": 4, "from_is_contract": False}
    transfers = [tx(1, 124, 1000), tx(2, 54, 6998999.01), tx(3, 90000, 1_000_000)]
    summary, = aggregate(transfers, before=TS)
    assert summary["funding_first_ts"] == TS - 124
    data = archive()
    data[B]["resolver"] = 5
    data[B]["sources"][0].update(summary)
    lead, = nominate(data)[0]
    assert not lead["legacy"] and lead["payment_refs"] == summary["source_refs"]
    data[B]["sources"][0]["source_refs"] = [transfers[0]["tx_hash"]] * 2
    assert not nominate(data)[0]
    data[B]["sources"][0].pop("funding_usd")
    assert not nominate(data)[0]


def populate(root):
    store.save(root / "provenance/accounts", archive())
    (root / "newborn").mkdir()
    (root / "newborn/seen.json").write_text(json.dumps(SEEN))


def indexed():
    return {"hl": {"read_at": datetime.fromtimestamp(NOW - 60, UTC).isoformat(),
                   "read_ok": True, "deposits_indexed": True, "exits_indexed": True,
                   "circle_indexed": True}}


def ledgers(*, receiver=True):
    table = {A: indexed()}
    table[A]["hl"]["exit_history"] = hl_ledger.exits(RAW["ledger"][:1], A)
    if receiver:
        table[B] = indexed()
        table[B]["hl"]["bridge_deposits"] = hl_ledger.bridge_deposits(RAW["ledger"][1:])
    return table


def test_end_to_end_unenrolled_pair_reuses_the_idle_slot_and_never_casts_a_vote(tmp_path):
    populate(tmp_path)
    reader = Reader(RAW)
    def follow(d, *, blocked):
        return bridge_history.read(d, request=reader, blocked=blocked)
    def run(**cfg):
        return check_rotations.run(tmp_path, {"target_wallet": S, **cfg}, NOW, follow=follow)

    first = run()
    assert first["ledger_queue"] == [A] and not reader.requests
    assert first["venue_relays"][0]["status"] == "payer_ledger_pending"
    store.save(tmp_path / "trace/registry", ledgers(receiver=False))
    second = run()
    assert second["ledger_queue"] == [B] and not reader.requests
    store.save(tmp_path / "trace/registry", ledgers())
    proved = run()
    lead, = proved["venue_relays"]
    assert lead["status"] == "payment_verified" and lead["path"]["credit_status"] == "credited"
    assert lead["path"]["wallet"] == B and len(lead["path"]["payments"]) == 2
    assert not proved["bridge_routes"] and not proved["findings"] and not proved["ledger_queue"]
    assert not proved["registered"] and not candidate_registry.iter_candidates(tmp_path)
    assert len(reader.requests) == 4 and run()["venue_relays"] == proved["venue_relays"]
    assert len(reader.requests) == 4
    assert not run(casebook_rulings={A: {"verdict": "not_him"}})["venue_relays"]
    assert not run(known_service_addresses=[B])["venue_relays"]

    # An enrolled payer triggers an independent anchored replay before registration.
    registered = run(known_self_wallets=[A])
    assert not registered["venue_relays"] and len(reader.requests) == 8
    assert registered["registered"] == 1 and registered["bridge_routes"][0]["wallet"] == B


def test_missing_and_ambiguous_ledger_data_cannot_trigger_route_verification(tmp_path):
    populate(tmp_path)
    def refuse(*args, **kwargs):
        pytest.fail("a partial, conflicting or missing ledger cannot launch a read")
    def check(table):
        store.save(tmp_path / "trace/registry", table)
        return check_rotations.run(tmp_path, {"target_wallet": S}, NOW, follow=refuse)["venue_relays"][0]
    rows = ledgers()
    rows[A]["hl"]["incomplete"] = True
    assert check(rows)["status"] == "payer_ledger_pending"
    rows = ledgers()
    rows[A]["hl"]["exit_history"].clear()
    assert check(rows)["status"] == "no_matching_exit"
    rows = ledgers()
    exits = rows[A]["hl"]["exit_history"]
    exits.append({**deepcopy(exits[0]), "hash": "0x" + "b"*64})
    assert check(rows)["status"] == "contested_exit"
    rows = ledgers()
    rows[B]["hl"]["bridge_deposits"][0]["amount"] -= 1
    assert check(rows)["status"] == "credit_mismatch"


def test_prioritise_a_frozen_credit_match_when_the_payer_later_joins(tmp_path):
    populate(tmp_path)
    registry = ledgers()
    newer = {**registry[A]["hl"]["exit_history"][0], "ts": TS + 3000, "hash": "0x" + "7"*64}
    registry[A]["hl"]["exit_history"].append(newer)
    store.save(tmp_path / "trace/registry", registry)
    queried = []
    def follow(debit, *, blocked):
        queried.append(debit["hash"])
        return {"status": "unresolved", "routes": []}

    report = check_rotations.run(tmp_path, {"target_wallet": A}, NOW, follow=follow)
    assert not report["venue_relays"] and queried == [DEBIT["hash"]]


def test_live_anchored_check_keeps_priority_over_an_unlinked_relay(tmp_path):
    populate(tmp_path)
    registry = ledgers()
    registry[S] = indexed()
    registry[S]["hl"]["exit_history"] = [{**DEBIT, "hash": "0x" + "7"*64}]
    store.save(tmp_path / "trace/registry", registry)
    used = []
    def follow(debit, *, blocked):
        used.append(debit["wallet"])
        return {"status": "unresolved", "routes": []}
    result = check_rotations.run(tmp_path, {"target_wallet": S}, NOW, follow=follow)
    assert used == [S] and result["venue_relays"][0]["status"] == "route_pending"
    assert result["coverage"]["venue_relays"]["checks"]["attempted"] == 0


@pytest.mark.parametrize(("file", "obj"), [
    ("labels/inferred_deposits.json", {"addresses": {A: {}}}),
    ("deposit_sentinels/latest.json", {"sentinels": {B: {}}}),
    ("labels/code_cache.json", {f"arbitrum:{B}": True}),
    ("labels/address_activity.json", {f"arbitrum:{A}": {"txs": 99999999}}),
    ("roster/latest.json", {"wallets": [{"wallet": B, "tier": "INFRASTRUCTURE"}]}),
])
def test_suppress_infrastructure_discovered_since_the_original_read(tmp_path, file, obj):
    populate(tmp_path)
    path = tmp_path / file
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj))
    result = check_rotations.run(tmp_path, {"target_wallet": S}, NOW)
    assert not result["venue_relays"] and not result["ledger_queue"]
    assert result["coverage"]["venue_relays"]["status"] == "ok"


def test_two_deposits_cannot_share_an_exit_and_a_synthetic_path_cannot_verify():
    lead, = nominate()[0]
    records = ledgers()
    other = {**lead, "credit_ref": "0x" + "4"*64}
    assert venue_relays.plan([lead, other], records.get, NOW) == ([], [])
    assert lead["status"] == other["status"] == "contested_exit"
    lead["status"] = "route_pending"
    path = {"anchor": A, "wallet": B, "withdrawal": DEBIT, "deposit": {"hash": REF},
            "credit_status": "credited", "credit_ts": TS, "payments": [{"hash": "x"}, {"hash": "x"}]}
    venue_relays.attach_paths([lead], [path])
    assert lead["status"] == "route_mismatch" and "path" not in lead


def test_post_cut_witnesses_can_only_measure_a_frozen_list():
    from scripts.replay_venue_relays import challenge

    rows = nominate()[0]
    cache = {REF: {"request": {"type": "userNonFundingLedgerUpdates", "user": A,
                               "startTime": (TS-3600)*1000, "endTime": TS*1000},
                   "rows": 1, "exits": [DEBIT]}}
    before = deepcopy(rows)
    assert challenge(rows, cache)["matched"] == 1
    assert rows == before
    assert challenge(rows, {})["unread"] == 1
    for change in ({"rows": 2000}, {"request": {**cache[REF]["request"], "user": B}},
                   {"request": {**cache[REF]["request"], "endTime": (TS-30)*1000}}):
        assert challenge(rows, {REF: {**cache[REF], **change}})["unread"] == 1
    assert challenge(rows, {REF: {**cache[REF], "exits": []}})["no_match"] == 1
    assert challenge(rows, {REF: {**cache[REF], "exits": [DEBIT, {**DEBIT, "hash": "0x"+"8"*64}]}})["contested"] == 1


@pytest.mark.parametrize(("result", "status"), [
    ({"status": "unavailable", "error": "overloaded"}, "route_unavailable"),
    ({"status": "complete", "routes": []}, "route_mismatch"),
    ({"status": "unresolved", "reason": "no unique payout"}, "route_unresolved"),
])
def test_an_attempted_search_is_distinct_from_a_window_still_waiting(tmp_path, result, status):
    populate(tmp_path)
    store.save(tmp_path / "trace/registry", ledgers())
    def run(now):
        return check_rotations.run(tmp_path, {"target_wallet": S}, now,
                                   follow=lambda *a, **kw: result.copy())["venue_relays"][0]
    row = run(NOW)
    assert row["status"] == status and row["checked_at"] == NOW
    assert "path" not in row and run(NOW + 5)["status"] == status
    if status == "route_unavailable":
        assert row["retry_after"] == NOW + 3600


def test_a_mismatched_first_leg_on_circle_cannot_claim_a_payment():
    lead, = nominate()[0]
    lead.update(status="route_pending", exit=DEBIT)
    path = {"anchor": A, "wallet": B, "withdrawal": {**DEBIT, "ledger_hash": "0x" + "f"*64},
            "deposit": {"hash": REF}, "credit_status": "credited", "credit_ts": TS,
            "payments": [{"hash": "0x" + "b"*64}, {"hash": "0x" + "c"*64}]}
    venue_relays.attach_paths([lead], [path])
    assert lead["status"] != "payment_verified" and "path" not in lead
