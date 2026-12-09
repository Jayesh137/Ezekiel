# tests/test_frontier_services.py
"""The walk must not sweep, refresh or walk THROUGH an address measured to be a
service (2026-12-08).

Measured on production: the substrate had grown from 6.23M records (2026-11-13)
to 17.8M, 67% of them held only because a definitive service had been swept -
8.65M from one bot alone. Measured-busy addresses and cached contracts were
merged into the services set only AFTER the walk, so the walk kept refreshing
them; and the frontier was rebuilt from every child of every explored wallet,
services included - 2,039,963 entries ranked on every run to keep 2,000. The
graph step then outgrew its 20-minute cap.
"""

import json
import time

import pytest

from src import surveillance
from src import transfer_graph as tg
from src.transfer_graph import normalise_l1_transfer

T = "0x45d26f28196d226497130c4bac709d808fed4029"
NOW = time.time()


def addr(seed: str) -> str:
    return "0x" + (seed * 40)[:40]


def l1(src, dst, usd, hours_ago, ref):
    return normalise_l1_transfer({
        "from": src, "to": dst, "value": str(int(usd * 1e6)),
        "timeStamp": str(int(NOW - hours_ago * 3600)),
        "hash": ref, "tokenSymbol": "USDC"})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("ETHERSCAN_API_KEY", "test-key-not-a-secret")
    monkeypatch.setattr(tg, "_swept_for_graph", set)


def test_children_of_an_explored_service_are_not_walked():
    hub, person = addr("a"), addr("p")
    kids = [addr(c) for c in "bcdef"]
    edges = [l1(T, hub, 1_000_000, 50, "0xth"), l1(T, person, 900_000, 50, "0xtp")]
    edges += [l1(hub, k, 500_000, 40, f"0xh{i}") for i, k in enumerate(kids)]
    edges += [l1(person, addr("z"), 400_000, 40, "0xpz")]
    _, diag = tg.expand_frontier(
        edges, T, {**tg.DEFAULTS, "max_expansions": 0}, now_ts=NOW, resume=[],
        already_expanded=[hub, person], known_services={hub})
    queued = {q["wallet"] for q in diag["frontier_queue"]}
    assert queued == {addr("z")}, "a service's counterparties entered the frontier"


def test_the_target_is_never_a_service_parent():
    a = addr("a")
    edges = [l1(T, a, 1_000_000, 50, "0xta")]
    _, diag = tg.expand_frontier(
        edges, T, {**tg.DEFAULTS, "max_expansions": 0}, now_ts=NOW, resume=[],
        already_expanded=[], known_services={T})
    assert {q["wallet"] for q in diag["frontier_queue"]} == {a}


def test_the_walks_services_include_measured_busy_and_cached_contracts(monkeypatch):
    from src import utils
    labels = utils.DATA_DIR / "labels"
    labels.mkdir(parents=True, exist_ok=True)
    busy, contract, quiet, his = addr("b"), addr("c"), addr("q"), addr("h")
    (labels / "address_activity.json").write_text(json.dumps({
        f"arbitrum:{busy}": {"is_contract": False, "txs": 900_000, "token_transfers": 0},
        f"arbitrum:{quiet}": {"is_contract": False, "txs": 12, "token_transfers": 3},
        f"arbitrum:{his}": {"is_contract": False, "txs": 900_000, "token_transfers": 0}}))
    (labels / "code_cache.json").write_text(json.dumps({
        f"ethereum:{contract}": True, f"arbitrum:{quiet}": False}))
    monkeypatch.setattr(tg, "DATA_DIR", utils.DATA_DIR)
    got = tg.walk_services({addr("k")}, {"target_wallet": T, "known_self_wallets": [his]})
    assert {busy, contract, addr("k")} <= got
    assert quiet not in got
    assert his not in got and T not in got, "a wallet of his was made a service"


def test_a_failing_wallet_waits_out_its_backoff():
    # Never read in full, so last_successful_read is None: any edge at all used
    # to pull it due on EVERY run, whatever the hour-long backoff said.
    w = addr("w")
    state = {w: {"next_check": NOW + 3000, "last_successful_read": None,
                 "last_checked": NOW - 600, "last_error": "sweep partial", "depth": 1,
                 "coverage_schema": surveillance.COVERAGE_SCHEMA}}
    old_edge = [{"src": T, "dst": w, "amount_usd": 10, "ts": NOW - 86_400}]
    due, _ = surveillance.schedule_refreshes([w], old_edge, T, state, NOW, 10)
    assert due == []
    new_edge = [{"src": T, "dst": w, "amount_usd": 10, "ts": NOW - 60}]
    due, _ = surveillance.schedule_refreshes([w], new_edge, T, state, NOW, 10)
    assert [r["wallet"] for r in due] == [w], "activity after the failed attempt was ignored"


def test_a_nodes_edges_come_from_the_adjacency_and_match_a_full_scan():
    """build_graph read each node's edges by scanning every edge; it now reads
    them from the adjacency it already built. Same edges, same order, a
    self-loop once."""
    a, b, c = addr("a"), addr("b"), addr("c")
    edges = [l1(T, a, 1_000_000, 50, "0x1"), l1(a, b, 600_000, 40, "0x2"),
             l1(b, a, 100_000, 30, "0x3"), l1(a, c, 50_000, 20, "0x4"),
             l1(T, b, 70_000, 10, "0x5")]
    loop = {**l1(a, c, 5_000, 5, "0x6"), "dst": a, "id": "loop"}
    graph = tg.build_graph(edges + [loop], T)
    rows = {n["wallet"]: n for n in graph["nodes"]}
    assert rows[a]["totals"]["edge_count"] == 5, rows[a]["totals"]
    assert rows[b]["totals"]["edge_count"] == 3


def test_a_service_with_no_edge_left_is_still_never_refreshed(monkeypatch):
    """scripts/prune_substrate.py removes a swept service's service-only
    records. One with no edge left fell out of detect_services, so the refresh
    slice would have re-swept it and stored them all again."""
    svc, person = addr("s"), addr("p")
    edges = [l1(T, person, 900_000, 50, "0xtp")]
    seen = {}
    real = surveillance.schedule_refreshes

    def spy(*args, **kwargs):
        seen["skip"] = set(kwargs.get("skip") or ())
        return real(*args, **kwargs)
    monkeypatch.setattr(surveillance, "schedule_refreshes", spy)
    tg.expand_frontier(
        edges, T, {**tg.DEFAULTS, "max_expansions": 0}, now_ts=NOW, resume=[],
        already_expanded=[svc, person], known_services={svc})
    assert svc in seen["skip"] and person not in seen["skip"]
