"""Follow an anchor's old Bridge2 or CCTP exit without a preselected recipient.

Match Bridge2 withdrawals by transaction and nonce. Bind CCTP messages
independently at source and destination. Track principal on Arbitrum,
then ask the discovered account's ledger to confirm the specific credit.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

from src import circle_flows as cf
from src import core_routes, rotation, settlement, settlement_reader
from src import relay_watch as rw
from src.boundary import bridge2 as b
from src.boundary import hyperevm

HORIZON = 3600
LAG = 60  # HyperCore can record the withdrawal after Arbitrum finalized it
MAX_PEERS = 12
MINIMUM = rotation.MIN_TOTAL
MICRO = rotation.MICRO


def _logs(logs):
    seen = {}
    for log in logs:
        if log.get("removed"):
            raise ValueError("removed Arbitrum event, re-read the window")
        tx, index = log["transactionHash"].lower(), rw._int(log["logIndex"])
        if (not rotation.HASH.fullmatch(tx) or not int(tx, 16) or index < 0
                or log["logIndex"] in (None, "") or rw._int(log["blockNumber"]) <= 0):
            raise ValueError("malformed Arbitrum event")
        if seen.setdefault((tx, index), log) != log:
            raise ValueError("conflicting Arbitrum event")
    return sorted(seen.values(), key=lambda r: (rw._int(r["blockNumber"]), rw._int(r["logIndex"])))


def _payments(logs):
    for log in logs:
        if log["address"].lower() != b.USDC:
            continue
        transfers = rw.transfers([log])
        if (len(transfers) != 1 or not rotation.HASH.fullmatch(log["data"].lower())
                or any(len(t) != 66 or not t.lower().startswith("0x" + "0" * 24)
                       or not rotation.HASH.fullmatch(t.lower()) for t in log["topics"][1:])):
            raise ValueError("invalid USDC transfer")
        p = transfers[0]
        yield {**p, "units": int(log["data"], 16), "ts": rw._int(log["timeStamp"]),
               "ref": settlement._event(p)}


def _payout(debit, logs, transfers):
    a = debit["wallet"]
    events = [w for log in logs if log["address"].lower() == b.BRIDGE
              and (w := b.decode_withdrawal(log)) and w["tx_hash"] == debit["hash"]
              and w["user"] == a and w["nonce"] == debit["nonce"]]
    if len(events) != 1 or round(events[0]["usd"] * MICRO) != round(debit["amount"] * MICRO):
        return None
    w = events[0]
    payouts = [p for p in transfers if p["tx_hash"] == w["tx_hash"] and p["block"] == w["block"]
               and p["from"] == b.BRIDGE and p["to"] == a == w["destination"]
               and p["units"] == round(debit["amount"] * MICRO) and p["log_index"] < w["log_index"]]
    if len(payouts) != 1 or not -b.LEDGER_LAG_S <= w["ts"] - debit["ts"] <= LAG:
        return None
    return {"hash": debit["hash"], "ts": w["ts"], "ledger_ts": debit["ts"], "amount": w["usd"],
            "nonce": w["nonce"], "event_id": b.event_id(w), "payout": payouts[0]["ref"]}


def _outgoing(anchor, withdrawal, transfers):
    """Stop at a second payout so overlapping reads cannot credit a leg twice."""
    groups = defaultdict(list)
    remaining = 0
    end = withdrawal["ts"] + HORIZON
    for p in transfers:
        if p["ref"] == withdrawal["payout"]:
            remaining = p["units"]
        elif p["from"] in (b.BRIDGE, settlement.ZERO) and p["to"] == anchor and remaining and p["units"]:
            end = min(end, p["ts"] - 1)
            break
        elif p["from"] == anchor and p["to"] != anchor and remaining and p["ts"] <= end:
            principal = min(p["units"], remaining)
            remaining -= principal
            if p["units"] >= rw.MIN_PAYMENT_USD * MICRO:
                groups[p["to"]].append({**p, "principal": principal})
    return {w: rows for w, rows in groups.items() if sum(p["principal"] for p in rows) >= MINIMUM}, end


def _leg(p):
    return {"hash": p["tx_hash"], "event_id": p["ref"], "ts": p["ts"], "amount": p["units"] / MICRO}


def _circle_payout(debit, logs, transfers, core, issuer):
    """Require a unique Core burn and executed mint to the enrolled sender."""
    a = debit["wallet"]
    row = settlement._unique(r for r in core if settlement._core_agrees(r, debit, a, False)
                             and r.get("mint_recipient") == a)
    if not row:
        return None
    receipts = [r for log in logs if (r := cf.decode_received(log)) and r["domain"] == settlement.HYPER]
    match = settlement.withdrawal(row, receipts, transfers, issuer)
    if not match:
        return None
    evidence = settlement.evidence(row, match, debit)
    mint = settlement._unique(p for p in transfers if p["ref"] == evidence["mint_event"])
    if not mint:
        return None
    return {**_leg(mint), **evidence, "via": "cctp", "gross": debit["amount"], "payout": mint["ref"]}


def _circle_lookup(logs, transfers, peers, core_events, issuer):
    """Index all competing legs, but defer issuer reads until the balance test.

    A named forward still needs independent confirmation in the payee's ledger.
    """
    deposits = [d for d in settlement.circle_deposits(transfers, logs)
                if d["depositor"] in peers and d["hl_account"] == d["depositor"]]
    selected = {settlement._event(d) for d in deposits}
    index = settlement._indexed(logs)

    def resolve(payment):
        if payment["ref"] not in selected:
            return None
        candidates = []
        for row in core_events():
            if (row["direction"] != "in" or row["domain"] != settlement.ARB
                    or row["message_sender"] not in (rw.EXTENSION, payment["from"])
                    or not row.get("core_event_id")
                    or row.get("hl_account") != payment["from"] or row["ts"] < payment["ts"]
                    or row["amount_units"] != payment["units"]):
                continue
            outcome = settlement.deposit(row, deposits, index, issuer)
            if outcome:
                proof = settlement.evidence(row, outcome)
                if proof["payment_event"] == payment["ref"]:
                    candidates.append({**proof, "via": "cctp", "core_amount": row["core_usd"],
                                       "account_fee_usd": row.get("core_account_fee_usd", 0)})
        return settlement._unique(candidates)

    return resolve


def _routes(anchor, withdrawal, groups, transfers, end, resolve):
    """First material deposit for each peer. All other spends consume balance."""
    balances, issued = defaultdict(int), set()
    paid, applied, used = defaultdict(int), defaultdict(int), defaultdict(list)
    ordered = [(p["block"], p["log_index"], w, p) for w, rows in groups.items() for p in rows]
    ordered.extend((p["block"], p["log_index"], p["from"], p) for p in transfers
                   if p["from"] in groups and p["from"] != p["to"])
    for _, _, w, p in sorted(ordered, key=lambda row: row[:2]):
        if p["ts"] > end or w in issued:
            continue
        if p["from"] == anchor:
            balances[w] += p["principal"]
            paid[w] += p["units"]
            used[w].append(_leg(p))
            continue
        capacity = min(balances[w], p["units"])
        balances[w] -= capacity
        from_payments = min(paid[w] - applied[w], p["units"])
        applied[w] += from_payments
        if capacity < MINIMUM or capacity < rw.STRONG_SHARE * p["units"]:
            continue
        forward = resolve(p) if resolve and p["to"] in settlement.CIRCLE_PAYEES else None
        if p["to"] != b.BRIDGE and not forward:
            continue
        issued.add(w)
        refs = [withdrawal["event_id"], withdrawal["payout"], *withdrawal.get("event_ids", []),
                *(v["event_id"] for v in used[w]), p["ref"], *(forward or {}).get("event_ids", [])]
        yield {
            "anchor": anchor, "wallet": w, "ownership": "unverified",
            "relation": "cctp_redeposit" if forward else "bridge2_redeposit",
            "withdrawal": withdrawal, "payments": used[w],
            "deposit": {**_leg(p), **(forward or {})}, "paid_usd": paid[w] / MICRO,
            "ordered_capacity_usd": capacity / MICRO, "payment_shortfall_usd": (p["units"] - from_payments) / MICRO,
            "parent_event_ids": list(dict.fromkeys(refs)),
        }


def trace(debit, primary, read_peers, *, blocked=lambda w: False, core_events=None, issuer=None):
    """Decode the anchor query first, then ask only for discovered payees."""
    a = debit["wallet"]
    logs = _logs(primary)
    transfers = list(_payments(logs))
    if debit.get("via") == "system_send":
        payout = _circle_payout(debit, logs, transfers, core_events(), issuer) if core_events else None
    else:
        payout = _payout(debit, logs, transfers)
    if not payout:
        return {"status": "unresolved", "reason": "no unique self payout", "routes": []}
    groups, end = _outgoing(a, payout, transfers)
    eligible = {w: r for w, r in groups.items()
                if w not in settlement.CIRCLE_PAYEES and w not in (a, b.BRIDGE) and int(w, 16) and not blocked(w)}
    result = {"status": "complete", "routes": [], "payout": payout,
              "suppressed": len(groups) - len(eligible), "peers": len(eligible)}
    if len(eligible) > MAX_PEERS:
        return {**result, "status": "unresolved", "reason": "peer fanout exceeded"}
    if eligible:
        peer_logs = _logs(read_peers(sorted(eligible)))
        payments = list(_payments(peer_logs))
        resolve = None
        if core_events and any(p["to"] in settlement.CIRCLE_PAYEES and p["from"] in eligible for p in payments):
            resolve = _circle_lookup(peer_logs, payments, eligible, core_events, issuer)
        result["routes"] = list(_routes(a, payout, eligible, payments, end, resolve))
    return result


def read(debit, *, blocked=lambda w: False, payout_lookback=LAG, **options):
    """One public withdrawal window, reusing its block boundaries."""
    def inspect(scan, fetch):
        key = [rw.pad(debit["wallet"])]
        messages = {}
        core = None

        def issuer(domain, tx):
            if (domain, tx) not in messages:
                messages[domain, tx] = fetch(domain, tx)
            return messages[domain, tx]

        def core_events():
            nonlocal core
            if core is None:
                logs = _logs(scan("hyperevm", hyperevm.SQD_PORTAL, [
                    {"address": [cf.MESSAGE_TRANSMITTER_V2],
                     "topic0": [cf.TOPIC_MESSAGE_RECEIVED, cf.TOPIC_MESSAGE_SENT]},
                    *core_routes.SELECTORS]))
                core = settlement.core_events(logs)
            return core

        circle = debit["via"] == "system_send"
        if circle and not any(settlement._core_agrees(r, debit, debit["wallet"], False)
                              and r.get("mint_recipient") == debit["wallet"] for r in core_events()):
            return {"status": "unresolved", "reason": "no Arbitrum self withdrawal", "routes": []}
        payout = ({"address": [cf.MESSAGE_TRANSMITTER_V2], "topic0": [cf.TOPIC_MESSAGE_RECEIVED]}
                  if circle else {"address": [b.BRIDGE], "topic0": [b.TOPIC_FINALIZED_WITHDRAWAL], "topic1": key})
        primary = scan("arbitrum", settlement_reader.ARBITRUM, [
            payout, {"address": [b.USDC], "topic0": [b.TOPIC_TRANSFER], "topic1": key},
            {"address": [b.USDC], "topic0": [b.TOPIC_TRANSFER], "topic2": key}])

        def read_peers(peers):
            rows = scan("arbitrum", settlement_reader.ARBITRUM, [
                {"address": [b.USDC], "topic0": [b.TOPIC_TRANSFER], "topic1": list(map(rw.pad, peers))}])
            authors = set()
            for payment in _payments(rows):
                if payment["to"] == rw.EXTENSION:
                    authors.add(rw.EXTENSION)
                elif payment["to"] == rw.TOKEN_MINTER_V2:
                    authors.add(payment["from"])
            if authors:
                burns = [{"address": [rw.TOKEN_MESSENGER_V2], "topic0": [rw.DEPOSIT_FOR_BURN_V2],
                          "topic2": sorted(map(rw.pad, authors))}]
                if rw.EXTENSION in authors:
                    # Other people can use the same extension in a batch.
                    burns.insert(0, {"address": [b.USDC], "topic0": [b.TOPIC_TRANSFER],
                                     "topic2": [rw.pad(rw.EXTENSION)]})
                rows += scan("arbitrum", settlement_reader.ARBITRUM, burns)
            return rows

        return trace(debit, primary, read_peers, blocked=blocked, core_events=core_events, issuer=issuer)
    # Retained replay windows start 60 seconds before the ledger row.
    # Production can request extra history for a transaction-bound Bridge2 payout.
    lookback = min(b.LEDGER_LAG_S, max(LAG, payout_lookback)) if debit["via"] == "withdraw" else LAG
    result = settlement_reader.public_window(debit["ts"] - lookback, debit["ts"] + HORIZON, inspect, **options)
    if debit["via"] == "withdraw":
        result["payout_lookback"] = lookback
    return result


def credit_status(row, hl):
    """Bridge2 shares a hash. Circle requires a unique net send from its forwarder."""
    deposit = row["deposit"]
    try:
        as_of = datetime.fromisoformat(hl.get("read_at") or "").timestamp()
    except (TypeError, ValueError):
        as_of = 0
    if (not hl.get("deposits_indexed") or hl.get("incomplete") or not hl.get("read_ok")
            or as_of < deposit.get("core_ts", deposit["ts"]) + LAG):
        return "pending"
    if deposit.get("via") == "cctp":
        if not hl.get("circle_indexed"):
            return "pending"
        receipts = [r for r in hl.get("circle_deposits", [])
                    if abs(r["ts"] - deposit["core_ts"]) <= settlement.CLOCK_SKEW_S
                    and r["amount"] == deposit["core_amount"]]
        if not receipts:
            return "missing"
        tx = receipts[0]["hash"]
        if (len(receipts) != 1 or not rotation.HASH.fullmatch(tx) or not int(tx, 16)
                or sum(r["hash"] == tx for r in hl["circle_deposits"]) != 1):
            return "conflicting"
        row.update(credit_ts=receipts[0]["ts"], credit_hash=tx,
                   parent_event_ids=[*row["parent_event_ids"], tx])
        return "credited"
    receipts = [r for r in hl.get("bridge_deposits", []) if r["hash"] == deposit["hash"]]
    if not receipts:
        return "missing"
    if (len(receipts) != 1 or receipts[0]["amount"] != deposit["amount"]
            or not 0 <= receipts[0]["ts"] - deposit["ts"] <= HORIZON):
        return "conflicting"
    row["credit_ts"] = receipts[0]["ts"]
    return "credited"


def covered_exits(findings):
    """Skip only episodes that cannot supply a further material payment."""
    seen = set()
    for row in findings:
        receipt = row.get("settlement") or {}
        if receipt.get("status") != "matched" or not receipt.get("ordered_capacity_usd"):
            continue
        withdrawals = receipt["withdrawals"]
        minted = sum(round(w["amount_usd"] * MICRO) - round(w["fee_usd"] * MICRO) for w in withdrawals)
        remaining = minted - round(receipt["ordered_capacity_usd"] * MICRO)
        if 0 <= remaining < MINIMUM:
            seen.update((row["anchor"], w["ledger_hash"]) for w in withdrawals)
    return seen


def window_key(debit):
    prefix = "circle:" if debit["via"] == "system_send" else ""
    return (f"{prefix}{debit['wallet']}:{debit['hash']}:{debit['nonce']}:"
            f"{debit['ts']}:{debit['units']}")


def follow(exits, previous, *, now, blocked, record, reader=None, covered=frozenset(), priority=frozenset()):
    """Spend one idle slot, preferring unexamined withdrawals from new anchors.

    The cache is keyed by evidence, separate from the review file. Only
    currently supplied anchor events can emit a lead from cached payments.
    """
    cache = {k: v for k, v in (previous.get("windows") or {}).items()
             if (v.get("proof_version") == settlement.PROOF_VERSION or v.get("status") == "unavailable")
             and not (v.get("reason") == "no unique self payout" and not k.startswith("circle:")
                      and v.get("payout_lookback", 0) < b.LEDGER_LAG_S)}
    eligible = {}
    stats = {"attempted": 0, "requests": 0, "already_matched": 0}
    events = rotation._events(exits, rotation.EXIT_ROUTES, now, Counter())
    for a, ledger in events.items():
        for d in ledger:
            if (d["units"] >= MINIMUM and d.get("nonce") and d["ts"] + HORIZON + LAG <= now):
                if (a, d["hash"]) in covered:
                    stats["already_matched"] += 1
                    continue
                eligible[window_key(d)] = d
    completed = Counter(d["wallet"] for k, d in eligible.items() if k in cache)
    due = [k for k in eligible if k not in cache or (cache[k]["status"] == "unavailable"
                                                   and now >= cache[k]["retry_after"])]
    if reader and due:
        key = min(due, key=lambda k: (cache.get(k, {}).get("checked_at", 0),
                                      (eligible[k]["wallet"], eligible[k]["hash"]) not in priority,
                                      completed[eligible[k]["wallet"]], -eligible[k]["ts"], k))
        old = cache.get(key) or {}
        try:
            result = reader(eligible[key], blocked=blocked)
        except OSError as exc:
            result = {"status": "unavailable", "error": str(exc)[:180]}
        n = old.get("attempts", 0) + 1
        if result["status"] == "partial":
            result.update(status="unavailable", error=result.get("provider_error", "incomplete issuer data"))
        if result["status"] == "unavailable":
            result["retry_after"] = now + min(86400, 3600 * 2 ** min(n - 1, 5))
        cache[key] = {**result, "attempts": n, "checked_at": now, "proof_version": settlement.PROOF_VERSION}
        stats.update(attempted=1, requests=result.get("requests", 0), reused=result.get("reused", 0),
                     response_bytes=result.get("response_bytes"), last_status=result["status"])
    counts, rows = Counter(), []
    for k in sorted(eligible):
        window = cache.get(k, {})
        counts[window.get("status", "pending")] += 1
        if window.get("status") != "complete":
            continue
        rows.extend({**route, "first_seen_ts": window["checked_at"]}
                    for route in window.get("routes", [])
                    if route["anchor"] == eligible[k]["wallet"] and not blocked(route["wallet"]))
    deposits = Counter(row["deposit"]["hash"] for row in rows)
    for row in rows:
        row["credit_status"] = ("ambiguous" if deposits[row["deposit"]["hash"]] > 1 else
                                credit_status(row, record(row["wallet"]).get("hl") or {}))
    credits = Counter(r.get("credit_hash") for r in rows if r.get("credit_hash"))
    for row in rows:
        if row.get("credit_hash") and credits[row["credit_hash"]] > 1:
            row["credit_status"] = "ambiguous"
    stats["circle_exits"] = sum(d["via"] == "system_send" for d in eligible.values())
    rows.sort(key=lambda r: (r["credit_status"] != "credited", -r["ordered_capacity_usd"], r["wallet"]))
    stats.update(eligible=len(eligible), **{s: counts[s] for s in ("complete", "unresolved", "unavailable", "pending")})
    return rows, {"windows": cache}, stats
