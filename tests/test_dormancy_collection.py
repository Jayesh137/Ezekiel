from scripts import check_dormancy as check
from src.hl_budget import ReadBudget

WALLETS = ['0x' + str(i) * 40 for i in range(1, 4)]
DAY = 86400_000
TARGET = [{'time': day * DAY} for day in [10, 12, 14, 16, 18, 20, 48]]


def portfolio(day):
    return {'ok': True, 'data': [['allTime', {'accountValueHistory': [[day * DAY, '100']]}]]}


def ledger(day):
    return {'ok': True, 'data': [{'time': day * DAY, 'delta': {'type': 'deposit', 'usdc': '100'}}]}


def answer(body, *, sampled=21, born=None, fills=None):
    """The portfolio point at `sampled`, the ledger's birth at `born` (default the same day)."""
    kind = body['type']
    if kind == 'portfolio':
        return portfolio(sampled)
    if kind == 'userNonFundingLedgerUpdates':
        return ledger(sampled if born is None else born)
    if kind == 'userRole':
        return {'ok': True, 'data': {'role': 'user'}}
    return {'ok': True, 'data': fills if fills is not None else [{'time': DAY}]}


def test_old_account_is_ruled_out_without_paging_fills():
    calls = []
    def fetch(body):
        calls.append(body['type'])
        return answer(body, sampled=1)
    candidates, coverage = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=fetch)
    assert calls == ['portfolio', 'userNonFundingLedgerUpdates'] and coverage['checked'] == WALLETS[:1]
    assert check.build_report(TARGET, candidates)['handoffs'] == {}


def test_plausible_birth_requires_observed_trades_and_rejects_older_activity():
    calls = []
    def fetch(body):
        calls.append(body['type'])
        return answer(body)
    candidates, coverage = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=fetch)
    assert calls == ['portfolio', 'userNonFundingLedgerUpdates', 'userRole', 'userFills']
    assert coverage['status'] == 'ok'
    assert check.build_report(TARGET, candidates)['handoffs'] == {}
    candidates, _ = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=lambda b:
        answer(b, fills=[{'time': 22 * DAY}]))
    assert WALLETS[0] in check.build_report(TARGET, candidates)['handoffs']


def test_the_ledger_birth_decides_not_the_weekly_portfolio_point():
    """Measured 2026-12-16: portfolio's all-time series is sampled weekly on shared
    dates, so its first point lands up to a week after the real birth."""
    # Sampled inside the silence that opens on day 20, really born before it.
    early, _ = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=lambda b:
        answer(b, sampled=21, born=17, fills=[{'time': 22 * DAY}]))
    assert check.build_report(TARGET, early)['handoffs'] == {}
    # Sampled after the window, really born on its first day.
    late, _ = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=lambda b:
        answer(b, sampled=26, born=21, fills=[{'time': 22 * DAY}]))
    assert check.build_report(TARGET, late)['handoffs'][WALLETS[0]]['delay_days'] == 1


def test_an_unreadable_ledger_defers_the_wallet():
    def fetch(body):
        if body['type'] == 'userNonFundingLedgerUpdates':
            return {'ok': False, 'error': 'rate limited'}
        return answer(body)
    candidates, coverage = check.collect_candidates(WALLETS[:1], TARGET, {}, fetch=fetch)
    assert candidates == {} and coverage['status'] == 'partial'
    assert 'rate limited' in coverage['errors'][0]['error']


def test_throttled_batch_publishes_partial_coverage_and_rotates_next_run():
    calls = []
    def fetch(body):
        calls.append(body['user'])
        budget.stopped_reason = 'rate_limited'
        return {'ok': False, 'error': 'rate limited'}
    with ReadBudget(seconds=100) as budget:
        candidates, coverage = check.collect_candidates(WALLETS, TARGET, {}, fetch=fetch)
    assert not candidates and len(calls) == 1
    assert coverage['status'] == 'partial' and coverage['deferred'] == 2
    again = []
    check.collect_candidates(WALLETS, TARGET, {'collection': coverage},
                             fetch=lambda b: again.append(b['user']) or answer(b, sampled=1))
    assert again[-1] == calls[0]


def test_failed_reads_keep_prior_handoffs_stale_and_cannot_realert(monkeypatch, tmp_path):
    import json
    wallet = WALLETS[0]
    old = {'handoffs': {wallet: {'score': .9, 'delay_days': 1, 'gap_length': 28,
                                 'birth_source': 'ledger'},
                        WALLETS[1]: {'score': .9, 'delay_days': 1, 'gap_length': 28}},
           'computed_at': '2026-09-01T00:00:00Z'}
    directory = tmp_path / 'dormancy'
    directory.mkdir()
    (directory / 'latest.json').write_text(json.dumps(old))
    monkeypatch.setattr(check, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(check, 'load_config', lambda: {})
    monkeypatch.setattr(check, 'load_fills', lambda: TARGET)
    monkeypatch.setattr(check, 'candidate_wallets', lambda _: [wallet, WALLETS[1]])
    monkeypatch.setattr(check, 'collect_candidates', lambda *a, **k:
        ({}, {'status': 'partial', 'checked': [], 'attempted': 1, 'deferred': 0}))
    saved, alerts = [], []
    monkeypatch.setattr(check, 'save', saved.append)
    monkeypatch.setattr(check, 'alert_dormancy_handoff', lambda *a: alerts.append(a))
    monkeypatch.setattr(check, 'alert_target_dormant', lambda *a: None)
    assert check.main() == 0
    assert saved[0]['handoffs'][wallet]['stale'] is True and not alerts
    # A reading judged on the weekly-sampled portfolio point is not carried.
    assert WALLETS[1] not in saved[0]['handoffs']
