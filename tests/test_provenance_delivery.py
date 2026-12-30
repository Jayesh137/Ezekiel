"""Do not let a large credit stand in for a weaker observed payment."""

import json

from src import alerts, roster
from src.boundary import hyperevm
from tests.test_roster_boundary import NEW, OUT, T


def test_roster_keeps_original_credit_and_source_reference_but_votes_by_observed_payment(tmp_path, monkeypatch):
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    (tmp_path.parent / "profile").mkdir(parents=True, exist_ok=True)
    (tmp_path.parent / "profile" / "backtest.json").write_text(json.dumps({"passed": False}))
    (tmp_path / "provenance").mkdir()
    row = {"kind": "provenance_touches_his_world", "severity": "CRITICAL", "vote": "transfer",
           "hop": 1, "role": "core", "member": T, "route": "bridge2", "usd": 1e6,
           "ts": 1_790_000_000, "entry_ref": "0xe", "source_refs": ["0xabc"], "partial": True}
    (tmp_path / "provenance" / "latest.json").write_text(json.dumps({"findings": [
        {**row, "account": NEW, "source_usd": 400}, {**row, "account": OUT, "source_usd": 2e5}]}))
    doc = roster.build_roster({"target_wallet": T, "known_self_wallets": []})
    rows = {w["wallet"]: w for w in doc["wallets"]}
    assert "transfer" not in rows[NEW]["vectors"] and "transfer" in rows[OUT]["vectors"]
    kept = rows[NEW]["evidence"]["boundary"][0]
    assert kept["source_refs"] == ["0xabc"] and kept["source_usd"] == 400 and kept["partial"]
    sent = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda *args: sent.append(args) or True)
    assert alerts.alert_provenance_hit({**row, "account": OUT, "source_usd": 2e5})
    body = sent[0][-1]
    assert all(x in body for x in ("$200,000", "$1,000,000", "0xabc", "0xe", "partial", "ownership"))


def test_sqd_keeps_log_identity_and_does_not_trust_query_filters():
    who, dest = ("0x" + "0" * 24 + x[2:] for x in (T, NEW))
    log = {"topics": [hyperevm.TOPIC_TRANSFER, who, dest], "address": hyperevm.USDC,
           "transactionHash": "0xabc", "data": hex(200_000 * 10**6), "logIndex": 0}
    mixed = [log, dict(log, logIndex=1), dict(log, logIndex=2, removed=True),
             dict(log, logIndex=3, topics=["0xdead", who, dest]),
             dict(log, logIndex=4, transactionHash=None)]
    rows = hyperevm._rows_of([{"header": {"timestamp": 100}, "logs": mixed}], NEW, dest, 1, 110)
    assert [(x["log_index"], x["funding_usd"]) for x in rows] == [(0, 200000), (1, 200000)]
