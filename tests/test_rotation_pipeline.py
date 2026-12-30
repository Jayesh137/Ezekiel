"""Offline investigation lifecycle, including recognising a historical anchor."""

import json
from datetime import UTC, datetime

from scripts import check_rotations, run_provenance
from src import candidate_registry, feed_health, roster, utils
from src.casebook import extract, score

A, B, C, D = ("0x" + c * 40 for c in "abcd")
T = 1_796_481_358
DAY = 86400
CONFIG = {"target_wallet": C, "known_self_wallets": [A],
          "casebook_rulings": {A: {"verdict": "him", "at": "2026-12-16T17:57:50+00:00"}}}


def stamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat()


def write(data, path, content):
    utils.atomic_write_json(data / path, content)


def inputs(data, now, *, deposits=True, history=True, mirror=False):
    for w in [A, C]:
        payments = [{"ts": T, "hash": "0x" + "1" * 64, "via": "system_send", "amount": 4000000},
                    {"ts": T + 316, "hash": "0x" + "2" * 64, "via": "system_send",
                     "amount": 6000000}] if history and w == A else []
        write(data, f"trace/registry/{w[2:4]}.json",
              {w: {"hl": {"read_ok": True, "exit_history": payments,
                          "read_at": stamp(now), "exits_indexed": True}}})
    pool = [{"wallet": B, "ts": T + 221, "hash": "0x" + "3" * 64,
             "via": "cctp", "amount": 299999.8},
            {"wallet": B, "ts": T + 733, "hash": "0x" + "4" * 64,
             "via": "cctp", "amount": 9699999.4}] if deposits else []
    write(data, "correlations/cctp_pool.json", {"deposits": pool, "updated_at": stamp(now),
                                               "cursor_ms": now * 1000})
    write(data, "provenance/bridge_deposits.json", {"deposits": [], "updated_at": stamp(now)})
    if mirror:
        write(data, "twap_mirror/latest.json", {"findings": [
            {"wallet": C, "counterparty": B, "his_time": (T + 971) * 1000, "key": "wrong-anchor"},
            {"wallet": A, "counterparty": B, "his_time": (T + 900) * 1000,
             "its_time": (T + 950) * 1000, "key": "matched"},
            {"wallet": A, "counterparty": B, "his_time": (T + 8 * DAY) * 1000,
             "key": "wrong-episode"}]})


def test_rolled_off_deposits_are_searchable_when_sender_is_ruled_later(tmp_path):
    data = tmp_path / "data"
    inputs(data, T + 10 * DAY, history=False)
    assert check_rotations.run(data, {"target_wallet": C}, T + 10 * DAY)["findings"] == []
    inputs(data, T + 40 * DAY, deposits=False, mirror=True)
    report = check_rotations.run(data, CONFIG, T + 40 * DAY)
    assert report["status"] == "ok"
    assert len(report["findings"]) == 1
    f = report["findings"][0]
    assert f["anchor"] == A and f["wallet"] == B and f["historical"]
    assert f["corroboration"] == [{"kind": "twap_mirror", "ref": "matched"}]
    assert f["first_match_ts"] == T + 733 and f["first_seen_ts"] == T + 40 * DAY
    assert report["registered"] == 1
    again = check_rotations.run(data, CONFIG, T + 40 * DAY + 600)
    assert again["registered"] == 0 and again["findings"] == report["findings"]
    (candidate,) = candidate_registry.iter_candidates(data)
    assert candidate["wallet"] == B and len(candidate["observations"]) == 1
    assert candidate["observations"][0]["research_only"]
    assert run_provenance.queue(data, [], {}, {C, A})[0][2] == B


def test_incomplete_read_is_visible_and_does_not_clear_prior_positive(tmp_path):
    data = tmp_path / "data"
    now = T + DAY
    inputs(data, now)
    original = check_rotations.run(data, CONFIG, now)
    (data / "correlations/cctp_pool.json").write_text("{", encoding="utf-8")
    write(data, "trace/registry/aa.json", {A: {"hl": {"read_ok": False}}})
    report = check_rotations.run(data, CONFIG, now + 120)
    assert report["status"] == "partial" and report["coverage"]["issues"]
    assert report["findings"] == [dict(original["findings"][0], retained_since=now + 120)]
    assert report["registered"] == 0
    assert feed_health.BLIND_CHECKS["split funding"](report)
    assert not feed_health.BLIND_CHECKS["split funding"](original)


def test_contradicted_credit_stays_visible_but_cannot_feed_current_detectors(tmp_path, monkeypatch):
    data = tmp_path / "data"
    now = T + DAY
    inputs(data, now)
    original = check_rotations.run(data, CONFIG, now)
    path = data / "correlations/cctp_pool.json"
    pool = json.loads(path.read_text())
    pool["deposits"].append(dict(pool["deposits"][0], amount=1))
    write(data, "correlations/cctp_pool.json", pool)
    incomplete = check_rotations.run(data, CONFIG, now + 1)
    repeat = check_rotations.run(data, CONFIG, now + 2)
    assert incomplete["coverage"]["conflicts"] == 1
    assert repeat["findings"] == [dict(original["findings"][0], retained_since=now + 1)]
    assert not repeat["registered"]
    # The deposit stream can independently select the same address.
    assert all(reason != "split funding" for *_, reason in run_provenance.queue(data, [], {}, {A, C}))
    monkeypatch.setattr(roster, "DATA_DIR", data)
    monkeypatch.setattr(roster, "ROSTER_DIR", data / "roster")
    doc = roster.build_roster(CONFIG)
    assert all("split_funding" not in r["evidence"] for r in doc["wallets"] if r["wallet"] == B)
    inputs(data, now + 3)
    assert check_rotations.run(data, CONFIG, now + 3)["findings"] == original["findings"]


