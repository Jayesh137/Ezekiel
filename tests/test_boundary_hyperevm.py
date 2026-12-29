"""Where a credit through Circle's deposit wallet came from, read on HyperEVM.

Fixtures are mainnet logs captured 2026-10-06 from the public RPC: the dry
run's "unresolved" $15.3M account depositing its own HyperEVM USDC (block
46,703,637), and a Circle message from Arbitrum forwarded into an account
(block 46,703,460).
"""

import json
from pathlib import Path

import pytest

from src.boundary import hyperevm

FX = json.loads((Path(__file__).parent / "fixtures" / "boundary"
                 / "hyperevm_core_deposits.json").read_text())
HOLDER = "0x1cb5b5c2d32f384da2de2c7c8216868bf23136d9"
CCTP_ACCOUNT = "0x1d5fa8332b34c261cb90c6216b86f18cf2228fd2"
EXTENSION = "0xa95d9c1f655341597c94393fddc30cf3c08e4fce"


def chain(case, *, extra_logs=()):
    """A fake HyperEVM: blocks 0.9837 s apart, anchored on the fixture block."""
    anchor, anchor_ts = FX[case]["block"], FX[case]["block_ts"]
    calls = []

    def ts_of(block):
        return anchor_ts + round((block - anchor) * hyperevm.SECONDS_PER_BLOCK)

    def call(method, params):
        calls.append(method)
        if method == "eth_blockNumber":
            return hex(anchor + 2_000_000)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(ts_of(int(params[0], 16)))}
        if method == "eth_getLogs":
            q = params[0]
            lo, hi = int(q["fromBlock"], 16), int(q["toBlock"], 16)
            return [x for x in FX[case]["transfers"] + list(extra_logs)
                    if lo <= int(x["blockNumber"], 16) <= hi]
        if method == "eth_getTransactionReceipt":
            return {"logs": FX[case].get("receipt_logs") or []}
        raise AssertionError(method)
    return call, calls


def test_a_deposit_paid_from_a_hyperevm_address_names_that_address():
    call, calls = chain("holder")
    src = hyperevm.deposit_source(HOLDER, 10_000_000.0, FX["holder"]["block_ts"], call=call)
    assert (src["address"], src["chain"], src["kind"]) == (HOLDER, "hyperevm", "hyperevm_payer")
    assert "eth_getTransactionReceipt" not in calls


def test_a_circle_message_names_its_source_domain_and_sender():
    call, _ = chain("cctp")
    src = hyperevm.deposit_source(CCTP_ACCOUNT, 29_942.04, FX["cctp"]["block_ts"], call=call)
    assert (src["address"], src["chain"], src["domain"], src["kind"]) == \
        (EXTENSION, "arbitrum", 3, "circle_message")
    assert src["message_usd"] == pytest.approx(29_942.24)


def test_two_deposits_of_the_same_size_are_not_guessed():
    twin = {**FX["holder"]["transfers"][0], "transactionHash": "0x" + "ab" * 32,
            "topics": [FX["holder"]["transfers"][0]["topics"][0],
                       "0x" + "0" * 24 + "77" * 20, FX["holder"]["transfers"][0]["topics"][2]]}
    call, _ = chain("holder", extra_logs=[twin])
    assert hyperevm.deposit_source(HOLDER, 10_000_000.0, FX["holder"]["block_ts"],
                                   call=call) is None


def test_single_message_for_somebody_else_cannot_resolve_a_credit():
    call, _ = chain("cctp")
    assert hyperevm.deposit_source(HOLDER, 29_942.04, FX["cctp"]["block_ts"], call=call) is None
    assert hyperevm.deposit_source(CCTP_ACCOUNT, 29_942.05, FX["cctp"]["block_ts"], call=call) is None


def test_transfer_and_core_event_must_have_the_same_successful_receipt():
    call, _ = chain("cctp")
    def broken(method, params):
        if method == "eth_getTransactionReceipt":
            return {"logs": FX["cctp"]["receipt_logs"], "status": "0x0"}
        return call(method, params)
    assert hyperevm.deposit_source(CCTP_ACCOUNT, 29_942.04, FX["cctp"]["block_ts"], call=broken) is None


