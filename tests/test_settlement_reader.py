"""Selective verification uses public reads only when a lead needs them."""
import json
from datetime import UTC, datetime

from scripts import check_rotations
from src import candidate_registry, utils
from src.trace import hl_ledger
from tests.test_core_routes import sample
from tests.test_settlement import case, inspect

NOW = 1796483500


def setup(data, doc):
    a, b = doc["meta"]["a"], doc["meta"]["b"]
    stamp = datetime.fromtimestamp(NOW, UTC).isoformat()
    utils.atomic_write_json(data / "trace/registry" / f"{a[2:4]}.json", {
        a: {"hl": {"read_ok": True, "exits_indexed": True, "read_at": stamp,
                   "exit_history": hl_ledger.exits(doc["ledger"], a)}}})
    utils.atomic_write_json(data / "correlations/cctp_pool.json",
                            {"cursor_ms": NOW * 1000, "updated_at": stamp, "deposits":
                             [dict(x, wallet=b) for x in case(doc)["deposits"]]})
    utils.atomic_write_json(data / "provenance/bridge_deposits.json",
                            {"updated_at": stamp, "deposits": []})
    return {"target_wallet": a}


def test_automatic_verification_runs_once_per_episode_and_never_becomes_a_vote(tmp_path):
    doc = sample()
    config = setup(tmp_path, doc)
    calls = []
    def check(row):
        calls.append(row["wallet"])
        return inspect(doc, row)
    report = check_rotations.run(tmp_path, config, NOW, verify=check)
    assert report["coverage"]["verification"]["matched"] == 1
    row, = report["findings"]
    assert row["settlement"]["status"] == "matched"
    assert row["relation"] == "amount_and_time" and row["ownership"] == "unverified"
    candidate, = candidate_registry.iter_candidates(tmp_path)
    observation, = candidate["observations"]
    assert observation["research_only"]
    assert set(row["settlement"]["parent_event_ids"]) <= set(observation["parent_event_ids"])
    from src.casebook.extract import classify_row
    case_row = {"wallet": row["wallet"], "evidence": {"split_funding": row}, "tier": "WATCH"}
    item = next(i for i in classify_row(case_row, config)["items"] if i["kind"] == "split_funding")
    assert "4 direct" in item["summary"] and "Route unknown" not in item["summary"]
    assert item["facts"]["settlement"]["status"] == "matched"
    assert item["facts"]["settlement"]["payments"][0]["event_id"]
    for reader in [check, None]:
        report = check_rotations.run(tmp_path, config, NOW + 120, verify=reader)
        assert report["registered"] == 0 and report["findings"] == [row]
    assert calls == [doc["meta"]["b"]]
    # A new lead with different event IDs must never inherit a previous proof.
    path = tmp_path / "correlations/cctp_pool.json"
    pool = json.loads(path.read_text())
    pool["deposits"][0]["hash"] = "0x" + "1" * 64
    utils.atomic_write_json(path, pool)
    changed = check_rotations.run(tmp_path, config, NOW + 150)
    assert not changed["findings"][0].get("settlement")


def test_verification_provider_failure_does_not_lose_the_lead_and_retries_later(tmp_path):
    doc = sample()
    config = setup(tmp_path, doc)
    seen = []
    def reader(row):
        seen.append(1)
        if len(seen) == 1:
            raise ConnectionError("temporary")
        return inspect(doc, row)
    first = check_rotations.run(tmp_path, config, NOW, verify=reader)
    assert first["findings"][0]["settlement"]["status"] == "unavailable"
    assert first["coverage"]["verification"]["unavailable"] == 1
    check_rotations.run(tmp_path, config, NOW + 180, verify=reader)
    assert len(seen) == 1
    next_read = check_rotations.run(tmp_path, config, NOW + 7200, verify=reader)
    assert len(seen) == 2 and next_read["findings"][0]["settlement"]["status"] == "matched"


def test_rejected_or_curated_addresses_do_not_trigger_external_reads(tmp_path):
    doc = sample()
    config = setup(tmp_path, doc)
    utils.atomic_write_json(tmp_path / "labels/entities.json",
                            {"entities": [{"address": doc["meta"]["b"], "category": "cex_hot"}]})
    def never(row):
        raise AssertionError("service must be excluded first")
    report = check_rotations.run(tmp_path, config, NOW, verify=never)
    assert not report["findings"] and report["suppressed"] == 1


def test_one_delayed_recheck_retracts_an_early_match_if_the_chain_changed():
    from src import settlement_reader as reader
    doc = sample()
    first = case(doc)
    due = first["match_ts"] + 3600
    reader.attach([first], {}, NOW, lambda r: inspect(doc, r))
    assert first["settlement"]["recheck_after"] == due
    old = {"findings": [first]}
    still_fresh = case(doc)
    assert reader.attach([still_fresh], old, due - 1, None)["matched"] == 1
    waiting = case(doc)
    assert reader.attach([waiting], old, due, None)["partial"] == 1
    assert waiting["settlement"]["payments"] == first["settlement"]["payments"]
    doc["iris"].pop()
    changed = case(doc)
    stats = reader.attach([changed], {"findings": [waiting]}, due + 60, lambda r: inspect(doc, r))
    assert stats["attempted"] == stats["partial"] == 1
    assert len(changed["settlement"]["unresolved"]) == 1
    assert "recheck_after" not in changed["settlement"]
    assert first["settlement"]["status"] == "matched"  # prior report was not mutated


