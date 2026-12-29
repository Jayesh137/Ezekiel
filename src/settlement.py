"""Verify one suspected HyperCore → Arbitrum → HyperCore funding episode.

Every bridge needs immutable source fields, an Iris message for that exact
transaction and matching destination execution. The intervening transfers
are separate, observable payments. A wallet can hold other funds.
"""

from __future__ import annotations

from collections import Counter

from src import circle_flows as cf
from src import core_routes, route_index
from src import relay_watch as rw

ARB, HYPER = 3, cf.HYPEREVM_DOMAIN
CLOCK_SKEW_S = 5
ZERO = "0x" + "0" * 40
# Revisit earlier closed searches that could neither see direct deposits
# nor check the forwarding transaction against the destination receipt.
PROOF_VERSION = 2
CIRCLE_PAYEES = frozenset((rw.EXTENSION, rw.TOKEN_MINTER_V2))


def _unique(values):
    rows = list(values)
    return rows[0] if len(rows) == 1 else None


def _burn_digest(log):
    """Reconstruct the immutable CCTP fields of an Arbitrum USDC burn."""
    topics = log["topics"]
    data = cf._hex(log["data"])
    amount, recipient, domain, messenger, caller, fee, offset, length = (
        cf._word(data, i) for i in range(8))
    if int(offset, 16) != 224 or int(domain, 16) != HYPER or int(topics[3], 16) >= 2**32:
        return None
    hook = data[512:512 + 2 * int(length, 16)]
    header = (f"{1:08x}{ARB:08x}{HYPER:08x}" + "0" * 64 + rw.pad(rw.TOKEN_MESSENGER_V2)[2:]
              + messenger + caller + f"{int(topics[3], 16):08x}" + "0" * 8)
    body = ("00000001" + topics[1][2:] + recipient + amount + topics[2][2:] + fee
            + "0" * 128 + hook)
    return cf.immutable_digest(header + body)


def _match_message(payload, domain, tx, digest, received):
    """A source's unassigned nonce is never sufficient, even when unique."""
    if not digest or not received or not received.get("protocol_id_verified"):
        return None
    destination = HYPER if domain == ARB else ARB
    message = _unique(m for m in route_index.decode_source_messages(payload, tx, domain)
                      if m["protocol_message_id"] == received["protocol_message_id"])
    if (not message or message["destination_domain"] != destination or message["immutable_sha256"] != digest
            or message["protocol_sender_raw"] != received["protocol_sender_raw"]
            or message["message_body_sha256"] != received["message_body_sha256"]):
        return None
    # Completed forwarding can supply the destination hash on older messages.
    # Every reported hash must agree with the independently decoded receipt.
    claimed = {message["destination_tx"], message.get("forward_tx")} - {None}
    actual = received["tx_hash"]
    if claimed != {actual} or not core_routes.WORD.fullmatch(actual) or not int(actual, 16):
        return None
    basis = "mint_receipt" if message["destination_tx"] else "forwarded_receipt"
    return {**message, "destination_tx": actual, "destination_basis": basis}


def _timestamp(log):
    return rw._int(log.get("timeStamp"))


def _transfer_words(log):
    topics = [str(t).lower() for t in log.get("topics") or []]
    return (len(topics) == 3 and topics[0] == rw.TRANSFER
            and core_routes.WORD.fullmatch(str(log.get("data")).lower())
            and all(t.startswith("0x" + "0" * 24) and core_routes.WORD.fullmatch(t)
                    for t in topics[1:]))


