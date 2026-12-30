# src/relay_watch.py
"""His relay template, read on Arbitrum: money of his paid to an address that
deposits into Hyperliquid within minutes.

Measured on his own history (2026-12-09, §4b of the flow-trace report kept
locally): six times between 2026-08-21 and 09-23 a Circle mint landed at
P160F (`0x160f6ef9…`), P160F sent it to the target's Arbitrum address 22-48 s
later, and the target deposited it into Hyperliquid through the CCTP extension
22-42 s after that: two keys, under 80 seconds end to end, $20.4M. The same
template run with a FRESH address in the target's place is how a new
Hyperliquid account of his would most likely be funded - and nothing joined
the two halves. `circle_flows` sees an extension deposit as sent by the
extension contract (its `messageSender`), so even his own wallet depositing
straight into an outside account through the extension raised nothing.

Three deposit routes are read on Arbitrum, each complete and keyless:

- **CCTP extension** (`0xa95d9c1f…`): the depositor's USDC transfer into the
  extension and the extension's own `DepositForBurn` in the same transaction;
  the burn's hook data names the Hyperliquid account credited. Measured
  2026-12-09: 3,167 a day, $43.0M, one transfer and one burn per transaction.
- **Bridge2** (`0x2df1c51e…`): a USDC transfer into the bridge credits the
  sender's own account. 1,597 a day, $18.8M.
- **Direct Circle burns to Hyperliquid** (TokenMessengerV2, destination
  domain 19, depositor not the extension): about 3,500 a day; the hook names
  the account.

Each deposit is joined against every USDC payment his wallets made on Arbitrum
in the look-back before it (one multi-address log query a run; the stored
window rolls forward). His world is the perimeter (`data/perimeter/latest.json`)
plus the config cluster, at the weights it measured; an associate (0.3) never
counts.

Pure: scripts/check_relays.py does the I/O.
"""

from __future__ import annotations

import math
from collections import Counter

from src.chain.bridges import DEPOSIT_FOR_BURN_V2, _hook_account

EXTENSION = "0xa95d9c1f655341597c94393fddc30cf3c08e4fce"
BRIDGE2 = "0x2df1c51e09aecf9cacb7bc98cb1742757f163df7"
USDC = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TOKEN_MESSENGER_V2 = "0x28b5a0e9c621a5badaa536219b3a228c8168cf5d"
TOKEN_MINTER_V2 = "0xfd78ee919681417d192449715b2594ab58f5d002"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
HYPERCORE_DOMAIN = 19
# The mint recipient on HyperEVM of every burn to HyperCore that carries a
# cctp-forward hook (233 of 234 in an hour of Arbitrum burns, 2026-12-09): the
# hook names the account. A burn without a hook mints to its recipient on
# HyperEVM, which is a Hyperliquid address too.
CCTP_FORWARD_HOOK = "0xb21d281dedb17ae5b501f6aa8256fe38c4e45757"

ROUTE_EXTENSION = "cctp_extension"
ROUTE_BRIDGE2 = "bridge2"
ROUTE_DIRECT = "cctp_direct"

KIND_RELAY_OUTSIDE = "relay_into_outside_account"
KIND_HIS_WALLET_OUTSIDE = "his_wallet_deposited_into_outside_account"
KIND_HIS_RELAY = "his_relay"              # his money into his own account by a new address
KIND_HIS_DEPOSIT = "his_deposit"          # evidence only

# A member of his world at or above this weight is his for this tripwire:
# core / deposit / identity 1.0, sink / funder 0.6. An associate (0.3) is a
# large counterparty, not him.
HIS_MIN_WEIGHT = 0.6
# A payment counts as funding the deposit when it landed in the look-back
# window before the deposit. Arbitrum makes ~4 blocks a second.
BLOCKS_PER_SECOND = 4.0
LOOKBACK_BLOCKS = 345_600           # 24 hours
# "Strong" = the money that funded the deposit and the deposit are the same
# size and close in time, as his six relays were (whole amount, < 80 s).
# Anything weaker is still a payment of his followed by a deposit, and HIGH.
STRONG_SHARE = 0.5
STRONG_DELAY_SECONDS = 3_600
# Address poisoners call transferFrom(his wallet, look-alike, 0): the USDC
# contract then logs a Transfer FROM his wallet. Measured 2026-12-09: three of
# five "payments" by his wallets in six days were $0 spoofs to look-alikes of
# the target, F078 and P160F. A payment under a dollar moves no money.
MIN_PAYMENT_USD = 1.0


