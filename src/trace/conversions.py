"""Recover a missing swap credit and check later payments without propagating identity.

A legacy explorer row may contain only the debit. Screen for near-par changes
of token among the same sender's outgoings. Only a complete transaction and
receipt can establish what the sender received. Neither router inventory nor
the next recipient can be attributed to the sender.
"""

from collections import Counter, defaultdict
from decimal import Decimal

from src import relay_watch as rw
from src.chain.events import failed_or_removed, stored_log_index
from src.trace import direct_payments as direct
from src.trace.counterparties import ADDRESS, HASH

ROUTER = "0x1111111254eeb25477b68fb85ed929f73a960582"  # Ethereum 1inch AggregationRouterV5
PSM_WRAPPER = "0xa188eec8f81263234da3622a406892f3d630f98c"
PSM = "0xf6e72db5454dd049d0788e411b06cfaf16853042"
POCKET = "0x37305b1cd40574e4c5ce33f8e8306be057fd7341"
BUY_GEM = "0x085d06ecf4c34b237767a31c0888e121d89546a77f186f1987c6b8715e1a8caa"
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
USDS = "0xdc035d45d973e3ec169d2276ddab16f1e407384f"
# Observed calls only. Paired ERC20 legs in these transactions can be
# verified independently of any assumptions about the embedded routing.
PAIRED_CALLS = {
    "0x6131b5fae19ea4f9d964eac0408e4408b66337b5": {"0xe21fd0e9"},
    "0x6a000f20005980200259b80c5102003040001068": {"0xe3ead59e"},
    "0xcf5540fffcdc3d510b18bfca6d2b9987b0772559": {"0x83bd37f9"},
    "0xdef171fe48cf0115b1d80b88dc8eab59176fee57": {"0x54e3f31b", "0x3865bde6"},
}
DAI = "0x6b175474e89094c44da98b954eedeac495271d0f"
DECIMALS = {**direct.DECIMALS, DAI: 18}
WINDOW = 3600
MAX_SENDS = direct.BATCH - 1
MIN_UNITS = 100_000  # nominal token units for search only
ZERO = "0x" + "0" * 40


def _address(s):
    return isinstance(s, str) and ADDRESS.fullmatch(s) and s != ZERO


def _valid(e):
    h = e.get("tx_hash")
    amount = e.get("amount")
    return (e.get("chain") == "ethereum" and e.get("chain_id", 1) == 1
            and e.get("kind") == "erc20" and e.get("token_address") in DECIMALS
            and _address(e.get("src")) and _address(e.get("dst")) and e["src"] != e["dst"]
            and isinstance(h, str) and HASH.fullmatch(h) and int(h, 16)
            and type(amount) in (int, float) and 0 < amount <= 10**13
            and type(e.get("ts")) is int and e["ts"] > 0
            and type(e.get("block")) is int and e["block"] > 0
            and not e.get("spam") and not failed_or_removed(e))


def _witness(e):
    fields = ("src", "dst", "ts", "block", "block_hash", "transaction_index",
              "tx_hash", "amount", "token_address", "raw_value", "kind", "chain")
    return {**{k: e[k] for k in fields if k in e}, "log_index": stored_log_index(e)}


def _windows(rows):
    """No subsets, look-through, hash-order tie-breaking or competing prefixes."""
    for i, debit in enumerate(rows):
        if debit["amount"] < MIN_UNITS or i + 1 == len(rows):
            continue
        token = rows[i + 1]["token_address"]
        if token == debit["token_address"] or token not in direct.DECIMALS:
            continue
        amount = Decimal(str(debit["amount"]))
        paid = 0
        for j in range(i + 1, min(i + MAX_SENDS + 1, len(rows))):
            send = rows[j]
            if (send["token_address"] != token or send["ts"] - debit["ts"] > WINDOW
                    or send["ts"] <= rows[j - 1]["ts"] or send["block"] <= rows[j - 1]["block"]):
                break
            paid += Decimal(str(send["amount"]))
            if abs(amount - paid) * 100 <= amount:
                yield debit, rows[i + 1:j + 1]


