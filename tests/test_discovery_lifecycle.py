"""A frozen episode exercised through the scheduled readers and review queue."""

from datetime import UTC, datetime

from scripts import check_rotations, replay_wallet_discovery
from src import roster, utils
from src.casebook import extract, score
from src.trace import engine, store
from tests.test_settlement import inspect
from tests.test_twap_mirror import Fake, S, run


def test_disconnected_accounts_become_a_dated_payment_lead_without_an_identity_vote(tmp_path, monkeypatch):
    sample = replay_wallet_discovery.load_sample()
    meta, proof = sample["meta"], sample["settlement"]
    sender, payee = meta["sender"], meta["receiver"]
    start, head = meta["windows"]["2026-12-05"]["block_range"]
    now = meta["cutoff_s"]
    stamp = datetime.fromtimestamp(now, UTC).isoformat()
    for via, path in [("cctp", "correlations/cctp_pool.json"), ("bridge", "provenance/bridge_deposits.json")]:
        utils.atomic_write_json(tmp_path / path, {"updated_at": stamp, "cursor_ms": now * 1000,
                                                "deposits": [x for x in sample["deposits"] if x["via"] == via]})
    config = {"target_wallet": S}
    folder = tmp_path / "twap_mirror"
    utils.atomic_write_json(folder / "latest.json", {"cursor_block": start - 1})
    venue = Fake(sample["orders"], head=head, px=None)
    run(venue, folder, config)
    assert not venue.alerts
    registry, storage, requests, verifications = {}, {}, [], []

    def post(body):
        wallet = body["user"]
        requests.append(wallet)
        assert wallet in (S, sender)  # never request a preselected recipient's ledger
        return [r for r in proof["ledger"] if wallet == sender and r["delta"].get("user") == wallet
                and body["startTime"] <= r["time"] <= now * 1000]

    def verify(lead):
        verifications.append(lead["wallet"])
        return inspect(proof, lead)

    def observe(queue=()):
        report = engine.run(cluster={S, *config.get("known_self_wallets", [])},
                            registry=registry, hl_store=storage, previous=None,
                            l1_records_for=lambda _: {}, hl_post=post, activity=None, sweep=None,
                            services=set(), inferred=set(), research_ledgers=queue,
                            budgets={"hl_reads": 3, "classify_reads": 0, "l1_sweeps": 0}, now_ts=now)
        assert not report["errors"]
        store.save(tmp_path / "trace/registry", registry)
        return check_rotations.run(tmp_path, config, now, verify=verify)

    first = observe()
    assert requests == [S] and first["ledger_queue"] == [sender]
    assert not first["findings"] and not verifications
    second = observe(first["ledger_queue"])
    assert not second["findings"] and requests == [S, sender]
    pair, = second["research_pairs"]
    assert (pair["peer"], pair["wallet"]) == (sender, payee)
    assert pair["funding"]["settlement"]["status"] == "matched"
    assert verifications == [payee]

    # Replay the operator's later decision. No additional venue blocks,
    # receipts or deposit updates are supplied after the initial snapshot.
    enrolled = sample["joined"][sender]
    assert now < enrolled
    now = enrolled + 60
    config.update(known_self_wallets=[sender], casebook_rulings={
        sender: {"verdict": "him", "at": datetime.fromtimestamp(enrolled, UTC).isoformat()}})
    late = Fake([], head=head, px=None)
    run(late, folder, config)
    assert not late.alerts and not late.calls
    third = observe()
    assert not third["research_pairs"] and not third["ledger_queue"]
    assert third["status"] == "partial"  # the saved deposit pools are stale
    finding, = third["findings"]
    assert finding["wallet"] == payee and finding["historical"] and finding["corroboration"]
    assert finding["settlement"] == pair["funding"]["settlement"] and verifications == [payee]

    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    monkeypatch.setattr(roster, "ROSTER_DIR", tmp_path / "roster")
    row = next(r for r in roster.build_roster(config)["wallets"] if r["wallet"] == payee)
    assert row["tier"] == "WATCH" and not row["identity_confirmed"] and row["vector_count"] == 0
    item, = [i for i in extract.classify_row(row, config)["items"] if i["kind"] == "split_funding"]
    assert score.item_values({**item, "status": "current"}) == (0, 0, 0)