def test_a_transfer_alone_does_not_name_a_different_core_user():
    call, _ = chain("holder")
    assert hyperevm.deposit_source(CCTP_ACCOUNT, 10_000_000.0, FX["holder"]["block_ts"], call=call) is None


def test_unavailable_receipt_is_a_failed_read():
    call, _ = chain("cctp")
    def pending(method, params):
        return None if method == "eth_getTransactionReceipt" else call(method, params)
    with pytest.raises(hyperevm.EvmReadError):
        hyperevm.deposit_source(CCTP_ACCOUNT, 29_942.04, FX["cctp"]["block_ts"], call=pending)


def test_no_deposit_of_that_size_is_none_not_an_error():
    call, _ = chain("holder")
    assert hyperevm.deposit_source(HOLDER, 123_456.0, FX["holder"]["block_ts"], call=call) is None


def test_the_block_search_converges_from_the_estimate_in_a_few_reads():
    call, calls = chain("holder")
    assert hyperevm.block_at(FX["holder"]["block_ts"], call=call) == FX["holder"]["block"]
    assert calls.count("eth_getBlockByNumber") <= 4


def test_a_failed_read_raises_and_is_never_read_as_no_deposit():
    def down(method, params):
        raise RuntimeError("rate limited")
    with pytest.raises(hyperevm.EvmReadError):
        hyperevm.deposit_source(HOLDER, 10_000_000.0, FX["holder"]["block_ts"], call=down)


ACCT = "0x" + "5" * 40
HIM = "0x45d26f28196d226497130c4bac709d808fed4029"
HYPE_TOKEN = "0x5555555555555555555555555555555555555555"


RECIPIENT = "0x" + "c3" * 20        # never 0x5555...5555: that is WHYPE
OTHER = "0x" + "d4" * 20
HEAD, HEAD_TS = 10_000_000, 2_000_000_000


class Response:
    def __init__(self, status, blocks=(), headers=None):
        self.status_code, self.headers = status, headers or {}
        self.text = "\n".join(json.dumps(b) for b in blocks)


def block_ts(n):
    return HEAD_TS - round((HEAD - n) * hyperevm.SECONDS_PER_BLOCK)


def rpc_chain(method, params):
    if method == "eth_blockNumber":
        return hex(HEAD)
    if method == "eth_getBlockByNumber":
        return {"timestamp": hex(block_ts(int(params[0], 16)))}
    raise AssertionError(method)


def portal(blocks, *, head=HEAD, asked=None):
    """A fake SQD stream: every stored block in range, plus the first and last
    block scanned (the portal always sends both), 204 past its head."""
    def post(url, body):
        assert url.endswith("/stream") and body["type"] == "evm"
        lo, hi = body["fromBlock"], body["toBlock"]
        if asked is not None:
            asked.append((lo, hi))
        if lo > head:
            return Response(204)
        hi = min(hi, head)
        held = {n: b for n, b in blocks.items() if lo <= n <= hi}
        for n in (lo, hi):
            held.setdefault(n, {})
        return Response(200, [{"header": {"number": n, "timestamp": block_ts(n)}, **held[n]}
                              for n in sorted(held)])
    return post


def transfer(frm, to, raw, token=hyperevm.USDC, *, nft=False):
    topics = [hyperevm.TOPIC_TRANSFER, "0x" + "0" * 24 + frm[2:], "0x" + "0" * 24 + to[2:]]
    return {"address": token, "topics": topics + (["0x" + "0" * 63 + "1"] if nft else []),
            "data": "0x" if nft else hex(raw), "transactionHash": "0x" + "1" * 64}


def at(seconds_before_head):
    return HEAD - round(seconds_before_head / hyperevm.SECONDS_PER_BLOCK)


