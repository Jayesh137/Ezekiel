"""Re-evaluate what was observed without converting old guesses into funding."""

import json

from scripts import run_provenance as rp
from src.boundary import perimeter, provenance
from tests.test_boundary_provenance import INDEX, NEW, QUIET, T, label_of
from tests.test_provenance_evidence import NOW, resolve, send
from tests.test_run_provenance import OTHER, _deposit_row, dep, readers, sandbox  # noqa: F401


def test_new_role_and_its_removal_are_reflected_without_rereading_the_account(sandbox):  # noqa: F811
    tmp, sent = sandbox
    path = tmp / "perimeter" / "latest.json"
    report = tmp / "provenance" / "latest.json"
    initial = json.loads(path.read_text())
    r = readers([dep(NEW, 2e5, 900, "tx")],
                ledgers={NEW: _deposit_row(2e5, 1_790_000_900_000)}, inbound={NEW: [(OTHER, 2e5)]})
    rp.main([], readers=r, now="2026-10-06T00:00:00+00:00")
    assert not json.loads(report.read_text())["findings"]
    calls = []
    r = readers(head=1100)
    r["ledger"] = lambda a: calls.append(a) or []
    member = {"address": OTHER, "role": "core", "weight": 1, "why": "new ruling"}
    path.write_text(json.dumps({"members": {**initial["members"], OTHER: member}}))
    rp.main([], readers=r, now="2026-10-06T01:00:00+00:00")
    current = json.loads(report.read_text())
    assert current["reclassified_accounts"] == 1 and current["attempted"] == 0
    hit, = sent["prov"]
    assert hit["retro"] and hit["member"] == OTHER and hit["source_refs"] == ["0x1"]
    assert hit["ts"] == 1_790_000_900 and hit["reclassified_at"] > hit["ts"]
    path.write_text(json.dumps(initial))
    rp.main([], readers=r, now="2026-10-06T02:00:00+00:00")
    assert not json.loads(report.read_text())["findings"] and not calls
    assert len(sent["prov"]) == 1


def test_a_new_service_classification_breaks_the_path_but_keeps_observations():
    rec = resolve([send(QUIET, NEW, NOW)], hop2=[send(T, QUIET, NOW-30)])
    assert provenance.findings(rec)
    assert provenance.reclassify(rec, INDEX, lambda a, _: "exchange" if a == QUIET else None, NOW+200)
    assert not provenance.findings(rec)
    assert rec["verdict"] == "exchange"
    assert len(rec["sources"]) == 2
    assert not provenance.reclassify(rec, INDEX, lambda a, _: "exchange" if a == QUIET else None, NOW+300)
    assert provenance.reclassify(rec, INDEX, label_of, NOW+400)
    assert provenance.findings(rec)[0]["vote"] is None
    assert provenance.reclassify(rec, perimeter.Index({}), label_of, NOW+500)
    assert not provenance.findings(rec)
