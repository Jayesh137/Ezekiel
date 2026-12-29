"""Find the first payee of a Circle self-mint, then follow an extension deposit.

All addresses beyond the Ethereum sender are discovered from events. A caller
supplies the reads, so identical validation applies to live and historical data.
"""
from src import cctp_feed, circle_credits, core_routes, route_index, settlement
from src import circle_flows as cf
from src import relay_watch as rw
from src.trace.conversions import USDC, ZERO


def _check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _uint(value):
    return int(value, 16)


def _logs(receipt, tx_hash):
    _check(core_routes.WORD.fullmatch(tx_hash) and _uint(tx_hash) and receipt["transactionHash"] == tx_hash
           and _uint(receipt["status"]) == 1 and _uint(receipt["blockNumber"]) > 0
           and core_routes.WORD.fullmatch(receipt["blockHash"]) and _uint(receipt["blockHash"]),
           "receipt mismatch")
    logs = receipt["logs"]
    _check(isinstance(logs, list) and logs, "no receipt events")
    start = _uint(logs[0]["logIndex"])
    stamp = _uint(logs[0]["blockTimestamp"])
    for i, log in enumerate(logs):
        _check(log["removed"] is False and _uint(log["logIndex"]) == start+i and stamp > 0
               and _uint(log["blockTimestamp"]) == stamp and all(log[k] == receipt[k] for k in
               ("transactionHash", "transactionIndex", "blockHash", "blockNumber")), "inconsistent log")
    return [dict(lg, timeStamp=lg["blockTimestamp"]) for lg in logs], stamp


def _signed(doc, tx_hash, chain_id, to):
    tx, rc = doc["tx"], doc["receipt"]
    logs, ts = _logs(rc, tx_hash)
    _check(tx["hash"] == tx_hash and _uint(tx["chainId"]) == chain_id
           and _uint(tx["type"]) in (0, 1, 2) and _uint(tx["value"]) == 0
           and not tx.get("authorizationList") and _uint(tx["blockTimestamp"]) == ts
           and tx["to"] == to and all(rc[k] == tx[k] for k in
               ("from", "to", "transactionIndex", "blockNumber", "blockHash")), "caller or chain mismatch")
    return tx, logs, ts


def _same(a, b):
    # Some getLogs providers return blockTimestamp=0. The receipt supplies time.
    return all(a[k] == b[k] for k in ("address", "transactionHash", "blockNumber", "blockHash",
                                       "transactionIndex", "topics", "data", "logIndex", "removed"))


def _transfers(rows):
    for row in rows:
        _check(row["address"] == rw.USDC and row["removed"] is False and settlement._transfer_words(row),
               "invalid USDC log")
    return rw.transfers(rows)


def _one(rows, reason):
    rows = list(rows)
    _check(len(rows) == 1, reason)
    return rows[0]


def _origin(doc, h, get):
    tx, logs, ts = _signed(doc, h, 1, rw.TOKEN_MESSENGER_V2)
    wallet = tx["from"]
    _check(len(wallet) == 42 and wallet.startswith("0x") and _uint(wallet)
           and core_routes.WORD.fullmatch(rw.pad(wallet)), "invalid source address")
    data = tx["input"]
    _check(data.startswith("0x8e0250ee") and len(data) == 458, "expected direct depositForBurn")
    size, domain, to, token, caller, max_fee, finality = [cf._word(data[10:], i) for i in range(7)]
    units = _uint(size)
    _check(_uint(domain) == 3, "destination outside Arbitrum")
    _check(units > 0 and "0x"+to == rw.pad(wallet)
           and "0x"+token == rw.pad(USDC) and not _uint(caller) and not _uint(max_fee)
           and _uint(finality) == 2000, "only standard zero-fee self-mints")
    sent = _one((lg for lg in logs if lg["address"] == cf.MESSAGE_TRANSMITTER_V2
                 and lg["topics"] == [cf.TOPIC_MESSAGE_SENT]), "ambiguous MessageSent")
    body = sent["data"][2:]
    raw = body[128:128+2*_uint(body[64:128])]
    _check(_uint(body[:64]) == 32 and len(raw) == 752 and raw[:24] == "000000010000000000000003"
           and not _uint(raw[24:88]) and raw[88:152] == raw[152:216] == rw.pad(rw.TOKEN_MESSENGER_V2)[2:]
           and not _uint(raw[216:280]) and _uint(raw[280:288]) == 2000, "unexpected message header")
    debit = [lg for lg in logs if lg["address"] == USDC and lg["topics"][0] == rw.TRANSFER]
    _check([(lg["topics"][1:], lg["data"]) for lg in debit] == [
        ([rw.pad(wallet), rw.pad(rw.TOKEN_MINTER_V2)], "0x"+size),
        ([rw.pad(rw.TOKEN_MINTER_V2), rw.pad(ZERO)], "0x"+size)], "unbound burn amount")
    msg = _one(route_index.decode_source_messages(get("iris", h), h, 0), "missing or batched issuer message")
    _check(msg["destination_domain"] == 3 and msg["immutable_sha256"] == cf.immutable_digest(raw)
           and msg["message_sender"] == msg["recipient"] == wallet and msg["amount_units"] == units
           and msg["fee_units"] == 0 and msg["burn_token"] == rw.pad(USDC), "burn disagrees with issuer")
    return wallet, ts, msg, [f"ethereum:{h}:{r['logIndex']}" for r in [*debit, sent]]