def nominate(rows, focus, boundaries, cutoff):
    """Return bounded per-episode requests. No aggregate is a payment witness."""
    blocked = set(boundaries) | DECIMALS.keys() | PAIRED_CALLS.keys() | {ROUTER, PSM_WRAPPER, PSM, POCKET}
    senders = set(focus) - blocked
    coverage = Counter(duplicates=0, conflicts=0, contested=0, invalid=0)
    observed, disputed, disputed_tx = defaultdict(dict), set(), set()
    for row in rows:
        wallet = row.get("src")
        if wallet not in senders or row.get("token_address") not in DECIMALS:
            continue
        if type(row.get("ts")) is int and row["ts"] > cutoff:
            continue
        if not _valid(row):
            coverage["invalid"] += 1
            disputed.add(wallet)
            if isinstance(row.get("tx_hash"), str):
                disputed_tx.add(row["tx_hash"])
            continue
        event = _witness(row)
        previous = observed[wallet].setdefault(row["tx_hash"], event)
        if previous is event:
            continue
        # A legacy :0 is not a log position. A second distinct outgoing
        # transfer in the same transaction is outside this decoder's scope.
        if any(previous[k] != event[k] for k in previous.keys() & event.keys()
               if previous[k] is not None and event[k] is not None):
            coverage["conflicts"] += 1
            disputed.add(wallet)
            disputed_tx.add(row["tx_hash"])
        else:
            coverage["duplicates"] += 1
            previous.update({k: v for k, v in event.items() if v is not None})
    proposals, mint_inquiries = [], []
    senders_per_tx = Counter(h for wallet in observed for h in observed[wallet])
    for wallet in sorted(observed):
        rows = sorted(observed[wallet].values(), key=lambda r: (r["ts"], r["block"]))
        coverage["observed"] += len(rows)
        # A minter debit can start a new investigation even without a
        # preceding conversion. Only this transaction must be uncontested.
        mint_inquiries.extend(
            {"wallet": wallet, "source_tx": r["tx_hash"], "ts": r["ts"],
             "amount": r["amount"], "ownership": "unverified", "research_only": True}
            for r in rows if r["dst"] == rw.TOKEN_MINTER_V2 and r["token_address"] == USDC
            and r["tx_hash"] not in disputed_tx and senders_per_tx[r["tx_hash"]] == 1
        )
        if wallet in disputed:
            continue
        ties = Counter(r["ts"] for r in rows)
        windows = list(_windows(rows))
        uses = Counter(r["tx_hash"] for d, sends in windows for r in [d, *sends])
        for debit, payments in windows:
            if any(ties[e["ts"]] != 1 or uses[e["tx_hash"]] != 1 for e in [debit, *payments]):
                coverage["contested"] += 1
                continue
            proposals.append({
                "wallet": wallet, "debit": debit, "ownership": "unverified", "research_only": True,
                "payments": [{**p, "destination": "boundary_stop" if p["dst"] in blocked
                              else "payment_only"} for p in payments],
            })
    coverage.update(focus=len(focus), blocked=len(focus - senders), disputed_senders=len(disputed),
                    proposed=len(proposals), mint_inquiries=len(mint_inquiries))
    mint_inquiries.sort(key=lambda r: (-r["ts"], r["source_tx"]))
    return {"coverage": dict(coverage), "proposals": proposals, "mint_inquiries": mint_inquiries}


def _require(valid):
    if not valid:
        raise ValueError("inconsistent conversion evidence")


