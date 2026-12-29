"""Reconcile HyperEVM forwards and HyperCore sends independently of the watch list.

An assigned message nonce identifies the Circle execution, not the ledger
entry. The latter has its own hash. Require a unique match in BOTH directions
before filtering by anchors, value or source coverage.
"""
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from src import circle_flows as cf
from src import not_wallets
from src import relay_watch as rw
from src.chain.bridges import CCTP_DOMAINS
from src.core_routes import WORD
from src.trace.counterparties import measurement

SCALE = 100_000_000
SKEW_MS = 5_000
DAY_MS = 86_400_000
MIN_UNITS = 100_000 * SCALE
SERVICE = {rw.EXTENSION, rw.TOKEN_MESSENGER_V2, rw.TOKEN_MINTER_V2, rw.BRIDGE2,
           cf.FORWARDER, cf.SYSTEM_USDC, rw.CCTP_FORWARD_HOOK, cf.MESSAGE_TRANSMITTER_V2}


def _units(value):
    """Round only below half of one Core unit. Preserve raw ledger strings."""
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 < n < Decimal(2**64) / SCALE:
            raw = n * SCALE
            value = round(raw)
            if 0 < value < 2**64 and abs(raw - value) < Decimal("0.5"):
                return value
    except (ValueError, InvalidOperation):
        pass
    return None


def _hash(value):
    return isinstance(value, str) and WORD.fullmatch(value) and int(value, 16) != 0


def _send(row):
    ms, wallet = row.get("time_ms"), row.get("wallet")
    if (row.get("forwarder") != cf.FORWARDER or row.get("via") != "cctp"
            or type(ms) is not int or ms <= 0 or row.get("ts") != ms // 1000
            or not isinstance(wallet, str) or not not_wallets.ADDRESS.fullmatch(wallet)):
        return None
    units = _units(row.get("raw_amount"))
    if not units or units != _units(row.get("raw_value")):
        return None
    return wallet, units, ms


def _execution(row):
    wallet, ms = row.get("hl_account"), row.get("hyperevm_ts_ms")
    tx, domain = row.get("tx_hash"), row.get("domain")
    nonce = str(row.get("protocol_message_id")).removeprefix(f"{domain}:")
    gross, fee = row.get("amount_units"), row.get("fee_units")
    net, account_fee = row.get("core_units"), row.get("core_fee_units")
    if (not _hash(tx) or type(domain) is not int or not 0 <= domain < 2**32 or not _hash(nonce)
            or type(row.get("block")) is not int or row["block"] <= 0
            or row.get("protocol_message_id") != f"{domain}:{nonce}"
            or row.get("protocol_id_verified") is not True or row.get("removed")
            or type(ms) is not int or ms <= 0 or row.get("hl_account_basis") == "core_conflict"
            or row.get("core_event") not in ("send_asset", "spot_transfer")
            or row.get("mint_recipient") != rw.CCTP_FORWARD_HOOK
            or not isinstance(wallet, str) or not not_wallets.ADDRESS.fullmatch(wallet)
            or wallet != row.get("hook_account")
            or not all(type(v) is int for v in (gross, fee, net, account_fee))
            or not 0 <= fee < gross or account_fee < 0 or not 0 < net < 2**64
            or net != (gross - fee) * 100 - account_fee
            or not re.fullmatch("[a-f0-9]{64}", str(row.get("message_body_sha256")))):
        return None
    refs = [row.get(k) for k in ("event_id", "forward_event_id", "core_event_id")]
    if account_fee or row.get("core_fee_event_id"):
        refs.append(row.get("core_fee_event_id"))
    if (not all(isinstance(r, str) and r.startswith(f"hyperevm:{tx}:")
                and re.fullmatch("0x(?:0|[1-9a-f][0-9a-f]*)", r.rsplit(":", 1)[1])
                and r.count(":") == 2 for r in refs)
            or len({int(r.rsplit(":", 1)[1], 16) for r in refs}) != len(refs)):
        return None
    return wallet, net, ms, refs


