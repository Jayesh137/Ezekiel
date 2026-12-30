"""Search all observed depositors for split or consolidated USDC withdrawals.

Matching two ledgers across missing custody is hypothesis generation only.
Compare contiguous event sequences, never arbitrary subsets. A payment
cannot cover an earlier credit. No evidence here can promote a wallet.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from decimal import Decimal, InvalidOperation

WINDOW_S = 3600
MAX_LEGS = 4
MICRO = 1_000_000
MIN_TOTAL = 100_000 * MICRO
MAX_SHORTFALL = 2 * MICRO  # per leg on the longer side, a search tolerance, not a fee claim
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
HASH = re.compile(r"0x[0-9a-f]{64}")
EXIT_ROUTES = {"system_send", "withdraw"}
DEPOSIT_ROUTES = {"bridge", "cctp"}


def _events(rows, routes, cutoff_s, stats):
    events = {}
    conflicts = set()
    for r in rows:
        try:
            t = r["ts"]
            if type(t) is not int or t <= 0:
                raise ValueError
            if t > cutoff_s:
                continue
            wallet, tx = str(r["wallet"]).lower(), str(r["hash"]).lower()
            if (not ADDRESS.fullmatch(wallet) or not HASH.fullmatch(tx)
                    or not int(tx, 16) or not int(wallet, 16) or r["via"] not in routes):
                raise ValueError
            amount = Decimal(str(r["amount"]))
            if not amount.is_finite() or not 0 < amount <= 10**13:
                raise ValueError
            units = round(amount * MICRO)
            if not units:
                raise ValueError
        except (TypeError, KeyError, ValueError, InvalidOperation, OverflowError):
            stats["invalid"] += 1
            continue
        event = {"wallet": wallet, "ts": t, "via": r["via"], "hash": tx,
                 "amount": units / MICRO, "units": units}
        if type(r.get("nonce")) is int:
            event["nonce"] = r["nonce"]
        if tx in events and events[tx] != event:
            conflicts.add(tx)
        elif tx in events:
            stats["duplicates"] += 1
        else:
            events[tx] = event
    stats["conflicts"] += len(conflicts)
    grouped = defaultdict(list)
    for tx, e in events.items():
        if tx not in conflicts:
            grouped[e["wallet"]].append(e)
    for events_for_wallet in grouped.values():
        events_for_wallet.sort(key=lambda e: (e["ts"], e["hash"]))
    return grouped


def _windows(grouped):
    for ledger in grouped.values():
        for i, first in enumerate(ledger):
            # Treat ties as one batch. Hash order cannot decide which subset
            # of simultaneously observed credits is an apparent match.
            if i and ledger[i - 1]["ts"] == first["ts"]:
                continue
            units = 0
            for j in range(i, min(i + MAX_LEGS, len(ledger))):
                if ledger[j]["ts"] - first["ts"] > WINDOW_S:
                    break
                units += ledger[j]["units"]
                if units >= MIN_TOTAL and (j + 1 == len(ledger) or ledger[j + 1]["ts"] != ledger[j]["ts"]):
                    yield units, ledger[i:j + 1]


def episodes(archive, deposits, *, cutoff_s):
    """Search across the venue without consulting the list of anchors.

    Two closed, exclusive matches in the same direction on the same asset
    must resize beyond the order matching tolerance on both sides. At least
    one participant received large deposits around the first pair. This is
    an inexpensive way to select *the other* ledger to read, never evidence
    of whose accounts they are.
    """
    from src import twap_mirror as tm

    credits = _events(deposits, DEPOSIT_ROUTES, cutoff_s, defaultdict(int))
    grouped, seen = defaultdict(list), set()
    for p in sorted(archive, key=lambda x: x["b"]["time"]):
        a, b = p["a"], p["b"]
        if b["time"] + tm.WINDOW_MS >= cutoff_s * 1000 or not tm.is_mirror(a, b):
            continue
        ids = {tm.row_key(a), tm.row_key(b)}
        if ids & seen:
            continue
        seen.update(ids)
        buy, sell = (a, b) if a["buy"] else (b, a)
        grouped[buy["user"], sell["user"], a["asset"]].append(p)
    found = []
    for (buyer, seller, asset), matches in grouped.items():
        # Keep one independent explanation per period. A crowded bot session
        # cannot fill the queue with every combination of the same clips.
        end_ms = 0
        for i, first in enumerate(matches):
            start = first["a"]["time"]
            if start <= end_ms:
                continue
            for second in matches[i + 1:]:
                end = second["b"]["time"]
                if end - start > WINDOW_S * 1000:
                    break
                if second["a"]["time"] <= first["b"]["time"] + tm.WINDOW_MS:
                    continue
                small, large = sorted(sorted((p["a"]["size"], p["b"]["size"])) for p in (first, second))
                if small[1] >= large[0] * (1 - tm.SIZE_TOL):
                    continue
                for receiver, peer in ((buyer, seller), (seller, buyer)):
                    nearby = [r for r in credits.get(receiver, ())
                              if start // 1000 - WINDOW_S <= r["ts"] <= end // 1000]
                    amount = sum(d["units"] for d in nearby)
                    if amount < MIN_TOTAL:
                        continue
                    found.append({
                        "wallet": receiver, "peer": peer, "asset": asset, "buyer": buyer,
                        "relation": "orders_and_deposit", "trader_link": "unknown",
                        "start_ms": start, "end_ms": end, "credit_usd": amount / MICRO,
                        "order_refs": [first["key"], second["key"]],
                        "credit_refs": [d["hash"] for d in nearby],
                        "orders": [{"times_ms": [p[k]["time"] for k in ("a", "b")],
                                    "sizes": [p[k]["size"] for k in ("a", "b")],
                                    "minutes": p["a"]["minutes"], "first": p["a"]["user"]}
                                   for p in (first, second)],
                    })
                    end_ms = end
                if end_ms == end:
                    break
    return sorted(found, key=lambda x: (-x["end_ms"], -x["credit_usd"], x["peer"]))


def _causal(debits, credits):
    # A running balance at each credit rejects interleavings where most of
    # the funding arrives too late. Unknown same-second ordering is rejected.
    balance = index = 0
    for credit in credits:
        while index < len(debits) and debits[index]["ts"] < credit["ts"]:
            balance += debits[index]["units"]
            index += 1
        balance -= credit["units"]
        if balance < 0:
            return False
    return index == len(debits)


def _leg(e):
    return {key: e[key] for key in ("hash", "via", "ts", "amount", "nonce") if key in e}


def _match(debits, credits, sent, received):
    return {
        "wallet": credits[0]["wallet"], "anchor": debits[0]["wallet"],
        "relation": "amount_and_time", "ownership": "unverified",
        "exit_usd": sent / MICRO, "deposit_usd": received / MICRO,
        "residual_usd": (sent - received) / MICRO,
        "elapsed_s": credits[-1]["ts"] - debits[0]["ts"],
        "interleaved": credits[0]["ts"] < debits[-1]["ts"],
        "first_match_ts": credits[-1]["ts"], "match_ts": credits[-1]["ts"],
        "parent_event_ids": sorted(e["hash"] for e in debits + credits),
        "exits": [_leg(e) for e in debits], "deposits": [_leg(e) for e in credits],
    }


def _rank(row):
    return (-min(len(row["exits"]), len(row["deposits"])), not row["interleaved"],
            row["other_amount_recipients"], -len(row["parent_event_ids"]),
            row["residual_usd"], row["elapsed_s"], -row["match_ts"],
            row["wallet"], row["anchor"], row["parent_event_ids"])


def _episodes(rows):
    """Collapse windows connected by a common event. Independent visits stay separate."""
    by_event = defaultdict(list)
    for i, row in enumerate(rows):
        for ref in row["parent_event_ids"]:
            by_event[ref].append(i)
    visited = set()
    for i in range(len(rows)):
        if i in visited:
            continue
        todo, episode = [i], []
        while todo:
            j = todo.pop()
            if j in visited:
                continue
            visited.add(j)
            episode.append(rows[j])
            for ref in rows[j]["parent_event_ids"]:
                todo.extend(by_event.pop(ref, []))
        yield episode


def _deposit_overlap(senders, recipients):
    """Outer event bounds only. They cannot establish completeness within a feed."""
    routes = {via: {"events": 0, "first_s": None, "last_s": None} for via in sorted(DEPOSIT_ROUTES)}
    for ledger in recipients.values():
        for row in ledger:
            span, ts = routes[row["via"]], row["ts"]
            span["events"] += 1
            if span["first_s"] is None or ts < span["first_s"]:
                span["first_s"] = ts
            if span["last_s"] is None or ts > span["last_s"]:
                span["last_s"] = ts
    start = end = None
    if all(s["events"] for s in routes.values()):
        start = max(s["first_s"] for s in routes.values())
        end = min(s["last_s"] for s in routes.values())
        if start > end:
            start = end = None
    inside, full, material = 0, 0, 0
    wallets = set()
    if start is not None:
        for wallet, ledger in senders.items():
            for row in ledger:
                if start <= row["ts"] <= end:
                    inside += 1
                    if row["ts"] + WINDOW_S <= end:
                        wallets.add(wallet)
                        full += 1
                        material += int(row["units"] >= MIN_TOTAL)
    return dict(routes=routes, start_s=start, end_s=end, exits=sum(map(len, senders.values())),
                inside=inside, full_hour=full, full_hour_senders=len(wallets), material_full_hour=material)


def find(exits, deposits, *, cutoff_s, exclude=(), exclude_senders=True):
    """One lead per distinct funding episode, with overlapping explanations exposed."""
    stats = {"invalid": 0, "conflicts": 0, "duplicates": 0, "deposit_windows": 0,
             "amount_comparisons": 0, "matching_windows": 0}
    by_sender = _events(exits, EXIT_ROUTES, cutoff_s, stats)
    by_receiver = _events(deposits, DEPOSIT_ROUTES, cutoff_s, stats)
    stats["deposit_overlap"] = _deposit_overlap(by_sender, by_receiver)
    excluded = {str(a).lower() for a in exclude}
    if exclude_senders:
        excluded.update(by_sender)
    debits = sorted(_windows(by_sender), key=lambda x: x[0])
    totals = [x[0] for x in debits]
    stats.update(anchors=len(by_sender), recipients=len(by_receiver), exit_windows=len(debits))
    candidates = defaultdict(list)
    owners = defaultdict(set)
    amount_recipients = defaultdict(set)
    for amount, credits in _windows(by_receiver):
        stats["deposit_windows"] += 1
        lo = bisect_left(totals, amount)
        hi = bisect_right(totals, amount + MAX_LEGS * MAX_SHORTFALL)
        for sent, exits_in_window in debits[lo:hi]:
            stats["amount_comparisons"] += 1
            size = max(len(exits_in_window), len(credits))
            if size < 2 or sent - amount > size * MAX_SHORTFALL:
                continue
            # Count the background across all observed dates, before timing
            # restrictions. A round aggregate can recur on unrelated days.
            frequency_key = sent, len(exits_in_window)
            amount_recipients[frequency_key].add(credits[0]["wallet"])
            if (credits[-1]["ts"] - exits_in_window[0]["ts"] > WINDOW_S
                    or credits[0]["ts"] <= exits_in_window[0]["ts"]
                    or not _causal(exits_in_window, credits)):
                continue
            row = _match(exits_in_window, credits, sent, amount)
            if len(set(row["parent_event_ids"])) < len(row["parent_event_ids"]):
                continue
            stats["matching_windows"] += 1
            key = row["anchor"], row["wallet"]
            # Even a known self-return can explain away a stranger's match.
            for event_id in row["parent_event_ids"]:
                owners[event_id].add(key)
            if row["wallet"] not in excluded and row["wallet"] != row["anchor"]:
                candidates[key].append((row, frequency_key))

    findings = []
    for key, matches in candidates.items():
        rows = []
        for row, bucket in matches:
            row["other_amount_recipients"] = len(amount_recipients[bucket]) - 1
            rows.append(row)
        for episode in _episodes(rows):
            best = min(episode, key=_rank)
            first = min(episode, key=lambda r: (r["match_ts"], r["exits"][0]["ts"], r["parent_event_ids"]))
            best["episode_ref"] = first["exits"][0]["hash"]
            best["first_match_ts"] = first["match_ts"]
            best["matching_windows"] = len(episode)
            rivals = {pair for r in episode for ref in r["parent_event_ids"] for pair in owners[ref]}
            best["competing_wallets"] = sorted({w for _, w in rivals if w != key[1]})
            best["competing_anchors"] = sorted({a for a, _ in rivals if a != key[0]})
            best["priority"] = "ambiguous" if rivals - {key} else "review"
            findings.append(best)
    stats["episodes"] = len(findings)
    stats["directed_pairs"] = len(candidates)
    findings.sort(key=lambda r: (r["priority"] == "ambiguous", _rank(r)))
    return {"coverage": stats, "findings": findings}
