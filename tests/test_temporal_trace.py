"""Time and value conservation on the same observables used by the trace job."""

import pytest

from src.trace import engine, hl_ledger, value

SEED, X, Y, Z, COLD, TOKEN, FAKE = ("0x" + c * 40 for c in "abcdef1")


def leg(src, dst, usd, ts, *, token=TOKEN, chain="arbitrum", amount=None, tag=""):
    return {"id": f"{ts}-{src}-{dst}-{tag}", "src": src, "dst": dst, "ts": ts,
            "chain": chain, "kind": "erc20", "asset": "USDC", "token_address": token,
            "amount": usd if amount is None else amount, "amount_usd": usd,
            "tx_hash": f"tx{ts}{tag}"}


def trace(*rows, **kwargs):
    return value.his_money(list(rows), seeds={SEED}, boundaries=set(), **kwargs)


def test_later_deposit_cannot_cover_a_payment_and_later_noise_cannot_dilute_it():
    early = leg(X, Y, 100, 1)
    money = leg(SEED, X, 100, 2)
    late = leg(X, Z, 100, 3)
    result = trace(late, early, money, leg(COLD, X, 900, 4))
    assert Y not in result
    assert result[Z]["in_usd"] == 100
    assert result[X]["share"] == 0.1  # share of all observed inflow remains useful for triage


def test_upstream_requires_prior_funding_and_reports_the_original_transfer_direction():
    rows = [leg(Y, X, 80, 10), leg(X, SEED, 50, 11), leg(Z, X, 50, 12)]
    result = trace(*rows, upstream=True)
    assert Z not in result
    assert result[Y]["in_usd"] == 50
    assert [(h["src"], h["dst"], h["ts"]) for h in result[Y]["path"]] == [
        (Y, X, 10), (X, SEED, 11)]


@pytest.mark.parametrize("extra", [{"chain": "base"}, {"token": FAKE}, {"token": None}])
def test_no_implicit_bridge_or_ticker_swap(extra):
    assert Y not in trace(leg(SEED, X, 100, 10), leg(X, Y, 100, 11, **extra))


def test_spent_value_is_gone_even_if_payment_was_to_a_boundary():
    result = value.his_money([leg(SEED, X, 100, 1), leg(X, COLD, 70, 2), leg(X, Y, 300, 3),
                              leg(X, Z, 300, 4)], seeds={SEED}, boundaries={COLD})
    assert result[Y]["in_usd"] == 30
    assert Z not in result


def test_no_inflation_through_round_trips_or_the_same_event_twice():
    deposit = leg(SEED, X, 100, 1)
    result = trace(deposit, deposit, leg(X, Y, 80, 2), leg(Y, X, 80, 3), leg(X, Z, 100, 4))
    assert result[X]["in_usd"] == 100
    assert result[Y]["in_usd"] == 80
    assert result[Z]["in_usd"] == 20


def test_conflicting_versions_stop_propagation_in_both_directions_regardless_of_order():
    debit = leg(X, Y, 100_000, 2)
    changed = {**debit, "amount": 1, "amount_usd": 1}
    rows = [leg(SEED, X, 100_000, 1), debit, changed, leg(X, Z, 100_000, 3)]
    stats = {}
    assert trace(*rows, diagnostics=stats) == trace(*reversed(rows))
    assert stats["conflicts"] == 1
    assert set(trace(*rows)) == {X}
    upstream = [leg(Z, Y, 100_000, 1), debit, changed, leg(Y, SEED, 100_000, 3)]
    assert set(trace(*upstream, upstream=True)) == {Y}
    report = run_edges(rows)
    assert report["flow_coverage"]["conflicts"] == 1
    assert report["flow_coverage"]["uncertain_endpoints"] == 2
    assert not run_edges(upstream)["upstream_paths"]


def test_removed_copy_cannot_become_a_trace_or_a_funder_even_if_it_arrives_last():
    edge = leg(X, SEED, 100_000, 1)
    rows = [edge, dict(edge, removed=True)]
    assert not trace(*rows, upstream=True) and not trace(*reversed(rows), upstream=True)
    assert not run_edges(rows)["funders"]


def test_separate_transactions_do_not_collapse_into_one_missing_identifier():
    rows = [dict(leg(addr, SEED, 100_000, i), id=None) for i, addr in enumerate((X, Y), 1)]
    result = run_edges(rows)
    assert {r["address"] for r in result["funders"]} == {X, Y}