def test_hyperevm_inbound_reads_nearest_first_and_stops_at_the_first_window_with_a_funder():
    until = HEAD_TS - 1_000
    near, far = at(1_000 + 2 * 3600), at(1_000 + 2 * 86400)
    blocks = {
        near: {"logs": [transfer(HIM, RECIPIENT, 2_000_000 * 10**6),
                        transfer(HIM, RECIPIENT, 5 * 10**18, HYPE_TOKEN),
                        transfer(RECIPIENT, HIM, 7 * 10**6),                    # outbound
                        transfer(HIM, RECIPIENT, 0, HYPE_TOKEN, nft=True)],     # an NFT
               "transactions": [{"from": HIM, "to": RECIPIENT, "value": hex(3 * 10**18),
                                 "hash": "0x" + "2" * 64, "status": 1},
                                {"from": OTHER, "to": RECIPIENT, "value": hex(10**18),
                                 "hash": "0x" + "3" * 64, "status": 0}]},       # failed
        far: {"logs": [transfer(OTHER, RECIPIENT, 9 * 10**6)]}}
    asked = []
    rows = hyperevm.inbound_transfers(RECIPIENT, since_ts=until - 30 * 86400, until_ts=until,
                                      call=rpc_chain, post=portal(blocks, asked=asked))
    assert {(r["from"], r["usd"], r["symbol"]) for r in rows} == {
        (HIM, 2_000_000.0, "USDC"), (HIM, None, None), (HIM, None, "HYPE")}
    assert len(asked) == 1 and asked[0][0] <= near <= asked[0][1] < far + 10**6
    assert asked[0][0] > far                         # the 3-day window was never read

    rows = hyperevm.inbound_transfers(RECIPIENT, since_ts=until - 30 * 86400, until_ts=until,
                                      call=rpc_chain, post=portal(blocks), found=lambda r: False)
    assert (OTHER, 9.0) in {(r["from"], r["usd"]) for r in rows}
    assert [r["ts"] for r in rows] == sorted((r["ts"] for r in rows), reverse=True)
    assert len(rows) == 4                            # each row once across the windows


def test_hyperevm_inbound_keeps_rows_by_their_block_time_and_stops_at_since():
    until = HEAD_TS - 1_000
    early = at(1_000 + 3 * 3600)                     # older than since: outside
    rows = hyperevm.inbound_transfers(
        RECIPIENT, since_ts=until - 3600, until_ts=until, call=rpc_chain,
        post=portal({early: {"logs": [transfer(HIM, RECIPIENT, 5 * 10**6)]}}))
    assert rows == []


def test_sqd_never_reads_a_range_read_in_part_as_empty():
    query = {"fields": {"block": {"number": True}}, "logs": [{}]}
    with pytest.raises(hyperevm.EvmReadError, match="not reached"):
        hyperevm.sqd_read(query, HEAD - 10, HEAD + 10, post=portal({}, head=HEAD - 20))

    waits, answers = [], [Response(529)] * 5 + [Response(200, [{"header": {"number": 9}}])]
    got = hyperevm.sqd_read(query, 5, 9, post=lambda u, b: answers.pop(0), sleep=waits.append)
    assert got and waits == [hyperevm.SQD_FAST_WAIT] * 5

    waits = []
    with pytest.raises(hyperevm.EvmReadError, match="overloaded"):
        hyperevm.sqd_read(query, 5, 9, post=lambda u, b: Response(529, headers={"retry-after": "3"}),
                          sleep=waits.append)
    assert 3.0 in waits and len(waits) == hyperevm.SQD_MAX_OVERLOADS

    with pytest.raises(hyperevm.EvmReadError, match="no progress"):
        hyperevm.sqd_read(query, 5, 9, post=lambda u, b: Response(200, [{"header": {"number": 4}}]))
    with pytest.raises(hyperevm.EvmReadError, match="budget"):
        hyperevm.sqd_read(query, 5, 9, post=portal({}), clock=lambda: 10.0, deadline=5.0)

    def down(url, body):
        raise ConnectionError("reset")
    with pytest.raises(hyperevm.EvmReadError):
        hyperevm.sqd_read(query, 5, 9, post=down)


def _as_sqd(case):
    """The fixture's RPC-shaped logs as SQD blocks (logIndex an int, as SQD sends it)."""
    blocks = {}
    for x in FX[case]["transfers"]:
        n = int(x["blockNumber"], 16)
        log = {k: x[k] for k in ("address", "topics", "data", "transactionHash")}
        log["logIndex"] = int(x.get("logIndex") or "0x0", 16)
        blocks.setdefault(n, {"logs": []})["logs"].append(log)
    return blocks


