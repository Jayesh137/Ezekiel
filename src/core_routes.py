"""Bind Circle messages to the CoreDepositWallet logs in the same transaction.

The core nonce and CCTP nonce have different namespaces. The former binds
a withdrawal to an account. The latter can join two chains after attestation.
A SendAsset event records a forwarding instruction. Only a corresponding
HyperCore ledger reading establishes that a user received the credit.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from src import circle_flows as cf
from src import relay_watch as rw
from src.boundary import hyperevm

# keccak256 of the deployed Solidity event signatures (see the replay report).
WITHDRAW = "0x761918307e881a4e311536b54c38a673f25126bd4ad389ccbff15ef9b3a24c41"
SEND_ASSET = "0xf5e9b71b7a0ec5f112c549671463ab7b4f788764e329c97a9605296866a4a99d"
MINT_FORWARD = "0x7c77c294abdf00fb72b21272f440e7f664b15929dfe5e3689c33fb1456be0583"
ACCOUNT_FEE = "0x51fe9ef4689300b6a04239a070e28049852bf9841f9b01cf51f6145044fa078e"
SELECTORS = [
    {"address": [cf.FORWARDER], "topic0": [WITHDRAW, SEND_ASSET, ACCOUNT_FEE]},
    {"address": [cf.FORWARDER], "topic0": [rw.TRANSFER], "topic2": [rw.pad(cf.SYSTEM_USDC)]},
    {"address": [rw.CCTP_FORWARD_HOOK], "topic0": [MINT_FORWARD]},
]
_EXPECTED = {WITHDRAW: (4, 2), SEND_ASSET: (2, 2), MINT_FORWARD: (4, 2),
             rw.TRANSFER: (3, 1), ACCOUNT_FEE: (2, 3)}
WORD = re.compile("0x[0-9a-f]{64}")


def _parse(log):
    topics = tuple(str(t).lower() for t in log.get("topics") or ())
    if not topics or topics[0] not in _EXPECTED or log.get("removed"):
        return None
    topic = topics[0]
    emitter = rw.CCTP_FORWARD_HOOK if topic == MINT_FORWARD else cf.FORWARDER
    if str(log.get("address")).lower() != emitter or log.get("logIndex") is None:
        return None
    tx = str(log.get("transactionHash")).lower()
    data = str(log.get("data")).lower()
    n, size = _EXPECTED[topic]
    if (not WORD.fullmatch(tx) or len(topics) != n or not all(map(WORD.fullmatch, topics))
            or not re.fullmatch(f"0x[0-9a-f]{{{64 * size}}}", data)):
        return None
    try:
        block, index = rw._int(log.get("blockNumber")), rw._int(log["logIndex"])
    except (TypeError, ValueError):
        return None
    if block <= 0 or index < 0 or not topics[1].startswith("0x" + "0" * 24):
        return None
    args = tuple(int(cf._word(data[2:], i), 16) for i in range(size))
    return (tx, block), topic, (topics, args, f"hyperevm:{tx}:{hex(index)}")


def _withdraw(row, events):
    if (row.get("message_sender") != cf.FORWARDER or not events[WITHDRAW]
            or row.get("direction") != "out"):
        return None
    account = row.get("hook_account")
    if (not account or row.get("hook_nonce") is None
            or row.get("protocol_sender_raw") != rw.pad(rw.TOKEN_MESSENGER_V2)
            or row.get("burn_token") != rw.pad(hyperevm.USDC)):
        return None
    matches = [ref for topics, args, ref in events[WITHDRAW]
               if topics[1] == rw.pad(account) and topics[2] == row["counterparty_raw"]
               and int(topics[3], 16) == row["hook_nonce"]
               and args == (row["amount_units"], row["domain"])]
    if len(matches) == 1:
        return dict(core_event="cross_chain_withdraw", core_event_id=matches[0],
                    hl_account=account, hl_account_basis="core_event", core_nonce=row["hook_nonce"])


def _deposit(row, events):
    account = row.get("hl_account")
    if (not account or row.get("mint_recipient") != rw.CCTP_FORWARD_HOOK
            or not row.get("protocol_id_verified")):
        return None
    to = rw.pad(account)
    units = row["amount_units"] - row["fee_units"]
    forwards = [(args[0], ref) for topics, args, ref in events[MINT_FORWARD]
                if topics[1:] == (to, rw.pad(cf.FORWARDER), rw.pad(hyperevm.USDC))
                and args[1] == units and args[0] < 2 ** 32]
    if len(forwards) != 1:
        return None
    dex, forward_ref = forwards[0]
    # Core uses eight decimals, EVM USDC uses six. A new-account fee
    # requires its own event. No fixed fee schedule is assumed.
    fees = [(args, ref) for topics, args, ref in events[ACCOUNT_FEE]
            if topics[1] == to and args[1] == units]
    if len(fees) > 1:
        return None
    fee = fees[0][0][0] if fees else 0
    core_units = units * 100 - fee
    if core_units <= 0 or core_units >= 2 ** 64 or (fees and fees[0][0][2] != core_units):
        return None
    candidates = [(ref, "send_asset") for topics, args, ref in events[SEND_ASSET]
                  if topics[1] == to and args == (core_units, dex)]
    if not fees:
        candidates.extend((ref, "spot_transfer") for topics, args, ref in events[rw.TRANSFER]
                          if topics[1:] == (to, rw.pad(cf.SYSTEM_USDC)) and args == (units,))
    if len(candidates) != 1:
        return None
    ref, kind = candidates[0]
    return dict(core_event=kind, core_event_id=ref, core_usd=core_units / 100_000_000,
                core_units=core_units, core_fee_units=fee,
                forward_event_id=forward_ref, core_account_fee_usd=fee / 100_000_000,
                core_fee_event_id=fees[0][1] if fees else None)


def direct_credit(logs, account, units):
    """Evidence for a direct HyperEVM payment to a different Core account."""
    to = rw.pad(account)
    refs = []
    for log in logs:
        event = _parse(log)
        if not event:
            continue
        _, topic, (topics, args, ref) = event
        if ((topic == SEND_ASSET and topics[1] == to and args[0] == units * 100)
                or (topic == rw.TRANSFER and topics[1:] == (to, rw.pad(cf.SYSTEM_USDC))
                    and args == (units,))):
            refs.append(ref)
    return refs[0] if len(refs) == 1 else None


def bind(rows, logs):
    """Only assign an event when both sides of the join are unique.

    An explicit discrepancy can never fall through to the time heuristic.
    Log readers without these extra events retain their legacy fallback.
    """
    by_tx = defaultdict(lambda: defaultdict(list))
    for log in logs:
        parsed = _parse(log)
        if parsed:
            key, topic, event = parsed
            by_tx[key][topic].append(event)
    proposals, used = [], Counter()
    for row in rows:
        events = by_tx[row["tx_hash"], row["block"]]
        outgoing = row["direction"] == "out"
        info = _withdraw(row, events) if outgoing else _deposit(row, events)
        if info:
            used.update(v for k, v in info.items() if k.endswith("_event_id") and v)
        expected = ((row.get("message_sender") == cf.FORWARDER and events[WITHDRAW])
                    if outgoing else (row.get("mint_recipient") == rw.CCTP_FORWARD_HOOK
                                      and events[MINT_FORWARD]))
        proposals.append((row, info, expected))
    result = []
    for row, info, expected in proposals:
        if info and all(used[v] == 1 for k, v in info.items() if k.endswith("_event_id") and v):
            result.append({**row, **info})
        elif expected:
            result.append({**row, "hl_account": None, "hl_account_basis": "core_conflict"})
        else:
            result.append(row)
    return result
