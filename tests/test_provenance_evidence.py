"""Reject backward-in-time provenance and unpriced votes, preserving partial evidence."""
from src.boundary import provenance as p
from src.boundary import readers
from tests.test_boundary_provenance import INDEX, NEW, QUIET, T, label_of

NOW = 1_790_000_000


def deposit(ts=NOW):
    return {"hash": f"dep-{ts}", "time": ts * 1000, "delta": {"type": "deposit", "usdc": "1000000"}}


def send(src, dst, ts, amount=1e6):
    return {"hash": f"send-{src}-{ts}", "time": ts * 1000, "delta": {
        "type": "send", "user": src, "destination": dst, "token": "USDC", "amount": str(amount)}}


def payment(ts=NOW-50, **update):
    return {"chain": "arbitrum", "ts": ts, "from": T, "tx_hash": "0xabcd", "usd": 1e6, **update}


def resolve(ledger, inbound=(), gas=None, hop2=()):
    return p.resolve(NEW, ledger=ledger, unit_events=[], index=INDEX, label_of=label_of,
                     read_inbound=lambda *a, **kw: list(inbound), read_first_gas=gas or (lambda *a: None),
                     read_ledger=lambda *a: hop2, circle_source=lambda *a: None, now_ts=NOW+100)


def test_future_second_hop_cannot_displace_the_actual_preceding_source():
    ledger = [send(QUIET, NEW, NOW)]
    future = [send(T, QUIET, NOW+i, 5e6) for i in range(8)]
    assert not p.findings(resolve(ledger, hop2=future))
    prior = send(T, QUIET, NOW - 20)
    rec = resolve(ledger, hop2=[prior, *future])
    hit, = p.findings(rec)
    assert hit["severity"] == "HIGH" and hit["vote"] is None
    assert hit["source_refs"] == [prior["hash"]]
    assert not p.findings(resolve(ledger, hop2=[send(T, QUIET, NOW-p.LOOKBACK_S-1)]))


def test_inbound_amount_requires_timely_material_support_and_no_quote_spoofing():
    for leg in (payment(ts=NOW+60), payment(ts=NOW), payment(ts=NOW-7200),
                payment(usd=None), payment(usd=250), payment(usd=1e9, funding_usd=None)):
        rec = resolve([deposit()], [leg])
        assert not p.findings(rec)
        assert rec["verdict"] == "unresolved" and not rec["complete"]
    for gas in [payment(ts=NOW+10), payment(ts=NOW-25)]:
        rec = resolve([deposit()], gas=lambda *args, gas=gas: gas)
        assert not p.findings(rec) and rec["verdict"] == "unresolved"
        assert bool(rec["sources"]) == (gas["ts"] < NOW)


def test_a_payment_claimed_by_one_deposit_and_page_repeats_do_not_earn_another_vote():
    rec = resolve([deposit(), deposit(NOW+20)], [payment(), payment()])
    hit, = p.findings(rec)
    assert hit["entry_ref"] == deposit()["hash"]
    assert hit["source_refs"] == ["0xabcd"] and hit["source_usd"] == 1e6
    assert hit["severity"] == "CRITICAL"
    assert any(s.get("context_only") for s in rec["sources"])


def test_optional_gas_outage_never_erases_observed_payment():
    def missing(*args):
        raise readers.ReadError("gas service unavailable")

    rec = resolve([deposit()], [payment()], gas=missing)
    assert p.findings(rec)[0]["severity"] == "CRITICAL"
    assert not rec["complete"] and rec["retry"]


def test_partial_ledgers_carry_coverage_at_both_hops_and_keep_positive_observations():
    partial = p.LedgerRows([deposit()], error="interrupted")
    rec = resolve(partial, [payment()])
    assert not rec["complete"] and rec["retry"]
    assert p.findings(rec)[0]["severity"] == "CRITICAL"
    rec = resolve([send(QUIET, NEW, NOW)], hop2=p.LedgerRows([], error="interrupted"))
    assert not rec["complete"] and rec["retry"] and rec["verdict"] == "unresolved"
    assert rec["unreadable"][0]["via"] == QUIET
    limited = resolve(p.LedgerRows([send(QUIET, NEW, NOW)]))
    assert limited["verdict"] == "unresolved" and not limited["complete"] and not limited["retry"]


def test_real_ledger_adapter_keeps_partial_pages_distinct_from_complete_reads(tmp_path, monkeypatch):
    from scripts import run_provenance
    from src.trace import hl_ledger
    monkeypatch.setattr(run_provenance, "make_label_of", lambda *_: label_of)
    monkeypatch.setattr(hl_ledger, "read", lambda *args, **kw: ([deposit()], None, False))
    ledger = run_provenance.default_readers({}, tmp_path, None, 0)["ledger"]
    limited = ledger(NEW)
    assert limited == [deposit()] and isinstance(limited, p.LedgerRows)
    monkeypatch.setattr(hl_ledger, "read", lambda *a, **kw: ([deposit()], None, True))
    assert not isinstance(ledger(NEW), p.LedgerRows)


