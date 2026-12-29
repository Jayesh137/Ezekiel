"""A research pair must have observable funding and distinct orders.

Neither account supplies a path to the trader. No enrollment, no vote.
"""

from datetime import UTC, datetime

from scripts import check_rotations
from src import candidate_registry, roster, rotation, utils
from src import twap_mirror as tm
from src.casebook import extract, score
from src.trace import engine

A, B, C, D = ("0x" + c * 40 for c in "abcd")
T = 1_796_481_358


def transfer(w, gap, amount, h, via="cctp"):
    return dict(wallet=w, ts=T + gap, hash="0x" + h * 64, via=via, amount=amount)


CREDITS = [transfer(B, 221, 299999.8, "1"), transfer(B, 733, 9699999.4, "2")]
DEBITS = [transfer(A, 0, 4000000, "3", "system_send"), transfer(A, 316, 6000000, "4", "system_send")]


def pair(t, s, flip=False, asset=0):
    def order(user, gap, buy, size):
        return dict(time=(T + t + gap) * 1000, user=user, asset=asset, size=size, buy=buy,
                    minutes=15, ref=f"replica:{t}:{gap}")
    a, b = order(A, 0, flip, s), order(B, 13, not flip, 1.003 * s)
    return dict(a=a, b=b, key=tm.pair_key(a, b), coin="BTC", px=43000)


PAIRS = [pair(900, 673), pair(1900, 467)]


def test_resizing_requires_separation_between_both_size_ranges_in_any_time_order():
    first, second = pair(900, 100), pair(1900, 103)
    first["b"]["size"] = 99
    second["b"]["size"] = 101
    assert tm.is_mirror(first["a"], first["b"]) and tm.is_mirror(second["a"], second["b"])
    assert not rotation.episodes([first, second], CREDITS, cutoff_s=T + 3000)


def test_a_transition_needs_two_closed_distinct_matches_and_funding_on_that_account():
    for archive in ([PAIRS[0]], [PAIRS[0], PAIRS[0]], [PAIRS[0], pair(1200, 675)],
                    [PAIRS[0], pair(1200, 467, flip=True)], [PAIRS[0], pair(1200, 467, asset=1)],
                    [PAIRS[0], pair(9000, 467)]):
        assert not rotation.episodes(archive, CREDITS, cutoff_s=T + 10000)
    assert not rotation.episodes(PAIRS, CREDITS, cutoff_s=T + 1973)
    assert not rotation.episodes(PAIRS, [{**r, "wallet": D} for r in CREDITS], cutoff_s=T + 2000)
    assert not rotation.episodes(PAIRS, [transfer(B, -8600, 2e6, "a")], cutoff_s=T + 2000)
    assert not rotation.episodes(PAIRS, [transfer(B, 700, 1000, "a")], cutoff_s=T + 2000)
    episode, = rotation.episodes(PAIRS, CREDITS, cutoff_s=T + 1974)
    assert episode["wallet"] == B and episode["peer"] == A
    assert episode["order_refs"] == [r["key"] for r in PAIRS]
    assert episode["credit_refs"] == [r["hash"] for r in CREDITS]


def save(data, path, obj):
    utils.atomic_write_json(data / path, obj)


def scenario(data, now, config, *, debrief=False, competing=False):
    stamp = datetime.fromtimestamp(now, UTC).isoformat()
    hl = {"read_ok": True, "exits_indexed": True, "read_at": stamp, "rows": 6}
    save(data, "trace/registry/cc.json", {C: {"hl": hl}})
    if debrief:
        save(data, "trace/registry/aa.json", {A: {"hl": {**hl, "exit_history": DEBITS}}})
    credits = list(CREDITS)
    if competing:
        credits += [{**d, "hash": "0x" + h * 64, "wallet": D} for d, h in zip(CREDITS, "56", strict=True)]
    save(data, "correlations/cctp_pool.json", {"deposits": credits,
                                              "updated_at": stamp, "cursor_ms": now * 1000})
    save(data, "provenance/bridge_deposits.json", {"deposits": [], "updated_at": stamp})
    save(data, "twap_mirror/latest.json", {"archive": PAIRS, "computed_at": stamp})
    return check_rotations.run(data, config, now)


