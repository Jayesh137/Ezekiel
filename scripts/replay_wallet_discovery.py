"""Reproduce the Feb 5 and Dec 5 cases without network, credentials or writes.

The cutoffs filter event timestamps. The population and enrollment dates
were reconstructed later, so this measures a recognition opportunity, not
historical live availability or the precision of an identity classifier.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_twap_mirror import _search  # noqa: E402
from src import bridge_history, cctp_feed, circle_flows, rotation, settlement  # noqa: E402
from src import relay_watch as rw  # noqa: E402
from src import twap_mirror as tm  # noqa: E402
from src.boundary import hyperevm  # noqa: E402
from src.correlator import find_correlations  # noqa: E402
from src.trace import hl_ledger  # noqa: E402

SAMPLE = ROOT / "tests" / "fixtures" / "rotation" / "dec05.json"
DAY = 86_400


def load_sample(path=SAMPLE):
    """Expand local surrogate keys. Only the control pair has original addresses."""
    sample = json.loads(Path(path).read_text(encoding="utf-8"))
    meta = sample["meta"]
    joined = meta["anchor_joined_s"]

    def wallet(i):
        if i == len(joined) - 1:
            return meta["sender"]
        if i == len(joined):
            return meta["receiver"]
        return f"0x{i + 1:040x}"

    def cash(rows):
        return [dict(wallet=wallet(i), ts=t, amount=amount, via=via,
                     hash=ref if isinstance(ref, str) else f"0x{ref + 1:064x}")
                for i, t, amount, via, ref in rows]

    def actions(rows):
        return [dict(user=wallet(i), time=t, block=block, index=index,
                     status=status[0] if status else "ok", type="twapOrder",
                     vault_address=bool(vault), action={"twap": {"a": asset, "b": bool(side),
                                                                "s": size, "m": minutes}})
                for i, t, block, index, asset, side, size, minutes, vault, *status in rows]

    proof = Path(path).with_name("settlement.json")
    bridge = Path(path).with_name("bridge2.json")
    return dict(meta=meta, exits=cash(sample["exits"]), deposits=cash(sample["deposits"]),
                settlement=json.loads(proof.read_text(encoding="utf-8")) if proof.exists() else None,
                bridge2=json.loads(bridge.read_text(encoding="utf-8")) if bridge.exists() else None,
                orders=actions(sample["twaps"]), joined={wallet(i): ts for i, ts in enumerate(joined)},
                holdouts={d: actions(rows) for d, rows in sample.get("holdouts", {}).items()})


def shifted(exits, start, stop):
    """All non-zero whole-day translations fitting inside the common window."""
    first, last = min(r["ts"] for r in exits), max(r["ts"] for r in exits)
    for d in range(math.ceil((start - first) / DAY), 1 + (stop - last) // DAY):
        if d:
            yield d, [{**r, "ts": r["ts"] + d * DAY} for r in exits]


class NoPrices:
    def lookup(self, asset):
        return None, None


def shift_orders(rows, start_ms, stop_ms, rng, *, radius=None):
    """Translate each account's full schedule on a circle, keeping all order attributes."""
    span = stop_ms - start_ms
    by_user = {w: (rng.randrange(span) if radius is None else rng.randint(-radius, radius))
               for w in sorted({r["user"] for r in rows})}
    return [{**r, "time": start_ms + (r["time"] - start_ms + by_user[r["user"]]) % span,
             "ref": f"simulation:{i}", "block": None} for i, r in enumerate(rows)]


def _unlinked(rows, deposits, cutoff):
    _, history = _search({}, rows, rows, set(), NoPrices(), tm.MIN_USD, {})
    return rotation.episodes(history["archive"], deposits, cutoff_s=cutoff)