def _mint(receipt, indexed, msg):
    tx = indexed["transactionHash"]
    claimed = {msg.get("destination_tx"), msg.get("forward_tx")} - {None}
    _check(not claimed or claimed == {tx}, "issuer destination disagrees")
    logs, ts = _logs(receipt, tx)
    log = _one((lg for lg in logs if lg["address"] == cf.MESSAGE_TRANSMITTER_V2
                and lg["topics"][0] == cf.TOPIC_MESSAGE_RECEIVED), "ambiguous MessageReceived")
    received = cf.decode_received(log)
    # The origin allows anyone to submit the attestation. Verify the direct
    # caller but never use it to identify the receiving wallet.
    caller = receipt["from"]
    _check(_same(log, indexed) and len(log["topics"]) == 4
           and len(caller) == 42 and caller.startswith("0x") and _uint(caller)
           and core_routes.WORD.fullmatch(rw.pad(caller)) and log["topics"][1] == rw.pad(caller)
           and receipt["to"] == cf.MESSAGE_TRANSMITTER_V2
           and log["topics"][3] == f"0x{2000:064x}" and received and received["protocol_id_verified"]
           and all(received[k] == msg[k] for k in ("protocol_message_id", "protocol_sender_raw",
                   "message_body_sha256", "amount_units", "fee_units", "burn_token", "message_sender"))
           and received["mint_recipient"] == msg["recipient"], "unbound destination message")
    mint = _one((lg for lg in logs if lg["address"] == rw.USDC and lg["topics"][0] == rw.TRANSFER),
                "ambiguous mint")
    _check(settlement._transfer_words(mint) and mint["topics"][1:] == [rw.pad(ZERO), rw.pad(msg["recipient"])]
           and _uint(mint["data"]) == msg["amount_units"] and _uint(mint["logIndex"]) < _uint(log["logIndex"]),
           "wrong mint beneficiary or value")
    return mint, ts, [f"arbitrum:{tx}:{lg['logIndex']}" for lg in (log, mint)]


def _balance(row, wallet, block):
    _check(row["token"] == rw.USDC and row["wallet"] == wallet and row["block"] == block
           and core_routes.WORD.fullmatch(row["value"]), "wrong balance query")
    return _uint(row["value"])