def _description(calldata, debit, output):
    """Check the V5 swap ABI, including both dynamic byte-array boundaries."""
    _require(calldata.startswith("0x12aa3caf") and len(calldata) <= 262_144)
    data = bytes.fromhex(calldata[10:])
    _require(len(data) >= 384 and len(data) * 2 == len(calldata) - 10)
    executor, src, dst, payee, recipient, amount, minimum, flags, permit, payload = (
        int.from_bytes(data[i:i + 32]) for i in range(0, 320, 32)
    )
    _require(0 < executor < 2**160 and src == int(debit["token_address"], 16)
             and dst == int(output, 16) and payee == int(debit["dst"], 16)
             and recipient in (0, int(debit["src"], 16)) and minimum > 0 and amount > 0
             and flags in (0, 4) and permit == 320 and payload == 352
             and not any(data[permit:payload]))  # no permit, partial fill or extra ETH
    size = int.from_bytes(data[payload:payload + 32])
    end = 384 + ((size + 31) // 32) * 32
    # The router accepts a four-byte referral suffix outside the ABI payload.
    _require(size > 0 and len(data) - end in (0, 4) and not any(data[384 + size:end]))
    return amount, minimum


def _swap(debit, output, doc):
    tx, receipt = doc["tx"], doc["receipt"]
    h, wallet = debit["tx_hash"], debit["src"]
    _require(_valid(debit) and debit["token_address"] != output and output in direct.DECIMALS
             and tx["hash"] == receipt["transactionHash"] == h and int(tx["chainId"], 16) == 1
             and int(tx["value"], 16) == 0 and int(receipt["status"], 16) == 1
             and tx["from"] == receipt["from"] == wallet and tx["to"] == receipt["to"]
             and int(tx["type"], 16) in (0, 1, 2) and not tx.get("authorizationList"))
    bh = tx["blockHash"]
    pos, nonce = int(tx["transactionIndex"], 16), int(tx["nonce"], 16)
    _require(HASH.fullmatch(bh) and int(bh, 16) and pos >= 0 and 0 <= nonce < 2**64
             and int(tx["blockTimestamp"], 16) == debit["ts"]
             and debit.get("block_hash", bh) == bh and debit.get("transaction_index", pos) == pos)
    moves, last = [], None
    _require(isinstance(receipt["logs"], list))
    for item in [tx, receipt, *receipt["logs"]]:
        _require(item["blockHash"] == bh and int(item["blockNumber"], 16) == debit["block"]
                 and int(item["transactionIndex"], 16) == pos
                 and ("blockTimestamp" not in item or int(item["blockTimestamp"], 16) == debit["ts"]))
    for log in receipt["logs"]:
        index, topics = int(log["logIndex"], 16), log["topics"]
        _require(log["transactionHash"] == h and log.get("removed") is False and index >= 0
                 and (last is None or index == last + 1) and _address(log["address"])
                 and isinstance(topics, list) and topics and all(HASH.fullmatch(t) for t in topics))
        last = index
        if topics[0] != direct.TRANSFER:
            continue
        _require(len(topics) == 3 and HASH.fullmatch(log["data"])
                 and all(t.startswith("0x" + "0" * 24) for t in topics[1:]))
        src, dst = ("0x" + t[-40:] for t in topics[1:])
        if wallet in (src, dst):
            moves.append((src, dst, log["address"], int(log["data"], 16), index))
    _require(len(moves) == 2)
    outgoing, incoming = moves
    amount = outgoing[3]
    _require(direct._agrees(debit, amount, DECIMALS[debit["token_address"]])
             and outgoing[:3] == (wallet, debit["dst"], debit["token_address"])
             and debit.get("log_index") in (None, outgoing[4])
             and incoming[1:3] == (wallet, output) and incoming[3] > 0)
    target, calldata = tx["to"], tx["input"]
    if target == ROUTER:
        expected, minimum = _description(calldata, debit, output)
        _require(amount == expected and incoming[0] == ROUTER and incoming[3] >= minimum)
        basis = "swap_calldata"
    elif target == PSM_WRAPPER:
        # Require an exact, fee-free USDS -> USDC purchase, corroborated
        # by the module's event and the buyer's own token movements.
        raw = f"{incoming[3]:064x}"
        buyer = "0x" + wallet[2:].zfill(64)
        events = [log for log in receipt["logs"] if log["address"] == PSM and log["topics"][0] == BUY_GEM]
        _require(calldata == "0x8d7ef9bb" + buyer[2:] + raw
                 and outgoing[1:3] == (PSM_WRAPPER, USDS) and output == USDC and incoming[0] == POCKET
                 and amount == incoming[3] * 10**12 and len(events) == 1
                 and events[0]["topics"] == [BUY_GEM, buyer] and events[0]["data"] == "0x" + raw + "0" * 64)
        basis = "psm_purchase"
    else:
        _require(calldata[:10] in PAIRED_CALLS.get(target, ()) and len(calldata) > 138
                 and len(bytes.fromhex(calldata[2:])) * 2 == len(calldata) - 2
                 and incoming[0] in (target, outgoing[1]) and _address(incoming[0]))
        basis = "receipt_legs_only"
    return dict(basis=basis, target=target, input_units=str(amount), output_units=str(incoming[3]), input_log=outgoing[4],
                output_log=incoming[4], nonce=nonce, block_hash=bh, transaction_index=pos)


def verify(proposal, documents):
    """Require consecutive signer nonces and exact conservation of output token units.

    A spender could use pre-existing inventory. Even an exact match is a
    sequence of observed actions, never a claim to the same fungible coins.
    """
    try:
        debit, sends = proposal["debit"], proposal["payments"]
        h = debit["tx_hash"]
        _require(1 <= len(sends) <= MAX_SENDS and debit["src"] == proposal["wallet"])
        output = sends[0]["token_address"]
        if not (documents.get(h) or {}).get("receipt") or not documents[h].get("tx"):
            return {"status": "unavailable"}
        swap = _swap(debit, output, documents[h])
        refs = [f"ethereum:{h}:erc20:{swap[k]}" for k in ("input_log", "output_log")]
        paid, verified, previous = 0, [], debit
        for i, send in enumerate(sends, 1):
            tx_hash = send["tx_hash"]
            proof = direct.verify(send, documents.get(tx_hash))
            if proof["status"] == "unavailable":
                return {"status": "unavailable"}
            tx = documents[tx_hash]["tx"]
            _require(_valid(send) and proof["status"] == "direct" and send["src"] == debit["src"]
                     and send["token_address"] == output and send["block"] > previous["block"]
                     and previous["ts"] < send["ts"] <= debit["ts"] + WINDOW
                     and int(tx["blockTimestamp"], 16) == send["ts"]
                     and int(tx["type"], 16) in (0, 1, 2) and not tx.get("authorizationList")
                     and proof["sender_nonce"] == swap["nonce"] + i)
            paid += int(proof["raw_value"])
            refs.append(f"ethereum:{tx_hash}:erc20:{proof['log_index']}")
            verified.append({**send, **proof, "nonce": proof["sender_nonce"]})
            previous = send
        _require(paid == int(swap["output_units"]))
        status = "paired_transfers" if swap["basis"] == "receipt_legs_only" else "matched"
        return {**swap, "status": status, "payments": verified, "parent_event_ids": refs}
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return {"status": "unresolved"}