def reconcile(events, sends, now_ms):
    """Return proofs by nonce and explicit counts of omissions and conflicts."""
    stats = Counter()
    by_amount, ledger = defaultdict(list), {}
    for row in sends:
        tx = row.get("hash")
        if not _hash(tx):
            stats["invalid_hash"] += 1
            continue
        value = _send(row)
        if not value:
            stats["missing_ledger_fields"] += 1
            # A legacy pool entry has no evidence fields and cannot be used.
            if "forwarder" not in row:
                continue
        if ledger.setdefault(tx, value) != value:
            ledger[tx] = None
    for tx, v in ledger.items():
        if v and v[2] <= now_ms:
            wallet, units, ms = v
            by_amount[wallet, units].append((ms, tx))
        else:
            stats["unusable_ledger_hash"] += 1
    for values in by_amount.values():
        values.sort()
    unique, conflicts, used = {}, set(), Counter()
    for r in events:
        if r.get("direction") != "in":
            continue
        key = r.get("protocol_message_id")
        if not isinstance(key, str) or not key:
            stats["missing_nonce"] += 1
            continue
        # The alert copy includes its classification; the raw checkpoint
        # does not. All execution data still have to agree.
        old = unique.setdefault(key, r)
        if old != r and {**old, "kind": None} != {**r, "kind": None}:
            conflicts.add(key)
    proposed = {}
    for key, r in unique.items():
        parts = _execution(r)
        if not parts:
            stats["incomplete_execution"] += 1
            continue
        wallet, units, ms, refs = parts
        if ms > now_ms:
            stats["future_execution"] += 1
            continue
        bucket = by_amount.get((wallet, units), ())
        matches = bucket[bisect_left(bucket, (ms - SKEW_MS,)):
                         bisect_right(bucket, (ms + SKEW_MS + 1,))]
        used.update(refs)
        used.update(tx for _, tx in matches)
        if key in conflicts:
            stats["conflicting_message"] += 1
        elif len(matches) != 1:
            stats["ambiguous_sends" if matches else "no_matching_send"] += 1
        else:
            (t, tx), = matches
            proposed[key] = {"wallet": wallet, "protocol_message_id": key, "chain": r.get("chain"),
                             "message_sender": r.get("message_sender"), "execution_ms": ms,
                             "credit_ms": t, "ledger_hash": tx, "destination_tx": r["tx_hash"],
                             "amount_units": r["amount_units"], "fee_units": r["fee_units"],
                             "core_fee_units": r["core_fee_units"], "core_units": units,
                             "parent_event_ids": [*refs, f"hypercore:{tx}"]}
    proofs = {}
    for key, p in proposed.items():
        if used[p["ledger_hash"]] != 1 or any(used[r] != 1 for r in p["parent_event_ids"][:-1]):
            stats["reused_evidence"] += 1
        else:
            proofs[key] = p
    stats.update(incoming_messages=len(unique), credited=len(proofs), ledger_rows=len(sends))
    return proofs, dict(stats)


def source_agrees(rec, decoded, event):
    """Do not elevate a transfer-level hint when an older binding lacks proof."""
    from src.route_index import _matches_source_burn
    tx = event.get("tx_hash")
    domain = event.get("domain")
    claimed = {decoded.get("destination_tx"), decoded.get("forward_tx")} - {None}
    return (claimed == {tx} and _hash(tx) and _hash(rec.get("tx_hash"))
            and decoded.get("protocol_id_verified") is True and decoded.get("event_id")
            and decoded.get("source_tx_hash") == rec["tx_hash"]
            and decoded.get("destination_domain") == cf.HYPEREVM_DOMAIN
            and decoded.get("source_domain") == domain
            and rec.get("chain") == CCTP_DOMAINS.get(domain) == event.get("chain")
            and type(rec.get("ts")) is int and 0 < rec["ts"] * 1000 <= event["hyperevm_ts_ms"]
            and decoded.get("recipient") == rw.CCTP_FORWARD_HOOK
            and all(decoded.get(k) is not None and decoded[k] == event.get(k) for k in (
                "protocol_message_id", "protocol_sender_raw", "message_body_sha256",
                "amount_units", "fee_units", "burn_token", "message_sender", "hl_account"))
            and _matches_source_burn(rec, decoded))


def review(proofs, linked, anchors, blocked, activity, now_ms):
    """A shared quiet sender is an inquiry only. Never follow another sibling."""
    groups = defaultdict(list)
    leads = {}
    excluded = set(blocked) | SERVICE

    def add(p, anchor, relation, support=()):
        w = p["wallet"]
        if w in excluded or w in anchors or not_wallets.classify(w) is not None:
            return
        evidence = [*support, p]
        row = {"wallet": w, "relation": relation, "anchor": anchor, "credit_ms": p["credit_ms"],
               "research_only": True, "ownership": "unverified", "credits": evidence,
               "parent_event_ids": [ref for proof in evidence for ref in proof["parent_event_ids"]]}
        if w not in leads or rank(row) < rank(leads[w]):
            leads[w] = row

    def rank(row):
        return (row["relation"] != "anchor_payment", row["relation"] == "shared_sender",
                -row["credit_ms"], row["wallet"])

    for key, p in proofs.items():
        sender = p["message_sender"]
        if key in linked and linked[key]["payer"] in anchors:
            add(linked[key], linked[key]["payer"], "anchor_payment")
        if (not isinstance(sender, str) or not not_wallets.ADDRESS.fullmatch(sender)
                or sender in excluded or not_wallets.classify(sender) is not None):
            continue
        if sender in anchors:
            add(p, sender, "anchor_message_sender")
        else:
            groups[p["chain"], sender].append(p)

    for (chain, sender), rows in groups.items():
        if (len({p["wallet"] for p in rows}) > 3
                or measurement(activity.get(f"{chain}:{sender}"), now_ms / 1000) != "current"):
            continue
        prior = defaultdict(list)
        for p in sorted(rows, key=lambda r: r["credit_ms"]):
            if p["core_units"] < MIN_UNITS:
                continue
            if p["wallet"] in anchors:
                prior[p["wallet"]].append(p)
            else:
                for anchor, history in prior.items():
                    if (history[-1]["credit_ms"] - history[0]["credit_ms"] >= DAY_MS
                            and history[-1]["credit_ms"] < p["credit_ms"]):
                        add(p, anchor, "shared_sender", (history[0], history[-1]))
                        break
    ranked = sorted(leads.values(), key=rank)
    return {"leads": ranked[:50], "omitted": max(0, len(ranked) - 50)}
