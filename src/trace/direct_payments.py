"""Verify an Ethereum payment witness from the transaction AND its receipt.

Strictly scoped to simple dollar-token and ETH transfers. A delegated transfer, batch
or contract-mediated payment needs a different explanation. Nothing here
constitutes evidence of who controls either address.
"""
from decimal import Decimal

from src.chain.activity import BUSY_ACTIVITY
from src.chain.bridges import RPC_HOSTS
from src.trace.counterparties import ADDRESS, HASH, review_rows

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# The graph separately requires the address to be in the active token registry.
# Do not infer decimals from a token's claimed symbol or apply these to other chains.
DECIMALS = {
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": 6,  # USDC
    "0xdac17f958d2ee523a2206206994597c13d831ec7": 6,  # USDT
    "0xdc035d45d973e3ec169d2276ddab16f1e407384f": 18,  # USDS
}
BATCH = 4


def _supported(e):
    if e.get("chain", "ethereum") != "ethereum":
        return False
    if e.get("kind") == "native":
        return e.get("asset") == "ETH" and e.get("token_address") is None
    return e.get("kind", "erc20") == "erc20" and e.get("token_address") in DECIMALS


def _agrees(e, number, decimals):
    return (number > 0 and float(Decimal(number).scaleb(-decimals)) == e["amount"]
            and (e.get("raw_value") is None or str(number) == e["raw_value"]))


def verify(e: dict, doc: dict | None) -> dict:
    if not isinstance(doc, dict) or not doc.get("tx") or not doc.get("receipt"):
        return {"status": "unavailable"}
    tx, receipt = doc["tx"], doc["receipt"]
    try:
        token, h = e.get("token_address"), e["tx_hash"]
        if not _supported(e):
            return {"status": "unsupported"}
        if (not all(ADDRESS.fullmatch(e[k]) and int(e[k], 16) for k in ("src", "dst"))
                or not HASH.fullmatch(h) or not int(h, 16) or tx["hash"].lower() != h or receipt["transactionHash"].lower() != h
                or int(tx["chainId"], 16) != 1 or int(receipt["status"], 16) != 1):
            return {"status": "disputed", "reason": "transaction, chain or execution"}
        block_hash = tx["blockHash"].lower()
        block, position = int(tx["blockNumber"], 16), int(tx["transactionIndex"], 16)
        location = dict(block_hash=block_hash, block=block, transaction_index=position)
        if "blockTimestamp" in tx and int(tx["blockTimestamp"], 16) != e["ts"]:
            return {"status": "disputed", "reason": "transaction timestamp"}
        # Some old fixtures lack this field. Only attach it to successful
        # direct checks, where the caller was also the paying account.
        if "nonce" in tx:
            nonce = int(tx["nonce"], 16)
            if not 0 <= nonce < 2**64:
                return {"status": "unavailable", "reason": "invalid nonce"}
            location["sender_nonce"] = nonce
        if (not HASH.fullmatch(block_hash) or not int(block_hash, 16) or block <= 0 or position < 0
                or not isinstance(receipt["logs"], list)
                or any(e.get(k) is not None and e[k] != v for k, v in location.items())
                or receipt["blockHash"].lower() != block_hash or int(receipt["blockNumber"], 16) != block
                or int(receipt["transactionIndex"], 16) != position):
            return {"status": "disputed", "reason": "block or position"}
        if e.get("kind") == "native":
            if (tx["input"] != "0x" or int(tx["type"], 16) not in (0, 1, 2)
                    or tx.get("authorizationList") or receipt["logs"]
                    or int(receipt["gasUsed"], 16) != 21000 or e.get("log_index") is not None
                    or any(item["from"].lower() != e["src"] or item["to"].lower() != e["dst"]
                           for item in (receipt, tx))):
                return {"status": "other_execution", "reason": "expected a plain ETH transfer"}
            wei = int(tx["value"], 16)
            if not _agrees(e, wei, 18):
                return {"status": "disputed", "reason": "ETH amount"}
            return dict(status="direct", kind="native", raw_value=str(wei), **location)
        if len(receipt["logs"]) != 1:
            return {"status": "other_execution", "reason": "expected one transfer log"}
        log = receipt["logs"][0]
        index = int(log["logIndex"], 16)
        if (index < 0 or log.get("removed") is not False or log["transactionHash"].lower() != h
                or log["blockHash"].lower() != block_hash or int(log["blockNumber"], 16) != block
                or int(log["transactionIndex"], 16) != position
                or ("blockTimestamp" in log and int(log["blockTimestamp"], 16) != e["ts"])
                or (e.get("log_index") is not None and e["log_index"] != index)):
            return {"status": "disputed", "reason": "block, position or timestamp"}
        topics = [TRANSFER, "0x" + "0" * 24 + e["src"][2:], "0x" + "0" * 24 + e["dst"][2:]]
        raw = log["data"].lower()
        if (log["address"].lower() != token or [v.lower() for v in log["topics"]] != topics
                or not HASH.fullmatch(raw)):
            return {"status": "disputed", "reason": "transfer event"}
        number = int(raw, 16)
        # The old archive retained only the scaled float. New rows must also
        # agree exactly on raw units. Calldata and emitted units always match.
        if not _agrees(e, number, DECIMALS[token]):
            return {"status": "disputed", "reason": "amount"}
        if (any(item["from"].lower() != e["src"] or item["to"].lower() != token for item in (receipt, tx))
                or int(tx["value"], 16) != 0 or tx["input"].lower() != "0xa9059cbb" + topics[2][2:] + raw[2:]):
            return {"status": "other_execution", "reason": "different caller or instruction"}
        return dict(status="direct", log_index=index, raw_value=str(number), **location)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return {"status": "unavailable", "reason": "incomplete RPC fields"}


