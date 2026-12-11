# tests/test_relay_watch.py
"""His relay template on Arbitrum (src/relay_watch.py, scripts/check_relays.py)."""

import json

import pytest

import scripts.check_relays as cr
from src import relay_watch as rw

T = "0x45d26f28196d226497130c4bac709d808fed4029"
P160F = "0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b"
FRESH = "0x" + "f1" * 20
OTHER = "0x" + "0e" * 20
ROUTER = "0x" + "c0" * 20


def word(n: int) -> str:
    return f"{n:064x}"


def addr_word(a: str) -> str:
    return "0" * 24 + a[2:]


def transfer_log(frm, to, usd, tx, block, index=0):
    return {"topics": [rw.TRANSFER, rw.pad(frm), rw.pad(to)], "data": "0x" + word(int(usd * 1e6)),
            "transactionHash": tx, "blockNumber": hex(block), "logIndex": hex(index)}


def hook_hex(account: str) -> str:
    return "63637470" + "00" * 20 + "00000000" + "00000018" + account[2:] + "00" * 8


def burn_log(depositor, usd, domain, tx, block, *, account=None, recipient=rw.CCTP_FORWARD_HOOK, index=1):
    hook = hook_hex(account) if account else ""
    data = (word(int(usd * 1e6)) + addr_word(recipient) + word(domain) + word(0) + word(0) + word(0)
            + word(7 * 32) + word(len(hook) // 2) + hook + "0" * ((64 - len(hook) % 64) % 64))
    return {"topics": [rw.DEPOSIT_FOR_BURN_V2, addr_word(rw.USDC), rw.pad(depositor), word(1000)],
            "data": "0x" + data, "transactionHash": tx, "blockNumber": hex(block), "logIndex": hex(index)}


class Idx:
    def __init__(self, weights):
        self.w = weights

    def get(self, address):
        w = self.w.get(rw._low(address))
        return {"weight": w} if w is not None else None


HIS = Idx({T: 1.0, P160F: 1.0, "0x" + "a5" * 20: 0.3})


def ext_deposit(depositor, usd, tx, block, account=None):
    return rw.deposits(rw.transfers([transfer_log(depositor, rw.EXTENSION, usd, tx, block)]), [],
                       rw.burns([burn_log(rw.EXTENSION, usd, 19, tx, block, account=account or depositor)]))


def pay(frm, to, usd, tx, block):
    return rw.transfers([transfer_log(frm, to, usd, tx, block)])[0]


def judge(deps, pays, *, cluster=(T, P160F), contracts=()):
    return rw.judge(deps, pays, index=HIS, cluster=set(cluster),
                    is_contract=lambda a: a in contracts)


# --- reading the three routes -----------------------------------------------

def test_the_extension_joins_its_transfer_to_the_burns_hook_account():
    [d] = ext_deposit(FRESH, 1_000.0, "0x01", 100, account=OTHER)
    assert (d["route"], d["depositor"], d["hl_account"], d["amount_usd"]) == (
        rw.ROUTE_EXTENSION, FRESH, OTHER, 1_000.0)


def test_bridge2_credits_its_sender_and_direct_burns_name_the_hook_or_the_recipient():
    b2 = rw.transfers([transfer_log(FRESH, rw.BRIDGE2, 5.0, "0x02", 10)])
    burns = rw.burns([burn_log(ROUTER, 7.0, 19, "0x03", 11, account=OTHER),
                      burn_log(ROUTER, 8.0, 19, "0x04", 12, recipient=FRESH),
                      burn_log(ROUTER, 9.0, 3, "0x05", 13, account=OTHER)])
    got = {d["tx_hash"]: d for d in rw.deposits([], b2, burns)}
    assert got["0x02"]["route"] == rw.ROUTE_BRIDGE2 and got["0x02"]["hl_account"] == FRESH
    assert got["0x03"]["route"] == rw.ROUTE_DIRECT and got["0x03"]["hl_account"] == OTHER
    assert got["0x04"]["hl_account"] == FRESH, "a hookless burn mints to its HyperEVM recipient"
    assert "0x05" not in got, "a burn to another chain is not a deposit into Hyperliquid"


# --- judging ------------------------------------------------------------------

def test_his_measured_relay_is_evidence_and_with_a_fresh_address_it_is_critical():
    """The 2026-08-21 relay: P160F paid the target $5.08M, which deposited it
    through the extension 27 s later. As it happened: his own deposit. With a
    fresh address in the target's place: the alert this tripwire exists for."""
    p = pay(P160F, T, 5_078_496.84, "0xaa", 1_000)
    [real] = judge(ext_deposit(T, 5_078_496.84, "0xbb", 1_108), [p])
    assert real["kind"] == rw.KIND_HIS_DEPOSIT and rw.severity(real) is None

    p = pay(P160F, FRESH, 5_078_496.84, "0xaa", 1_000)
    [row] = judge(ext_deposit(FRESH, 5_078_496.84, "0xbb", 1_108), [p])
    assert row["kind"] == rw.KIND_RELAY_OUTSIDE and row["strong"] is True
    assert row["delay_seconds"] == 27.0 and row["funders"] == [P160F]
    assert rw.severity(row) == "CRITICAL"


def test_a_weak_link_is_high_not_critical():
    late = judge(ext_deposit(FRESH, 1_000_000.0, "0xbb", 1_000 + 5 * 3600 * 4),
                 [pay(P160F, FRESH, 1_000_000.0, "0xaa", 1_000)])
    small = judge(ext_deposit(FRESH, 1_000_000.0, "0xbb", 1_100),
                  [pay(P160F, FRESH, 10_000.0, "0xaa", 1_000)])
    assert [rw.severity(r) for r in late + small] == ["HIGH", "HIGH"]


def test_his_wallet_depositing_into_an_outside_account_is_critical():
    [row] = judge(ext_deposit(T, 50_000.0, "0xcc", 500, account=OTHER), [])
    assert row["kind"] == rw.KIND_HIS_WALLET_OUTSIDE and rw.severity(row) == "CRITICAL"


def test_a_new_relay_address_of_his_is_high_once_and_a_router_never():
    pays = [pay(P160F, FRESH, 2.0e6, "0xaa", 1_000)]
    [row] = judge(ext_deposit(FRESH, 2.0e6, "0xbb", 1_100, account=T), pays)
    assert row["kind"] == rw.KIND_HIS_RELAY and rw.severity(row) == "HIGH"
    assert rw.severity(row, known_relays={FRESH}) is None
    assert rw.finding_key(row) == f"his_relay:{FRESH}"
    # His wallet paying a router that deposits for him in the same transaction.
    same_tx = [pay(P160F, ROUTER, 2.0e6, "0xdd", 1_200)]
    burn = rw.deposits([], [], rw.burns([burn_log(ROUTER, 2.0e6, 19, "0xdd", 1_200, account=T)]))
    [r2] = judge(burn, same_tx, contracts={ROUTER})
    assert r2["kind"] == rw.KIND_HIS_RELAY and rw.severity(r2) is None


def test_a_contract_his_wallet_paid_earlier_funded_nobody():
    """A pool or router he paid an hour ago deposits for everyone afterwards."""
    pays = [pay(P160F, ROUTER, 2.0e6, "0xaa", 1_000)]
    burn = rw.deposits([], [], rw.burns([burn_log(ROUTER, 2.0e6, 19, "0xee", 1_400, account=OTHER)]))
    assert judge(burn, pays, contracts={ROUTER}) == []
    assert judge(burn, pays)[0]["kind"] == rw.KIND_RELAY_OUTSIDE, "an EOA relay is the template"


def test_spoofs_associates_and_old_payments_are_not_his_money():
    """$0 transferFrom spoofs to look-alikes (3 of his 5 'payments' in six days,
    2026-12-09), an associate at weight 0.3, and a payment outside the look-back."""
    dep = ext_deposit(FRESH, 1.0e6, "0xbb", 2_000_000)
    assert judge(dep, [pay(P160F, FRESH, 0.0, "0xaa", 1_999_990)]) == []
    assert judge(dep, [pay("0x" + "a5" * 20, FRESH, 1.0e6, "0xaa", 1_999_990)]) == []
    assert judge(dep, [pay(P160F, FRESH, 1.0e6, "0xaa", 2_000_000 - rw.LOOKBACK_BLOCKS - 1)]) == []


def test_an_unreadable_hook_is_never_read_as_his_account():
    deps = rw.deposits(rw.transfers([transfer_log(FRESH, rw.EXTENSION, 1.0e6, "0xbb", 1_100)]), [], [])
    [row] = judge(deps, [pay(P160F, FRESH, 1.0e6, "0xaa", 1_000)])
    assert row["kind"] == rw.KIND_RELAY_OUTSIDE and row["hook_read"] is False
    assert rw.severity(row) == "HIGH"


# --- the script -----------------------------------------------------------------

def test_get_logs_narrows_a_window_the_rpc_refuses_for_size():
    served = []

    def call(method, params):
        lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
        if hi - lo + 1 > 1_000:
            raise cr.RangeTooWide("query returned more than 10000 results")
        served.append((lo, hi))
        return [{"blockNumber": hex(lo)}]

    got = cr.get_logs({}, 0, 3_999, call=call)
    assert served == [(0, 999), (1_000, 1_999), (2_000, 2_999), (3_000, 3_999)]
    assert len(got) == 4, "every block read once, none skipped"


def test_an_rpc_size_refusal_narrows_and_other_errors_try_the_next_host(monkeypatch):
    class R:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    answers = iter([{"error": {"message": "internal"}}, {"result": "0x10"}])
    assert cr.rpc("eth_blockNumber", [], post=lambda *a, **k: R(next(answers))) == "0x10"
    with pytest.raises(cr.RangeTooWide):
        cr.rpc("eth_getLogs", [{}], post=lambda *a, **k: R(
            {"error": {"message": "block range is too large"}}))


def test_payments_are_read_once_and_a_new_address_is_backfilled():
    reads = []

    def call(method, params):
        f = params[0]
        reads.append((int(f["fromBlock"], 16), int(f["toBlock"], 16), len(f["topics"][1])))
        return []

    prev = {"payment_addresses": [T], "payments_through": 5_000_000,
            "payments": [{"block": 4_900_000, "log_index": 0, "tx_hash": "0x1"},
                         {"block": 1, "log_index": 0, "tx_hash": "0x0"}]}
    store = cr.update_payments(prev, {T, P160F}, 5_000_001, 5_010_000, call=call)
    floor = 5_000_001 - rw.LOOKBACK_BLOCKS
    assert reads[0] == (5_000_001, 5_010_000, 1), "the known address resumes from its cursor"
    assert reads[1][0] == floor and reads[-1][1] == 5_010_000, "the new one is read from the floor"
    assert [p["tx_hash"] for p in store["payments"]] == ["0x1"], "rows older than the floor drop"
    assert store["payments_through"] == 5_010_000


def test_the_window_starts_at_the_cursor_and_a_first_run_reads_an_hour():
    assert cr.plan_window({}, 1_000_000) == (1_000_000 - cr.FIRST_RUN_BLOCKS, 1_000_000)
    assert cr.plan_window({"to_block": 900}, 1_000_000) == (901, 900 + cr.CHUNK_BLOCKS * cr.MAX_CHUNKS)


def test_an_unreadable_head_keeps_the_cursor(monkeypatch, tmp_path):
    path = tmp_path / "relays" / "latest.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"to_block": 77}))
    monkeypatch.setattr(cr, "PATH", path)
    monkeypatch.setattr(cr, "load_config", lambda: {"target_wallet": T})

    def down(*a, **k):
        raise cr.ReadError("no host answered")

    monkeypatch.setattr(cr, "rpc", down)
    assert cr.main() == 0
    saved = json.loads(path.read_text())
    assert saved["to_block"] == 77 and saved["read_ok"] is False and "no host" in saved["error"]


def test_a_run_alerts_a_relay_once_and_moves_the_cursor(monkeypatch, tmp_path):
    from scripts import check_deposit_sentinels
    from src import alerts

    path = tmp_path / "relays" / "latest.json"
    monkeypatch.setattr(cr, "PATH", path)
    monkeypatch.setattr(cr, "load_config", lambda: {"target_wallet": T, "known_self_wallets": [P160F]})
    monkeypatch.setattr(cr, "_read_json", lambda p: json.loads(p.read_text()) if p == path and p.exists() else {})
    head = 2_000_000
    logs = {"pay": [transfer_log(P160F, FRESH, 3.0e6, "0xaa", head - 300)],
            "ext": [transfer_log(FRESH, rw.EXTENSION, 3.0e6, "0xbb", head - 200)],
            "burn": [burn_log(rw.EXTENSION, 3.0e6, 19, "0xbb", head - 200, account=FRESH)]}

    def fake(method, params):
        if method == "eth_blockNumber":
            return hex(head + cr.CONFIRM_BLOCKS)
        if method == "eth_getCode":
            return "0x"
        f = params[0]
        lo, hi = int(f["fromBlock"], 16), int(f["toBlock"], 16)
        if f["address"] == rw.TOKEN_MESSENGER_V2:
            rows = logs["burn"]
        elif isinstance(f["topics"][1], list):
            rows = logs["pay"]
        elif f["topics"][2] == rw.pad(rw.EXTENSION):
            rows = logs["ext"]
        else:
            rows = []
        return [r for r in rows if lo <= int(r["blockNumber"], 16) <= hi]

    monkeypatch.setattr(cr, "rpc", fake)
    monkeypatch.setattr(check_deposit_sentinels, "hl_state", lambda a, post=None: {"read_ok": True})
    fired = []
    monkeypatch.setattr(alerts, "alert_relay_deposit", lambda row, level, state: fired.append((row["kind"], level)) or True)
    monkeypatch.setattr("src.candidate_registry.observe_candidate", lambda *a, **k: {})
    assert cr.main() == 0
    assert fired == [(rw.KIND_RELAY_OUTSIDE, "CRITICAL")]
    saved = json.loads(path.read_text())
    assert saved["to_block"] == head and saved["read_ok"] is True
    assert saved["by_route"][rw.ROUTE_EXTENSION]["count"] == 1
    assert cr.main() == 0 and len(fired) == 1, "nothing new on the next run"


def test_judge_can_measure_its_look_back_and_delay_in_seconds():
    """Base changed its block time from 2 s to 0.2 s inside one backlog, so a
    block count says nothing about time there: the Base watch judges on ts."""
    his = "0x" + "11" * 20
    relay = "0x" + "ab" * 20
    outside = "0x" + "cd" * 20
    pay = {"from": his, "to": relay, "amount_usd": 5_000.0, "tx_hash": "0xp", "block": 1, "ts": 1_000,
           "log_index": 0}
    dep = {"route": rw.ROUTE_DIRECT, "depositor": relay, "hl_account": outside, "amount_usd": 4_990.0,
           "tx_hash": "0xd", "block": 900_000, "ts": 1_090, "log_index": 1}
    index = {his: {"weight": 1.0}}
    rows = rw.judge([dep], [pay], index=index, cluster={his}, axis="ts", per_second=1.0,
                    lookback_blocks=86_400)
    assert len(rows) == 1 and rows[0]["delay_seconds"] == 90 and rows[0]["strong"] is True
    # On blocks, 900,000 blocks is far outside the look-back: nothing.
    assert rw.judge([dep], [pay], index=index, cluster={his}) == []
