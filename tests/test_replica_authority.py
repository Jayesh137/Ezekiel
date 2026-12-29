"""Authority evidence replay controls. No network or operational writes."""

import json
from datetime import UTC, datetime

import pytest

from src import replica_sweep
from src.replica_authority import review

A, B, X, Y, ZERO = ("0x" + c * 40 for c in "12ab0")
T = 1_700_000_000_000


def action(n, agent=X, *, wallet=A, name=None, status="ok", block=None, index=1):
    payload = {"type": "approveAgent", "hyperliquidChain": "Mainnet", "agentAddress": agent,
               "agentName": name, "nonce": T + n}
    raw = {"user": wallet, "action": payload, "status": status, "time": T + n,
           "block": block or n, "index": index, "nonce": T + n, "vault_address": None}
    return replica_sweep.by_wallet([raw])[wallet][0]


def explorer(row, number=99):
    return {**row, "hash": f"0x{number:064x}", "replica_status": None}


def audit(*rows, end=T + 100, **kwargs):
    histories = {w: [r for r in rows if r["user"] == w] for w in (A, B)}
    return review(histories, anchors={A}, as_of_ms=end, **kwargs)


def test_unknown_replica_status_and_failed_retry_cannot_revoke_or_approve():
    a = action(1)
    assert a["replica_status"] == "ok"
    legacy = action(2, Y)
    legacy.pop("replica_status")
    d = audit(a, legacy, action(3, Y, status=None), action(4, X, status="err"))
    assert len(d["intervals"]) == 1
    assert d["intervals"][0]["end_ms"] is None
    assert d["rejected"] == {"unknown_status": 2, "failed": 1}


def test_slot_expiry_replacement_and_zero_clear_are_distinct_and_bounded():
    d = audit(action(1), action(2, Y, name=f"bot valid_until {T+5}"),
              action(3, Y), action(4, ZERO), action(9, X, name="bot"))
    rows = {r["start_ms"] - T: r for r in d["intervals"]}
    assert set(rows) == {1, 2, 3, 9}
    assert rows[1]["end_ms"] == T + 3 and rows[1]["end_reason"] == "slot_replaced"
    assert rows[2]["slot"] == "bot" and rows[2]["end_ms"] == T + 5
    assert rows[2]["end_reason"] == "expiry"
    assert rows[3]["end_reason"] == "zero_address_replacement"
    assert rows[9]["end_ms"] is None
    assert rows[1]["end_ref"] == "replica:3:1"


def test_future_actions_and_readings_cannot_change_previous_event_cut():
    row = action(1)
    later = action(9, Y)
    future_role = {X: {"read_ok": True, "checked_ms": T + 5, "role": "missing"}}
    assert audit(row, later, end=T+4, owner_readings=future_role) == audit(row, end=T+4)


def test_cross_source_duplicate_retains_both_witnesses_and_conflicts_are_quarantined():
    a = action(1)
    d = audit(a, a, explorer(a))
    assert len(d["intervals"]) == 1
    assert set(d["intervals"][0]["refs"]) == {a["hash"], explorer(a)["hash"]}
    for bad in [action(1, Y), explorer(action(1, Y)), {**a, "error": "error"}]:
        conflict = audit(a, bad)
        assert conflict["conflicts"]
        assert not conflict["intervals"]


def test_same_block_requires_position_for_two_approvals_of_one_slot():
    row = action(1, X)
    other = action(2, Y, block=1, index=2)
    other["time"] = row["time"]
    d = audit(other, row)
    first, last = sorted(d["intervals"], key=lambda r: r["start_ref"])
    assert first["end_ms"] == row["time"] and last["end_ms"] is None
    assert not audit(row, explorer(other))["intervals"]
    assert len(audit(row, explorer(action(2, Y, block=1, name="else")))["intervals"]) == 2


@pytest.mark.parametrize("name", ["bot valid_until nope", "bot valid_until 42",
                                  f"bot valid_until {T+181*86400000}", 7])
def test_bad_expiry_cannot_become_a_permanent_slot(name):
    assert not audit(action(1, name=name))["intervals"]


def test_permissions_record_reuse_after_replacement_without_claiming_overlap():
    d = audit(action(1), action(5, Y), action(8, X, wallet=B))
    [lead] = d["review"]
    assert lead["authority"] == X and lead["accounts"] == [A, B]
    assert lead["confirms_owner"] is False and lead["overlap"] == "unproven"
    assert not audit(action(1), action(2, Y, wallet=B))["review"]


def test_role_is_a_dated_point_and_matching_frontend_expiry_is_recorded():
    stamp = datetime.fromtimestamp((T+4)/1000, UTC).isoformat()
    identities = {A: {"read_ok": True, "agent_address": X, "checked_at": stamp,
                      "agent_valid_until": T+80}}
    row = audit(action(1), identities=identities)["intervals"][0]
    assert row["end_ms"] == T+80 and row["end_reason"] == "frontend_expiry"
    role = {X: {"read_ok": True, "checked_ms": T+6, "role": "agent", "owner": B}}
    doc = audit(action(1), identities=identities, owner_readings=role)
    assert doc["intervals"][0]["end_ms"] == T+6
    assert doc["review"][0]["accounts"] == [A, B]
    role[X]["read_ok"] = False
    doc = audit(action(1), owner_readings=role)
    assert not doc["review"] and doc["intervals"][0]["end_ms"] is None


def test_unbound_actions_and_testnet_are_rejected():
    row = action(1)
    for invalid in [{**row, "hash": "replica:99:1"}, {**row, "destination": Y},
                    {**row, "nonce": T+8}, {**row, "user": B}, {**row, "vault_address": Y},
                    {**row, "action": {**row["action"], "hyperliquidChain": "Testnet"}}]:
        assert not review({A: [invalid]}, anchors={A}, as_of_ms=T+100)["intervals"]


def test_multisig_policy_threshold_rotation_and_reversion():
    def change(n, value):
        row = action(n)
        payload = {"type": "convertToMultiSigUser", "hyperliquidChain": "Mainnet",
                   "nonce": T+n, "signers": json.dumps(value)}
        if value is None:
            row["user"] = B
            payload = {"type": "multiSig", "signatures": [{"r": "placeholder"}],
                       "payload": {"multiSigUser": A, "outerSigner": B, "action": payload}}
        return {**row, "type": payload["type"], "action": payload}

    data = audit(change(1, {"authorizedUsers": [X, Y], "threshold": 2}),
                 change(3, {"authorizedUsers": [Y], "threshold": 2}), change(5, None))
    assert len(data["intervals"]) == 2
    assert {r["authority"] for r in data["intervals"]} == {X, Y}
    assert all(r["threshold"] == 2 and r["end_reason"] == "multisig_cleared"
               and r["end_ms"] == T+5 for r in data["intervals"])