def test_unordered_spends_share_a_finite_balance_without_using_simultaneous_credits():
    rows = [leg(SEED, X, 90, 1), leg(X, Y, 300, 2), leg(X, Z, 150, 2),
            leg(SEED, X, 900, 2), leg(Y, COLD, 50, 2)]
    result = trace(*rows)
    assert result == trace(*reversed(rows))
    assert result[Y]["in_usd"] == 60
    assert result[Z]["in_usd"] == 30
    assert COLD not in result


def test_path_exposes_one_real_supporting_route_and_caps_by_token_units_and_cost():
    raw = [leg(SEED, X, 100, 1, amount=10), leg(X, Y, 100, 2, amount=5),
           leg(X, Z, 20, 3, amount=10)]
    edges = engine.l1_edges(raw)
    result = trace(*edges)
    assert result[Y]["in_usd"] == 50
    assert result[Z]["in_usd"] == 10
    assert result[Y]["path_usd"] == 50
    assert [h["tx_hash"] for h in result[Y]["path"]] == ["tx1", "tx2"]
    assert all(h["token_address"] == TOKEN for h in result[Y]["path"])


def test_an_unpriced_debit_spends_units_without_inventing_usd():
    result = trace(leg(SEED, X, 100, 1), leg(X, Y, None, 2, amount=90), leg(X, Z, 100, 3))
    assert result[Z]["in_usd"] == 10
    assert result[Y]["in_usd"] == 0 and result[Y]["unvalued"] == 1


def test_a_tiny_direct_edge_does_not_mask_a_later_substantial_indirect_route():
    result = trace(leg(SEED, Y, 1, 1), leg(SEED, X, 500, 2), leg(X, Y, 400, 3))
    assert result[Y]["in_usd"] == 401
    assert [h["tx_hash"] for h in result[Y]["path"]] == ["tx2", "tx3"]


def test_unknown_intermediary_and_vault_cannot_become_an_attribution_path():
    rows = [leg(SEED, X, 100_000, 1), leg(X, Y, 100_000, 2)]
    reg = {X: {"l1": {"swept_at": "2026-01-01T00:00:00+00:00"}},
           Y: {"hl": {"rows": 5, "read_ok": True}, "his_money": {"in_usd": 1e5}}}

    class Unmeasured:
        def cached(self, address, chain):
            return None

    engine.run(cluster={SEED}, registry=reg, hl_store={}, previous=None,
               l1_records_for=lambda addrs: {SEED: rows}, hl_post=None, activity=Unmeasured(),
               sweep=None, services=set(), inferred=set(),
               budgets={"classify_reads": 0, "hl_reads": 0, "l1_sweeps": 0})
    assert reg[X]["his_money"]["in_usd"] == 100_000
    assert "his_money" not in reg.get(Y, {})
    edges = hl_ledger.normalise([
        {"time": 1000, "hash": "0xa", "delta": {"type": "vaultDeposit", "vault": X, "usdc": "50"}},
        {"time": 2000, "hash": "0xb", "delta": {"type": "vaultWithdraw", "vault": X,
                                               "user": Y, "netWithdrawnUsd": "50"}}], SEED)
    assert Y not in trace(*edges)


def run_edges(rows, *, ledgers=None, reg=None, services=()):
    class Measured:
        def cached(self, address, chain):
            return {"is_contract": False, "txs": 3, "token_transfers": 4}

    return engine.run(cluster={SEED}, registry=reg or {}, hl_store=ledgers or {}, previous=None,
                      l1_records_for=lambda addrs: {SEED: rows}, hl_post=None, activity=Measured(),
                      sweep=None, services=set(services), inferred=set(),
                      budgets={"classify_reads": 0, "hl_reads": 0, "l1_sweeps": 0})


@pytest.mark.parametrize("direct", [1, 20_000])
def test_an_indirect_upstream_path_cannot_inflate_direct_payments_or_hide_itself(direct):
    r = run_edges([leg(X, Y, 500_000, 100), leg(Y, SEED, 500_000, 101),
                   leg(X, SEED, direct, 102)])
    direct_row = next((row for row in r["funders"] if row["address"] == X), None)
    if direct == 1:
        assert not direct_row
    else:
        assert direct_row["paid_him_usd"] == direct
        assert [h["tx_hash"] for h in direct_row["path"]] == ["tx102"]
    upstream = next(row for row in r["upstream_paths"] if row["address"] == X)
    assert upstream["in_usd"] == 500_000 and upstream["depth"] == 2
    assert [h["tx_hash"] for h in upstream["path"]] == ["tx100", "tx101"]


