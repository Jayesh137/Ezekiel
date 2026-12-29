"""Replaying later evidence may measure a frozen list only."""

import json
from copy import deepcopy

import pytest

from scripts import replay_venue_relays as replay


def test_joint_retrieval_deduplicates_endpoints_and_ignores_later_contract_labels():
    snap = dict(cutoff="2026-12-09T18:32:06+00:00", commit=replay.CUTS[1], anchors=["x"])
    graph = dict(snap, direct=["a"], review={"findings": [{"wallet": "a"}, {"wallet": "b"}]},
                 updated_token_registry_only={"findings": [{"wallet": "e"}]})
    style = dict(snap, review={"leads": [{"wallet": "a"}, {"wallet": "c"}]})
    venue = dict(snap, leads=[dict(payer="c", wallet="d", payer_enrolled=False),
                              dict(payer="x", wallet="e", payer_enrolled=True)])
    rows = replay.combined(venue, graph, style, {"a", "b", "d", "e"})
    assert [r["unique_wallets"] for r in rows] == [1, 2, 3, 4]
    assert [r["later_hits"] for r in rows] == [1, 2, 2, 3]
    assert rows[-1]["additional"] == ["d"]
    for change in (dict(commit=replay.CUTS[2]), dict(anchors=[]), dict(cutoff="2026-12-16T00:00:00Z")):
        with pytest.raises(ValueError, match="snapshot"):
            replay.combined(venue, {**graph, **change}, style, set())
        with pytest.raises(ValueError, match="snapshot"):
            replay.combined(venue, graph, {**style, **change}, set())


def test_payment_replay_needs_both_matching_ledgers_and_rejects_an_omitted_competitor():
    doc = json.loads(replay.WITNESSES.read_text(encoding="utf-8"))
    ref, = [k for k, r in doc["credit_reads"].items() if r["fixture"] == "direct_burn"]
    read = doc["credit_reads"][ref]
    payer = doc["observations"][ref]["request"]["user"]
    entry = dict(credit_ref=ref, payer=payer, wallet=read["request"]["user"], first_ts=1794596324,
                 credit_ts=1794596590, credit_usd=1079809.8, payment_refs=[], via="circle")
    initial = deepcopy(entry)
    verified = replay.check_payments([entry], doc)
    assert entry == initial and verified["payment_verified"] == 1
    row, = verified["results"]
    assert row["ingress"] == "cctp_direct" and row["ordered_capacity_usd"] == 1078759.8
    assert row["ownership"] == "unverified"
    for change in (dict(other_times_ms=[1794596590200]), dict(rows=3),
                   dict(request={**read["request"], "user": payer})):
        other = {**doc, "credit_reads": {ref: {**read, **change}}}
        assert replay.check_payments([entry], other)["payment_verified"] == 0
    assert replay.check_payments([entry], {**doc, "observations": {}})["payment_verified"] == 0
    assert replay.check_payments([entry], {**doc, "credit_reads": {}})["payment_verified"] == 0
    assert replay.check_payments([dict(entry, credit_usd=1079999)], doc)["payment_verified"] == 0
