# tests/test_activity.py
"""Global address activity: the measurement that separates a router from a
person and a person from a deposit address."""

import json
from datetime import UTC, datetime, timedelta

from src.chain import activity as act


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


def _get_factory(info, counters, *, status=200):
    def get(url, timeout=0, headers=None):
        if url.endswith("/counters"):
            return _Resp(status, counters)
        return _Resp(status, info)
    return get


def test_fetch_reads_code_flag_and_counters():
    got = act.fetch_activity(
        "0xAAA", "arbitrum",
        get=_get_factory({"is_contract": True, "name": "SocketGateway"},
                         {"transactions_count": "2190933", "token_transfers_count": "3011170"}))
    assert got == {"is_contract": True, "txs": 2190933, "token_transfers": 3011170,
                   "name": "SocketGateway"}
    assert act.is_busy(got) is True


def test_a_404_is_zero_activity_not_a_failure():
    got = act.fetch_activity("0xAAA", "ethereum", get=_get_factory({}, {}, status=404))
    assert got == {"is_contract": False, "txs": 0, "token_transfers": 0, "name": None}
    assert act.is_busy(got) is False


def test_a_failed_read_is_none_and_unknown():
    got = act.fetch_activity("0xAAA", "ethereum", get=_get_factory({}, {}, status=500))
    assert got is None
    assert act.is_busy(None) is None


def test_an_unknown_chain_is_none():
    assert act.fetch_activity("0xAAA", "sei") is None


def test_cache_spends_one_lookup_and_persists(tmp_path):
    calls = []

    def fetch(addr, chain):
        calls.append((addr, chain))
        return {"is_contract": False, "txs": 35, "token_transfers": 558, "name": None}

    cache = act.ActivityCache(tmp_path / "act.json", fetch, sleep=lambda s: None)
    a = cache.get("0xAbC", "arbitrum")
    b = cache.get("0xabc", "arbitrum")
    assert a["txs"] == 35 and b["txs"] == 35
    assert calls == [("0xAbC", "arbitrum")]
    # A second instance reads the same file and spends nothing.
    again = act.ActivityCache(tmp_path / "act.json", fetch, sleep=lambda s: None)
    assert again.get("0xabc", "arbitrum")["txs"] == 35
    assert calls == [("0xAbC", "arbitrum")]


def test_a_failed_lookup_is_not_cached(tmp_path):
    cache = act.ActivityCache(tmp_path / "act.json", lambda a, c: None, sleep=lambda s: None)
    assert cache.get("0xabc", "arbitrum") is None
    assert cache.cached("0xabc", "arbitrum") is None


def test_the_lookup_budget_bounds_a_run(tmp_path):
    calls = []

    def fetch(addr, chain):
        calls.append(addr)
        return {"is_contract": False, "txs": 1, "token_transfers": 0, "name": None}

    cache = act.ActivityCache(tmp_path / "act.json", fetch, max_lookups=2, sleep=lambda s: None)
    for a in ("0x1", "0x2", "0x3"):
        cache.get(a, "arbitrum")
    assert calls == ["0x1", "0x2"]
    assert cache.get("0x3", "arbitrum") is None


def test_a_stale_reading_is_refreshed(tmp_path):
    readings = iter([
        {"is_contract": False, "txs": 10, "token_transfers": 0, "name": None},
        {"is_contract": False, "txs": 50_000, "token_transfers": 0, "name": None},
    ])
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    cache = act.ActivityCache(tmp_path / "act.json", lambda a, c: next(readings),
                              sleep=lambda s: None, now=lambda: clock[0])
    assert cache.get("0xabc", "arbitrum")["txs"] == 10
    clock[0] += timedelta(days=act.REFRESH_DAYS + 1)
    assert cache.get("0xabc", "arbitrum")["txs"] == 50_000
    assert act.is_busy(cache.cached("0xabc", "arbitrum")) is True


