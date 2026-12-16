# tests/test_substrate_writers.py
"""A substrate file has ONE writer, or a push race takes records away.

Measured 2026-12-16. The close watch (concurrency group watch-data) and the
trace (data-commit) both appended to `data/transfers/<chain>/<day>.json`. The
watch stored 383 of 0xffbd3e51's Arbitrum records on 2026-12-12 (commit
4580aea), among them the $6,998,999 payment that names his live account
0x091159a8. The trace had checked out the file before that, appended its own,
and on push rebased with `-X theirs`: the conflicting tail of the file came
from the trace's side whole, so the watch's records were gone (395355e), while
the watch's cursor lines, elsewhere in the cursor file, merged cleanly. The
history read as swept, and nothing ever read it again.

A writer outside data-commit now names its own files (`<day>.<writer>.json`),
and a data-commit job rewrites them only once that writer can no longer be
appending (`collect.rewritable`).
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from src.chain import collect


@pytest.fixture
def chain_dir(tmp_path, monkeypatch):
    root = tmp_path / "transfers"
    (root / "arbitrum").mkdir(parents=True)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", root)
    monkeypatch.delenv(collect.WRITER_ENV, raising=False)
    collect._FILE_CACHE.clear()
    return root / "arbitrum"


def _records(n, start=0):
    return [{"id": f"arbitrum:0x{i:064x}:erc20:0", "src": "0xa", "dst": "0xb",
             "asset": "USDC", "amount_usd": 1.0, "spam": False, "pad": "x" * 600}
            for i in range(start, start + n)]


def _names(directory):
    return sorted(p.name for p in directory.iterdir())


def _stored(directory):
    out = []
    for path in collect.substrate_files(directory):
        out.extend(collect.read_records(path))
    return out


@pytest.mark.parametrize("name, parsed", [
    ("2026-12-12.json", ("2026-12-12", None, 1)),
    ("2026-12-12.p5.json", ("2026-12-12", None, 5)),
    ("2026-12-12.p5.jsonl.gz", ("2026-12-12", None, 5)),
    ("2026-12-16.watch.json", ("2026-12-16", "watch", 1)),
    ("2026-12-16.watch.p2.json", ("2026-12-16", "watch", 2)),
    ("2026-12-16.watch.p2.jsonl.gz", ("2026-12-16", "watch", 2)),
    ("latest.json", None),
    ("2026-12-16.a.b.json", None),
    ("health.json", None),
])
def test_a_day_file_name_names_its_day_writer_and_shard(name, parsed):
    assert collect.parse_substrate_name(name) == parsed


def test_a_named_writer_appends_to_its_own_file_only(chain_dir):
    collect.append_transfer_records(str(chain_dir), _records(3), writer="watch")

    assert _names(chain_dir) == [f"{collect.today_str()}.watch.json"]


def test_the_workflow_environment_names_the_writer(chain_dir, monkeypatch):
    """watch.yml sets SUBSTRATE_WRITER once; every sweep in the job obeys it."""
    monkeypatch.setenv(collect.WRITER_ENV, "watch")

    collect.append_transfer_records(str(chain_dir), _records(3))

    assert _names(chain_dir) == [f"{collect.today_str()}.watch.json"]


def test_data_commit_keeps_its_own_file(chain_dir):
    collect.append_transfer_records(str(chain_dir), _records(3))

    assert _names(chain_dir) == [f"{collect.today_str()}.json"]


def test_a_transfer_one_writer_holds_today_is_not_stored_again(chain_dir):
    """Dedupe reads every writer's files for the day; writes only its own."""
    collect.append_transfer_records(str(chain_dir), _records(5), writer="watch")
    written = collect.append_transfer_records(str(chain_dir), _records(8))

    assert written == 3
    assert len(_stored(chain_dir)) == 8
    own = json.loads((chain_dir / f"{collect.today_str()}.json").read_text())
    assert [r["id"] for r in own] == [r["id"] for r in _records(3, start=5)]


def test_a_named_writer_shards_under_its_own_name(chain_dir, monkeypatch):
    monkeypatch.setattr(collect, "SHARD_MAX_BYTES", 50_000)

    collect.append_transfer_records(str(chain_dir), _records(300), writer="watch")

    day = collect.today_str()
    names = _names(chain_dir)
    assert names[0] == f"{day}.watch.json"
    assert all(n.startswith(f"{day}.watch") for n in names)
    assert any(n.startswith(f"{day}.watch.p") for n in names)
    assert len(_stored(chain_dir)) == 300


def test_each_writer_s_shards_are_read_back(chain_dir, monkeypatch):
    monkeypatch.setattr(collect, "SHARD_MAX_BYTES", 50_000)
    collect.append_transfer_records(str(chain_dir), _records(200), writer="watch")
    collect.append_transfer_records(str(chain_dir), _records(200, start=200))
    collect._FILE_CACHE.clear()

    assert len(_stored(chain_dir)) == 400
    assert len(collect.records_for("0xb")) == 400


@pytest.mark.parametrize("bad", ["p2", "Watch!", "a.b", "2026"])
def test_a_writer_name_that_would_read_as_a_shard_or_a_day_is_refused(bad):
    with pytest.raises(ValueError):
        collect.substrate_writer(bad)


def test_data_commit_s_own_days_are_always_rewritable():
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert collect.rewritable(f"/x/{today}.json")
    assert collect.rewritable(f"/x/{today}.p3.json")