def _block_logs(rows, start, stop, *, arbitrum=False):
    """Quarantine uncertain observations. A missing debit invalidates capacity."""
    seen, issues = {}, 0
    for log in rows:
        try:
            ts = _timestamp(log)
            if ts > 0 and not start <= ts <= stop:
                continue
            tx = str(log.get("transactionHash")).lower()
            index = rw._int(log["logIndex"])
            if (not core_routes.WORD.fullmatch(tx) or not int(tx, 16) or index < 0
                    or log["logIndex"] in (None, "")):
                raise ValueError("invalid event id")
            key = tx, index
            uncertain = (ts <= 0 or rw._int(log["blockNumber"]) <= 0 or log.get("removed")
                         or (arbitrum and log["address"].lower() == rw.USDC and not _transfer_words(log)))
        except (AttributeError, KeyError, TypeError, ValueError):
            issues += 1
            continue
        if uncertain or (key in seen and seen[key] != log):
            seen[key] = None
        else:
            seen[key] = log
    valid = sorted((r for r in seen.values() if r),
                   key=lambda r: (rw._int(r["blockNumber"]), rw._int(r["logIndex"])))
    return valid, issues + len(seen) - len(valid)


def _event(row):
    return f"arbitrum:{row['tx_hash']}:{hex(row['log_index'])}"


def _indexed(logs):
    return {(r["transactionHash"].lower(), rw._int(r["logIndex"])): r for r in logs}


def _core_agrees(row, leg, account, incoming):
    if row.get("hl_account") != account or not row.get("core_event_id"):
        return False
    if abs(row["ts"] - leg["ts"]) > CLOCK_SKEW_S:
        return False
    if incoming:
        return (row["direction"] == "in" and row["message_sender"] in (rw.EXTENSION, account)
                and row["domain"] == ARB and row.get("core_usd") == leg["amount"]
                and leg["via"] == "cctp")
    return (row["direction"] == "out" and row["domain"] == ARB and leg["via"] == "system_send"
            and row.get("core_nonce") == leg.get("nonce") and leg.get("nonce") is not None
            and row["amount_units"] == round(leg["amount"] * 1_000_000))


def _capacity(transfers, withdrawn, deposited, anchor, wallet):
    """Replay only minted USDC, consuming observed outflows at either wallet.

    Each payment can use only earlier mints. Any excess must come from
    another balance. This is one feasible allocation, never token identity.
    """
    mints = {r["mint_event"] for r in withdrawn if r["recipient"] == anchor}
    entries = {r["payment_event"] for r in deposited if r["depositor"] == wallet}
    sender = receiver = covered = excess = 0
    for p in transfers:  # block and log index order
        units = round(p["amount_usd"] * 1_000_000)
        if p["from"] == p["to"] or units <= 0:
            continue
        if _event(p) in mints:
            sender += units
        elif p["from"] == anchor:
            used = min(sender, units)
            sender -= used
            if p["to"] == wallet and p["amount_usd"] >= rw.MIN_PAYMENT_USD:
                receiver += used
                excess += units - used
        elif p["from"] == wallet:
            used = min(receiver, units)
            receiver -= used
            if _event(p) in entries:
                covered += used
    return covered, excess


def withdrawal(row, receipts, transfers, iris):
    """Bind a Core withdrawal to its issuer message and executed mint."""
    tx = row["tx_hash"]
    payload = iris(HYPER, tx)
    matches = []
    for receipt in receipts:
        proof = _match_message(payload, HYPER, tx, row["immutable_sha256"], receipt)
        if not proof:
            continue
        amount = receipt["amount_units"] - receipt["fee_units"]
        mint = _unique(r for r in transfers if r["tx_hash"] == receipt["tx_hash"]
                       and r["from"] == ZERO and r["to"] == row["mint_recipient"]
                       and round(r["amount_usd"] * 1_000_000) == amount and r["ts"] >= row["ts"])
        if mint:
            matches.append((proof, receipt, [_event(mint), "arbitrum:" + receipt["event_id"].split(":", 1)[1]],
                            {"recipient": mint["to"], "nonce": row["core_nonce"],
                             "mint_event": _event(mint), "mint_ts": mint["ts"]}))
    return _unique(matches)