# --- a wall-clock deadline, not just a call count -----------------------------
#
# `max_lookups` bounds CALLS, and each call is two HTTP requests at a 30s
# timeout, so 30 lookups is up to 30 minutes of wall clock. Measured
# 2026-09-12: transfer_graph's step ran 64-202s for eight successful runs and
# then blew past 699s and a 6-minute step cap twice in a row, killing the
# graph, roster, accounting, dormancy, identity and agents with it. Every
# other network phase in this project carries both a call budget AND a time
# budget (chain.budget.CallBudget); this one carried only the first.

def _slow_fetcher(seconds, clock):
    def fetch(address, chain):
        clock.append(clock[-1] + seconds)
        return {"chain": chain, "transactions": 1, "token_transfers": 0}
    return fetch


def test_readings_stop_when_the_time_budget_is_spent(tmp_path):
    clock = [0.0]
    cache = act.ActivityCache(tmp_path / "a.json", fetcher=_slow_fetcher(10.0, clock),
                              max_lookups=30, seconds=25.0, sleep=lambda s: None,
                              clock=lambda: clock[-1])

    got = [cache.get(f"0x{i:040x}", "arbitrum") for i in range(10)]

    # Three fit inside 25s; the rest are refused without spending a call.
    assert cache.lookups == 3
    assert got[3] is None, "a reading we did not take must be None, never a fake"
    assert cache.out_of_time is True


def test_the_call_budget_still_applies_when_time_remains(tmp_path):
    clock = [0.0]
    cache = act.ActivityCache(tmp_path / "a.json", fetcher=_slow_fetcher(0.0, clock),
                              max_lookups=2, seconds=9999.0, sleep=lambda s: None,
                              clock=lambda: clock[-1])
    for i in range(5):
        cache.get(f"0x{i:040x}", "arbitrum")
    assert cache.lookups == 2 and cache.out_of_time is False


def test_a_stale_reading_is_still_returned_when_out_of_time(tmp_path):
    """Stale beats nothing, exactly as it does when the call budget runs out."""
    p = tmp_path / "a.json"
    p.write_text(json.dumps({"arbitrum:0xaa": {"chain": "arbitrum", "transactions": 5,
                                               "checked_at": "2000-01-01T00:00:00+00:00"}}))
    clock = [0.0]
    cache = act.ActivityCache(p, fetcher=_slow_fetcher(10.0, clock), max_lookups=30,
                              seconds=0.0, sleep=lambda s: None, clock=lambda: clock[-1])
    got = cache.get("0xaa", "arbitrum")
    assert cache.lookups == 0 and got is not None and got["transactions"] == 5


def test_no_time_budget_means_unbounded_as_before(tmp_path):
    clock = [0.0]
    cache = act.ActivityCache(tmp_path / "a.json", fetcher=_slow_fetcher(1000.0, clock),
                              max_lookups=3, sleep=lambda s: None, clock=lambda: clock[-1])
    for i in range(5):
        cache.get(f"0x{i:040x}", "arbitrum")
    assert cache.lookups == 3 and cache.out_of_time is False


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def test_a_chain_without_blockscout_is_read_over_rpc():
    """Monad has no Blockscout host; without this every address there stayed
    unmeasured and the new-payee tripwire held the aMonUSDC token for ever."""
    def post(url, json=None, timeout=None):
        assert "monad" in url
        return _Resp(200, [{"id": 1, "result": "0x6080604052"}, {"id": 2, "result": "0x1"}])

    got = act.fetch_rpc_activity("0x35a73bacb179d3740395a3cecc87ff2e581d6042", "monad", post=post)
    assert got["is_contract"] is True and got["txs"] == 1 and got["source"] == "rpc"


def test_an_rpc_eoa_reads_its_nonce_and_a_failure_is_none():
    ok = act.fetch_rpc_activity("0xAAA", "monad", post=lambda url, json=None, timeout=None:
                                _Resp(200, [{"id": 1, "result": "0x"}, {"id": 2, "result": "0x12"}]))
    assert ok == {"is_contract": False, "txs": 18, "token_transfers": 0, "name": None,
                  "source": "rpc"}
    assert act.fetch_rpc_activity("0xAAA", "monad", post=lambda url, json=None, timeout=None:
                                  _Resp(500, {})) is None
    assert act.fetch_rpc_activity("0xAAA", "monad", post=lambda url, json=None, timeout=None:
                                  _Resp(200, [{"id": 1, "error": "x"}])) is None
    assert act.fetch_rpc_activity("0xAAA", "sei") is None


