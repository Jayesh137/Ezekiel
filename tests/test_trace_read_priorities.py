"""Spend lookup slots on observable evidence. Research leads never become seeds."""
import json
from datetime import UTC, datetime

from src.chain.activity import ActivityCache
from src.trace import engine

A, P, B, C, D, T = ("0x" + x * 40 for x in "abcdef")
DAY = 86400
NOW = 100 * DAY
TOKENS = {("ethereum", "USDC"): {T}}


def transfer(a, b, n, **kw):
    return {"id": str(n), "chain": "ethereum", "tx_hash": f"0x{n:064x}", "ts": DAY * n,
            "asset": "USDC", "token_address": T, "amount": 2e6, "amount_usd": 2e6,
            "kind": "erc20", "src": a, "dst": b, "value_basis": "stable_par", **kw}


def reading(when=NOW):
    return {"is_contract": False, "txs": 20, "token_transfers": 9,
            "checked_at": datetime.fromtimestamp(when, UTC).isoformat()}


def run(tmp_path, rows, cache=None, previous=None, *, refused=(), cap=3, hl=0):
    path = tmp_path / "activity.json"
    path.write_text(json.dumps(cache or {}), encoding="utf-8")
    attempts, ledgers = [], []

    def fetch(w, c):
        attempts.append((w, c))
        return reading()

    def ledger(body):
        ledgers.append(body["user"])
        return []

    activity = ActivityCache(path, fetcher=fetch, sleep=lambda _: None,
                             now=lambda: datetime.fromtimestamp(NOW, UTC))
    result = engine.run(cluster={A}, registry={}, hl_store={}, previous=previous or {},
                        hl_post=ledger, activity=activity, services=set(), inferred=set(),
                        l1_records_for=lambda ws: {w: [e for e in rows if w in (e["src"], e["dst"])] for w in ws},
                        sweep=None, already_swept={P}, review_tokens=TOKENS,
                        review_excluded=set(refused), now_ts=NOW,
                        budgets={"hl_reads": hl, "classify_reads": cap, "l1_sweeps": 0})
    assert result["units"]["classify"] == activity.lookups == len(attempts)
    return result, attempts, ledgers


def test_dust_and_unpriced_erc20_claims_do_not_block_the_next_pass(tmp_path):
    rows = [transfer(A, P, 1), transfer(P, B, 2),
            transfer(C, A, 3, amount=0.0000001, amount_usd=0.0),
            transfer(D, A, 4, amount_usd=None, token_address=C, value_basis="unpriced")]
    report, attempts, ledgers = run(tmp_path, rows, cap=2, hl=3)
    assert attempts == [(P, "ethereum"), (B, "ethereum")]
    assert set(ledgers) == {A, P, B}
    assert report["flow_coverage"]["unsupported_unpriced"] == 1


def test_zero_counter_inquiries_consume_one_slot_and_rotate_without_a_wall_clock_tick(tmp_path):
    rows = [transfer(A, P, 7), transfer(P, A, 9), transfer(B, P, 11), transfer(B, P, 13),
            transfer(C, P, 15), transfer(C, P, 17)]
    cache = {"ethereum:" + P: reading()}
    for w in (B, C):
        cache["ethereum:" + w] = dict(reading(NOW - DAY), txs=0, token_transfers=0)
    original, _, _ = run(tmp_path, rows, cache, cap=0)
    assert original["counterparty_review"]["coverage"]["unmeasured_inquiries"] == 2
    first, attempts, _ = run(tmp_path, rows, cache, previous=original, cap=3)
    assert attempts == [(B, "ethereum")]
    second, attempts, _ = run(tmp_path, rows, cache, previous=first, cap=3)
    assert attempts == [(C, "ethereum")]
    # A fresh zero is still a gap but does not warrant hammering the same host.
    for w in (B, C):
        cache["ethereum:" + w] = dict(reading(), txs=0, token_transfers=0)
    _, attempts, _ = run(tmp_path, rows, cache, previous=second)
    assert attempts == []


def test_native_missing_quote_and_recognised_majors_retain_lookup_priority(tmp_path):
    rows = [transfer(A, B, 1, kind="native", token_address=None, amount_usd=None,
                     value_basis="price_unavailable"),
            transfer(C, A, 2, asset="WETH", amount_usd=None, value_basis="price_unavailable")]
    _, attempts, _ = run(tmp_path, rows)
    assert set(attempts) == {(B, "ethereum"), (C, "ethereum")}


def test_identified_missing_quote_yields_to_material_history_available_next_pass(tmp_path):
    rows = [transfer(A, P, 1), transfer(P, B, 2),
            transfer(A, D, 3, kind="native", token_address=None, amount_usd=None,
                     value_basis="price_unavailable")]
    _, limited, _ = run(tmp_path, rows, cap=2)
    assert limited == [(P, "ethereum"), (B, "ethereum")]
    _, enough, _ = run(tmp_path, rows, cap=3)
    assert enough == [*limited, (D, "ethereum")]


def test_chain_with_a_fresh_cached_read_does_not_use_a_classification_slot(tmp_path):
    rows = [transfer(A, P, 1), transfer(A, P, 2, chain="polygon")]
    report, attempts, _ = run(tmp_path, rows, {"ethereum:" + P: reading()}, cap=1)
    assert attempts == [(P, "polygon")]
    assert report["flow_coverage"]["unmeasured_stops"] == 0