def test_highest_priority_deposit_lead_stays_and_another_slot_rotates_within_budget():
    wallets = ["0x" + c * 40 for c in "bdef"]
    rows = [{"wallet": w, "tier": "WATCH", "evidence": {"split_funding": {
        "settlement": {"status": "matched" if w == B else "partial"}, "first_seen_ts": T + i}}}
            for i, w in enumerate(wallets)]
    observed = set()
    for n in range(3):
        doc = {"computed_at": stamp(T + 6 * 3600 * n), "wallets": rows}
        ordered = roster.detector_candidates(CONFIG, doc, 3, casebook={"cases": []})
        assert len(ordered) == 3 and ordered[:2] == [A, B]
        assert ordered == roster.detector_candidates(CONFIG, doc, 3, casebook={"cases": []})
        observed.add(ordered[-1])
    assert observed == set(wallets[1:])


def test_bad_source_lag_is_not_coverage_and_rejected_or_service_wallets_do_not_enter_queue(tmp_path):
    for i, extra in enumerate([{"known_service_addresses": [B]},
                               {"casebook_rulings": {B: {"verdict": "not_him"}}},
                               {"known_self_wallets": [A, B]}]):
        data = tmp_path / str(i)
        inputs(data, T + DAY)
        report = check_rotations.run(data, {**CONFIG, **extra}, T + 2 * DAY)
        assert report["status"] == "partial" and not report["findings"]
        assert not candidate_registry.iter_candidates(data)


def test_new_payments_to_the_same_recipient_have_separate_detection_dates_and_checks(tmp_path):
    data = tmp_path / "data"
    now = T + 1000
    inputs(data, now)
    cfg = {"target_wallet": A}
    calls = []
    def verify(row):
        calls.append(row["match_ts"])
        return {"status": "partial", "payments": []}
    def append_episode(file, key):
        path = data / file
        obj = json.loads(path.read_text())
        rows = obj["deposits"] if key == "deposits" else obj[A]["hl"][key]
        if key == "exit_history":
            for i, r in enumerate(rows):
                r["nonce"] = i + 1
        rows.extend([{**r, "ts": r["ts"] + 4000, "hash": "0x" + ("a" if key == "deposits" else "b") * 63 + str(i),
                      "nonce": i + 4} for i, r in enumerate(rows)])
        write(data, file, obj)
    append_episode("trace/registry/aa.json", "exit_history")
    matches = check_rotations.run(data, cfg, now, verify=verify)["findings"]
    assert len(matches) == 1
    append_episode("correlations/cctp_pool.json", "deposits")
    result = check_rotations.run(data, cfg, now + 4000, verify=verify)
    new, original = result["findings"]
    assert calls == [T + 733, T + 4733]
    assert (new["first_seen_ts"], original["first_seen_ts"]) == (now + 4000, now)
    assert original == matches[0] and result["registered"] == 1
    candidate, = candidate_registry.iter_candidates(data)
    assert len(candidate["observations"]) == 2


def test_context_enters_casebook_and_bounded_enrichment_without_casting_a_vote(tmp_path, monkeypatch):
    data = tmp_path / "data"
    inputs(data, T + DAY)
    check_rotations.run(data, CONFIG, T + DAY)
    monkeypatch.setattr(roster, "DATA_DIR", data)
    monkeypatch.setattr(roster, "ROSTER_DIR", data / "roster")
    doc = roster.build_roster(CONFIG)
    row = next(r for r in doc["wallets"] if r["wallet"] == B)
    assert row["tier"] == "WATCH" and not row["vectors"] and not row["identity_confirmed"]
    assert row["vector_count"] == 0
    verdict = extract.classify_row(row, CONFIG)
    assert verdict["status"] == "admitted"
    item = next(i for i in verdict["items"] if i["kind"] == "split_funding")
    assert score.item_values({**item, "status": "current"}) == (0.0, 0.0, 0.0)
    assert item["facts"]["exits"][0]["hash"] == "0x" + "1" * 64
    ranked = {"wallets": [{"wallet": D, "tier": "POSSIBLE"}, row]}
    assert roster.detector_candidates(CONFIG, ranked, 2, casebook={"cases": []}) == [A, B]
    assert roster.detector_candidates(CONFIG, ranked, 1, casebook={"cases": []}) == [A]
    assert json.loads((data / "rotations/latest.json").read_text())["findings"][0]["wallet"] == B


def test_uncertain_and_malformed_mirrors_are_never_corroboration(tmp_path):
    data = tmp_path / "data"
    inputs(data, T + DAY)
    event = {"wallet": A, "counterparty": B, "key": "x", "his_time": (T + 900) * 1000}
    write(data, "twap_mirror/latest.json", {"findings": [
        {**event, "his_time": "bad"},
        *[{**event, "match_state": state} for state in ("provisional", "competing", "left_censored")]]})
    report = check_rotations.run(data, CONFIG, T + DAY)
    assert report["status"] == "partial"
    assert report["findings"][0]["corroboration"] == []
    assert "invalid twap_mirror finding" in report["coverage"]["issues"]


def test_a_summary_only_hub_or_deposit_account_is_blocked_without_an_edge_class(tmp_path):
    for flag in ("hub", "deposit_hub"):
        data = tmp_path / flag
        inputs(data, T + DAY)
        write(data, "trace/registry/bb.json", {B: {"hl": {flag: True}}})
        report = check_rotations.run(data, CONFIG, T + DAY)
        assert report["findings"] == [] and report["suppressed"] == 1
        assert not candidate_registry.iter_candidates(data)
