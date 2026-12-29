"""Missing explorer log indexes must not collapse a swap or manufacture a log."""
import pytest

from scripts.backfill_transfers import held_ids_touching
from src.chain import collect
from src.chain.budget import CallBudget
from src.chain.pagination import WalkResult, walk_blocks
from src.trace.engine import l1_edges

ARB = {"name": "arbitrum", "chain_id": 42161, "native": "ETH"}
A, B, C, USDC, OTHER = ("0x" + c * 40 for c in "abcde")
TX = "0x" + "f" * 64


def row(**kw):
    return {"hash": TX, "from": A, "to": B, "contractAddress": USDC,
            "value": "200000000000", "tokenSymbol": "USDC", "tokenDecimal": "6",
            "blockNumber": "100", "timeStamp": "1781000000", "transactionIndex": "42", **kw}


def normal(raw, kind="erc20"):
    return collect.normalise_row(raw, ARB, kind, lambda *_: None)


def test_overlap_and_order_independent_without_log_indexes():
    legs = [row(), row(to=C), row(contractAddress=OTHER), row(value="200000000001"),
            row(**{"from": B, "to": A})]
    ids = {normal(r)["id"] for r in legs}
    for order in (legs, list(reversed(legs))):
        pages = [[row(hash="0xother", blockNumber="99"), row(hash="0xolder", blockNumber="99"),
                  *order], [*order, dict(order[0], hash=TX.upper(), to=order[0]["to"].upper())]]
        got = walk_blocks(lambda *_, pages=pages: pages.pop(0), 0, page_size=7)
        found = [normal(r) for r in got.rows[2:]]
        assert len(found) == 5
        assert len(ids) == 5 and {r["id"] for r in found} == ids
        assert all(r["log_index"] is None and ":erc20:u-" in r["id"] for r in found)


def test_no_rounding_collision_on_raw_units_or_forged_log_index():
    a = row(value="100000000000000000000", tokenDecimal="18", logIndex="garbage")
    b = dict(a, value="100000000000000000001", logIndex=None)
    assert normal(a)["amount"] == normal(b)["amount"]
    assert normal(a)["id"] != normal(b)["id"]
    assert normal(a)["log_index"] is normal(b)["log_index"] is None
    assert normal(a)["id"] == normal(dict(a, transactionIndex="99", logIndex="-1"))["id"]


def test_true_zero_and_multiple_identical_indexed_logs_stay_distinct():
    raw = [row(logIndex=i) for i in (0, "0x0", "0", "0x10", "16")]
    events = [normal(r) for r in walk_blocks(lambda *_: raw, 0).rows]
    assert [e["log_index"] for e in events] == [0, 16]
    assert [e["id"] for e in events] == [f"arbitrum:{TX}:erc20:{i}" for i in (0, 16)]
    assert normal(row(traceId="0_1"), "internal")["id"].endswith(":internal:0_1")
    assert normal(row(), "native")["id"].endswith(":native:0")


@pytest.mark.parametrize("status", [
    {"isError": "1"}, {"isError": True}, {"txreceipt_status": "0"},
    {"txreceipt_status": 0}, {"removed": True}, {"removed": "true"},
])
def test_explicit_failures_never_become_transfers(status):
    for kind in ("erc20", "native", "internal"):
        assert normal(row(**status), kind) is None
        assert normal(row(isError="0", txreceipt_status="", removed="false"), kind)


@pytest.fixture
def substrate(tmp_path, monkeypatch):
    root = tmp_path / "transfers"
    chain = root / ARB["name"]
    chain.mkdir(parents=True)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", root)
    monkeypatch.setattr(collect, "CURSOR_PATH", tmp_path / "cursors.json")
    monkeypatch.setattr(collect, "today_str", lambda: "2026-10-01")
    return chain


def legacy():
    rec = normal(row(logIndex=0))
    rec.pop("log_index", None)
    rec.pop("raw_value", None)
    return rec


def test_an_unknown_id_format_does_not_supply_a_missing_log_position():
    from src.chain.events import prefer_indexed
    old = dict(legacy(), id="imported")
    current = normal(row())
    assert prefer_indexed([old, current]) == [old, current]
    old["id"] = f"arbitrum:{TX}:erc20:3"
    assert prefer_indexed([old, current]) == [old]


def readers():
    return [collect.records_for(A), collect.records_by_wallet([A, B])[A],
            collect.records_by_wallet_capped([A], 20)[A][0],
            collect.records_by_wallet_capped([A], 1, touching=[B, C])[A][0]]


def test_legacy_zero_does_not_block_a_new_leg_or_count_the_old_payment_twice(substrate):
    old = legacy()
    fresh, other = normal(row()), normal(row(to=C))
    collect.write_records(substrate / "2026-10-01.json", [old])
    assert collect.append_transfer_records(str(substrate), [fresh, other, fresh]) == 1
    # Simulate a repeat from the other wallet on another writer/day.
    collect.write_records(substrate / "2026-10-02.json", [fresh, other])
    for observed in readers():
        assert sorted(r["dst"] for r in observed) == [B, C]
        assert sum(e["amount_usd"] for e in l1_edges(observed)) == 400_000
    assert collect.read_records(substrate / "2026-10-01.json")[0] == old


@pytest.mark.parametrize("reverse", [False, True])
def test_real_log_ids_supersede_an_unindexed_alias_in_either_read_order(substrate, reverse):
    rows = [[normal(row()), normal(row(to=C))],
            [normal(row(logIndex=0)), normal(row(logIndex=15))]]
    if reverse:
        rows.reverse()
    for day, batch in enumerate(rows, 1):
        collect.write_records(substrate / f"2026-10-0{day}.json", batch)
    for observed in readers():
        assert len(observed) == 3
        assert {r["log_index"] for r in observed if r["dst"] == B} == {0, 15}
    assert collect.records_by_wallet_capped([A], 20)[A][1] == 3


def test_reset_from_old_days_skips_held_payment_and_exposes_coverage(substrate, monkeypatch):
    collect.write_records(substrate / "2026-09-30.json", [legacy()])
    known = held_ids_touching([A], root=substrate.parent)
    monkeypatch.setenv("ETHERSCAN_API_KEY", "fake")
    monkeypatch.setattr(collect, "newest_block", lambda *_: (100, None))
    monkeypatch.setattr(collect.spam_mod, "classify_spam", lambda *a, **kw: None)

    def fetch(_, chain, kind, start, budget, **kw):
        rows = [row(), row(to=C), row(to=C, isError="1")] if kind == "erc20" else []
        return WalkResult(rows, 100, 1, False, []), None

    monkeypatch.setattr(collect, "fetch_kind", fetch)
    result = collect.sweep_wallet(A, [ARB], CallBudget(max_calls=50, seconds=30),
                                  cluster=True, known_ids=known)["chains"]["arbitrum"]
    assert result["records"] == result["already_held"] == 1
    assert result["unindexed_erc20"] == 2
    assert result["unindexed_multi_transactions"] == result["failed_or_removed"] == 1
    assert [r["dst"] for r in collect.read_records(substrate / "2026-10-01.json")] == [C]