def test_a_named_writer_s_day_waits_out_its_grace():
    """A watch run that began before midnight may still push to yesterday."""
    day = "2026-12-15"
    midnight = datetime(2026, 12, 16, tzinfo=UTC)
    path = f"/x/{day}.watch.json"

    assert not collect.rewritable(path, now=midnight - timedelta(hours=3))
    assert not collect.rewritable(path, now=midnight + timedelta(minutes=30))
    assert collect.rewritable(
        path, now=midnight + timedelta(seconds=collect.WRITER_GRACE_SECONDS))


def test_compaction_leaves_a_named_writer_s_open_day_alone(tmp_path, monkeypatch):
    import scripts.compact_data as cd

    root = tmp_path / "transfers"
    (root / "arbitrum").mkdir(parents=True)
    monkeypatch.setattr(cd, "DATA_DIR", tmp_path)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", root)
    today = collect.today_str()
    old = "2026-09-10"
    for name in (f"{today}.watch.json", f"{old}.watch.json", f"{old}.json"):
        (root / "arbitrum" / name).write_text(json.dumps(_records(2)))

    cd.compact_transfers(dry_run=False)

    names = _names(root / "arbitrum")
    assert f"{today}.watch.json" in names
    assert f"{old}.watch.jsonl.gz" in names and f"{old}.jsonl.gz" in names
    assert len(_stored(root / "arbitrum")) == 6     # three files, nothing lost in the roll


def test_reprice_skips_a_named_writer_s_open_day(tmp_path, monkeypatch):
    from src.chain import reprice

    root = tmp_path / "transfers"
    (root / "arbitrum").mkdir(parents=True)
    rec = {"id": "arbitrum:0x1:erc20:0", "src": "0xa", "dst": "0xb", "asset": "WETH",
           "amount": 1.0, "amount_usd": None, "value_basis": "price_unavailable",
           "timestamp": "2026-12-16T00:00:00+00:00", "spam": False}
    today = collect.today_str()
    path = root / "arbitrum" / f"{today}.watch.json"
    path.write_text(json.dumps([rec]))
    before = path.read_text()

    health = reprice.reprice_stored_records(lambda s, d: 3000.0, root=root)

    assert path.read_text() == before
    assert health["files_deferred"] == 1


def test_reprice_still_rewrites_data_commit_s_own_day(tmp_path):
    """The deferral is for another group's open day, nothing else."""
    from src.chain import reprice

    root = tmp_path / "transfers"
    (root / "arbitrum").mkdir(parents=True)
    rec = {"id": "arbitrum:0x1:erc20:0", "src": "0xa", "dst": "0xb", "asset": "WETH",
           "amount": 1.0, "amount_usd": None, "value_basis": "price_unavailable",
           "timestamp": "2026-12-16T00:00:00+00:00", "spam": False}
    path = root / "arbitrum" / f"{collect.today_str()}.json"
    path.write_text(json.dumps([rec]))

    health = reprice.reprice_stored_records(lambda s, d: 3000.0, root=root)

    assert health["files_deferred"] == 0
    assert health["examined"] == 1


# Scripts that sweep a wallet into data/transfers (callers of sweep_wallet).
SWEEPERS = ("check_watchlist.py", "backfill_transfers.py", "run_trace_engine.py",
            "transfer_graph.py", "src/tracer.py")


def test_every_workflow_outside_data_commit_that_sweeps_names_its_writer():
    """The guard the bug needed: a new job in another concurrency group that
    sweeps would write data-commit's `<day>.json` again, and lose to the race."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / ".github" / "workflows"
    checked = 0
    for path in sorted(root.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        runs = [line for line in text.splitlines()
                if not line.lstrip().startswith("#") and any(s in line for s in SWEEPERS)]
        if not runs:
            continue
        groups = set(re.findall(r"^\s*group:\s*([\w-]+)", text, re.M))
        if groups <= {"data-commit"}:
            continue
        checked += 1
        assert re.search(r"^\s*SUBSTRATE_WRITER:\s*[a-z][a-z0-9_]*\s*$", text, re.M), (
            f"{path.name} sweeps outside data-commit without SUBSTRATE_WRITER")
    assert checked >= 1      # watch.yml, at least: the guard is live


def test_a_reset_holds_back_only_the_swept_wallets_records(tmp_path):
    """The recovery re-reads lost history from block 0; it must not re-store
    what survived, and must not pay for the whole substrate's ids to know it."""
    import gzip

    from scripts.backfill_transfers import held_ids_touching

    root = tmp_path / "transfers"
    (root / "arbitrum").mkdir(parents=True)
    mine = "0xffbd3e51ae0e2c4407434e157965c064f2a11628"
    rows = [{"id": "a:1", "src": mine, "dst": "0xb"},
            {"id": "a:2", "src": "0xc", "dst": mine},
            {"id": "a:3", "src": "0xc", "dst": "0xd"}]
    (root / "arbitrum" / "2026-12-12.json").write_text(json.dumps(rows[:2]))
    with gzip.open(root / "arbitrum" / "2026-12-11.watch.jsonl.gz", "wt") as gz:
        for r in rows[1:]:
            gz.write(json.dumps(r) + "\n")

    assert held_ids_touching([mine.upper().replace("0X", "0x")], root=root) == {"a:1", "a:2"}
    assert held_ids_touching([], root=root) == set()