def test_outage_at_recheck_retains_evidence_as_partial_until_confirmed():
    from src import settlement_reader as reader
    doc = sample()
    first = case(doc)
    reader.attach([first], {}, NOW, lambda r: inspect(doc, r))
    def offline(r):
        raise ConnectionError("offline")
    late = case(doc)
    due = first["match_ts"] + 3600
    assert reader.attach([late], {"findings": [first]}, due, offline)["partial"] == 1
    held = late["settlement"]
    assert held["last_error"] == "offline" and held["payments"] == first["settlement"]["payments"]
    recovered = case(doc)
    prev = {"research_pairs": [{"funding": late}]}
    assert reader.attach([case(doc)], prev, due + 100, offline)["attempted"] == 0
    assert reader.attach([recovered], prev, held["retry_after"], lambda r: inspect(doc, r))["matched"] == 1
    assert "recheck_after" not in recovered["settlement"]
    stats = reader.attach([case(doc)], {"findings": [recovered]}, due + 86400, offline)
    assert stats["attempted"] == 0 and stats["matched"] == 1


def test_only_one_lead_per_cycle_and_partial_evidence_cannot_use_all_future_slots():
    from src import settlement_reader as reader
    doc = sample()
    a = case(doc)
    b = {**case(doc), "wallet": "0x" + "a" * 40, "parent_event_ids": ["other"]}
    calls = []
    def check(r):
        calls.append(r["wallet"])
        return {"status": "partial", "payments": []}
    stats = reader.attach([a, b], {}, NOW, check)
    assert len(calls) == 1 and stats["pending"] == 1
    new = [{k: v for k, v in row.items() if k != "settlement"} for row in [a, b]]
    reader.attach(new, {"findings": [a, b]}, NOW + 120, check)
    assert set(calls) == {a["wallet"], b["wallet"]}


def test_public_reader_validates_closed_blocks_and_obeys_call_and_time_limits():
    from src import settlement_reader as reader
    doc = sample()
    calls = []

    class Response:
        def __init__(self, body, stream=False):
            self.status_code = 200
            self.text = "\n".join(map(json.dumps, body)) if stream else json.dumps(body)

        def json(self):
            return json.loads(self.text)

    def request(method, url, **kwargs):
        calls.append((method, url))
        if "iris-api" in url:
            tx = kwargs["params"]["transactionHash"]
            return Response(next(r for r in doc["iris"] if r["sourceTxHash"] == tx))
        chain = "arbitrum" if "arbitrum-one" in url else "hyperevm"
        logs = doc[chain]
        blocks = {}
        for r in logs:
            number = int(r["blockNumber"], 16)
            b = blocks.setdefault(number, {"header": {"number": number, "timestamp": int(r["timeStamp"], 16)},
                                           "logs": []})
            b["logs"].append({**r, "logIndex": int(r["logIndex"], 16)})
        if method == "GET":
            stamp = int(url.split("/")[-2])
            return Response({"block_number": min((i for i, b in blocks.items()
                                                   if b["header"]["timestamp"] >= stamp),
                                                  default=max(blocks) + 1)})
        lo, hi = kwargs["json"]["fromBlock"], kwargs["json"]["toBlock"]
        assert lo == min(blocks)
        page = [b for i, b in blocks.items() if lo <= i <= hi]
        if page[-1]["header"]["number"] < hi:
            page.append({"header": {"number": hi, "timestamp": 1796483268}})
        return Response(page, stream=True)

    result = reader.read(case(doc), request=request)
    assert result["status"] == "matched" and len(calls) == result["requests"] == 12
    assert result["response_bytes"] > 0
    calls.clear()
    def offline(method, url, **kwargs):
        if "iris-api" in url:
            calls.append(("GET", url))
            raise TimeoutError("issuer offline")
        return request(method, url, **kwargs)
    partial = reader.read(case(doc), request=offline)
    assert partial["status"] == "partial" and len(calls) == 7
    assert partial["iris_queries"] == 1 and partial["provider_error"] == "issuer offline"
    assert partial["payments"] == result["payments"] and len(partial["unresolved"]) == 6
    assert partial["ordered_capacity_usd"] == 0
    calls.clear()
    result = reader.read(case(doc), request=request, max_calls=2)
    assert result["status"] == "unavailable" and len(calls) == 2
    calls.clear()
    assert reader.read(case(doc), request=request, seconds=0)["status"] == "unavailable"
    assert not calls