def circle_deposits(transfers, logs):
    """Bind each burn to a unique USDC debit in the same transaction.

    An extension is the caller for many different users. For a direct
    burn, the caller must itself pay TokenMinterV2. Only the payment's
    log position participates in chronological balance accounting.
    """
    burns = rw.burns(logs, usdc=rw.USDC)

    def key(r, sender):
        return r["tx_hash"], r["block"], sender, round(r["amount_usd"] * 1_000_000)

    counts = Counter(key(b, b["depositor"]) for b in burns)
    payments = {}
    for t in transfers:
        if t["to"] == rw.TOKEN_MINTER_V2:
            payments.setdefault(key(t, t["from"]), []).append(t)
    result = []
    for d in rw.deposits(transfers, [], burns):
        if d["route"] == rw.ROUTE_EXTENSION:
            result.append(d)
            continue
        if (d["route"] != rw.ROUTE_DIRECT or d.get("recipient_basis") != "forward_hook"
                or d["depositor"] != d["hl_account"]):
            continue
        k = key(d, d["depositor"])
        payment = _unique(payments.get(k, ()))
        if payment and counts[k] == 1 and payment["log_index"] < d["log_index"]:
            result.append({**d, "burn_index": d["log_index"], "log_index": payment["log_index"]})
    return result


def deposit(row, deposits, arb_index, iris):
    """Bind a Core forward to its unique Arbitrum payment and burn."""
    wallet = row["hl_account"]
    # A duplicate burn/payment of the same amount in a batch is already
    # unresolved in relay_watch. A second transaction must compete too.
    matches = []
    for d in deposits:
        sender = rw.EXTENSION if d["route"] == rw.ROUTE_EXTENSION else d["depositor"]
        if (row["message_sender"] != sender or d["hl_account"] != wallet
                or d["amount_usd"] != row["amount_usd"] or d.get("burn_index") is None):
            continue
        tx = d["tx_hash"]
        burn = arb_index[tx, d["burn_index"]]
        if _timestamp(burn) > row["ts"]:
            continue
        proof = _match_message(iris(ARB, tx), ARB, tx, _burn_digest(burn), row)
        if proof:
            matches.append((proof, row, [_event(d), f"arbitrum:{tx}:{hex(d['burn_index'])}",
                                          row["forward_event_id"]],
                            {"depositor": d["depositor"], "ingress": d["route"], "payment_event": _event(d),
                             "payment_ts": _timestamp(burn)}))
    return _unique(matches)


def evidence(row, outcome, leg=None):
    """Keep protocol receipts separate from a ledger that may still be missing."""
    proof, receipt, refs, extra = outcome
    refs += [row["core_event_id"], row["event_id"]]
    if leg:
        refs.append(leg["hash"])
    refs.append(proof["event_id"])
    if row.get("core_fee_event_id"):
        refs.append(row["core_fee_event_id"])
    item = dict(core_ts=row["ts"],
                source_tx=proof["source_tx_hash"], destination_tx=proof["destination_tx"],
                destination_basis=proof["destination_basis"],
                protocol_message_id=proof["protocol_message_id"],
                amount_usd=row["amount_usd"], fee_usd=receipt["fee_usd"],
                message_body_sha256=proof["message_body_sha256"], event_ids=refs, **extra)
    if leg:
        item.update(ledger_hash=leg["hash"], ledger_ts=leg["ts"])
    return item


def core_events(logs):
    """Attach the Core event in the same transaction as each Circle message."""
    return core_routes.bind([{**r, "ts": _timestamp(log)} for log in logs if (r := cf.decode(log))], logs)