def _low(a) -> str:
    return str(a or "").strip().lower()


def _topic_address(topic: str) -> str:
    t = _low(topic)
    return "0x" + t[-40:] if len(t) >= 40 else ""


def _int(value) -> int:
    v = str(value or "0")
    return int(v, 16) if v.startswith("0x") else int(v)


def _usd(data: str) -> float:
    return _int(data or "0x0") / 1e6


def pad(address: str) -> str:
    return "0x" + "0" * 24 + _low(address)[2:]


def transfers(logs) -> list[dict]:
    """USDC Transfer logs -> rows. Pure."""
    out = []
    for log in logs or []:
        topics = [_low(t) for t in log.get("topics") or []]
        if (len(topics) != 3 or topics[0] != TRANSFER or log.get("removed")
                or (log.get("address") and _low(log["address"]) != USDC)
                or not log.get("transactionHash") or log.get("logIndex") is None):
            continue
        out.append({"from": _topic_address(topics[1]), "to": _topic_address(topics[2]),
                    "amount_usd": round(_usd(log.get("data")), 6),
                    "tx_hash": _low(log.get("transactionHash")),
                    "block": _int(log.get("blockNumber")),
                    "log_index": _int(log.get("logIndex"))})
    return out


def burns(logs, *, usdc=None) -> list[dict]:
    """TokenMessengerV2 DepositForBurn logs -> rows. Pure.

    Data words: amount, mintRecipient, destinationDomain, destinationTokenMessenger,
    destinationCaller, maxFee, then hookData as dynamic bytes at the offset in
    word 6 (src/chain/bridges.decode_burn_logs reads the same layout)."""
    out = []
    for log in logs or []:
        topics = [_low(t) for t in log.get("topics") or []]
        if (len(topics) != 4 or topics[0] != DEPOSIT_FOR_BURN_V2 or log.get("removed")
                or (log.get("address") and _low(log["address"]) != TOKEN_MESSENGER_V2)
                or not log.get("transactionHash") or log.get("logIndex") is None
                or _topic_address(topics[1]) not in ({usdc} if usdc else {USDC, BASE_USDC})):
            continue
        data = _low(log.get("data"))
        data = data[2:] if data.startswith("0x") else data
        words = [data[i:i + 64] for i in range(0, len(data) - 63, 64)]
        try:
            amount = int(words[0], 16) / 1e6
            domain = int(words[2], 16)
            start = int(words[6], 16) * 2
            if start != 7 * 64 or len(data) % 64 or amount <= 0:
                continue
            length = int(data[start:start + 64], 16) * 2
            hook = data[start + 64:start + 64 + length]
            if len(hook) != length:
                continue
        except (IndexError, ValueError):
            continue
        recipient = "0x" + words[1][-40:]
        out.append({"depositor": _topic_address(topics[2]), "amount_usd": round(amount, 6),
                    "domain": domain, "hl_account": _hook_account(hook) if recipient == CCTP_FORWARD_HOOK else None,
                    "mint_recipient": recipient, "has_hook": bool(hook),
                    "tx_hash": _low(log.get("transactionHash")),
                    "block": _int(log.get("blockNumber")),
                    "log_index": _int(log.get("logIndex"))})
    return out