def test_measurable_chains_include_the_rpc_only_ones():
    assert "monad" in act.MEASURABLE_CHAINS and "arbitrum" in act.MEASURABLE_CHAINS


# --- Blockscout gated (2026-12-08) -------------------------------------------------
# arbitrum.blockscout.com, base.blockscout.com and polygon.blockscout.com answer
# 403 behind Cloudflare to every client (measured with three user agents), and
# api.blockscout.com asks for a key (402). Every reading on those chains had
# failed since 2026-10-06, so a new payee of his on Arbitrum was held as
# "unmeasured" for ever and could never alert.


class _Gate:
    def __init__(self, status):
        self.status_code = status

    def json(self):
        return {}


def test_a_gated_blockscout_host_falls_back_to_the_chains_public_rpc():
    asked = []

    def post(url, json=None, timeout=None):
        asked.append(url)
        return _Resp(200, [{"id": 1, "result": "0x"}, {"id": 2, "result": "0x2af"}])

    got = act.fetch_activity("0xAAA", "arbitrum", get=lambda *a, **k: _Gate(403), post=post)
    assert got == {"is_contract": False, "txs": 687, "token_transfers": 0, "name": None,
                   "source": "rpc"}
    assert asked and "arbitrum" in asked[0]


def test_a_transient_blockscout_failure_is_not_replaced_by_a_thinner_reading():
    def post(url, json=None, timeout=None):
        raise AssertionError("an RPC reading replaced a 503")
    assert act.fetch_activity("0xAAA", "arbitrum", get=lambda *a, **k: _Gate(503), post=post) is None


def test_every_gated_chain_has_a_fallback():
    for chain in ("arbitrum", "base", "polygon"):
        assert chain in act.RPC_FALLBACK


def test_a_contracts_nonce_says_nothing_about_how_busy_it_is():
    # SocketGateway over RPC: code, nonce 1. Read as "quiet" it would become a
    # private deposit address shared by everyone who ever bridged.
    router = {"is_contract": True, "txs": 1, "token_transfers": 0, "source": "rpc"}
    assert act.is_busy(router) is None
    assert act.is_busy({**router, "is_contract": False}) is False
    assert act.is_busy({**router, "is_contract": False, "txs": 25_000}) is True
    # A Blockscout reading of a contract counts every transaction: a real answer.
    assert act.is_busy({"is_contract": True, "txs": 3, "token_transfers": 0}) is False


def test_a_re_reading_never_lowers_what_was_counted(tmp_path):
    from datetime import UTC, datetime, timedelta
    path = tmp_path / "a.json"
    stale = (datetime.now(UTC) - timedelta(days=act.REFRESH_DAYS + 1)).isoformat()
    key = act.ActivityCache.key("0xAAA", "arbitrum")
    path.write_text(json.dumps({key: {"is_contract": False, "txs": 40, "token_transfers": 600_000,
                                      "name": "Hot Wallet", "checked_at": stale}}))
    cache = act.ActivityCache(path, fetcher=lambda a, c: {"is_contract": False, "txs": 41,
                                                          "token_transfers": 0, "name": None,
                                                          "source": "rpc"},
                              sleep=lambda s: None)
    got = cache.get("0xAAA", "arbitrum")
    assert act.is_busy(got) is True, "an exchange wallet turned quiet on a nonce-only re-read"
    assert got["txs"] == 41 and got["token_transfers"] == 600_000 and got["name"] == "Hot Wallet"
    assert got["checked_at"] != stale


def test_the_cache_counts_readings_it_could_not_take(tmp_path):
    from src.chain.activity import ActivityCache
    answers = iter([None, {"txs": 5, "token_transfers": 0}, None])
    cache = ActivityCache(tmp_path / "a.json", fetcher=lambda a, c: next(answers),
                          max_lookups=10, sleep=lambda s: None)
    for i in range(3):
        cache.get(f"0x{i:040x}", "arbitrum")
    assert (cache.lookups, cache.failed) == (3, 2)