def test_pair_investigation_reuses_ledger_budget_and_never_creates_an_anchor(tmp_path, monkeypatch):
    cfg = {"target_wallet": C}
    initial = scenario(tmp_path, T + 2000, cfg)
    assert initial["ledger_queue"] == [A] and not initial["findings"]
    assert not candidate_registry.iter_candidates(tmp_path)
    matched = scenario(tmp_path, T + 3000, cfg, debrief=True)
    assert matched["ledger_queue"] == [] and not matched["findings"]
    r, = matched["research_pairs"]
    assert r["peer"] == A and r["wallet"] == B and r["relation"] == "orders_and_split_funding"
    assert r["funding"]["residual_usd"] == 0.8 and r["trader_link"] == "unknown"
    assert {row["wallet"] for row in candidate_registry.iter_candidates(tmp_path)} == {A, B}
    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    monkeypatch.setattr(roster, "ROSTER_DIR", tmp_path / "roster")
    doc = roster.build_roster(cfg)
    found = {r["wallet"] for r in doc["wallets"] if "research_pair" in r["evidence"]
             and not r["identity_confirmed"] and r["vector_count"] == 0}
    assert found == {A, B}
    for row in doc["wallets"]:
        if row["wallet"] in found:
            case = extract.classify_row(row, cfg)
            assert case["status"] == "admitted" and "review:research_pair" in case["why"]
            item, = [v for v in case["items"] if v["kind"] == "research_pair"]
            assert score.item_values({**item, "status": "current"}) == (0, 0, 0)
    again = scenario(tmp_path, T + 3600, cfg, debrief=True)
    assert again["registered"] == 0
    ruled = scenario(tmp_path, T + 7200, {**cfg, "known_self_wallets": [A]}, debrief=True)
    assert not ruled["research_pairs"] and ruled["findings"][0]["wallet"] == B


def test_competing_credits_rejection_and_service_labels_suppress_research(tmp_path):
    for i, extra in enumerate([{}, {"known_service_addresses": [B]},
                               {"casebook_rulings": {A: {"verdict": "not_him"}}}]):
        folder = tmp_path / str(i)
        d = scenario(folder, T + 3000, {"target_wallet": C, **extra}, debrief=True,
                     competing=not extra)
        assert not d["findings"] and not d["ledger_queue"]
        assert all(r["relation"] != "orders_and_split_funding" for r in d["research_pairs"])
        assert not candidate_registry.iter_candidates(folder)


def test_only_two_research_ledgers_after_anchors_inside_the_same_limit():
    seen, reg, store = [], {}, {}

    def post(body):
        seen.append(body["user"])
        return [{"time": T * 1000, "hash": "0x" + "1" * 64,
                 "delta": {"type": "withdraw", "usdc": "300000"}}]

    def read(limit):
        return engine.run(cluster={C}, registry=reg, hl_store=store, previous=None,
                          l1_records_for=lambda addresses: {}, hl_post=post, activity=None,
                          sweep=None, services={D}, inferred=set(), research_ledgers=[C, D, A, B, "0x" + "f" * 40],
                          budgets={"hl_reads": limit, "classify_reads": 0, "l1_sweeps": 0}, now_ts=T + 1000)
    report = read(1)
    assert seen == [C] and report["units"]["hl"] == 1
    report = read(8)
    assert seen == [C, A, B] and report["units"]["hl"] == 2
    assert reg[A]["hl"]["exit_history"][0]["amount"] == 300000
    assert not report["funders"] and not report["reached_hl_accounts"]
    read(8)
    assert seen == [C, A, B, "0x" + "f" * 40]  # already-read peers do not starve the rest


def test_failed_ledger_reads_cannot_permanently_block_other_peers():
    reg, store = {}, {}
    def fail(body):
        if body["user"] != C:
            raise ConnectionError("a failing peer")
        return []
    def run(now):
        return engine.run(cluster={C}, registry=reg, hl_store=store, previous=None,
                          l1_records_for=lambda addresses: {}, hl_post=fail, activity=None,
                          sweep=None, services=set(), inferred=set(), research_ledgers=[A, B, D],
                          budgets={"hl_reads": 3, "classify_reads": 0, "l1_sweeps": 0}, now_ts=now)
    assert run(T)["research_ledgers"] == [A, B]
    assert run(T + 900)["research_ledgers"] == [D, A]
    assert run(T + 1800)["research_ledgers"][0] == B
