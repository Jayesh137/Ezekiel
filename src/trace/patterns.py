# src/trace/patterns.py
"""Shapes in the flow that name a relationship. Pure functions only.

* A **hub** (exchange hot wallet, distributor, bridge account) is boundary, not
  a wallet: walking it learns nothing about him.
* A **deposit address inside Hyperliquid**: exchanges give each customer a
  HyperCore address that forwards every deposit, whole and within seconds, to
  one hub. Found 2026-10-04: `0x4aecac3b…` received 140,777 UENA from
  `0xf078969e…` and forwarded the identical amount 11 seconds later to
  `0x1f6093d3…`. This is evidence of forwarding. Multiple people can pay a
  customer, a broker or a service using one destination.
* A **shared quiet payee**: two wallets paying the same quiet wallet within days
  of each other. `0x793a3e8a…` and `0xf078969e…` both funded `0x734c9213…`
  (5 transactions in its life) within two hours on 2025-09-20; nothing scored it.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation

from src.ledger_analyzer import counterparty_spread, hl_service_reason

HUB_DEGREE = 25          # matches ledger_analyzer / transfer_graph service fan degree
SATURATED_ROWS = 2000    # a full first ledger page: far busier than any person
FORWARD_WINDOW_S = 600   # an exchange sweeps a deposit address in seconds
PAYEE_WINDOW_S = 7 * 86400
MIN_LINK_EDGE_USD = 100.0
# A single-purpose wallet is paid by a handful of hands. 0x734c9213 had two;
# 0x160f6ef9, a busy personal wallet the first production dry run linked
# fourteen strangers through, had dozens.
MAX_PAYEE_SENDERS = 4
ZERO = "0x0000000000000000000000000000000000000000"

_MOVES = ("send", "spotTransfer")


def _low(a) -> str:
    return (a or "").strip().lower()


def is_hub(ledger, address: str) -> bool:
    """Whether this HL account's own ledger shows a service, not a person."""
    rows = [r for r in ledger or [] if isinstance(r, dict)]
    if len(rows) >= SATURATED_ROWS:
        return True
    out_degree, in_degree = counterparty_spread(rows, address)
    return hl_service_reason(out_degree, in_degree, HUB_DEGREE, HUB_DEGREE) is not None


def history_shape(edges, address):
    """Re-evaluate the whole retained ledger across cursor boundaries."""
    ledger = [{"time": e.get("time_ms") or e["ts"] * 1000,
               "delta": {"type": e.get("kind"), "user": e["src"], "destination": e["dst"],
                         "token": e.get("asset"), "amount": e.get("amount")}}
              for e in edges if e.get("kind") in (*_MOVES, "internalTransfer")]
    if is_hub(ledger, address):
        return True, None
    if any(r["delta"]["type"] == "internalTransfer" for r in ledger):
        return False, None
    return False, deposit_hub(ledger, address)


def deposit_hub(ledger, address: str, *, window_s: int = FORWARD_WINDOW_S) -> str | None:
    """The hub this address forwards every deposit to, or None.

    Every inbound move must leave again whole — same token, same amount — to one
    destination within `window_s`. A partial forward, a slow one, or a second
    destination is a wallet that spends, not a deposit address.
    """
    me = _low(address)
    ins, outs = [], []
    for row in ledger or []:
        delta = (row or {}).get("delta") or {}
        if delta.get("type") not in _MOVES:
            continue
        try:
            amount = float(delta.get("amount"))
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(amount) or amount <= 0:
            return None
        src, dst = _low(delta.get("user")), _low(delta.get("destination"))
        item = (int(row.get("time") or 0), str(delta.get("token") or "USDC"),
                str(delta.get("amount")), src, dst)
        if dst == me and src != me:
            ins.append(item)
        elif src == me and dst != me:
            outs.append(item)
    if not ins or not outs:
        return None
    hubs = {o[4] for o in outs}
    if len(hubs) != 1:
        return None
    used = set()
    for t_in, token, amount, _src, _dst in sorted(ins):
        match = next((i for i, o in enumerate(outs)
                      if i not in used and o[1] == token and o[2] == amount
                      and 0 < o[0] - t_in <= window_s * 1000), None)
        if match is None:
            return None
        used.add(match)
    if len(used) != len(outs):
        return None
    return hubs.pop()