# --- Blockscout cannot describe some addresses (2026-12-11) ---------------------
# eth.blockscout.com answers 500 to /api/v2/addresses/<a> for some addresses on
# every request, while /counters answers 200 with the full counts (measured on
# 0x493f461a...: 31,641 transactions, 181,707 token transfers). The reading was
# refused whole, the address stayed unmeasured, and the graph's twelve
# value-ranked slots went to the same twelve such addresses run after run:
# 12 of 22 lookups failed every run and feed health called the graph blind.


def _info_fails(counters, *, counters_status=200):
    def get(url, timeout=0, headers=None):
        if url.endswith("/counters"):
            return _Resp(counters_status, counters)
        return _Resp(500, "Internal server error")
    return get


def test_blockscout_counters_and_rpc_bytecode_stand_in_for_a_refused_address_page():
    asked = []

    def post(url, json=None, timeout=None):
        asked.append(url)
        return _Resp(200, [{"id": 1, "result": "0x"}, {"id": 2, "result": "0x7b"}])

    got = act.fetch_activity(
        "0x493f461aead031cee2027f1b95370a692611acb9", "ethereum",
        get=_info_fails({"transactions_count": "31641", "token_transfers_count": "181707"}),
        post=post)
    # Blockscout's own counts, not the nonce: the reading is not a thinner one.
    assert got == {"is_contract": False, "txs": 31641, "token_transfers": 181707, "name": None}
    assert act.is_busy(got) is True
    assert asked and "ethereum" in asked[0]


def test_the_bytecode_still_decides_contract_when_the_address_page_is_refused():
    post = lambda url, json=None, timeout=None: _Resp(  # noqa: E731
        200, [{"id": 1, "result": "0x6080604052"}, {"id": 2, "result": "0x1"}])
    got = act.fetch_activity("0xAAA", "optimism",
                             get=_info_fails({"transactions_count": "3", "token_transfers_count": "0"}),
                             post=post)
    assert got["is_contract"] is True and got["txs"] == 3


def test_no_guessed_contract_flag_when_the_bytecode_cannot_be_read():
    # A contract read as an EOA becomes a quiet "person" (rule 9): unmeasured instead.
    got = act.fetch_activity("0xAAA", "ethereum",
                             get=_info_fails({"transactions_count": "3", "token_transfers_count": "0"}),
                             post=lambda url, json=None, timeout=None: _Resp(500, {}))
    assert got is None


def test_a_refused_address_page_with_refused_counters_is_unmeasured():
    def post(url, json=None, timeout=None):
        raise AssertionError("bytecode read with no counts to go with it")
    got = act.fetch_activity("0xAAA", "ethereum", get=_info_fails({}, counters_status=500), post=post)
    assert got is None


def test_every_blockscout_chain_can_read_bytecode_over_rpc():
    for chain in act.HOSTS:
        assert chain in act.RPC_HOSTS or chain in act.RPC_FALLBACK or chain in act.CODE_RPC, chain


def test_bsc_and_hyperevm_are_read_over_rpc():
    """Both are chains of his world with no Blockscout host here: every address
    on them was unmeasured for ever, so a service seen there could never be told
    from a person."""
    for chain in ("bsc", "hyperevm"):
        assert chain in act.MEASURABLE_CHAINS
        seen = []

        def post(url, json=None, timeout=None, seen=seen):
            seen.append(url)
            return _Resp(200, [{"id": 1, "result": "0x"}, {"id": 2, "result": "0x2a"}])

        got = act.fetch_activity("0xAAA", chain, post=post)
        assert got["txs"] == 42 and got["source"] == "rpc" and seen


def test_a_chain_with_no_reader_spends_no_lookup_and_is_no_failure(tmp_path):
    # A coverage gap, not a failed read (CLAUDE.md: a plan refusal is not a rate limit).
    def fetch(addr, chain):
        raise AssertionError("asked a chain nothing can read")
    cache = act.ActivityCache(tmp_path / "a.json", fetcher=fetch, sleep=lambda s: None)
    assert cache.get("0xAAA", "sei") is None
    assert (cache.lookups, cache.failed) == (0, 0)


