"""A label expands the search perimeter. Every control decision needs its own evidence."""

from copy import deepcopy

import pytest

from scripts import check_gcr_wallets as job
from src import alerts, relay_watch
from src import gcr_wallets as gcr
from src.boundary import attribution, perimeter, provenance
from tests.test_gcr_wallets import DATA, NOW, SHARER, fresh_pool, quiet_states, sharer_report

A, B, D, E = ("0x" + h * 40 for h in "abde")
LABELS = {"addresses": {A: {"tier": "linked"}, B: {"tier": "confirmed"},
                        D: {"tier": "exchange_deposit"}}}
CONFIG = {"target_wallet": A, "known_self_wallets": [A]}


def build(config=CONFIG, **kwargs):
    inputs = dict(config=config, sentinels={}, trace_report={}, trace_registry={}, solana={},
                  associates_found={}, families={}, services=set(), previous=None,
                  now_iso=NOW.isoformat(), gcr=gcr.perimeter_rows(config, LABELS))
    return perimeter.build(**{**inputs, **kwargs})


def event(source, target, direction="in"):
    return attribution.event(source="hl_send", direction=direction, hl_account=target,
                             counterparty=source, chain="hyperliquid", ts=100, ref="tx", amount_usd=1e6)


def test_one_individual_ruling_cannot_make_other_labels_anchors_or_voting_members():
    current = build()
    assert current["members"][A]["role"] == "core"
    assert current["members"][B]["research_only"] and current["members"][D]["research_only"]
    legacy = {"members": {A: current["members"][A],
                          B: dict(address=B, role="identity", weight=1, sources=["gcr_labels"]),
                          D: dict(address=D, role="deposit", weight=1, sources=["gcr_labels"])}}
    for doc in (current, legacy):
        before = deepcopy(doc)
        index = perimeter.Index(doc)
        for source in (B, D):
            member = index.get(source)
            assert member["weight"] < relay_watch.HIS_MIN_WEIGHT
            for direction in ("in", "out"):
                row = attribution.classify(event(source, E, direction), index)
                assert row and row["severity"] is None and row["vote"] is None
            src = dict(member, member=source, hop=1, entry="t", **{"class": "perimeter"})
            hit, = provenance.findings({"account": E, "entries": [], "sources": [src]})
            assert not hit["severity"] and not hit["vote"]
            # A watch label must not conceal an actual transfer to an unapproved address.
            assert attribution.classify(event(source, A, "out"), index)["kind"] == attribution.KIND_HIS_ACCOUNT_PAID_OUTSIDE
            assert attribution.classify(event(A, source), index)["vote"] == "transfer"
        assert doc == before


def test_independent_adjudication_or_sentinel_can_supply_a_separate_role():
    cfg = {**CONFIG, "casebook_rulings": {B: {"verdict": "him"}}}
    index = perimeter.Index(build(cfg, sentinels={D: {"reason": "measured forwarding"}}))
    assert attribution.classify(event(B, E), index)["vote"] == "transfer"
    assert attribution.classify(event(D, E, "out"), index)["vote"] == "linkage"
    assert relay_watch.weight(index, D) == 0, "a custodian cannot supply attributed principal"
    assert relay_watch.weight(index, B) == 1
    denied = {**CONFIG, "casebook_rulings": {B: {"verdict": "not_him"}}}
    assert B not in build(denied)["members"]


def test_an_incomplete_read_is_not_clean_even_if_nothing_paged():
    report = gcr.build_report(hl_states={}, bridge_pool=fresh_pool(), data=DATA, now=NOW)
    assert report["unreadable"] and not report["clean"]
    assert report["coverage"] == "partial" and not any(report["due"].values())


@pytest.mark.parametrize("role", ["agent", "vault", "missing", "unrecognised", None, ""])
def test_a_sender_with_an_address_role_does_not_necessarily_have_a_trading_account(role):
    report = sharer_report([dict(SHARER)], {"0xnew": {"class": "quiet", "hl_role": role}},
                           previous={"sharers_seen": []})
    assert not report["due"]["new_hl_accounts"] and not report["sharer_hl_accounts"]
    row, = report["sharers"]
    assert row["hl_role"] == role and row["ownership"] == "unverified"


def test_two_deposits_do_not_create_two_account_alerts_or_an_identity(monkeypatch):
    addresses = deepcopy(DATA)
    addresses["addresses"]["0x222"] = {"tier": "exchange_deposit"}
    report = gcr.build_report(hl_states=quiet_states(addresses), bridge_pool=fresh_pool(), data=addresses, now=NOW,
                              sharers=[SHARER, {**SHARER, "deposit": "0x222"}],
                              sharer_reads={"0xnew": {"class": "quiet", "hl_role": "user"}},
                              previous={"sharers_seen": []}, ruled={"0xbbb"})
    assert len(report["sharers"]) == 2
    hit, = report["due"]["new_hl_accounts"]
    assert hit["ownership"] == "unverified" and hit["research_only"]
    assert "ownership" in report["reading"].lower() and "a wallet of his" not in report["reading"].lower()
    messages = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda *a: messages.append(a) or True)
    for ruled in (True, False):
        assert alerts.alert_gcr("new_hl_accounts", hit, ruled=ruled)
        _, _, subject, body = messages[-1]
        assert SHARER["tx_hash"] in body and SHARER["address"] in body
        assert "ownership" in body.lower() and "unverified" in body.lower()
        assert "of his" not in subject.lower() and "trades" not in subject.lower()


