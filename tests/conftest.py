# tests/conftest.py
"""No test may write into the real data/ directory.

This exists because a test suite quietly wrote production state and it was
committed. src/alerts.py records every send attempt to data/alerts/latest.json
so the dashboard can show an ALERTING IS DOWN banner. Ten existing tests
exercise send_alert without redirecting DATA_DIR, so running the suite filled
that file with fixture rows — subjects "s", "s1", "first" — and it reached a
commit. Pushed, the dashboard would have announced "ALERTING IS DOWN, 4 alerts
not delivered" on the strength of unit-test data.

A false alarm from the alerting-health monitor is worse than no monitor, so the
guard is global rather than per-test: an eleventh test that forgets is otherwise
inevitable. The same class of leak had already happened once with the cursor
files in data/state/ — a warning this file carried before src/chain/collect.py
existed to make it literal: it writes data/state/transfer_cursors.json,
data/transfers_spam/latest.json and the whole data/transfers/ tree, none of
which utils.DATA_DIR patching alone protects, since collect.py derives its own
TRANSFERS_DIR/SPAM_DIR/CURSOR_PATH from DATA_DIR once at import time — a test
that forgets to patch those three module globals directly writes straight
through to the real paths regardless of what utils.DATA_DIR is set to.

Tests that need their own data dir still patch it themselves; an explicit
monkeypatch inside a test applies after this fixture and wins.
"""

import os
from pathlib import Path

import pytest

from src import alerts, utils

REAL_DATA_DIR = utils.DATA_DIR

# label -> real path a leaking test must never touch.
_PROBES = {
    "alert-delivery state": REAL_DATA_DIR / "alerts" / "latest.json",
    # The per-run delivery shards, which are the DURABLE record since
    # 2026-09-12 — latest.json is only a cache derived from them. A leaked
    # fixture shard would therefore survive being recomputed, where a leak into
    # latest.json alone is overwritten by the next real run.
    "alert-delivery shards": REAL_DATA_DIR / "alerts" / "runs",
    "sweep cursor state": REAL_DATA_DIR / "state" / "transfer_cursors.json",
    # src/tracer.py's incremental gate. A test that reaches trace_fund_flow
    # without repointing tracer.DATA_DIR would mark production records as
    # already-traced, and a real fund movement would then never alert.
    "the tracer's already-traced marker": REAL_DATA_DIR / "state" / "traced_outbound.json",
    "the spam rollup": REAL_DATA_DIR / "transfers_spam" / "latest.json",
    "collected transfer records": REAL_DATA_DIR / "transfers",
    # transfer_graph.label_contracts' bytecode cache. Asked once per address
    # ever, so a wrong entry written by a test is permanent.
    "the bytecode cache": REAL_DATA_DIR / "labels" / "code_cache.json",
    # src/chain/prices.py's CoinGecko cache (assets.PriceCache). A test that
    # forgets to redirect this writes a wrong price -- or a wrongly-permanent
    # None, see prices._BudgetExhausted's docstring -- straight into the file
    # every run reads first, for a symbol/date pair that is never re-fetched.
    "the price cache": REAL_DATA_DIR / "prices",
    # src/cctp_feed.py's incremental pool of Circle deposits. A test that
    # reaches the real feed walks thirty days of a live ledger and writes the
    # result here; it happened once (2026-09-12, 1.3MB) before this probe.
    "the Circle deposit pool": REAL_DATA_DIR / "correlations" / "cctp_pool.json",
    # chain/activity.ActivityCache: whole-chain transaction counts that decide
    # what is infrastructure (rule 9). A reading written by a test is a
    # fabricated measurement the roster then trusts for 30 days, and one taken
    # live from a test is a network call. A live reading of the target's first
    # funder appeared in this file during a local test session on 2026-09-16.
    "the whole-chain activity cache": REAL_DATA_DIR / "labels" / "address_activity.json",
    # linkage.FIRST_FUNDER_PATH: permanent facts, cached forever once written.
    "the first-funder cache": REAL_DATA_DIR / "labels" / "first_funders.json",
    'the discovery database': REAL_DATA_DIR / '.local' / 'discovery.sqlite3',
}

# Trees whose every writer writes atomically — a temp file in the target's own
# directory, then os.replace — or deletes. Each such write changes that
# directory's mtime, so a signature over the directories alone catches it, at a
# fraction of a full file walk's cost. Measured 2026-10-07: walking every file of
# the candidate study tree took 164 ms, twice per test (~15 of the local suite's
# 30 minutes, +3 minutes in CI), and it grows with every study run; its
# directories grow only with its wallets. A tree written in place (the transfer
# records, see _signature) must stay in _PROBES.
_DIR_PROBES = {
    # src/study/archive.py: the candidate study's irreplaceable daily records,
    # state and dossiers. Its modules read utils.DATA_DIR at call time, so the
    # sandbox covers them; this probe proves it stays that way.
    "the candidate study tree": REAL_DATA_DIR / "study",
    # src/casebook/store.py: every suspect the project has ever had, kept forever.
    # Every write there is atomic, so directory mtimes are enough.
    "the casebook": REAL_DATA_DIR / "casebook",
}