def verify(lead, hyperevm, arbitrum, fetch, *, cutoff_s=None):
    """Return auditable per-leg evidence. `fetch(domain, source_tx)` supplies Iris.

    Cutoff restricts both executions by block time. Iris records can arrive
    later, so historical evidence is never a claim of live availability.
    """
    anchor, wallet = lead["anchor"], lead["wallet"]
    stop = lead["match_ts"] + CLOCK_SKEW_S
    if cutoff_s is not None:
        stop = min(stop, cutoff_s)
    start = lead["exits"][0]["ts"] - CLOCK_SKEW_S
    he, he_issues = _block_logs(hyperevm, start, stop)
    arb, arb_issues = _block_logs(arbitrum, start, stop, arbitrum=True)
    uncertain = bool(he_issues or arb_issues)
    core = core_events(he)
    arb_index = _indexed(arb)
    receipts = [r for log in arb if (r := cf.decode_received(log)) and r["domain"] == HYPER]
    transfers = rw.transfers([r for r in arb if r.get("address", "").lower() == rw.USDC])
    for p in transfers:
        p["ts"] = _timestamp(arb_index[p["tx_hash"], p["log_index"]])
    payments = [p for p in transfers if p["from"] == anchor and p["to"] == wallet
                and p["amount_usd"] >= rw.MIN_PAYMENT_USD]
    deposits = circle_deposits(transfers, arb)
    cache = {}

    def iris(domain, tx):
        if (domain, tx) not in cache:
            cache[domain, tx] = fetch(domain, tx)
        return cache[domain, tx]

    proposals, uses = [], Counter()
    for incoming, legs, account in [(False, lead["exits"], anchor), (True, lead["deposits"], wallet)]:
        for leg in legs:
            row = _unique(r for r in core if _core_agrees(r, leg, account, incoming))
            item = None
            if row and leg["ts"] <= stop:
                outcome = (deposit(row, deposits, arb_index, iris) if incoming else
                           withdrawal(row, receipts, transfers, iris))
                if outcome:
                    item = evidence(row, outcome, leg)
                    uses.update(item["event_ids"] + [item["protocol_message_id"]])
            proposals.append((incoming, leg, item))

    withdrawn, deposited, unresolved = [], [], []
    for incoming, leg, item in proposals:
        if item and all(uses[ref] == 1 for ref in item["event_ids"] + [item["protocol_message_id"]]):
            (deposited if incoming else withdrawn).append(item)
        else:
            unresolved.append(leg["hash"])

    # Allocation only estimates how much of an observed deposit could be
    # covered by prior payments. It never proves which balance was spent.
    entries = {r["payment_event"] for r in deposited if r["depositor"] == wallet}
    allocated = [d for d in rw.judge(deposits, payments, index={anchor: {"weight": 1.0}}, cluster={anchor})
                 if _event(d) in entries]
    capacity, other = _capacity(transfers, withdrawn, deposited, anchor, wallet)
    amount = sum(round(r["funded_usd"] * 1_000_000) for r in allocated)
    cost = sum(round(r["amount_usd"] * 1_000_000) for r in deposited)
    status = "matched" if (not uncertain and not unresolved and amount == cost == capacity and cost
                           and all(r["recipient"] == anchor for r in withdrawn)) else "partial"
    return {
        "status": status, "ownership": "unverified", "withdrawals": withdrawn, "deposits": deposited,
        "payments": [{"amount": p["amount_usd"], "ts": p["ts"], "event_id": _event(p),
                      "from": p["from"], "to": p["to"]} for p in payments],
        "allocations": [{"deposit": _event(d), "payments": d["allocations"]} for d in allocated],
        "allocated_usd": amount / 1_000_000,
        "ordered_capacity_usd": None if uncertain else capacity / 1_000_000,
        "other_payment_usd": None if uncertain else other / 1_000_000,
        "log_issues": {"hyperevm": he_issues, "arbitrum": arb_issues},
        "fees_usd": round(sum(r["fee_usd"] for r in withdrawn + deposited), 6),
        "parent_event_ids": sorted({ref for r in withdrawn + deposited for ref in r["event_ids"]}
                                   | {_event(p) for p in payments}),
        "unresolved": unresolved, "iris_queries": len(cache),
        "limitation": "Direct transfers establish payment. Prior balances and intermediaries can explain the funding.",
    }