def test_research_refresh_then_ledger_is_bounded_revocable_and_never_becomes_a_flow(tmp_path):
    rows = [transfer(B, P, 1), transfer(P, B, 2), transfer(A, P, 3), transfer(P, A, 4)]
    cache = {"ethereum:" + P: reading(), "ethereum:" + B: reading(50 * DAY)}
    first, _, _ = run(tmp_path, rows, cache, cap=0)
    assert first["counterparty_review"]["findings"][0]["needs_refresh"] == [B]
    refreshed, attempts, _ = run(tmp_path, rows, cache, previous=first, cap=1)
    assert attempts == [(B, "ethereum")]
    assert refreshed["counterparty_review"]["findings"][0]["needs_refresh"] == []
    cache["ethereum:" + B] = reading()
    report, _, ledgers = run(tmp_path, rows, cache, previous=refreshed, cap=0, hl=4)
    assert B in ledgers and B in report["research_ledgers"]
    assert not report["new_reached"] and not report["new_links"]
    assert B not in [r["address"] for r in report["funders"]]
    refused, _, ledgers = run(tmp_path, rows, cache, previous=refreshed, refused={B}, hl=4)
    assert B not in ledgers and not refused["counterparty_review"]["findings"]


def test_trace_budget_starts_with_provider_work_and_reports_real_lookups(tmp_path, monkeypatch):
    """A cold pass took 184s here. The trace activity cap is only 90s."""
    from types import SimpleNamespace

    from scripts import run_trace_engine as runner
    from src import linkage
    from src.chain import activity, collect

    clock, lookups = [0], []

    def cold(addresses, *args, **kwargs):
        clock[0] += 184
        return {A: ([transfer(A, B, 1)], 1)}

    def fetch(w, c):
        lookups.append((w, c))
        return reading()

    def ledger(body):
        if body["user"] == A:
            clock[0] += 95
        return []

    def cache(*args, **kwargs):
        return ActivityCache(*args, fetcher=fetch, **kwargs, sleep=lambda _: None, clock=lambda: clock[0])

    source = tmp_path / "labels/address_activity.json"
    source.parent.mkdir()
    source.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runner, "DATA_DIR", tmp_path)
    monkeypatch.setattr(runner, "TRACE_DIR", tmp_path / "trace")
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: NOW))
    monkeypatch.setattr(runner, "load_config", lambda: {"target_wallet": A})
    monkeypatch.setattr(runner, "paced_post", lambda _: ledger)
    monkeypatch.setattr(linkage, "swept_wallets", lambda _: set())
    monkeypatch.setattr(collect, "records_by_wallet_capped", cold)
    monkeypatch.setattr(activity, "ActivityCache", cache)
    folder = tmp_path / "dry"
    assert runner.main(["--dry-run", str(folder)]) == 0
    report = json.loads((folder / "latest.json").read_text())
    assert lookups == [(B, "ethereum")]
    assert report["substrate_seconds"] == 184
    assert report["activity_budget"] == {"lookups": 1, "failed": 0, "out_of_time": False}
    assert report["units"]["classify"] == 1
    assert source.read_text() == "{}" and not (tmp_path / "trace").exists()


def test_ledger_taking_the_remaining_time_prevents_further_sources(tmp_path):
    clock, calls = [0], []

    def ledger(body):
        if body["user"] == B:
            clock[0] += 40
        return []

    cache = ActivityCache(tmp_path / "activity.json", fetcher=lambda w, c: calls.append(w),
                          sleep=lambda _: None, clock=lambda: clock[0])
    report = engine.run(cluster={A}, registry={}, hl_store={}, previous={}, hl_post=ledger,
                        activity=cache, services=set(), inferred=set(),
                        l1_records_for=lambda ws: {A: [transfer(A, B, 1)]},
                        sweep=None, already_swept=set(), now_ts=NOW, clock=lambda: clock[0],
                        budgets={"seconds": 30, "l1_sweeps": 0})
    assert not calls and report["units"] == {"hl": 2, "l1": 0, "classify": 0}


def test_activity_ceiling_does_not_count_suppressed_network_calls(tmp_path):
    clock, calls = [0], []

    def fetch(addr, chain):
        calls.append((addr, chain))
        clock[0] += 4
        return reading()

    cache = ActivityCache(tmp_path / "activity.json", fetcher=fetch, seconds=3,
                          sleep=lambda _: None, clock=lambda: clock[0])
    report = engine.run(cluster={A}, registry={}, hl_store={}, previous={}, hl_post=None,
                        activity=cache, services=set(), inferred=set(),
                        l1_records_for=lambda ws: {A: [transfer(A, B, 1), transfer(A, C, 2), transfer(A, D, 3)]},
                        sweep=None, already_swept=set(), now_ts=NOW, clock=lambda: clock[0],
                        budgets={"seconds": 30, "hl_reads": 0, "l1_sweeps": 0})
    assert cache.out_of_time and cache.lookups == len(calls) == report["units"]["classify"] == 1
    assert report["flow_coverage"]["unmeasured_stops"] == 2
    assert any("out of time" in e["error"] for e in report["errors"])