def investigate(h, get, *, as_of_ms):
    """Stop at the last supported stage. Incomplete reads never imply no activity."""
    report = {"source_tx": h, "stage": "unresolved", "ownership": "unverified",
              "research_only": True, "parent_event_ids": []}
    refs = report["parent_event_ids"]
    try:
        wallet, ts, msg, ids = _origin(get("source", h), h, get)
        _check(ts * 1000 <= as_of_ms, "future burn")
        report.update(stage="burn", wallet=wallet, burn_ts=ts, protocol_message_id=msg["protocol_message_id"])
        refs.extend(ids)
        indexed = _one(get("lookup", ts, msg["protocol_message_id"].split(":")[1]), "no unique nonce execution")
        receipt = get("mint", indexed["transactionHash"])
        mint, mt, ids = _mint(receipt, indexed, msg)
        _check(ts <= mt <= ts+3600 and mt*1000 <= as_of_ms, "mint outside window")
        refs.extend(ids)
        height = _uint(mint["blockNumber"])
        report.update(stage="mint", mint_ts=mt, mint_tx=mint["transactionHash"], minted_units=msg["amount_units"],
                      third_party_submission=receipt["from"] != wallet)
        out = get("out", wallet, height)
        moves = _transfers(out)
        _check(all(v["from"] == wallet and height <= v["block"] <= height+7199 for v in moves),
               "unexpected outgoing range")
        paid = min((x for x in moves if x["amount_usd"] > 0), key=lambda x: (x["block"], x["log_index"]))
        target, tx = paid["to"], paid["tx_hash"]
        end = paid["block"]
        _check(target not in (ZERO, wallet, rw.BRIDGE2, rw.EXTENSION, rw.TOKEN_MINTER_V2, rw.USDC)
               and height < end <= height+7199, "unsupported payment boundary")
        transaction, logs, pt = _signed(get("payment", tx), tx, 42161, rw.USDC)
        payment, = logs
        amount = _uint(payment["data"])
        _check(transaction["from"] == wallet and transaction["input"] == (
            "0xa9059cbb" + rw.pad(target)[2:] + payment["data"][2:]) and mt <= pt <= mt+1800
            and pt*1000 <= as_of_ms and sum(_same(lg, payment) for lg in out) == 1,
            "payment is not a direct spend by mint recipient")
        incoming = get("incoming", wallet, height, end)
        arrivals = _transfers(incoming)
        # Earlier receipts in a historical export contribute to the opening
        # balance. Only count movements inside the reconciliation interval.
        _check(all(t["to"] == wallet and 0 < t["block"] <= end for t in arrivals)
               and sum(_same(lg, mint) for lg in incoming) == 1
               and sum(t["amount_usd"] > 0 and height <= t["block"] <= end for t in arrivals) == 1
               and sum(t["amount_usd"] > 0 and t["block"] <= end for t in moves) == 1,
               "competing balance movements")
        before, after = get("balance", wallet, height-1, end)
        pre = _balance(before, wallet, height-1)
        _check(_balance(after, wallet, end) == 0 and amount == pre + msg["amount_units"],
               "payment does not close the observed balance")
        refs.append(settlement._event(paid))
        report.update(stage="sweep", payee=target, payment_tx=tx, paid_units=amount,
                      previous_units=pre, payment_ts=pt, seconds_after_mint=pt-mt,
                      balance_blocks=[height-1, end])
        forward = get("forward", target, end)
        onward = _transfers(forward)
        _check(all(t["from"] == target and end <= t["block"] <= end+1200 for t in onward),
               "unexpected forward range")
        first = min((t for t in onward if t["amount_usd"] > 0), key=lambda x: (x["block"], x["log_index"]))
        _check(first["from"] == target and first["to"] == rw.EXTENSION and end < first["block"] <= end+1200,
               "first observed spend does not enter the extension")
        deposit_tx = first["tx_hash"]
        arb, dt = _logs(get("deposit", deposit_tx), deposit_tx)
        _check(sum(_same(query, log) for query in forward if query["transactionHash"] == deposit_tx
                   and _uint(query["logIndex"]) == first["log_index"] for log in arb) == 1,
               "deposit receipt changed")
        _check(pt <= dt <= pt+300 and dt*1000 <= as_of_ms, "late extension call")
        deposits = settlement.circle_deposits(rw.transfers(arb), arb)
        leg = _one((d for d in deposits if d["depositor"] == d["hl_account"] == target
                    and d["route"] == rw.ROUTE_EXTENSION and settlement._event(d) == settlement._event(first)),
                   "extension deposit cannot be bound")
        _check(leg["amount_usd"] == first["amount_usd"] and round(leg["amount_usd"]*1e6) <= amount,
               "deposit requires additional inventory")
        iris = get("second_iris", deposit_tx)
        m = _one((r for r in route_index.decode_source_messages(iris, deposit_tx, 3)
                  if r["hl_account"] == target and r["amount_usd"] == leg["amount_usd"]), "missing deposit message")
        head = m["destination_tx"] or m["forward_tx"]
        _check(head, "missing HyperEVM transaction")
        core, ct = _logs(get("core", head), head)
        _check(dt <= ct <= dt+600 and ct*1000 <= as_of_ms, "outside credit window")
        executions = settlement.core_events(core)
        for item in executions:
            item["hyperevm_ts_ms"] = item["ts"] * 1000
        event = _one((r for r in executions if r.get("protocol_message_id") == m["protocol_message_id"]),
                     "no unique destination execution")
        proof = settlement.deposit(event, deposits, settlement._indexed(arb), lambda *_: iris)
        _check(proof and proof[3]["payment_event"] == settlement._event(first), "different deposit leg")
        ledger = get("ledger", target, ct)
        _check(isinstance(ledger, list) and len(ledger) < cctp_feed.PAGE_ROWS, "incomplete recipient ledger")
        sends = cctp_feed.parse_page(ledger, cf.FORWARDER, (), 0, evidence=True)
        credits, _ = circle_credits.reconcile(executions, sends, as_of_ms)
        credit = credits.get(m["protocol_message_id"])
        _check(credit and credit["wallet"] == target, "no unique ledger credit")
        refs.extend([*proof[2][:2], *credit["parent_event_ids"]])
        report.update(stage="credit", credit=credit, deposit_ts=dt, deposit_tx=deposit_tx,
                      deposit_units=event["amount_units"], seconds_to_credit=(credit["credit_ms"]-ts*1000)/1000)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, OSError) as exc:
        report["stop"] = str(exc)[:160] or type(exc).__name__
    return report