def schedule_controls(sample, trials):
    """Whole-venue search on shifted schedules. A stress test, not an identity error rate."""
    meta, result = sample["meta"], {}
    start, stop = (int(datetime.fromisoformat(s).timestamp() * 1000)
                   for s in meta["orders_observation_utc"])
    for actions in [sample["orders"], *sample["holdouts"].values()]:
        rows = tm.twap_rows(actions)
        delta = ((min(r["time"] for r in rows) - start) // (DAY * 1000)) * DAY * 1000
        lo, hi = start + delta, stop + delta
        if not all(lo <= r["time"] < hi for r in rows):
            raise ValueError("action outside the observation window")
        deposits = [d for d in sample["deposits"] if lo // 1000 - rotation.WINDOW_S <= d["ts"] < hi // 1000]
        day = datetime.fromtimestamp(lo / 1000, tz=UTC)
        stats = result[day.date().isoformat()] = {
            "observed": len(_unlinked(rows, deposits, hi // 1000)), "deposits": len(deposits)}
        for name, radius in [("local", 300_000), ("full_window", None)]:
            rng = Random(f"v1:{lo}:{name}")
            hits = selected = 0
            for _ in range(trials):
                sham = shift_orders(rows, lo, hi, rng, radius=radius)
                leads = _unlinked(sham, deposits, hi // 1000)
                hits += bool(leads)
                selected += any(p["peer"] == meta["sender"] and p["wallet"] == meta["receiver"]
                                for p in leads)
            stats[name] = {"trials": trials, "with_any": hits, "with_control": selected}
    return result


def _orders(actions, deposits, cutoff, sender, receiver):
    rows = tm.twap_rows(actions)
    stats = {}
    _, saved = _search({}, rows, rows, set(), NoPrices(), tm.MIN_USD, stats)
    later, _ = _search(saved, [], [], {sender}, NoPrices(), tm.MIN_USD, {})
    case = [p for p, _, _, _ in later if p["other"]["user"] == receiver]
    pairs = rotation.episodes(saved["archive"], deposits, cutoff_s=cutoff)
    return {
        **stats, "raw_accounts": len({a["user"] for a in actions}),
        "actions": len(actions), "usable_orders": len(rows),
        "unique_pairs": stats["raw_pairs"] - stats["ambiguous_pairs"],
        "archived_no_prices": len(saved["archive"]), "late_matches": len(case),
        "unlinked_pairs": len(pairs), "case_durations": [p["his"]["minutes"] for p in case],
    }, pairs


def _relay_accounting(raw, anchor, recipient, cutoff):
    """On this fixture the old relay rule summed every preceding eligible
    payment again at every deposit. Use the exact same filtered receipts."""
    logs = [x for x in raw["arbitrum"] if int(x["timeStamp"], 16) <= cutoff]
    lookup = {r["transactionHash"]: int(r["timeStamp"], 16) for r in logs}
    txs = rw.transfers(logs)
    burns = rw.burns(logs, usdc=rw.USDC)
    deposits = [r for r in rw.deposits(txs, [], burns) if r["depositor"] == recipient
                and r["hl_account"] == recipient and r["route"] == rw.ROUTE_EXTENSION]
    payments = [r for r in txs if r["from"] == anchor and r["to"] == recipient
                and r["amount_usd"] >= rw.MIN_PAYMENT_USD]
    matched = rw.judge(deposits, payments, index={anchor: {"weight": 1}}, cluster={anchor})
    cumulative = sum(rw._micros(p) for d in deposits for p in payments
                     if 0 < d["block"] - p["block"] <= rw.LOOKBACK_BLOCKS)
    return {"first_relay_ts": min((lookup[r["tx_hash"]] for r in matched), default=None),
            "direct_payment_total_usd": sum(map(rw._micros, payments)) / rotation.MICRO,
            "cumulative_payment_sum_usd": cumulative / rotation.MICRO}


def _settlement(raw, control, cutoff, first, details):
    """Only retrieve nonces and selected receipts after blind candidate search."""
    anchor, wallet = control["anchor"], control["wallet"]
    ledger = raw["ledger"]
    exits = hl_ledger.exits(ledger, anchor)
    deposits = cctp_feed.parse_page(ledger, circle_flows.FORWARDER, excluded=())

    def keys(rows):
        return sorted((r["hash"], r["ts"], r["via"], round(Decimal(str(r["amount"])) * rotation.MICRO))
                      for r in rows)

    if (keys(exits) != keys(control["exits"]) or keys(deposits) != keys(control["deposits"])
            or any(d["wallet"] != wallet for d in deposits)
            or any(Decimal(r["delta"]["amount"]) != Decimal(r["delta"]["usdcValue"]) for r in ledger)):
        raise ValueError("Selected ledger events disagree with the retrieved funding window")
    iris = {r["sourceTxHash"]: r for r in raw["iris"]}
    if len(iris) != len(raw["iris"]):
        raise ValueError("Duplicate message response for a source transaction")
    fees = sum(Decimal(r["delta"]["fee"]) for r in ledger if r["delta"]["feeToken"] == "USDC")
    proof = settlement.verify({**control, "exits": sorted(exits, key=lambda r: r["time_ms"])},
                              raw["hyperevm"], raw["arbitrum"], lambda domain, tx: iris.get(tx),
                              cutoff_s=cutoff)
    payment = min((p["ts"] for p in proof["payments"]), default=None)
    return {
        **_relay_accounting(raw, anchor, wallet, cutoff),
        **{k: proof[k] for k in ("status", "ownership", "ordered_capacity_usd", "other_payment_usd", "allocated_usd",
                                 "fees_usd", "iris_queries")},
        "ledger_fees_usdc": float(fees), "messages": len(proof["withdrawals"]) + len(proof["deposits"]),
        "references": len(proof["parent_event_ids"]), "unresolved": len(proof["unresolved"]),
        "direct_payments": len(proof["payments"]), "first_payment_ts": payment,
        "seconds_before_split": first - payment if payment else None,
        **({"events": proof} if details else {}),
    }


def circle_from_exit(raw, as_of, details):
    """Replay the historical search with the recipient and its ledger initially hidden."""
    anchor = raw["meta"]["a"]
    debit, = hl_ledger.exits(raw["ledger"][:1], anchor)
    iris = {r["sourceTxHash"]: r for r in raw["iris"]}
    primary = [r for r in raw["arbitrum"]
               if r["topics"][0] == circle_flows.TOPIC_MESSAGE_RECEIVED
               or (r["topics"][0] == rw.TRANSFER and rw.pad(anchor) in r["topics"][1:])]

    def read_peers(peers):
        senders = set(map(rw.pad, peers))
        return [r for r in raw["arbitrum"]
                if r["topics"][0] == rw.DEPOSIT_FOR_BURN_V2 or (r["topics"][0] == rw.TRANSFER
                    and (r["topics"][1] in senders or r["topics"][2] == rw.pad(rw.EXTENSION)))]

    result = bridge_history.trace({**debit, "wallet": anchor}, primary, read_peers,
                                  core_events=lambda: settlement.core_events(raw["hyperevm"]),
                                  issuer=lambda domain, tx: iris.get(tx))
    row, = result["routes"]
    credits = list(hl_ledger.circle_deposits(raw["ledger"][1:], row["wallet"]))
    status = bridge_history.credit_status(row, {
        "read_at": as_of, "read_ok": True, "deposits_indexed": True,
        "circle_indexed": True, "circle_deposits": credits,
    })
    return {
        **{k: row[k] for k in ("anchor", "wallet", "ownership", "ordered_capacity_usd", "paid_usd")},
        "direct_payments": len(row["payments"]), "credit_status": status,
        "seconds_until_deposit": row["deposit"]["ts"] - row["payments"][-1]["ts"],
        "seconds_until_credit": row["credit_ts"] - row["deposit"]["ts"] if status == "credited" else None,
        "net_credit_usd": row["deposit"]["core_amount"] if status == "credited" else None,
        "references": len(row["parent_event_ids"]),
        **({"events": row} if details else {}),
    }


def _bridge(raw, as_of, details):
    def events(name):
        return [{**hyperevm._rpc_log(block, log), "timeStamp": hex(block["header"]["timestamp"])}
                for block in raw[name] for log in block.get("logs", [])]

    a = raw["meta"]["anchor"]
    debit, = hl_ledger.exits(raw["ledger"][:1], a)
    result = bridge_history.trace({**debit, "wallet": a}, events("primary"), lambda peers: events("peers"))
    row, = result["routes"]
    if row["wallet"] != raw["meta"]["credit_ledger_owner"]:
        raise ValueError("Discovered Bridge2 payee and credit ledger owner disagree")
    status = bridge_history.credit_status(row, {
        "read_at": as_of, "read_ok": True, "deposits_indexed": True,
        "bridge_deposits": hl_ledger.bridge_deposits(raw["ledger"][1:]),
    })
    return {
        **{k: row[k] for k in ("anchor", "wallet", "ownership", "ordered_capacity_usd",
                               "paid_usd", "payment_shortfall_usd")},
        "direct_payments": len(row["payments"]), "credit_status": status,
        "seconds_until_deposit": row["deposit"]["ts"] - row["payments"][-1]["ts"],
        "seconds_until_credit": row["credit_ts"] - row["deposit"]["ts"] if status == "credited" else None,
        **({"events": row} if details else {}),
    }


def _later_anchors(sample, cutoff_s):
    """Search from enrolled accounts only. Apply later rulings after ranking.

    The frozen fixtures predate all the dated enrollments. Label availability
    is a proxy for search utility, never an ownership or funding label.
    """
    known = {w for w, t in sample["joined"].items() if t <= cutoff_s}
    exits = [e for e in sample["exits"] if e["wallet"] in known and e["ts"] <= cutoff_s]
    report = rotation.find(exits, sample["deposits"], cutoff_s=cutoff_s, exclude=known)
    candidates = {r["wallet"] for r in report["findings"]}
    later = set(sample["joined"]) - known
    credits = [r for r in sample["deposits"] if r["wallet"] in later and r["ts"] <= cutoff_s]
    near = [r for r in credits if any(0 < r["ts"] - e["ts"] <= rotation.WINDOW_S for e in exits)]
    return dict(enrolled=len(known), exits=len(exits),
                exits_full_hour=report["coverage"]["deposit_overlap"]["full_hour"],
                held_out=len(later), with_deposits=len({d["wallet"] for d in credits}),
                deposits=len(credits), near_exit=len(near), leads=len(candidates),
                retrieved=len(candidates & later))


def evaluate(sample, *, shifts=True, details=False):
    meta, exits, deposits = sample["meta"], sample["exits"], sample["deposits"]
    sender, recipient, cut = meta["sender"], meta["receiver"], meta["cutoff_s"]
    anchor_dates = sample["joined"]
    case_exits = [r for r in exits if r["wallet"] == sender and
                  meta["case_exit_s"] <= r["ts"] <= meta["case_exit_s"] + rotation.WINDOW_S]
    times = sorted({r["ts"] for r in deposits if r["wallet"] == recipient
                    and meta["case_exit_s"] <= r["ts"] <= meta["case_exit_s"] + rotation.WINDOW_S})
    first, old_ts = None, None
    for t in times:
        # A one-to-one matcher is given exactly the same sender's debits
        # even when the production custody filter would lack that input.
        old = find_correlations([r for r in case_exits if r["ts"] <= t],
                                [r for r in deposits if r["ts"] <= t])
        if old_ts is None and any(f["wallet"] == recipient for f in old):
            old_ts = t
        if first is None:
            scored = rotation.find(exits, deposits, cutoff_s=t, exclude=anchor_dates)
            for rank, row in enumerate(scored["findings"], 1):
                if row["anchor"] == sender and row["wallet"] == recipient:
                    first = dict(match_ts=t, rank=rank, deposit_usd=row["deposit_usd"],
                                 other_amount_recipients=row["other_amount_recipients"],
                                 recipients=scored["coverage"]["recipients"])
                    break
    if not first:
        raise ValueError("The control was not retrieved from the frozen population")
    before = rotation.find(exits, deposits, cutoff_s=first["match_ts"] - 1, exclude=anchor_dates)
    known = {a for a, joined in anchor_dates.items() if joined <= first["match_ts"]}
    as_known = rotation.find([x for x in exits if x["wallet"] in known], deposits,
                             cutoff_s=first["match_ts"], exclude=known)
    ablated = rotation.find(exits, [d for d in deposits if d["wallet"] != recipient],
                            cutoff_s=cut, exclude=anchor_dates)
    started = time.perf_counter()
    all_rows = rotation.find(exits, deposits, cutoff_s=cut, exclude=anchor_dates)
    elapsed = time.perf_counter() - started
    control = next(r for r in all_rows["findings"] if r["wallet"] == recipient and r["anchor"] == sender)
    orders, pairs = _orders(sample["orders"], deposits, cut, sender, recipient)
    # Use only the ledgers requested by the anonymous pair screen.
    peers = {p["peer"] for p in pairs}
    research = rotation.find([r for r in exits if r["wallet"] in peers], deposits,
                             cutoff_s=cut, exclude_senders=False)
    verified = [p for p in pairs if any(
        r["wallet"] == p["wallet"] and r["anchor"] == p["peer"] and r["priority"] == "review"
        and set(p["credit_refs"]).intersection(d["hash"] for d in r["deposits"])
        for r in research["findings"])]
    episode = next(p for p in verified if p["wallet"] == recipient and p["peer"] == sender)
    # The live archive only closes on an actual observation after the window.
    # Rebuild both prefixes from raw actions, without the later third match.
    rows = tm.twap_rows(sample["orders"])
    mark = min(r["time"] for r in rows if r["time"] > episode["end_ms"] + tm.WINDOW_MS)
    prefix = _unlinked([r for r in rows if r["time"] <= mark], deposits, mark // 1000)
    previous = _unlinked([r for r in rows if r["time"] < mark], deposits, (mark - 1) // 1000)
    if not any(p["wallet"] == recipient and p["peer"] == sender for p in prefix):
        raise ValueError("pair could not be reproduced at the first venue watermark")
    orders.update(matched_funding_pairs=len(verified), requested_ledgers=len(peers),
                  first_unlinked_watermark_ms=mark, previous_watermark_pairs=len(previous),
                  seconds_before_order=episode["start_ms"] // 1000 - first["match_ts"],
                  second_window_closed_s=(episode["end_ms"] + tm.WINDOW_MS) // 1000 + 1)
    result = {
        "population": dict(exits=len(exits), deposits=len(deposits), twap_actions=len(sample["orders"])),
        "as_known": dict(anchors=len(known), leads=len(as_known["findings"])),
        "later_anchors": _later_anchors(sample, cut),
        "first_split": first, "old_matcher_ts": old_ts,
        "earlier_s": old_ts - first["match_ts"] if old_ts else None,
        "pre_credit_leads": len(before["findings"]), "without_receiver": len(ablated["findings"]),
        "leads": len(all_rows["findings"]), "residual_usd": control["residual_usd"],
        "coverage": all_rows["coverage"], "match_seconds": round(elapsed, 4),
        "orders": orders, "validated_ownership": False,
        "holdouts": {day: _orders(actions, deposits, cut, sender, recipient)[0]
                     for day, actions in sample["holdouts"].items()},
    }
    if sample.get("settlement"):
        result["settlement"] = _settlement(sample["settlement"], control, cut, first["match_ts"], details)
        result["circle_from_exit"] = circle_from_exit(sample["settlement"], meta["snapshot"], details)
    if sample.get("bridge2"):
        result["bridge2"] = _bridge(sample["bridge2"], meta["snapshot"], details)
    if shifts:
        start = max(min(d["ts"] for d in deposits if d["via"] == via) for via in rotation.DEPOSIT_ROUTES)
        counts = {}
        for day, rows in shifted(case_exits, start, cut):
            outcome = rotation.find(rows, deposits, cutoff_s=cut, exclude=anchor_dates)
            counts[day] = [{"other_amount_recipients": row["other_amount_recipients"],
                            "exits": len(row["exits"]), "deposits": len(row["deposits"]),
                            "elapsed_s": row["elapsed_s"], "interleaved": row["interleaved"]}
                           for row in outcome["findings"]]
        result["day_shifts"] = {"runs": len(counts), "with_matches": {d: n for d, n in counts.items() if n}}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-shifts", action="store_true")
    parser.add_argument("--details", action="store_true", help="include each bridge and payment reference")
    parser.add_argument("--schedule-trials", type=int, default=0, metavar="N",
                        help="also run N deterministic schedule shifts per time scale and venue window")
    args = parser.parse_args(argv)
    sample = load_sample()
    result = evaluate(sample, shifts=not args.skip_shifts, details=args.details)
    if args.schedule_trials > 0:
        result["order_controls"] = schedule_controls(sample, args.schedule_trials)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