def forwarding_review(edges, address):
    """Multiple whole-token sweeps with only sub-threshold USDC left over.

    This stops propagation. It cannot confer a deposit role or a vote.
    A separate spend, an unsupported residual or an ambiguous match cancels it.
    """
    if len(edges) < 7 or len(edges) >= SATURATED_ROWS:
        return None
    me = _low(address)
    pending, seen, pairs = {}, set(), []
    destination = None
    for edge in sorted(edges, key=lambda e: (e.get("time_ms") or 0, e.get("tx_hash") or "")):
        tx = _low(edge.get("tx_hash"))
        ts = edge.get("time_ms")
        if (edge.get("chain") != "hyperliquid" or edge.get("kind") not in _MOVES
                or edge.get("removed") or edge.get("spam") or type(ts) is not int or ts <= 0
                or tx in seen or not re.fullmatch("0x[0-9a-f]{64}", tx) or not int(tx, 16)):
            return None
        seen.add(tx)
        try:
            units = Decimal(str(edge.get("token_quantity", edge.get("amount"))))
            value = Decimal(str(edge.get("amount_usd")))
        except InvalidOperation:
            return None
        if (not units.is_finite() or not value.is_finite() or units <= 0 or value <= 0
                or units >= 10**18 or value >= 10**18):
            return None
        src, dst, asset = _low(edge.get("src")), _low(edge.get("dst")), edge.get("asset")
        if not asset or not src or not dst or src == dst or ZERO in (src, dst):
            return None
        key = (asset, units)
        if dst == me:
            if key in pending:
                return None
            pending[key] = (src, tx, ts, value)
            continue
        if src != me or (destination and destination != dst) or key not in pending:
            return None
        destination = dst
        sender, payment, start, usd = pending.pop(key)
        if sender == dst or not 0 < ts - start <= FORWARD_WINDOW_S * 1000:
            return None
        pairs.append({"sender": sender, "asset": asset, "quantity": str(units), "payment": payment,
                      "forward": tx, "received_ms": start, "forwarded_ms": ts, "usd": float(usd)})
    if (not pending or len(pairs) < 3 or len({(p["asset"], p["quantity"]) for p in pairs}) < 2
            or sum(p["usd"] >= MIN_LINK_EDGE_USD for p in pairs) < 2):
        return None
    residual = Decimal()
    for (asset, units), (sender, _, _, usd) in pending.items():
        if asset != "USDC" or units != usd or sender == destination:
            return None
        residual += units
    if residual >= MIN_LINK_EDGE_USD:
        return None
    return {"address": me, "destination": destination, "matched": len(pairs),
            "matched_usd": round(sum(p["usd"] for p in pairs), 2),
            "unmatched_usd": float(residual), "unmatched_refs": [p[1] for p in pending.values()][:10],
            "unmatched_count": len(pending), "examples": pairs[-10:], "research_only": True,
            "reason": "Repeated forwards to one destination. Custody and control are unverified."}


def shared_hl_deposits(edges, registry, cluster, boundaries):
    """One material HyperCore sender per observed forwarding address.

    Payments on other chains, vault actions, services and dust are excluded.
    A missing or partial reading cannot establish exclusive forwarding.
    """
    grouped = {}
    for e in edges:
        if e.get("chain") != "hyperliquid" or e.get("kind") not in _MOVES:
            continue
        addr = e["dst"]
        hl = registry.get(addr, {}).get("hl") or {}
        if (not hl.get("deposit_hub") or not hl.get("read_ok") or hl.get("incomplete")
                or hl.get("hub") or e["src"] in boundaries or e["src"] in {hl["deposit_hub"], ZERO}):
            continue
        usd = e.get("amount_usd")
        if not usd or not math.isfinite(usd) or usd < MIN_LINK_EDGE_USD or not e.get("tx_hash"):
            continue
        grouped.setdefault(addr, []).append(e)
    for addr, rows in sorted(grouped.items()):
        paid = [r for r in rows if r["src"] in cluster]
        if not paid or len({r["src"] for r in rows}) > MAX_PAYEE_SENDERS:
            continue
        total = round(sum(r["amount_usd"] for r in paid), 2)
        for sender in sorted({r["src"] for r in rows} - cluster):
            transfers = [r for r in rows if r["src"] == sender]
            recent = max(transfers, key=lambda r: r["ts"])
            nearest = min(paid, key=lambda r: abs(r["ts"] - recent["ts"]))
            yield {"kind": "shared_hl_deposit", "wallet": sender, "via": addr,
                   "hub": registry[addr]["hl"]["deposit_hub"], "cluster_usd": total,
                   "outsider_usd": round(sum(r["amount_usd"] for r in transfers), 2),
                   "anchor": nearest["src"], "anchor_tx_hash": nearest["tx_hash"],
                   "anchor_ts": nearest["ts"], "ts": recent["ts"], "tx_hash": recent["tx_hash"]}


