"""Reverse-search deposits for a possible exit by a second venue participant.

An old resolver's dollar totals are useful search terms, never payment proof.
Rank separately from anchored funding. Independently reconstruct the actual
route, both ledgers and the specific credit before reporting a payment.
"""

from collections import Counter, defaultdict
from datetime import datetime

from src import bridge_history, rotation
from src.chain.activity import is_busy

MINIMUM = rotation.MIN_TOTAL / rotation.MICRO
WINDOW = bridge_history.HORIZON
LIMIT = 50


def infrastructure(read):
    """Any positive custody or service finding supersedes an old quiet reading."""
    denied = set(read("labels/inferred_deposits.json").get("addresses") or {})
    denied.update(read("deposit_sentinels/latest.json").get("sentinels") or {})
    denied.update(row["wallet"] for row in read("roster/latest.json").get("wallets") or []
                  if row.get("tier") == "INFRASTRUCTURE" or row.get("is_service"))
    denied.update(k.split(":", 1)[1] for k, coded in read("labels/code_cache.json").items()
                  if coded is True and k.startswith("arbitrum:"))
    denied.update(k.split(":", 1)[1] for k, activity in read("labels/address_activity.json").items()
                  if k.startswith("arbitrum:") and (activity.get("is_contract") or is_busy(activity)))
    return {address.lower() for address in denied}


def _time(stamp):
    try:
        parsed = datetime.fromisoformat(stamp)
        return parsed.timestamp() if parsed.tzinfo else None
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _near(value, credit):
    return type(value) in (int, float) and 0 < value <= 10**13 and abs(value - credit) <= max(2, .01 * credit)


def _address(a):
    return isinstance(a, str) and rotation.ADDRESS.fullmatch(a) and int(a, 16)


def _hash(h):
    return isinstance(h, str) and rotation.HASH.fullmatch(h) and int(h, 16)


def _payments(source, entry, legacy):
    """v3 counts are an unverified hint. New records require distinct USDC transactions."""
    if (source.get("chain") != "arbitrum" or source.get("route") != entry["route"]
            or source.get("hop") != 1 or source.get("context_only")):
        return None
    if legacy:
        if source.get("unvalued") != 0:
            return None
        first, last = source.get("first_ts"), source.get("last_ts")
        count, paid, refs = source.get("count"), source.get("usd"), []
    else:
        first, last = source.get("funding_first_ts"), source.get("funding_ts")
        refs = source.get("source_refs")
        if not isinstance(refs, list) or not all(map(_hash, refs)) or len(set(refs)) != len(refs):
            return None
        count, paid = len(refs), source.get("funding_usd")
    cutoff = entry.get("payment_cutoff", entry["ts"])
    if (not all(type(t) is int for t in (first, last, count, cutoff)) or count < 1
            or not entry["ts"] - WINDOW <= first <= last < cutoff <= entry["ts"]
            or not _near(paid, entry["usd"])):
        return None
    return {"payment_count": count, "first_ts": first, "last_ts": last, "payment_refs": refs,
            "reported_usd": paid}


def nominate(accounts, seen, *, now, anchors, blocked, include_single=False):
    """Join only data already available. Withhold a credit with competing plausible payers."""
    stats = Counter(accounts=len(accounts), contested=0, multiple_payments=0, single_payment=0)
    proposals = []
    uses = Counter(e.get("ref") for r in accounts.values() for e in r.get("entries") or []
                   if _hash(e.get("ref")))
    for wallet, rec in accounts.items():
        at = rec.get("resolved_at")
        if (not _address(wallet) or rec.get("account") != wallet or rec.get("resolver") not in (3, 5)
                or type(at) is not int or not 0 < at <= now):
            continue
        legacy = rec["resolver"] == 3
        by_ref = defaultdict(list)
        for source in rec.get("sources") or []:
            by_ref[source.get("entry")].append(source)
        for entry in rec.get("entries") or []:
            ref, ts, usd = entry.get("ref"), entry.get("ts"), entry.get("usd")
            if (not _hash(ref) or uses[ref] != 1 or type(ts) is not int or not 0 < ts <= at
                    or type(usd) not in (float, int) or not MINIMUM <= usd <= 10**13
                    or entry.get("route") not in ("bridge2", "circle")):
                continue
            payers = [(s, pay) for s in by_ref[ref] if (pay := _payments(s, entry, legacy))]
            if len(payers) != 1:
                stats["contested"] += int(len(payers) > 1)
                continue
            source, payment = payers[0]
            payer = source.get("address")
            if (not _address(payer) or payer == wallet or source.get("is_contract") is not False
                    or wallet in anchors or blocked(wallet)
                    or (payer not in anchors and (source.get("class") not in ("quiet", "unmeasured")
                                                  or blocked(payer)))):
                continue
            observed = [_time(seen.get(w)) for w in (payer, wallet)]
            if not all(t and 0 < t <= now for t in observed):
                continue
            multiple = payment["payment_count"] >= 2
            stats["multiple_payments" if multiple else "single_payment"] += 1
            if not multiple and not include_single:
                continue
            proposals.append({**payment, "payer": payer, "wallet": wallet, "credit_ref": ref,
                              "credit_ts": ts, "credit_usd": usd, "via": entry["route"],
                              "payer_enrolled": payer in anchors, "legacy": legacy,
                              "partial": not rec.get("complete"), "available_ts": max(at, *observed),
                              "research_only": True, "ownership": "unverified"})
    proposals.sort(key=lambda r: (not r["payer_enrolled"], -r["credit_usd"], r["credit_ref"]))
    stats["truncated"] = max(0, len(proposals) - LIMIT)
    return proposals[:LIMIT], dict(stats)