def transfer_item(**changes):
    item = {"timestamp": "2026-09-28T01:00:00.000Z", "transaction_hash": "0x" + "a" * 64,
            "token": {"symbol": "USDC", "address_hash": "0xaf88d065e77c8cc2239327c5edb3a432268e5831",
                      "exchange_rate": "1.25"}, "from": {"hash": T}, "to": {"hash": NEW},
            "total": {"value": str(1000000 * 10**6), "decimals": "6"}}
    return {**item, **changes}


def test_provider_quote_is_distinct_from_verified_usdc_units():
    from copy import deepcopy
    good = transfer_item()
    clean = readers._transfer(good, "arbitrum")
    assert clean["usd"] == 1250000 and clean["funding_usd"] == 1000000
    for field, value in (("address_hash", T), ("symbol", "USDT")):
        bad = deepcopy(good)
        bad["token"][field] = value
        leg = readers._transfer(bad, "arbitrum")
        assert leg["funding_usd"] is None and leg["usd"] == 1250000
    good["total"]["decimals"] = "0"
    assert readers._transfer(good, "arbitrum")["funding_usd"] is None


def test_transfer_paging_limit_and_later_failure_preserve_evidence_with_different_retry_policy():
    doc = {"items": [transfer_item()], "next_page_params": {"block_number": 100}}

    def pages(url, params):
        if "block_number" in params:
            raise OSError("blocked")
        return doc

    for limit in [1, 2]:
        prefix = readers.inbound_transfers("arbitrum", NEW, since_ts=0, until_ts=2_000_000_000,
                                           budget=readers.Budget(3), get=pages, has_key=False, pages=limit)
        assert len(prefix) == 1 and isinstance(prefix, readers.PartialRows)
        assert prefix.transient == (limit == 2)
        rec = p.resolve(NEW, ledger=[deposit(prefix[0]["ts"] + 30)], unit_events=[], index=INDEX,
                        label_of=label_of, read_inbound=lambda *a, data=prefix, **kw: data,
                        read_first_gas=lambda *a: None, read_ledger=lambda *a: [],
                        circle_source=lambda *a: None, now_ts=2_000_000_000)
        assert not rec["complete"] and rec["retry"] == (limit == 2)
        assert p.findings(rec)[0]["source_usd"] == 1e6


def test_untrusted_execution_and_wrong_recipient_cannot_be_a_new_gas_or_payment_source():
    frm, when = {"hash": T}, "2026-09-28T01:00:00.000Z"
    failed = {"status": "error", "value": "123", "from": frm, "timestamp": when}
    wrong = dict(failed, status="ok", to={"hash": QUIET})

    def http(url, _params):
        if url.endswith("counters"):
            return {"transactions_count": "2"}
        if url.endswith("transactions"):
            return {"items": [failed, wrong]}
        return {"items": [transfer_item(to={"hash": QUIET}), transfer_item(removed=True)]}

    assert not readers.first_gas("arbitrum", NEW, budget=readers.Budget(4), get=http, has_key=False)
    assert not readers.inbound_transfers("arbitrum", NEW, since_ts=0, until_ts=2_000_000_000,
                                          budget=readers.Budget(4), get=http, has_key=False)


def test_a_single_earlier_second_hop_cannot_back_multiple_new_ledger_payments():
    ledger = [send(QUIET, NEW, NOW), send(QUIET, NEW, NOW+30)]
    upstream = send(T, QUIET, NOW-60)
    rec = resolve(ledger, hop2=[upstream, upstream])
    assert [x["entry_ref"] for x in p.findings(rec)] == [ledger[0]["hash"]]
    assert len(p.findings(resolve(ledger, hop2=[upstream, send(T, QUIET, NOW+10)]))) == 2


def test_two_disagreeing_observations_at_one_log_position_are_not_two_payments():
    rows = [payment(usd=110_000, log_index=1), payment(usd=120_000, log_index=1)]
    rec = resolve([deposit()], inbound=rows)
    assert not p.findings(rec)
    assert not rec["complete"]
    rec = resolve([deposit()], inbound=[rows[0], dict(rows[0], log_index=2)])
    assert p.findings(rec)[0]["source_usd"] == 220_000


def test_gas_and_usdc_reject_invalid_raw_quantities_and_recipient_formats():
    assert not readers._eligible_inbound(transfer_item(to=QUIET), NEW)
    for v in ["-10", "abc", "0x0"]:
        def api(url, params, v=v):
            return {"transactions_count": 1, "items": [transfer_item(value=v)]}
        assert not readers.first_gas("arbitrum", NEW, budget=readers.Budget(2), get=api, has_key=False)
    value = transfer_item()
    value["token"]["decimals"] = 6
    value["total"]["decimals"] = 0
    assert readers._transfer(value, "arbitrum")["funding_usd"] is None
    assert readers._transfer(transfer_item(total={"value": "199999999999", "decimals": 6}),
                             "arbitrum")["funding_usd"] == 199999.999999