def test_funding_sources_have_to_precede_the_payment_on_the_same_rail():
    r = run_edges([leg(COLD, X, 500_000, 99), leg(Y, X, 500_000, 100, token=FAKE),
                   leg(X, SEED, 500_000, 101), leg(Z, X, 100_000, 102)], services={COLD})
    funder, = r["funders"]
    assert funder["funded_by"] == [{"address": COLD, "class": engine.SERVICE}]


def test_vaults_and_partly_read_hl_only_intermediaries_cannot_be_reached_or_relay():
    edges = hl_ledger.normalise([
        {"time": 1000, "hash": "0x1", "delta": {"type": "vaultDeposit", "vault": X, "usdc": "50000"}},
        {"time": 2000, "hash": "0x2", "delta": {"type": "send", "user": SEED,
                                               "destination": Y, "token": "USDC", "amount": "50000"}},
        {"time": 3000, "hash": "0x3", "delta": {"type": "send", "user": Y,
                                               "destination": Z, "token": "USDC", "amount": "50000"}},
    ], SEED)
    reg = {w: {"hl": {"rows": 2, "read_ok": True, "read_at": "2026-12-05T00:00:00+00:00",
                     "incomplete": w == Y}} for w in (X, Y, Z)}
    r = run_edges([], ledgers={SEED: edges}, reg=reg)
    assert r["reached_hl_accounts"] == []
    assert "his_money" not in reg[Z]
    assert reg[X]["class"] in engine.BOUNDARY_CLASSES


def test_shared_hypercore_deposit_rejects_cross_chain_spam_and_service_sources():
    def send(src, n, amount):
        return {"time": n * 1000, "hash": f"0x{n}", "delta": {
            "type": "send", "token": "USDC", "user": src, "destination": X, "amount": str(amount)}}

    edges = hl_ledger.normalise([send(SEED, 1, 100000), send(COLD, 2, 50000),
                                 send(Y, 3, 0.0001), send(Z, 4, 5000)], X)
    reg = {X: {"hl": {"deposit_hub": FAKE, "rows": 8, "read_ok": True,
                      "read_at": "2026-12-05T00:00:00+00:00"}}}
    r = run_edges([leg(TOKEN, X, 9000, 6)], ledgers={X: edges}, reg=reg, services={COLD})
    link, = r["links"]
    assert link["wallet"] == Z and link["outsider_usd"] == 5000
    assert link["tx_hash"] == "0x4" and link["anchor_tx_hash"] == "0x1"


def test_alert_names_estimate_and_path_without_claiming_control(monkeypatch):
    from src import alerts

    messages = []
    monkeypatch.setattr(alerts, "_send_with_cooldown", lambda *args: messages.append(args))
    row = trace(leg(SEED, X, 500_000, 1), leg(X, Y, 300_000, 2))[Y]
    alerts.alert_trace_reached({"address": Y, "hl_rows": 10, **row})
    _, _, subject, body = messages[0]
    assert "estimated" in subject.lower()
    assert "tx1" in body and "tx2" in body and "arbitrum" in body
    assert "ownership" in body.lower() and "300,000" in body


def test_a_fourth_hop_is_reachable_even_if_only_previous_pass_histories_are_loaded():
    class Activity:
        def cached(self, address, chain):
            return {"is_contract": False, "txs": 4, "token_transfers": 5}

    wallets = [SEED, X, Y, Z, COLD, FAKE]
    edges = [leg(w, wallets[i + 1], 500_000, 100 + i) for i, w in enumerate(wallets[:-1])]
    reg = {COLD: {"hl": {"rows": 2, "read_ok": True, "read_at": "2026-12-05T00:00:00+00:00"}}}
    r = engine.run(cluster={SEED}, registry=reg, hl_store={}, previous=None,
                   l1_records_for=lambda addrs: {
                       w: [e for e in edges if w in (e["src"], e["dst"])] for w in addrs},
                   hl_post=None, activity=Activity(), sweep=None, services=set(), inferred=set(),
                   already_swept=set(wallets),
                   budgets={"classify_reads": 0, "hl_reads": 0, "l1_sweeps": 0})
    reached, = r["reached_hl_accounts"]
    assert reached["address"] == COLD and len(reached["path"]) == 4
    assert "his_money" not in reg.get(FAKE, {})


def test_circle_forwarder_is_a_service_before_any_activity_read():
    from src.cctp_feed import FORWARDER_FALLBACK
    assert engine.classify(FORWARDER_FALLBACK, {}, cluster=set(), services=set(),
                           inferred=set(), activity=[]) == engine.SERVICE