def _signature(path: Path):
    """Existence + mtime; for a directory, every entry beneath it, recursively.

    One level of children caught a new chain subdirectory being created, but
    `append_records` truncates and rewrites an existing `{date}.json` in place —
    that bumps the file's own mtime but neither its chain directory's nor
    `transfers/`'s, so once a chain directory and a dated file both exist for
    real, a test that appends into that same file on the same day went
    undetected. A full recursive walk catches a rewrite at any depth.
    """
    if not path.exists():
        return None
    if path.is_file():
        return path.stat().st_mtime_ns
    return {str(child.relative_to(path)): child.stat().st_mtime_ns
           for child in path.rglob("*")}


def _dir_signature(path: Path):
    """Existence + mtime of `path` and of every directory beneath it — enough for a
    tree written only atomically or by deletion (see _DIR_PROBES)."""
    if not path.exists():
        return None
    dirs = [path, *(Path(root) / name for root, names, _ in os.walk(path) for name in names)]
    return {str(d.relative_to(path)): d.stat().st_mtime_ns for d in dirs}


@pytest.fixture(autouse=True)
def _never_write_to_real_data(tmp_path, monkeypatch):
    """Point every module's DATA_DIR at a per-test temp directory."""
    sandbox = tmp_path / "data"
    sandbox.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(utils, "DATA_DIR", sandbox)
    monkeypatch.setattr(alerts, "DATA_DIR", sandbox)
    # src.linkage captured DATA_DIR at import and derives its caches from it at
    # call time (activity readings) or at import (first funders), so a test that
    # reaches linkage through the graph read production caches and wrote a live
    # Blockscout reading into the real activity cache — found 2026-09-16 when
    # the target's first funder began to be measured.
    from src import linkage
    monkeypatch.setattr(linkage, "DATA_DIR", sandbox)
    monkeypatch.setattr(linkage, "FIRST_FUNDER_PATH",
                        sandbox / "labels" / "first_funders.json")
    from src.chain import collect
    monkeypatch.setattr(collect, 'DATA_DIR', sandbox)
    monkeypatch.setattr(collect, 'TRANSFERS_DIR', sandbox / 'transfers')
    monkeypatch.setattr(collect, 'SPAM_DIR', sandbox / 'transfers_spam')
    monkeypatch.setattr(collect, 'CURSOR_PATH', sandbox / 'state' / 'transfer_cursors.json')
    from src import discovery_evaluation, evaluation_cohort
    monkeypatch.setattr(discovery_evaluation, 'DATA_DIR', sandbox)
    monkeypatch.setattr(evaluation_cohort, 'DATA_DIR', sandbox)
    yield sandbox


@pytest.fixture(autouse=True)
def _no_etherscan_key(monkeypatch):
    """Tests are network-free whatever the shell exports. With a key set, the
    boundary readers read Etherscan FIRST (src/boundary/logs.py, readers.py),
    so a developer with ETHERSCAN_API_KEY in their environment would otherwise
    send every reader test to the real API. A test that wants the keyed path
    passes has_key=True, or sets the variable itself."""
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _fail_if_the_real_data_dir_was_touched():
    """Backstop: catch a module that captured DATA_DIR before we patched it.

    Compares a cheap existence+mtime signature across the test for every real
    path this suite has been caught writing to, or is positioned to write to.
    Fails loudly rather than leaving state to be discovered in a diff later.
    """
    probes = {**{label: (p, _signature) for label, p in _PROBES.items()},
              **{label: (p, _dir_signature) for label, p in _DIR_PROBES.items()}}
    before = {label: sign(p) for label, (p, sign) in probes.items()}
    yield
    for label, (p, sign) in probes.items():
        assert before[label] == sign(p), (
            f"a test wrote to the real {p} — redirect DATA_DIR instead. "
            f"Production {label} must never come from a test run."
        )


@pytest.fixture(autouse=True)
def _no_live_sqd_hyperevm(monkeypatch):
    """scripts/check_circle_flows.py asks SQD's keyless portal FIRST (2026-12-08),
    so a test of main() that mocks only the RPC walk would stream live HyperEVM
    logs - it did, once, while this was written. Unless a test hands walk_sqd its
    own get/post (or replaces it), the SQD source refuses like a dead portal and
    the walk hands over to the next source, which the test controls."""
    from scripts import check_circle_flows as ccf
    real = ccf.walk_sqd

    def offline(previous, *, get=None, post=None, **kw):
        if get is None or post is None:
            raise ccf.RpcError("tests are network-free: hand walk_sqd its own get/post")
        return real(previous, get=get, post=post, **kw)
    monkeypatch.setattr(ccf, "walk_sqd", offline)