def test_a_deposit_is_resolved_the_same_through_sqd_as_through_the_rpc():
    for case, account, usd in (("holder", HOLDER, 10_000_000.0), ("cctp", CCTP_ACCOUNT, 29_942.04)):
        call, _ = chain(case)
        direct = hyperevm.deposit_source(account, usd, FX[case]["block_ts"], call=call)
        rest = []

        def rpc_part(method, params, call=call, rest=rest):
            rest.append(method)
            return call(method, params)
        via = hyperevm.deposit_source(account, usd, FX[case]["block_ts"], call=hyperevm.sqd_call(
            rpc_part, post=portal(_as_sqd(case), head=FX[case]["block"] + 2_000_000)))
        assert via == direct and via is not None
        assert "eth_getLogs" not in rest


def test_a_bare_0x_from_etherscan_reads_as_zero():
    assert hyperevm._int("0x") == 0


def test_a_year_old_deposit_is_read_in_a_window_sized_to_the_window_not_to_its_age():
    # 0x0ddf9bae ($99.8M), 2026-12-17: its year-old deposits were read with a 2%
    # margin of their distance from the head, ~600K blocks too wide each side, and
    # every read ran out of time.
    until = HEAD_TS - 100 * 86400                    # ~8.8M blocks back: the old margin was ~176K a side
    funder_block = at(100 * 86400 + 3600)
    asked = []
    rows = hyperevm.inbound_transfers(
        RECIPIENT, since_ts=until - 30 * 86400, until_ts=until, call=rpc_chain,
        post=portal({funder_block: {"logs": [transfer(HIM, RECIPIENT, 500_000 * 10**6)]}}, asked=asked))
    assert [(r["from"], r["usd"]) for r in rows] == [(HIM, 500_000.0)]
    (lo, hi), = asked
    six_hours = 6 * 3600 / hyperevm.SECONDS_PER_BLOCK
    assert hi - lo < six_hours * 1.1 + 2 * hyperevm.ESTIMATE_PAD


def test_credits_of_one_account_read_only_what_earlier_reads_did_not():
    # 0xad8bf903, 2026-12-17: six HyperEVM credits into one account read six
    # overlapping windows - 12 reads, 79 of the account's 81 seconds.
    funder = at(10 * 3600)
    blocks = {funder: {"logs": [transfer(HIM, RECIPIENT, 300_000 * 10**6)]}}
    asked, spans = [], {}
    for hours in (9, 8, 7):                          # credits an hour apart
        until = HEAD_TS - hours * 3600
        rows = hyperevm.inbound_transfers(RECIPIENT, since_ts=until - 14 * 86400, until_ts=until,
                                          call=rpc_chain, post=portal(blocks, asked=asked),
                                          cache=spans)
        assert [(r["from"], r["usd"]) for r in rows] == [(HIM, 300_000.0)]   # each still sees it
    first, *later = asked
    assert all(hi - lo < 3600 / hyperevm.SECONDS_PER_BLOCK * 1.1 + 2 * hyperevm.ESTIMATE_PAD
               for lo, hi in later)                  # only the new hour is read
    assert hyperevm._gaps(0, 100, [(10, 20, []), (15, 40, []), (60, 100, [])]) == [(0, 9), (41, 59)]
    assert hyperevm._gaps(0, 9, [(0, 9, [])]) == []


def test_a_cached_funder_never_reaches_a_credit_it_came_after():
    later_funder = at(2 * 3600)
    blocks = {later_funder: {"logs": [transfer(HIM, RECIPIENT, 300_000 * 10**6)]},
              at(5 * 3600): {"logs": [transfer(OTHER, RECIPIENT, 400_000 * 10**6)]}}
    spans = {}
    late = hyperevm.inbound_transfers(RECIPIENT, since_ts=HEAD_TS - 30 * 86400, until_ts=HEAD_TS - 3600,
                                      call=rpc_chain, post=portal(blocks), cache=spans,
                                      found=lambda r: False)
    assert {r["from"] for r in late} == {HIM, OTHER}
    early = hyperevm.inbound_transfers(RECIPIENT, since_ts=HEAD_TS - 30 * 86400,
                                       until_ts=HEAD_TS - 3 * 3600, call=rpc_chain,
                                       post=portal(blocks), cache=spans)
    assert [r["from"] for r in early] == [OTHER]      # HIM paid two hours after this credit
