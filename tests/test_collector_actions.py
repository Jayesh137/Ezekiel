"""The collector's action step: what pages, and what is a wallet's past."""

import json

import pytest

import src.collector as collector
import src.hl_actions as ha

T = "0x45d26f28196d226497130c4bac709d808fed4029"
NEWW = "0x" + "5" * 40
OUT = "0x" + "7" * 40


def _row(h, t, user):
    return {"hash": h, "time": t, "user": user,
            "action": {"type": "usdSend", "destination": OUT, "amount": "5000"}}


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(ha, "ACTIONS_DIR", tmp_path / "actions")
    sent = []
    monkeypatch.setattr("src.alerts.alert_foreign_destination",
                        lambda wallet, kind, dest, *a, **k: sent.append((wallet, dest)) or True)
    monkeypatch.setattr("time.sleep", lambda s: None)

    def go(config, windows):
        monkeypatch.setattr(collector, "load_config", lambda: config)
        monkeypatch.setattr(ha, "fetch_actions", lambda w: (windows.get(w, []), None))
        collector.collect_actions()
        return json.loads((tmp_path / "actions" / "latest.json").read_text())
    return go, sent


def test_a_wallet_new_to_the_cluster_brings_a_baseline_then_pages(run):
    go, sent = run
    go({"target_wallet": T, "known_self_wallets": []}, {T: []})
    go({"target_wallet": T, "known_self_wallets": [NEWW]}, {NEWW: [_row("0xold", 1, NEWW)]})
    assert sent == []
    go({"target_wallet": T, "known_self_wallets": [NEWW]},
       {NEWW: [_row("0xold", 1, NEWW), _row("0xnew", 2, NEWW)]})
    assert sent == [(NEWW, OUT)]


def test_a_wallet_read_every_run_with_nothing_stored_pages_its_first_action(run):
    go, sent = run
    go({"target_wallet": T, "known_self_wallets": [NEWW]}, {})
    go({"target_wallet": T, "known_self_wallets": [NEWW]}, {NEWW: [_row("0xa", 5, NEWW)]})
    assert sent == [(NEWW, OUT)]


def test_a_failed_read_does_not_make_the_next_window_a_baseline(run, monkeypatch):
    go, sent = run
    go({"target_wallet": T, "known_self_wallets": []}, {})
    monkeypatch.setattr(ha, "fetch_actions", lambda w: ([], "explorer 500"))
    monkeypatch.setattr(collector, "load_config", lambda: {"target_wallet": T, "known_self_wallets": []})
    collector.collect_actions()
    go({"target_wallet": T, "known_self_wallets": []}, {T: [_row("0xa", 5, T)]})
    assert sent == [(T, OUT)]


def test_actions_before_a_him_ruling_are_its_past(run):
    go, sent = run
    cfg = {"target_wallet": T, "known_self_wallets": [NEWW],
           "casebook_rulings": {NEWW: {"verdict": "him", "at": "1970-01-01T00:00:10+00:00"}}}
    go({"target_wallet": T, "known_self_wallets": [NEWW]}, {})
    go(cfg, {NEWW: [_row("0xold", 9_000, NEWW), _row("0xnew", 11_000, NEWW)]})
    assert sent == [(NEWW, OUT)]
