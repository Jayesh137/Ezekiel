# tests/test_solana_watch.py
from src import solana_watch as sw

ADDR = "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv"


def test_new_since_stops_at_the_last_seen_signature():
    rows = [{"signature": "s3"}, {"signature": "s2"}, {"signature": "s1"}]
    assert [r["signature"] for r in sw.new_since(rows, "s1")] == ["s3", "s2"]
    assert sw.new_since(rows, "s3") == []
    assert [r["signature"] for r in sw.new_since(rows, None)] == ["s3", "s2", "s1"]


def test_report_names_failures_and_first_runs():
    addresses = {ADDR: {"role": "cluster", "provenance": "cctp"}, "other": {"role": "lead"}}
    readings = {ADDR: ([{"signature": "s9", "blockTime": 1787280924},
                        {"signature": "s8", "blockTime": 1787280853}], None),
                "other": ([], "timeout")}
    report = sw.build_report(addresses, readings, {ADDR: "s8"})
    by = {w["address"]: w for w in report["wallets"]}
    assert by[ADDR]["new_signatures"] == ["s9"] and by[ADDR]["first_run"] is False
    assert by[ADDR]["last_activity"].startswith("2026-08-21")
    assert by["other"]["read_ok"] is False and by["other"]["new_signatures"] == []


def test_fetch_reports_rpc_errors():
    class R:
        def json(self):
            return {"jsonrpc": "2.0", "error": {"code": -32005, "message": "rate limited"}}

    rows, err = sw.fetch_signatures(ADDR, post=lambda *a, **k: R(), sleep=lambda s: None)
    assert rows == [] and "rate limited" in err


# --- 2026-12-09: every new transaction decoded and judged ---------------------

import json  # noqa: E402
from pathlib import Path  # noqa: E402

OWNER = "3ZhLGSCbnm1jsgfviS8fXmdzD1Z55MduG38Rgy6y9G9s"
P160F = "0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b"
OUTSIDE = "0x" + "ab" * 20
HIS = {OWNER, ADDR}


def _judge(row, role="cluster", seen_payees=(), seen_payers=(), his_evm=(), cluster=()):
    return sw.judge(row, role=role, seen_payees=set(seen_payees), seen_payers=set(seen_payers),
                    his_evm=set(his_evm), his_raw=set(), cluster=set(cluster), his=HIS)


def test_the_token_accounts_owner_is_his_key_and_a_lead_is_not():
    keys, accounts = sw.his_keys({
        ADDR: {"role": "cluster", "kind": "token_account", "owner": OWNER},
        "Legacy111111111111111111111111111111111111": {"role": "cluster"},
        "Lead1111111111111111111111111111111111111": {"role": "lead"}})
    assert keys == {OWNER, "Legacy111111111111111111111111111111111111"}
    assert accounts == {ADDR}


def test_an_outside_circle_payer_is_a_finding_and_p160f_is_not_once_ruled():
    row = {"signature": "s", "circle_in": [{"payer": P160F, "payer_kind": "evm",
                                            "source_domain": 0, "amount_usd": 999_999.0}]}
    [f] = _judge(row)
    assert f["kind"] == sw.KIND_CIRCLE_IN_OUTSIDE and f["severity"] == "HIGH"
    assert _judge(row, his_evm={P160F}) == []


def test_circle_money_out_to_an_outside_address_or_account_is_critical():
    to_outside = {"signature": "s", "circle_out": [{"recipient": OUTSIDE, "recipient_kind": "evm",
                                                    "destination_domain": 3, "hl_account": None}]}
    assert [f["severity"] for f in _judge(to_outside)] == ["CRITICAL"]
    assert _judge(to_outside, his_evm={OUTSIDE}) == []
    hook = {"signature": "s", "circle_out": [{"recipient": "0x" + "cd" * 20, "recipient_kind": "evm",
                                              "destination_domain": 19, "hl_account": OUTSIDE}]}
    assert [f["kind"] for f in _judge(hook, his_evm={"0x" + "cd" * 20})] == [sw.KIND_CIRCLE_OUT_OUTSIDE]
    assert _judge(hook, his_evm={"0x" + "cd" * 20}, cluster={OUTSIDE}) == []


def test_a_new_person_paid_alerts_once_seen_or_small_or_spam_does_not():
    def paid(to, asset, amount):
        return {"signature": "s", "he_paid": [{"to": to, "asset": asset, "amount": amount}]}
    assert [f["kind"] for f in _judge(paid("New1", "USDC", 5_000.0))] == [sw.KIND_NEW_PAYEE]
    assert _judge(paid("New1", "USDC", 5_000.0), seen_payees={"New1"}) == []
    assert _judge(paid("New1", "USDC", 999.0)) == []
    assert _judge(paid("New1", "SOL", 4.9)) == []
    assert _judge(paid("New1", "SOL", 5.0)) != []
    assert _judge(paid("New1", "4sQEY47g5xtxsphtKCEwewUEaYEZumGxmZkd7vBVaM6j", 8_000_000.0)) == [], (
        "a token is its contract: 'CoinEx USDC' spam carries no value")