def deposits(into_extension, into_bridge2, all_burns) -> list[dict]:
    """Every deposit into Hyperliquid in a window, from the three routes. Pure.

    `into_extension`/`into_bridge2`: `transfers()` rows; `all_burns`: `burns()` rows.
    """
    out = []
    # One transaction can contain several separate authors and burns. A
    # shared amount is meaningful only when unique on BOTH sides.
    def batch_key(r):
        return r["tx_hash"], r["block"], round(r["amount_usd"] * 1_000_000)

    incoming = [r for r in into_extension or [] if r["to"] == EXTENSION]
    multiplicity = Counter(map(batch_key, incoming))
    candidates = {}
    for b in all_burns or []:
        if b["depositor"] == EXTENSION and b["domain"] == HYPERCORE_DOMAIN:
            candidates.setdefault(batch_key(b), []).append(b)
    for t in incoming:
        key = batch_key(t)
        mine = candidates.get(key, [])
        burn = (mine[0] if len(mine) == multiplicity[key] == 1
                and t["log_index"] < mine[0]["log_index"] else None)
        out.append({"route": ROUTE_EXTENSION, "depositor": t["from"],
                    "hl_account": burn["hl_account"] if burn else None,
                    "burn_index": burn["log_index"] if burn else None,
                    "recipient_basis": "forward_hook" if burn and burn["hl_account"] else "unresolved",
                    "amount_usd": t["amount_usd"], "tx_hash": t["tx_hash"],
                    "block": t["block"], "log_index": t["log_index"]})
    out.extend({"route": ROUTE_BRIDGE2, "depositor": t["from"], "hl_account": t["from"],
                "recipient_basis": "bridge_sender",
                "amount_usd": t["amount_usd"], "tx_hash": t["tx_hash"],
                "block": t["block"], "log_index": t["log_index"]}
               for t in into_bridge2 or [] if t["to"] == BRIDGE2)
    for b in all_burns or []:
        if b["domain"] != HYPERCORE_DOMAIN or b["depositor"] == EXTENSION:
            continue
        recipient = b.get("mint_recipient")
        account = b["hl_account"] or (recipient if not b.get("has_hook") and recipient and recipient != CCTP_FORWARD_HOOK
                                      and recipient != "0x" + "0" * 40 else None)
        out.append({"route": ROUTE_DIRECT, "depositor": b["depositor"],
                    "recipient_basis": "forward_hook" if b["hl_account"] else (
                        "hyperevm_mint" if account else "unresolved"),
                    "hl_account": account, "amount_usd": b["amount_usd"],
                    "tx_hash": b["tx_hash"], "block": b["block"], "log_index": b["log_index"]})
    return sorted(out, key=lambda d: (d["block"], d["log_index"]))


