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

from src.chain.bridges import DEPOSIT_FOR_BURN_V2, _hook_account

EXTENSION = "0xa95d9c1f655341597c94393fddc30cf3c08e4fce"
BRIDGE2 = "0x2df1c51e09aecf9cacb7bc98cb1742757f163df7"
USDC = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"
TOKEN_MESSENGER_V2 = "0x28b5a0e9c621a5badaa536219b3a228c8168cf5d"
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
        if len(topics) < 3 or topics[0] != TRANSFER:
            continue
        out.append({"from": _topic_address(topics[1]), "to": _topic_address(topics[2]),
                    "amount_usd": round(_usd(log.get("data")), 6),
                    "tx_hash": _low(log.get("transactionHash")),
                    "block": _int(log.get("blockNumber")),
                    "log_index": _int(log.get("logIndex"))})
    return out


def burns(logs) -> list[dict]:
    """TokenMessengerV2 DepositForBurn logs -> rows. Pure.

    Data words: amount, mintRecipient, destinationDomain, destinationTokenMessenger,
    destinationCaller, maxFee, then hookData as dynamic bytes at the offset in
    word 6 (src/chain/bridges.decode_burn_logs reads the same layout)."""
    out = []
    for log in logs or []:
        topics = [_low(t) for t in log.get("topics") or []]
        if len(topics) < 3 or topics[0] != DEPOSIT_FOR_BURN_V2:
            continue
        data = _low(log.get("data"))
        data = data[2:] if data.startswith("0x") else data
        words = [data[i:i + 64] for i in range(0, len(data) - 63, 64)]
        try:
            amount = int(words[0], 16) / 1e6
            domain = int(words[2], 16)
            start = int(words[6], 16) * 2
            length = int(data[start:start + 64], 16) * 2
            hook = data[start + 64:start + 64 + length]
        except (IndexError, ValueError):
            continue
        out.append({"depositor": _topic_address(topics[2]), "amount_usd": round(amount, 6),
                    "domain": domain, "hl_account": _hook_account(hook) if hook else None,
                    "mint_recipient": "0x" + words[1][-40:],
                    "tx_hash": _low(log.get("transactionHash")),
                    "block": _int(log.get("blockNumber")),
                    "log_index": _int(log.get("logIndex"))})
    return out


def deposits(into_extension, into_bridge2, all_burns) -> list[dict]:
    """Every deposit into Hyperliquid in a window, from the three routes. Pure.

    `into_extension`/`into_bridge2`: `transfers()` rows; `all_burns`: `burns()` rows.
    """
    out = []
    by_tx: dict[str, list] = {}
    for b in all_burns or []:
        by_tx.setdefault(b["tx_hash"], []).append(b)
    for t in into_extension or []:
        mine = [b for b in by_tx.get(t["tx_hash"], [])
                if b["depositor"] == EXTENSION and b["domain"] == HYPERCORE_DOMAIN]
        # One transfer and one burn per transaction (measured: 3,167 of 3,167);
        # with several, the burn of the same amount is the one.
        burn = (mine[0] if len(mine) == 1 else
                next((b for b in mine if abs(b["amount_usd"] - t["amount_usd"]) < 0.01), None))
        out.append({"route": ROUTE_EXTENSION, "depositor": t["from"],
                    "hl_account": burn["hl_account"] if burn else None,
                    "amount_usd": t["amount_usd"], "tx_hash": t["tx_hash"],
                    "block": t["block"], "log_index": t["log_index"]})
    out.extend({"route": ROUTE_BRIDGE2, "depositor": t["from"], "hl_account": t["from"],
                "amount_usd": t["amount_usd"], "tx_hash": t["tx_hash"],
                "block": t["block"], "log_index": t["log_index"]}
               for t in into_bridge2 or [])
    for b in all_burns or []:
        if b["domain"] != HYPERCORE_DOMAIN or b["depositor"] == EXTENSION:
            continue
        recipient = b.get("mint_recipient")
        account = b["hl_account"] or (recipient if recipient and recipient != CCTP_FORWARD_HOOK
                                      and recipient != "0x" + "0" * 40 else None)
        out.append({"route": ROUTE_DIRECT, "depositor": b["depositor"],
                    "hl_account": account, "amount_usd": b["amount_usd"],
                    "tx_hash": b["tx_hash"], "block": b["block"], "log_index": b["log_index"]})
    return sorted(out, key=lambda d: (d["block"], d["log_index"]))


def weight(index, address) -> float:
    """His-world weight of an address, 0.0 when it is not a member."""
    member = index.get(address) if index is not None else None
    try:
        return float((member or {}).get("weight") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def judge(deposit_rows, payments, *, index, cluster: set, is_contract=None,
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
    """
    cluster = {_low(c) for c in cluster or ()}
    by_recipient: dict[str, list] = {}
    for p in payments or []:
        if float(p.get("amount_usd") or 0) >= MIN_PAYMENT_USD:
            by_recipient.setdefault(p["to"], []).append(p)
    out = []
    for d in deposit_rows or []:
        if d["amount_usd"] < min_usd:
            continue
        x, y = d["depositor"], _low(d.get("hl_account"))
        x_weight = weight(index, x)
        y_his = bool(y) and y in cluster
        if x_weight >= HIS_MIN_WEIGHT:
            kind = KIND_HIS_DEPOSIT if (y_his or not y) else KIND_HIS_WALLET_OUTSIDE
            out.append({**d, "kind": kind, "funders": [], "funded_usd": 0.0,
                        "delay_seconds": None, "funder_weight": x_weight,
                        "strong": True, "hook_read": bool(y)})
            continue
        funding = [p for p in by_recipient.get(x, [])
                   if d[axis] - lookback_blocks <= p[axis] <= d[axis]
                   and weight(index, p["from"]) >= HIS_MIN_WEIGHT]
        if not funding:
            continue
        same_tx = [p for p in funding if p["tx_hash"] == d["tx_hash"]]
        contract = is_contract(x) if is_contract else None
        if not same_tx and contract:
            continue
        used = same_tx or funding
        funded = round(sum(p["amount_usd"] for p in used), 6)
        last = max(p[axis] for p in used)
        delay = round((d[axis] - last) / per_second, 1)
        top = max(weight(index, p["from"]) for p in used)
        strong = (top >= 1.0 and delay <= STRONG_DELAY_SECONDS
                  and min(funded, d["amount_usd"]) >= STRONG_SHARE * max(funded, d["amount_usd"]))
        if not y:
            kind = KIND_RELAY_OUTSIDE          # an unreadable hook is never "his"
        elif y_his:
            kind = KIND_HIS_RELAY
        else:
            kind = KIND_RELAY_OUTSIDE
        out.append({**d, "kind": kind, "funder_weight": top, "funded_usd": funded,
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
    if kind == KIND_HIS_WALLET_OUTSIDE:
        return "CRITICAL" if float(row.get("funder_weight") or 0) >= 1.0 else "HIGH"
    if kind == KIND_RELAY_OUTSIDE:
        return "CRITICAL" if row.get("strong") and row.get("hook_read") else "HIGH"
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