def test_a_new_payer_alerts_and_a_lead_only_alerts_when_it_bridges():
    row = {"signature": "s", "paid_him": [{"authority": "New2", "asset": "USDT", "amount": 50_000.0}]}
    assert [f["kind"] for f in _judge(row)] == [sw.KIND_NEW_PAYER]
    assert _judge(row, role="lead") == []
    bridge = {"signature": "s", "circle_out": [{"recipient": "0x" + "cd" * 20, "recipient_kind": "evm",
                                                "destination_domain": 19, "hl_account": OUTSIDE}]}
    assert [(f["kind"], f["severity"]) for f in _judge(bridge, role="lead")] == [
        (sw.KIND_LEAD_BRIDGED, "HIGH")]


def test_the_summary_keeps_dollars_and_asset_units_apart():
    rows = [{"block_time": 1, "circle_in": [{"payer": P160F, "source_domain": 0, "amount_usd": 2.0}],
             "he_paid": [{"to": "X", "asset": "SOL", "amount": 159.0}]},
            {"block_time": 2, "circle_in": [{"payer": P160F, "source_domain": 0, "amount_usd": 3.0}]}]
    s = sw.summarise(rows)
    assert s["circle_in"][0]["usd"] == 5.0 and s["circle_in"][0]["count"] == 2
    assert s["payees"][0] == {"address": "X", "asset": "SOL", "count": 1, "amount": 159.0,
                              "first": 1, "last": 1}


def test_a_watch_run_decodes_new_transactions_and_alerts_on_an_outside_payer(monkeypatch, tmp_path):
    """The whole path, offline: P160F's real Circle payment arrives as a new
    signature on the token account; P160F outside his world pages, inside it
    does not; a baseline run decodes nothing."""
    import scripts.check_solana as cs
    from scripts import check_deposit_sentinels
    from src import alerts

    fixture = json.loads((Path(__file__).parent / "fixtures" / "solana_circle_in_p160f.json").read_text())
    sig = fixture["transaction"]["signatures"][0]
    labels = {ADDR: {"role": "cluster", "kind": "token_account", "owner": OWNER},
              OWNER: {"role": "cluster", "kind": "wallet"}}
    monkeypatch.setattr(sw, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(sw, "load_addresses", lambda path=None: labels)
    monkeypatch.setattr(cs, "PACE_SECONDS", 0)
    newest = {"value": "old"}

    def fake_rpc(method, params, hosts, **kw):
        if method == "getSignaturesForAddress":
            address, options = params
            if address == ADDR and newest["value"] != options.get("until"):
                return [{"signature": newest["value"], "blockTime": fixture["blockTime"]}], None
            return [], None
        return fixture, None

    monkeypatch.setattr(sw, "rpc", fake_rpc)
    monkeypatch.setattr(check_deposit_sentinels, "hl_state", lambda a, post=None: {"read_ok": True,
                                                                                    "account_value": 0})
    fired = []
    monkeypatch.setattr(alerts, "alert_solana_flow", lambda row, level, state: fired.append((row["kind"], level)) or True)
    monkeypatch.setattr(alerts, "send_notice", lambda *a, **k: [])
    worlds = {"evm": set()}
    monkeypatch.setattr(cs, "his_world", lambda: (worlds["evm"], set(), set()))

    cs.run()                                   # first run: baseline, nothing decoded
    assert fired == []
    newest["value"] = sig
    cs.run()
    assert fired == [(sw.KIND_CIRCLE_IN_OUTSIDE, "HIGH")]
    saved = json.loads((tmp_path / "latest.json").read_text())
    assert saved["history"][0]["circle_in"][0]["payer"] == P160F
    assert P160F in saved["seen_payers"]


def test_a_reading_older_than_the_backfill_starts_from_the_seed(monkeypatch, tmp_path):
    """The old watch, or a run of it in flight at the merge, writes a reading
    with none of the decoded state. The new watch must start from the committed
    backfill seed instead of from nothing (history lost, every old counterparty
    announced as new)."""
    import scripts.check_solana as cs

    monkeypatch.setattr(sw, "WATCH_DIR", tmp_path)
    assert cs._previous() == {}                                  # nothing stored at all
    old = {"computed_at": "2026-12-09T21:00:00+00:00",
           "wallets": [{"address": ADDR, "last_signature": "newer"}]}
    (tmp_path / "latest.json").write_text(json.dumps(old))
    assert cs._previous() == old                                 # no seed: the reading as it is
    seed = {"backfilled_at": "2026-12-09T20:24:49+00:00", "history": [{"signature": "s"}],
            "seen_payers": [P160F], "wallets": [{"address": ADDR, "last_signature": "seeded"}]}
    (tmp_path / cs.SEED_NAME).write_text(json.dumps(seed))
    assert cs._previous() == seed                                # the old-format reading gives way
    new = {**seed, "backfilled_at": seed["backfilled_at"], "history": [], "computed_at": "later"}
    (tmp_path / "latest.json").write_text(json.dumps(new))
    assert cs._previous() == new                                 # a reading that carries the backfill wins
    (tmp_path / "latest.json").write_text("{not json")
    assert cs._previous() == seed                                # a torn reading falls back to the seed