def test_deduplicate_repeated_payment_records_and_retain_the_witness_that_moved_value():
    payment = dict(src=E, chain="ethereum", tx_hash="0x" + "3"*64, ts=20, usd=60)
    assert gcr.deposit_sharers({D: [payment, payment]}, LABELS) == []
    second = {**payment, "tx_hash": "0x" + "4"*64, "ts": 30}
    dust = {**payment, "tx_hash": "0x" + "2"*64, "usd": None, "ts": 10}
    row, = gcr.deposit_sharers({D: [dust, payment, second, second]}, LABELS)
    assert row["usd"] == 120 and row["tx_hash"] == payment["tx_hash"] and row["count"] == 2
    assert row["last_ts"] == 30 and row["first_ts"] == 20
    assert row["ownership"] == "unverified"
    for value in (float("nan"), float("inf"), -999):
        assert gcr.deposit_sharers({D: [{**payment, "usd": value}]}, LABELS) == []


def test_paged_ledger_includes_boundary_events_once_and_fails_closed_when_saturated(monkeypatch):
    from src.trace import hl_ledger
    monkeypatch.setattr(hl_ledger, "PAGE_ROWS", 3)
    def row(t, h):
        return {"time": t, "hash": h, "delta": {"type": "withdraw"}}
    full = [row(100, "1"), row(110, "2"), row(120, "3")]
    def post(body):
        return full if not body["startTime"] else [row(120, "3"), row(120, "4")]
    rows = job._ledger_since(post, lambda _: None, B, 0)
    assert [r["hash"] for r in rows] == ["1", "2", "3", "4"]
    with pytest.raises(RuntimeError, match="saturated"):
        job._ledger_since(lambda _: [row(120, str(i)) for i in range(3)], lambda _: None, B, 0)


@pytest.mark.parametrize("legacy", [True, False])
def test_a_saved_label_keeps_its_witness_and_never_adds_casebook_weight(tmp_path, monkeypatch, legacy):
    import json

    from src import roster
    from src.casebook import extract

    monkeypatch.setattr(roster, "DATA_DIR", tmp_path)
    member = {"address": B, "role": "identity", "weight": 1, "sources": ["gcr_labels"]}
    finding = {"kind": "his_world_funded_outside_account", "hl_account": E,
               "amount_usd": 1e6, "ref": "old", "member": B,
               "severity": "CRITICAL", "vote": "transfer", "role": "identity"}
    if not legacy:
        finding.update(research_only=True, vote=None, role="associate", severity=None)
    for name, data in (("perimeter", {"members": {B: member}}), ("boundary", {"findings": [finding]})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "latest.json").write_text(json.dumps(data))
    r, = [r for r in roster.build_roster(CONFIG)["wallets"] if r["wallet"] == E]
    witness, = r["evidence"]["boundary"]
    assert witness["ref"] == "old" and witness["research_only"]
    assert witness["vote"] is None and r["vectors"] == []
    items, _ = extract.extract_items(r, CONFIG)
    assert [item["kind"] for item in items] == ["watchlist_contact"]
    assert not extract.supporting(items[0])


def test_interval_before_new_perimeter_keeps_only_independent_evidence(tmp_path):
    import json

    for name, data in (("labels/gcr_addresses", LABELS),
                       ("perimeter/latest", build(sentinels={D: {"reason": "verified"}}))):
        path = tmp_path / f"{name}.json"
        path.parent.mkdir()
        path.write_text(json.dumps(data))
        review = perimeter.review_only_members(tmp_path, CONFIG)
        assert B in review and A not in review
    assert D not in review


def test_existing_case_retains_historical_witness_but_voids_only_unsupported_weight():
    from src.casebook import cases
    case, _ = cases.new_case(E, 1000, [], "live")
    for key, members in (("boundary_transfer", [B]), ("boundary_member", [B, A]),
                         ("boundary_deposit_address", [D]), ("circle_flow", [B])):
        case["evidence"][key] = {"kind": key, "status": "lapsed",
                                 "facts": {"rows": [{"member": addr} for addr in members]}}

    events = cases.rejudge_watchlist(case, {B}, at_ms=3000, origin="live")
    assert [e["detail"]["key"] for e in events] == ["boundary_transfer"]
    item = case["evidence"]["boundary_transfer"]
    assert cases.effective_status(item) == "invalidated" and item["facts"]["rows"][0]["member"] == B
    assert not cases.rejudge_watchlist(case, set(), at_ms=4000, origin="live")
    assert cases.effective_status(item) == "invalidated", "a missing label alone cannot restore support"
    item["facts"]["rows"] = [{"member": A, "vote": "transfer", "research_only": False}]
    restored, = cases.rejudge_watchlist(case, {B}, at_ms=5000, origin="live")
    assert restored["kind"] == "evidence_revalidated" and cases.effective_status(item) == "lapsed"


def test_restored_independent_role_drops_stale_review_flags():
    row = attribution.classify(event(B, E), perimeter.Index(build()))
    assert row["research_only"]
    current = perimeter.Index(build({**CONFIG, "casebook_rulings": {B: {"verdict": "him"}}}))
    revised = attribution.classify(row, current)
    assert revised["vote"] == "transfer" and not revised.get("research_only")


def test_an_inconsistent_saved_watch_source_never_becomes_a_transfer():
    bad = {"address": B, "member": B, "class": "perimeter", "weight": 1, "role": "identity",
           "research_only": True, "hop": 1, "entry": "x"}
    record = {"account": E, "sources": [bad]}
    assert provenance.verdict(record) != "touches_his_world"
    hit, = provenance.findings(record)
    assert not hit["severity"] and not hit["vote"]