def test_the_cache_names_the_readings_it_could_not_take(tmp_path):
    cache = act.ActivityCache(tmp_path / "a.json", fetcher=lambda a, c: None, sleep=lambda s: None)
    for i in range(30):
        cache.get(f"0x{i:040x}", "ethereum")
    assert cache.failed == 30
    assert cache.failed_keys[0] == f"ethereum:0x{0:040x}"
    assert len(cache.failed_keys) == act.FAILED_KEYS_KEPT


SAMPLE = "0x" + "17" * 20


def _rpc(nonce="0x1", code="0x", chain="0x1"):
    def post(url, json, timeout):
        assert [v["method"] for v in json] == ["eth_getCode", "eth_getTransactionCount", "eth_chainId"]
        assert timeout <= 5
        return _Resp(200, [{"id": 2, "result": nonce}, {"id": 1, "result": code}, {"id": 3, "result": chain}])
    return post


def _blocked_with_floor(count=30_000, kind="lowerBound", chain="1", address=SAMPLE):
    def get(url, timeout, headers):
        if "blockscout" in url or "optimism.io" in url:
            return _Gate(403)
        assert f"/address/{SAMPLE}/erc20-transfers?limit=1&count=true" in url
        return _Resp(200, {"count": count, "countType": kind, "items": [{
            "chainId": chain, "from": address, "to": "0x" + "af" * 20,
            "txHash": "0x" + "bb" * 32, "tokenAddress": "0x" + "cc" * 20,
        }]})
    return get


def test_ethereum_gate_can_confirm_vetoes_but_never_infer_quiet():
    gate = _blocked_with_floor(1)
    assert act.fetch_activity(SAMPLE, "ethereum", get=gate, post=_rpc()) is None
    busy = act.fetch_activity(SAMPLE, "ethereum", get=gate, post=_rpc(hex(20_000)))
    assert act.is_busy(busy) is True and busy["source"] == "rpc"
    contract = act.fetch_activity(SAMPLE, "ethereum", get=gate, post=_rpc(code="0x6000"))
    assert contract["is_contract"] is True and act.is_busy(contract) is None
    assert act.fetch_activity(SAMPLE, "optimism", get=gate, post=_rpc(chain="0xa")) is None
    assert act.fetch_activity(SAMPLE, "optimism", get=gate, post=_rpc(hex(25_000), chain="0xa"))["txs"] == 25_000


def test_a_busy_token_lower_bound_must_name_the_address_and_chain():
    row = act.fetch_activity(SAMPLE, "ethereum", get=_blocked_with_floor(19_999), post=_rpc())
    assert act.is_busy(row) is True and row["token_transfer_source"] == "routescan_lower_bound"
    for args in [{"address": "0x" + "00" * 20}, {"kind": "approx"}, {"chain": "10"},
                 {"count": "50000"}, {"count": 2}]:
        assert act.fetch_activity(SAMPLE, "ethereum", get=_blocked_with_floor(**args), post=_rpc()) is None
    for invalid in [_rpc(chain="0xa"), _rpc(code="garbage"), _rpc(nonce="-1")]:
        assert act.fetch_activity(SAMPLE, "ethereum", get=_blocked_with_floor(), post=invalid) is None


def test_partial_activity_remains_unknown_and_separate_from_transport_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(act.requests, "get", _blocked_with_floor(2))
    monkeypatch.setattr(act.requests, "post", _rpc())
    cache = act.ActivityCache(tmp_path / "activity.json", sleep=lambda _: None)
    assert cache.get(SAMPLE, "ethereum") is None
    assert cache.cached(SAMPLE, "ethereum") is None
    assert cache.partial_keys == ["ethereum:" + SAMPLE]
    assert (cache.lookups, cache.partial, cache.failed) == (1, 1, 0)
    monkeypatch.setattr(act.requests, "post", lambda *a, **k: _Gate(503))
    assert cache.get(SAMPLE, "ethereum") is None
    assert (cache.lookups, cache.partial, cache.failed) == (2, 1, 1)
