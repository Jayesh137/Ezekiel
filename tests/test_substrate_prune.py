# tests/test_substrate_prune.py
"""Records held only because a definitive SERVICE was swept are pruned.

Measured 2026-12-08: 17.84M stored records, 8.86M of them on a service's side
alone (6.28M from one bot), swept before the walk knew they were services. The
graph step loaded 13 GB and outgrew its 20-minute cap. The rule keeps anything
that touches his world, anything a non-service swept wallet holds, and - the
deposit-inference case - a service record whose other side appears elsewhere.
"""

import gzip
import json

import pytest

from src.chain import prune

SVC, PERSON, HIS = "0x" + "5" * 40, "0x" + "6" * 40, "0x" + "4" * 40
STRANGER, DEPOSIT, PAYER = "0x" + "7" * 40, "0x" + "8" * 40, "0x" + "9" * 40


def _gz(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def _read(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def _rec(i, src, dst):
    return {"id": f"r{i}", "src": src, "dst": dst, "amount_usd": 10.0, "chain": "arbitrum"}


@pytest.fixture
def substrate(tmp_path):
    root = tmp_path / "transfers"
    sealed = root / "arbitrum" / "2026-11-01.jsonl.gz"
    _gz(sealed, [
        _rec(1, SVC, STRANGER),          # service-only, stranger seen nowhere else: pruned
        _rec(2, DEPOSIT, SVC),           # service-only, but the deposit address is anchored: kept
        _rec(3, SVC, HIS),               # touches his world: kept
        _rec(4, PERSON, "0x" + "b" * 40),  # a non-service swept wallet's record: kept
    ])
    open_day = root / "arbitrum" / "2026-12-08.json"
    open_day.write_text(json.dumps([_rec(5, PAYER, DEPOSIT), _rec(6, SVC, "0x" + "a" * 40)]))
    return root, sealed, open_day


def _plan(root):
    return prune.Plan(root=root, swept={SVC, PERSON, HIS}, services={SVC},
                      protected={HIS})


def test_service_only_records_go_and_everything_that_matters_stays(substrate):
    root, sealed, open_day = substrate
    report = prune.run(_plan(root))
    kept = {r["id"] for r in _read(sealed)}
    assert kept == {"r2", "r3", "r4"}
    assert report["records_pruned"] == 1 and report["files_rewritten"] == 1
    assert report["by_service"] == {SVC: 1}


def test_a_day_still_being_written_is_never_rewritten(substrate):
    root, _sealed, open_day = substrate
    before = open_day.read_text()
    prune.run(_plan(root))
    assert open_day.read_text() == before, "the open day was rewritten under another writer"


def test_a_day_held_in_both_encodings_is_left_alone(substrate):
    root, sealed, _open = substrate
    (sealed.parent / "2026-11-01.json").write_text(json.dumps([_rec(1, SVC, STRANGER)]))
    prune.run(_plan(root))
    assert {r["id"] for r in _read(sealed)} == {"r1", "r2", "r3", "r4"}


def test_an_unreadable_file_stops_the_prune_before_anything_is_rewritten(substrate):
    root, sealed, _open = substrate
    (root / "arbitrum" / "2026-11-02.jsonl.gz").write_bytes(b"not gzip")
    with pytest.raises(prune.PruneError):
        prune.run(_plan(root))
    assert {r["id"] for r in _read(sealed)} == {"r1", "r2", "r3", "r4"}


def test_a_dry_run_counts_and_writes_nothing(substrate):
    root, sealed, _open = substrate
    report = prune.run(_plan(root), dry_run=True)
    assert report["records_pruned"] == 1 and report["files_rewritten"] == 0
    assert len(_read(sealed)) == 4


def test_the_gate_reads_nothing_when_no_new_service_was_swept():
    assert prune.due({SVC}, {"services_pruned": [SVC], "last_run": "2099-01-01T00:00:00+00:00"}) is False
    assert prune.due({SVC, PERSON}, {"services_pruned": [SVC],
                                      "last_run": "2099-01-01T00:00:00+00:00"}) is True
    assert prune.due({SVC}, {}) is True
    assert prune.due({SVC}, {"services_pruned": [SVC], "last_run": "2000-01-01T00:00:00+00:00"}) is True


def test_every_wallet_of_his_world_is_protected_whatever_its_shape(tmp_path, monkeypatch):
    """watch_wallets entries are {"address", "why"} dicts, and a filter that kept
    only strings protected none of them; casebook suspects were not protected
    at all. A suspect funded from an exchange can sit in the substrate only on
    the hot wallet's side."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "prune_substrate", Path(__file__).resolve().parent.parent / "scripts" / "prune_substrate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    watched, suspect, lead = "0x" + "a" * 40, "0x" + "b" * 40, "0x" + "c" * 40
    bot = "0x" + "d" * 40
    (tmp_path / "casebook").mkdir()
    (tmp_path / "casebook" / "latest.json").write_text(json.dumps(
        {"cases": [{"address": suspect.upper().replace("0X", "0x")}, {"address": None},
                   # The casebook's own verdict that a case is a service (or a
                   # forgery) is not suspicion: 0xf70da978..., a bot with 6.28M
                   # records, sat there and the first dry run kept them all.
                   {"address": bot, "excluded": "service: global activity: 397,742 txs"}]}))
    (tmp_path / "roster").mkdir()
    (tmp_path / "roster" / "latest.json").write_text(json.dumps(
        {"wallets": [{"wallet": lead, "tier": "POSSIBLE"}]}))
    monkeypatch.setattr(mod.utils, "DATA_DIR", tmp_path)
    got, unreadable = mod.protected_addresses({
        "target_wallet": "0x" + "1" * 40,
        "known_self_wallets": ["0x" + "2" * 40],
        "watch_wallets": [{"address": watched.upper().replace("0X", "0x"), "why": "x"}, "0x" + "3" * 40]})
    assert {watched, suspect, lead, "0x" + "1" * 40, "0x" + "2" * 40, "0x" + "3" * 40} <= got
    assert "" not in got and None not in got
    assert bot not in got
    # The two files this test did not write are reported, so main() stops.
    assert sorted(unreadable) == ["deposit_sentinels/latest.json", "perimeter/latest.json"]