def read(hashes, *, post=None):
    """One request, at most eight public RPC method calls. Bind responses by ID."""
    import requests

    if not 0 < len(hashes) <= BATCH or not all(HASH.fullmatch(h) for h in hashes):
        raise ValueError("invalid payment batch")
    methods = ("eth_getTransactionByHash", "eth_getTransactionReceipt")
    body = [dict(id=i * 2 + n, method=method, jsonrpc="2.0", params=[h])
            for i, h in enumerate(hashes) for n, method in enumerate(methods)]
    response = (post or requests.post)(RPC_HOSTS["ethereum"][0], json=body, timeout=(3, 7),
                                       allow_redirects=False)
    response.raise_for_status()
    results = response.json()
    if not isinstance(results, list):
        raise ValueError("invalid RPC response")
    answers = {}
    for row in results:
        if (not isinstance(row, dict) or type(row.get("id")) is not int
                or not 0 <= row["id"] < len(body) or row["id"] in answers):
            raise ValueError("unexpected or duplicate RPC id")
        answers[row["id"]] = row.get("result") if not row.get("error") else None
    return {h: {"tx": answers.get(i * 2), "receipt": answers.get(i * 2 + 1)}
            for i, h in enumerate(hashes)}


def status(checks):
    statuses = {c["status"] for c in checks}
    if statuses & {"disputed", "other_execution"}:
        return "disputed"
    if "unsupported" in statuses:
        return "unsupported"
    return "direct" if statuses == {"direct"} else "pending"


def flag_activity_conflicts(review):
    """A high verified sender nonce vetoes follow-up. Low or absent never clears it.

    Apply across paths sharing that address on Ethereum. Keep the payment
    fact and the reason the candidate failed a volume check side by side.
    """
    busy = {}
    for row in review_rows(review):
        if row.get("chain") != "ethereum":
            continue
        for e, check in zip(row["evidence"], row.get("receipts", []), strict=False):
            nonce = check.get("sender_nonce")
            if (check["status"] == "direct" and check["tx_hash"] == e["tx_hash"]
                    and type(nonce) is int and nonce >= BUSY_ACTIVITY
                    and nonce > busy.get(e["src"], {}).get("sender_nonce", -1)):
                busy[e["src"]] = {"address": e["src"], "sender_nonce": nonce, "tx_hash": e["tx_hash"]}
    for row in review_rows(review):
        row.pop("activity_conflicts", None)
        if row.get("chain") == "ethereum":
            parties = {row.get("wallet"), *row.get("peers", []), *row.get("anchors", [])}
            hits = [busy[w] for w in sorted(busy.keys() & parties)]
            if hits:
                row["activity_conflicts"] = hits
    return len(busy)


def attach(review, previous, now, *, fetch=None):
    """Reuse only matching, active witnesses. Failed reads back off for one hour."""
    cached = {}
    for row in review_rows(previous):
        if row.get("chain") == "ethereum":
            for event, check in zip(row["evidence"], row.get("receipts", []), strict=False):
                if event["tx_hash"] == check.get("tx_hash"):
                    cached[event["tx_hash"]] = event, check
    pending, current = {}, {}
    for row in review_rows(review):
        if row["chain"] != "ethereum":
            continue
        for e in row["evidence"]:
            h = e["tx_hash"]
            old, prior = cached.get(h, (None, {}))
            if not _supported(e):
                current[h] = {"tx_hash": h, "status": "unsupported"}
                continue
            checked = prior.get("checked_at", 0) if old == e else 0
            # Re-read recent evidence once it has aged. This is a check for a
            # changed observation, not a claim of network finality.
            recheck = (prior.get("status") == "unavailable" and now >= checked + 3600
                       or checked < e["ts"] + 86400 <= now)
            if (0 < checked <= now and not recheck
                    and prior.get("status") in ("direct", "other_execution", "disputed", "unavailable")):
                current[h] = prior
            else:
                pending[h] = checked, e
    batch = sorted(pending, key=lambda h: (pending[h][0], h))[:BATCH] if fetch else []
    if batch:
        try:
            docs = fetch(batch)
            if not isinstance(docs, dict):
                docs = {}
        except (OSError, ValueError):
            docs = {}
        for h in batch:
            current[h] = {**verify(pending[h][1], docs.get(h)), "checked_at": now, "tx_hash": h}
    for row in review_rows(review):
        if row["chain"] != "ethereum":
            row["payment_check"] = "unsupported"
            continue
        row["receipts"] = [current.get(e["tx_hash"], {"tx_hash": e["tx_hash"], "status": "pending"})
                           for e in row["evidence"]]
        row["payment_check"] = status(row["receipts"])
    return {"requested": len(batch), "rpc_calls": 2 * len(batch),
            "high_nonce_senders": flag_activity_conflicts(review),
            "unavailable": sum(current[h]["status"] == "unavailable" for h in batch)}