def weight(index, address) -> float:
    """Custodial addresses cannot supply personally attributed principal."""
    member = index.get(address) if index is not None else None
    if member and (member.get("role") == "deposit" or member.get("research_only")):
        return 0.0
    try:
        return float((member or {}).get("weight") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _event(row):
    return f"{row['tx_hash']}:{row['log_index']}"


def _micros(row):
    amount = float(row.get("amount_usd") or 0)
    return round(amount * 1_000_000) if math.isfinite(amount) and amount > 0 else 0


def carry_allocations(payments, *states):
    """Join overlapping cursor state by log identity, retaining active debits.

    Each source payment has a map of deposit log IDs to consumed micro-USDC.
    Joining a tip with an overlapping backfill must never sum the same spend.
    """
    active = {_event(p) for p in payments}
    carried = {}
    for state in states:
        for key, uses in (state.get("funding_allocations") or {}).items():
            if key in active:
                bucket = carried.setdefault(key, {})
                for dest, units in uses.items():
                    bucket[dest] = max(bucket.get(dest, 0), units)
    return carried


def judge(deposit_rows, payments, *, index, cluster: set, is_contract=None, allocations=None,
          lookback_blocks: int = LOOKBACK_BLOCKS, min_usd: float = 0.0,
          axis: str = "block", per_second: float = BLOCKS_PER_SECOND) -> list[dict]:
    """Which deposits his money reached, and how. Pure.

    `payments`: `transfers()` rows FROM addresses of his. `index`: a perimeter
    Index (anything with `.get(address)` -> {"weight": ...}). `cluster`: the
    Hyperliquid accounts that are his (config). `is_contract(address)` -> bool or
    None (unknown), asked only for a depositor his money reached in an EARLIER
    transaction: a router or a pool his wallet paid hours ago did not fund
    everyone it later deposits for. `axis`/`per_second`: what the look-back and
    the delay are measured on - Arbitrum's blocks by default; the Base watch
    passes "ts" and 1.0, because Base's block time changed inside its backlog.
    Optional `allocations` is the caller's mutable spend journal. This is
    a bounded allocation of observed USDC, never proof of a wallet balance.
    """
    cluster = {_low(c) for c in cluster or ()}
    journal = allocations if allocations is not None else {}
    consumed = {dest for uses in journal.values() for dest in uses}
    balance = {}
    by_recipient: dict[str, list] = {}
    for p in payments or []:
        key = _event(p)
        if (key not in balance and _micros(p) >= MIN_PAYMENT_USD * 1_000_000
                and weight(index, p["from"]) >= HIS_MIN_WEIGHT):
            balance[key] = max(0, _micros(p) - sum(journal.get(key, {}).values()))
            by_recipient.setdefault(p["to"], []).append(p)
    def order(row):
        return row[axis], row["block"], row["log_index"]

    out = []
    for d in sorted(deposit_rows or [], key=order):
        dest = _event(d)
        if dest in consumed or not _micros(d):
            continue
        consumed.add(dest)
        x, y = d["depositor"], _low(d.get("hl_account"))
        x_weight = weight(index, x)
        y_his = bool(y) and y in cluster
        if x_weight >= HIS_MIN_WEIGHT:
            if d["amount_usd"] < min_usd:
                continue
            kind = KIND_HIS_DEPOSIT if (y_his or not y) else KIND_HIS_WALLET_OUTSIDE
            out.append({**d, "kind": kind, "funders": [], "funded_usd": 0.0,
                        "delay_seconds": None, "funder_weight": x_weight,
                        "strong": True, "hook_read": bool(y)})
            continue
        funding = [p for p in by_recipient.get(x, [])
                   if balance[_event(p)] and d[axis] - lookback_blocks <= p[axis]
                   and order(p) < order(d)]
        if not funding:
            continue
        same_tx = [p for p in funding if p["tx_hash"] == d["tx_hash"]]
        contract = is_contract(x) if is_contract else None
        if not same_tx and contract:
            continue
        eligible = same_tx or funding
        available = sum(balance[_event(p)] for p in eligible)
        left, trusted = _micros(d), 0
        used, portions = [], []
        # Within a transaction use only payments in that transaction. Across
        # transactions prefer the nearest earlier payment and consume it once.
        for p in sorted(eligible, key=order, reverse=True):
            key = _event(p)
            units = min(left, balance[key])
            balance[key] -= units
            left -= units
            journal.setdefault(key, {})[dest] = units
            used.append(p)
            portions.append({"payment_tx": p["tx_hash"], "payment_index": p["log_index"],
                             "applied_usd": units / 1_000_000})
            if weight(index, p["from"]) >= 1:
                trusted += units
            if not left:
                break
        funded = (_micros(d) - left) / 1_000_000
        if d["amount_usd"] < min_usd or funded < MIN_PAYMENT_USD:
            continue
        last = max(p[axis] for p in used)
        delay = round((d[axis] - last) / per_second, 1)
        top = max(weight(index, p["from"]) for p in used)
        strong = (delay <= STRONG_DELAY_SECONDS
                  and trusted >= STRONG_SHARE * max(available, _micros(d))
                  and all(d[axis] - p[axis] <= STRONG_DELAY_SECONDS * per_second for p in used))
        if not y:
            kind = KIND_RELAY_OUTSIDE          # an unreadable hook is never "his"
        elif y_his:
            kind = KIND_HIS_RELAY
        else:
            kind = KIND_RELAY_OUTSIDE
        out.append({**d, "kind": kind, "funder_weight": top, "funded_usd": funded,
                    "available_usd": available / 1_000_000, "allocations": portions,
                    "delay_seconds": delay, "strong": strong, "hook_read": bool(y),
                    "same_transaction": bool(same_tx), "depositor_contract": contract,
                    "funders": sorted({p["from"] for p in used}),
                    "funding_txs": sorted({p["tx_hash"] for p in used})[:10]})
    return out


def severity(row: dict, known_relays: set | None = None) -> str | None:
    """The alert a judged row deserves, or None for evidence only. Pure.

    CRITICAL is about him (CLAUDE.md): money of his reaching a Hyperliquid
    account outside the cluster, strongly. A weak link, a hook nobody could
    read, or a relay address of his feeding his own account is HIGH.
    """
    kind = row.get("kind")
    if row.get("recipient_basis") == "hyperevm_mint" and kind in (KIND_RELAY_OUTSIDE, KIND_HIS_WALLET_OUTSIDE):
        return "HIGH"
    if kind == KIND_HIS_WALLET_OUTSIDE:
        return "CRITICAL" if float(row.get("funder_weight") or 0) >= 1.0 else "HIGH"
    if kind == KIND_RELAY_OUTSIDE:
        return ("CRITICAL" if row.get("strong") and row.get("hook_read")
                and row.get("depositor_contract") is False else "HIGH")
    if kind == KIND_HIS_RELAY:
        # A router or pool contract depositing his money for him in the same
        # transaction is plumbing; an address that holds a key is a new
        # address of his, reported once (an unreadable code is not "a contract").
        if row.get("depositor_contract") or row.get("depositor") in (known_relays or set()):
            return None
        return "HIGH"
    return None


def finding_key(row: dict) -> str:
    if row.get("kind") == KIND_HIS_RELAY:
        return f"his_relay:{row.get('depositor')}"
    return f"{row.get('route')}:{row.get('tx_hash')}:{row.get('log_index')}"
