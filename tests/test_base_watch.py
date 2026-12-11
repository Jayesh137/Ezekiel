# tests/test_base_watch.py
"""His wallets on Base, read from SQD's base-mainnet portal (src/base_watch.py)."""

import pytest

from src import base_watch as bw
from src import relay_watch as rw

HIS = "0x45d26f28196d226497130c4bac709d808fed4029"
P160F = "0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b"
X = "0x" + "ab" * 20
Y = "0x" + "cd" * 20
TOKEN = "0x" + "77" * 20
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
STABLES = {USDC: "USDC"}


def pad(a):
    return "0x" + "0" * 24 + a[2:]


def transfer(token, src, dst, raw, *, tx="0x" + "11" * 32, index=7, extra_topic=None):
    topics = [rw.TRANSFER, pad(src), pad(dst)] + ([extra_topic] if extra_topic else [])
    return {"address": token, "topics": topics, "data": hex(raw), "transactionHash": tx,
            "logIndex": index}


def block(number, ts, logs=(), txs=()):
    return {"header": {"number": number, "timestamp": ts}, "logs": list(logs),
            "transactions": list(txs)}


def test_a_block_becomes_substrate_records_of_his():
    b = block(52_100_000, 1_790_900_000, logs=[
        transfer(USDC, HIS, X, 5_000_000_000, index=3),                 # $5,000 out
        transfer(TOKEN, Y, P160F, 123, tx="0x" + "22" * 32, index=4),   # unpriced in
        transfer(USDC, HIS, "0x" + "45d2" + "0" * 32 + "4029", 0, tx="0x" + "33" * 32, index=5),
        transfer(TOKEN, HIS, X, 1, tx="0x" + "44" * 32, index=6, extra_topic=pad(X)),  # an NFT
        transfer(USDC, X, Y, 9_000_000, tx="0x" + "55" * 32, index=8),  # not his
    ], txs=[
        {"from": HIS, "to": Y, "value": hex(10 ** 18), "hash": "0x" + "66" * 32, "status": 1},
        {"from": HIS, "to": Y, "value": hex(10 ** 18), "hash": "0x" + "77" * 32, "status": 0},
        {"from": X, "to": P160F, "value": "0x0", "hash": "0x" + "88" * 32, "status": 1},
    ])
    rows = bw.records(b, {HIS, P160F}, STABLES)
    by_id = {r["id"]: r for r in rows}
    usdc = by_id[f"base:{'0x' + '11' * 32}:erc20:3"]
    assert (usdc["src"], usdc["dst"], usdc["amount"], usdc["amount_usd"], usdc["asset"]) == \
        (HIS, X, 5_000.0, 5_000.0, "USDC")
    assert usdc["value_basis"] == "par_contract" and usdc["chain"] == "base" and usdc["chain_id"] == 8453
    assert usdc["ts"] == 1_790_900_000 and usdc["timestamp"].startswith("2026-")
    odd = by_id[f"base:{'0x' + '22' * 32}:erc20:4"]
    assert odd["amount"] is None and odd["amount_raw"] == "123" and odd["amount_usd"] is None
    assert odd["asset"] == TOKEN and odd["value_basis"] == "unpriced"
    zero = by_id[f"base:{'0x' + '33' * 32}:erc20:5"]
    assert zero["spam"] is True and zero["spam_reason"] == "zero_amount"
    native = by_id[f"base:{'0x' + '66' * 32}:native:0"]
    assert (native["kind"], native["amount"], native["asset"]) == ("native", 1.0, "ETH")
    assert len(rows) == 4          # no NFT, no failed or zero-value tx, nothing not his


def test_his_usdc_payments_are_the_relay_payments():
    rows = bw.records(block(10, 1_000, logs=[transfer(USDC, HIS, X, 5_000_000_000)]), {HIS}, STABLES)
    rows += bw.records(block(11, 1_001, logs=[transfer(USDC, HIS, X, 500_000, tx="0x" + "99" * 32)]),
                       {HIS}, STABLES)
    pays = bw.payments(rows, {HIS})
    assert [(p["from"], p["to"], p["amount_usd"], p["ts"]) for p in pays] == [(HIS, X, 5_000.0, 1_000)]


def test_relay_windows_open_on_his_payment_and_close_after_a_day():
    pays = [{"from": HIS, "to": X, "amount_usd": 5_000.0, "ts": 1_000}]
    windows = bw.open_windows({}, pays, his={HIS})
    assert windows == {X: 1_000 + bw.LOOKBACK_SECONDS}
    assert bw.open_windows(windows, [], his={HIS}, now_ts=1_000 + bw.LOOKBACK_SECONDS + 1) == {}
    # A payment between his own wallets opens nothing.
    assert bw.open_windows({}, [{"from": HIS, "to": P160F, "amount_usd": 9e6, "ts": 5}],
                           his={HIS, P160F}) == {}


def _burn(depositor, amount_raw, account, *, ts, tx="0x" + "aa" * 32):
    words = [amount_raw, int(rw.CCTP_FORWARD_HOOK, 16), rw.HYPERCORE_DOMAIN, 0, 0, 0, 7 * 32]
    # CctpForwarderHookData: 24 bytes of magic, version 0 at bytes 24-27, the
    # recipient at bytes 32-51 (src/chain/bridges._hook_account).
    hook = (b"cctp-forward" + bytes(12) + bytes(4) + (20).to_bytes(4, "big")
            + bytes.fromhex(account[2:]))
    data = "".join(f"{w:064x}" for w in words) + f"{len(hook):064x}" + hook.hex().ljust(128, "0")
    return {"address": rw.TOKEN_MESSENGER_V2, "transactionHash": tx, "logIndex": 2,
            "topics": [rw.DEPOSIT_FOR_BURN_V2, pad(USDC), pad(depositor), "0x" + "0" * 64],
            "data": "0x" + data, "blockNumber": 0, "ts": ts}


def test_his_money_burned_to_an_outside_account_within_a_day_is_a_relay():
    pays = [{"from": HIS, "to": X, "amount_usd": 5_000.0, "tx_hash": "0x" + "11" * 32,
             "block": 10, "ts": 1_000, "log_index": 3}]
    burn = _burn(X, 4_990_000_000, Y, ts=1_060)
    assert rw.burns([burn])[0]["hl_account"] == Y      # the fixture decodes as a real burn would
    judged = bw.judge([burn], pays, index={HIS: {"weight": 1.0}}, cluster={HIS})
    assert len(judged) == 1
    row = judged[0]
    assert row["kind"] == rw.KIND_RELAY_OUTSIDE and row["strong"] is True and row["hook_read"]
    assert row["delay_seconds"] == 60 and row["chain"] == "base" and row["hl_account"] == Y
    # A day and more later the burn is someone else's business.
    late = _burn(X, 4_990_000_000, Y, ts=1_000 + bw.LOOKBACK_SECONDS + 5)
    assert bw.judge([late], pays, index={HIS: {"weight": 1.0}}, cluster={HIS}) == []


def test_his_own_wallet_burning_to_his_own_account_is_evidence_only():
    burn = _burn(HIS, 1_000_000_000, HIS, ts=2_000)
    judged = bw.judge([burn], [], index={HIS: {"weight": 1.0}}, cluster={HIS})
    assert [r["kind"] for r in judged] == [rw.KIND_HIS_DEPOSIT]
    assert rw.severity(judged[0]) is None


@pytest.mark.parametrize("stamp,expected", [(1_790_900_000, "2026-10-02"), (None, None)])
def test_a_timestamp_reads_as_a_day(stamp, expected):
    assert bw.day(stamp) == expected