def shared_payees(edges, *, cluster, quiet, boundaries=(), window_s: int = PAYEE_WINDOW_S,
                  min_edge_usd: float = MIN_LINK_EDGE_USD,
                  max_senders: int = MAX_PAYEE_SENDERS) -> list[dict]:
    """Outsiders who paid a quiet wallet within `window_s` of one of his paying it.

    `quiet` holds payees MEASURED quiet (rule 9: unmeasured is never quiet); a
    deposit address belongs to `linkage`, so callers keep those out. Unvalued
    and dust edges link nobody, a payee with more than `max_senders` distinct
    senders is not single-purpose, and a boundary (exchange, contract, mint
    address) sending is not a person choosing to pay it.
    """
    cluster = {_low(c) for c in cluster}
    boundaries = {_low(b) for b in boundaries} | {ZERO}
    quiet = {_low(q) for q in quiet} - cluster
    by_payee: dict[str, list[tuple[int, str, float]]] = {}
    for e in edges or []:
        dst, src = _low(e.get("dst")), _low(e.get("src"))
        usd = e.get("amount_usd")
        if dst not in quiet or not src or src == dst or usd is None:
            continue
        if float(usd) < min_edge_usd:
            continue
        by_payee.setdefault(dst, []).append((int(e.get("ts") or 0), src, float(usd)))

    links = []
    for payee, rows in sorted(by_payee.items()):
        his = [(ts, usd) for ts, src, usd in rows if src in cluster]
        if not his or len({src for _, src, _ in rows}) > max_senders:
            continue
        outsiders: dict[str, dict] = {}
        for ts, src, usd in rows:
            if src in cluster or src in boundaries:
                continue
            gap = min(abs(ts - t) for t, _ in his)
            row = outsiders.setdefault(src, {"usd": 0.0, "gap": gap})
            row["usd"] += usd
            row["gap"] = min(row["gap"], gap)
        for wallet, row in sorted(outsiders.items()):
            if row["gap"] > window_s:
                continue
            links.append({"wallet": wallet, "via": payee,
                          "outsider_usd": round(row["usd"], 2),
                          "cluster_usd": round(sum(u for _, u in his), 2),
                          "gap_hours": round(row["gap"] / 3600, 2)})
    return links


L1_FORWARD_WINDOW_S = 24 * 3600
L1_FORWARD_RATIO = 0.95


def l1_deposit_hot(edges, address: str, *, hot, window_s: int = L1_FORWARD_WINDOW_S,
                   ratio: float = L1_FORWARD_RATIO) -> str | None:
    """The exchange hot wallet an L1 address forwards every deposit to, or None.

    Judged deposit by deposit: each valued inflow must be swept on to one hot
    wallet within `window_s` of arriving, nearly all value must leave there, and
    nothing material may go anywhere else. `chain.labels.infer_deposit_addresses`
    measures from the first inflow to the largest forward instead, which calls a
    deposit address used for weeks a wallet (0x841b9e4f, his, 2023).
    """
    me = _low(address)
    hot = {_low(h) for h in hot}
    ins, outs = [], []
    for e in edges or []:
        usd = e.get("amount_usd")
        if usd is None or float(usd) < MIN_LINK_EDGE_USD:
            continue
        src, dst = _low(e.get("src")), _low(e.get("dst"))
        if dst == me and src != me:
            ins.append((int(e.get("ts") or 0), float(usd)))
        elif src == me and dst != me:
            outs.append((int(e.get("ts") or 0), float(usd), dst))
    if not ins or not outs:
        return None
    total_in = sum(u for _, u in ins)
    to_hot = [o for o in outs if o[2] in hot]
    hubs = {o[2] for o in to_hot}
    if len(hubs) != 1 or sum(o[1] for o in to_hot) / total_in < ratio:
        return None
    if sum(o[1] for o in outs if o[2] not in hot) / total_in > 1 - ratio:
        return None
    sweeps = sorted(o[0] for o in to_hot)
    for t_in, _usd in ins:
        if not any(0 <= t - t_in <= window_s for t in sweeps):
            return None
    return hubs.pop()