def matching_exits(lead, exits):
    """Return all plausible debits. A system send alone says nothing about the destination."""
    start = lead["credit_ts"] - WINDOW
    return [d for d in exits if start <= d["ts"] <= min(lead["credit_ts"], lead["first_ts"] + bridge_history.LAG)
            and _near(d["amount"], lead["credit_usd"]) and type(d.get("nonce")) is int and d["nonce"] > 0]


def _ready(ledger, event, now, index):
    read = _time(ledger.get("read_at"))
    return (ledger.get("read_ok") and ledger.get(index) and not ledger.get("incomplete")
            and read and event <= read <= now)


def plan(leads, record, now):
    """Queue a sender first, then the recipient. Never reuse a debit across two credits."""
    requested, debits = [], defaultdict(list)
    for row in leads:
        payer = row["payer"]
        hl = record(payer).get("hl") or {}
        if not _ready(hl, row["credit_ts"], now, "exits_indexed"):
            row["status"] = "payer_ledger_pending"
            requested.append(payer)
            continue
        found = rotation._events((dict(d, wallet=payer) for d in hl.get("exit_history") or []),
                                 rotation.EXIT_ROUTES, now, Counter())
        matches = matching_exits(row, found.get(payer, []))
        if len(matches) != 1:
            row["status"] = "contested_exit" if matches else "no_matching_exit"
            continue
        row["exit"] = matches[0]
        debits[matches[0]["hash"]].append(row)
    ready = []
    for rows in debits.values():
        if len(rows) != 1:
            for row in rows:
                row["status"] = "contested_exit"
            continue
        row, = rows
        wallet = row["wallet"]
        hl = record(wallet).get("hl") or {}
        circle = row["via"] == "circle"
        if not _ready(hl, row["credit_ts"], now, "circle_indexed" if circle else "deposits_indexed"):
            row["status"] = "recipient_ledger_pending"
            requested.append(wallet)
            continue
        credits = [c for c in hl.get("circle_deposits" if circle else "bridge_deposits") or []
                   if c["hash"] == row["credit_ref"]]
        if (len(credits) != 1 or credits[0]["ts"] != row["credit_ts"]
                or round(credits[0]["amount"], 2) != round(row["credit_usd"], 2)):
            row["status"] = "credit_mismatch"
            continue
        row["status"] = "route_pending"
        ready.append(row["exit"])
    return ready, list(dict.fromkeys(requested))


def attach_paths(leads, paths, windows=None):
    """Claim only the exact route re-observed independently of the old aggregate."""
    for lead in leads:
        if lead["status"] != "route_pending":
            continue
        if windows is not None:
            window = windows.get(bridge_history.window_key(lead["exit"]))
            if window:
                lead["checked_at"] = window["checked_at"]
                if window["status"] == "unavailable":
                    lead.update(status="route_unavailable", retry_after=window.get("retry_after"))
                    continue
                if window["status"] != "complete":
                    lead["status"] = "route_unresolved"
                    continue
                lead["status"] = "route_mismatch"
        matches = [p for p in paths if p["anchor"] == lead["payer"] and p["wallet"] == lead["wallet"]
                   and p["withdrawal"].get("ledger_hash", p["withdrawal"]["hash"]) == lead["exit"]["hash"]
                   and p.get("credit_hash", p["deposit"]["hash"]) == lead["credit_ref"]]
        if len(matches) != 1:
            continue
        path, = matches
        payments = {p["hash"] for p in path["payments"]}
        if (path["credit_status"] != "credited" or path.get("credit_ts") != lead["credit_ts"]
                or len(payments) < 2 or not all(map(_hash, payments))
                or not set(lead["payment_refs"]).issubset(payments)):
            lead["status"] = "route_mismatch"
            continue
        lead.update(status="payment_verified", path=path)
