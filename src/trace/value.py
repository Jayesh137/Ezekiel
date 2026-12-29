"""Time-ordered, proportional attribution of observed transfer value.

Only a measured intermediary can forward a balance. Track token units and
remaining dollar basis separately so repricing cannot create principal. The
estimate is conditional on the observed history (opening inventory, trades
and off-chain movements may be missing). It ranks investigations only.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import groupby

MAX_DEPTH = 4
MAX_LOTS = 24


def _low(a) -> str:
    return str(a or "").strip().lower()


def _positive(raw):
    try:
        n = float(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def _asset(e):
    chain = _low(e.get("chain"))
    contract = _low(e.get("token_address"))
    if not chain:
        return None
    if chain == "hyperliquid":
        return (chain, e["asset"]) if e.get("asset") else None
    if e.get("kind") in ("native", "internal"):
        return chain, "native"
    if contract:
        return chain, contract
    # The original minimal edge format had no kind or contract. A modern
    # ERC20 row missing its contract is never fungible with a named asset.
    if not e.get("kind"):
        return chain, e.get("asset") or "legacy"
    return None


@dataclass(slots=True)
class Lot:
    units: float
    basis: float
    path: tuple
    visited: tuple


@dataclass(slots=True)
class Balance:
    units: float = 0.0
    lots: list[Lot] = field(default_factory=list)

    def credit(self, units, lots, stats):
        self.units += units
        self.lots.extend(lots)
        if len(self.lots) > MAX_LOTS:
            # Keep the dropped units in the denominator as unattributed.
            self.lots.sort(key=lambda lot: -lot.basis)
            stats["paths_trimmed"] += len(self.lots) - MAX_LOTS
            del self.lots[MAX_LOTS:]

    def debit(self, spent):
        if spent >= self.units:
            self.units = 0.0
            self.lots.clear()
        elif spent > 0:
            remaining = (self.units - spent) / self.units
            self.units -= spent
            for lot in self.lots:
                lot.units *= remaining
                lot.basis *= remaining


def _time(e):
    try:
        return (int(e.get("time_ms") or int(e.get("ts") or 0) * 1000),
                int(e.get("block") or 0))
    except (ValueError, TypeError, OverflowError):
        return 0, 0


def _hop(e):
    return {k: e[k] for k in ("id", "src", "dst", "ts", "time_ms", "block", "chain",
                               "asset", "token_address", "tx_hash", "amount_usd", "block_hash",
                               "transaction_index", "log_index") if k in e}


def event_version(e):
    """Columns which affect direction, causality, amount or the published path."""
    return (_low(e.get("src")), _low(e.get("dst")), _time(e), _asset(e),
            _low(e.get("tx_hash")), e.get("kind"), "amount" in e,
            _positive(e.get("amount")), _positive(e.get("amount_usd")), e.get("raw_value"),
            e.get("transaction_index"), e.get("log_index"), _low(e.get("block_hash")))


def reconcile(edges):
    """Do not pick a version by read order or spend a possibly disputed balance."""
    seen, anonymous, conflicts, uncertain = {}, [], set(), set()
    duplicates = removed = 0
    for e in edges or ():
        if e.get("spam"):
            continue
        key = e.get("id")
        if not key:
            # A missing key is not an event shared by every transaction.
            if e.get("removed"):
                removed += 1
                uncertain.update((_low(e.get("src")), _low(e.get("dst"))))
            else:
                anonymous.append(e)
            continue
        old = seen.get(key)
        if old is None:
            seen[key] = e
        if e.get("removed") or key in conflicts or (old and event_version(e) != event_version(old)):
            removed += int(bool(e.get("removed")))
            conflicts.add(key)
            for row in (e, seen[key]):
                uncertain.update((_low(row.get("src")), _low(row.get("dst"))))
        elif old:
            duplicates += 1
    uncertain.discard("")
    stats = {"conflicts": len(conflicts), "duplicates": duplicates, "removed": removed,
             "unidentified": len(anonymous), "uncertain_endpoints": len(uncertain)}
    return [e for k, e in seen.items() if k not in conflicts] + anonymous, uncertain, stats


def _events(edges, boundaries, upstream, stats):
    events = []
    for e in edges or ():
        src, dst = _low(e.get("src")), _low(e.get("dst"))
        if not src or not dst or src == dst:
            continue
        if e.get("kind") in ("vaultDeposit", "vaultWithdraw"):
            boundaries.add(dst if e["kind"] == "vaultDeposit" else src)
        if upstream:
            src, dst = dst, src
        when = _time(e)
        if when[0] <= 0:
            stats["undated"] += 1
        usd = _positive(e.get("amount_usd"))
        units = _positive(e.get("amount")) if "amount" in e else usd
        asset = _asset(e)
        if not asset:
            stats["missing_asset"] += 1
        events.append((when, src, dst, asset, units, usd, e))
    # File order cannot decide which payments consume a balance.
    events.sort(key=lambda x: (x[0], x[1], x[2], str(x[6].get("id") or "")), reverse=upstream)
    return events


def _block_batches(group, upstream, stats):
    """Use only observed positions. Keep unresolved simultaneous spends together."""
    if len(group) == 1 or group[0][-1].get("kind") != "erc20":
        return [group]
    hashes, tx_to_pos, pos_to_tx, logs = set(), {}, {}, {}
    for item in group:
        row = item[-1]
        tx = _low(row.get("tx_hash"))
        if len(tx) != 66 or not tx.startswith("0x") or row.get("kind") != "erc20":
            return [group]
        if row.get("block_hash"):
            hashes.add(_low(row["block_hash"]))
        pos, index = row.get("transaction_index"), row.get("log_index")
        if pos is not None:
            if (type(pos) is not int or pos < 0 or tx_to_pos.setdefault(tx, pos) != pos
                    or pos_to_tx.setdefault(pos, tx) != tx):
                return [group]
        if index is not None:
            if type(index) is not int or index < 0 or index in logs:
                return [group]
            logs[index] = item
    if len(hashes) > 1:
        return [group]
    # EVM log positions are block-wide. Neither an interleaved transaction
    # nor transaction positions contradicting log order can be canonical.
    ordered = [logs[k] for k in sorted(logs)]
    txs = [tx for tx, _ in groupby(_low(r[-1]["tx_hash"]) for r in ordered)]
    positions = [tx_to_pos[tx] for tx in txs if tx in tx_to_pos]
    if len(set(txs)) != len(txs) or positions != sorted(positions):
        return [group]
    if len(ordered) == len(group):
        stats["ordered_logs"] += len(group)
        return [[item] for item in (reversed(ordered) if upstream else ordered)]
    # A transaction index orders different transactions, never its own legs.
    batches = defaultdict(list)
    for item in group:
        pos = tx_to_pos.get(_low(item[-1]["tx_hash"]))
        if pos is None:
            return [group]
        batches[pos].append(item)
    if len(batches) > 1:
        stats["ordered_transactions"] += len(batches)
    return [batches[k] for k in sorted(batches, reverse=upstream)]


def _batches(events, upstream, stats):
    for _, simultaneous in groupby(events, key=lambda item: item[0][0]):
        same_time = list(simultaneous)
        if len(same_time) == 1:
            yield same_time
            continue
        # Only observations of the same asset can affect its balance. An
        # unrelated chain or token with missing indexes cannot erase its order.
        assets = defaultdict(list)
        for item in same_time:
            assets[item[3]].append(item)
        for items in assets.values():
            if any(item[0][1] <= 0 for item in items):
                yield items
                continue
            for _, block in groupby(items, key=lambda item: item[0][1]):
                yield from _block_batches(list(block), upstream, stats)


def his_money(edges, *, seeds, boundaries, upstream=False, diagnostics=None, reconciled=False) -> dict[str, dict]:
    """Return attributed inflow, lifetime share and the largest supporting path.

    Upstream uses the same allocation in reverse chronological order. A path
    always lists the original transfers in forward order. Results across
    different depths overlap and must never be summed as independent funds.
    """
    seeds = {_low(s) for s in seeds}
    boundaries = {_low(b) for b in boundaries} - seeds
    stats = dict(duplicates=0, undated=0, missing_asset=0, paths_trimmed=0,
                 cycle_stops=0, depth_stops=0, unknown_debits=0, ordered_logs=0, ordered_transactions=0)
    if not reconciled:
        edges, uncertain, coverage = reconcile(edges)
        stats.update(coverage)
        boundaries.update(uncertain - seeds)
    events = _events(edges, boundaries, upstream, stats)
    balances = defaultdict(Balance)
    total = defaultdict(float)
    result = {}

    def record(dst, src, basis, path, unpriced=False):
        row = result.setdefault(dst, {"in_usd": 0.0, "depth": len(path), "unvalued": 0,
                                      "parents": {}, "path": [], "path_usd": 0.0})
        row["unvalued"] += int(unpriced)
        row["depth"] = min(row["depth"], len(path))
        row["in_usd"] += basis
        parents = row["parents"]
        parents[src] = parents.get(src, 0.0) + basis
        if basis > row["path_usd"] or not row["path"]:
            row["path"] = list(reversed(path)) if upstream else list(path)
            row["path_usd"] = basis
        if upstream and basis > 0:
            # The same source can pay an anchor directly and through relays.
            # Never classify the sum by the minimum of those hop counts.
            bucket = "direct" if len(path) == 1 else "indirect"
            part = row.setdefault(bucket, {"in_usd": 0.0, "path_usd": 0.0})
            part["in_usd"] += basis
            if basis > part["path_usd"]:
                part.update(path=list(reversed(path)), path_usd=basis, depth=len(path))
            if len(path) == 2:
                # The payment on this path consumed positive basis in the
                # right asset and occurred after this source funded it.
                sources = result[src].setdefault("sources", {})
                sources[dst] = sources.get(dst, 0) + basis

    for group in _batches(events, upstream, stats):
        when = group[0][0]
        spent = defaultdict(float)
        for _, src, _, asset, units, _, _ in group:
            if asset and src not in seeds and src not in boundaries:
                if units is None:
                    stats["unknown_debits"] += 1
                spent[src, asset] += units if units is not None else math.inf
        credits = []
        for _, src, dst, asset, units, usd, e in group:
            if dst in seeds:
                continue
            total[dst] += usd or 0.0
            forward = asset and units and when[0] > 0 and dst not in boundaries
            lots = []
            if src in seeds:
                path = (_hop(e),)
                record(dst, src, usd or 0.0, path, e.get("amount_usd") is None)
                if forward and usd:
                    lots.append(Lot(units, usd, path, (src, dst)))
            elif asset and src not in boundaries and when[0] > 0 and units:
                balance = balances.get((src, asset))
                if balance and balance.lots:
                    available = max(balance.units, spent[src, asset])
                    for lot in balance.lots:
                        if dst in lot.visited:
                            stats["cycle_stops"] += 1
                            continue
                        portion = lot.units / available
                        basis = min(lot.basis * units / available, (usd or 0.0) * portion)
                        if portion <= 0:
                            continue
                        path = (*lot.path, _hop(e))
                        if basis:
                            record(dst, src, basis, path)
                            if forward and len(path) < MAX_DEPTH:
                                lots.append(Lot(units * portion, basis, path, (*lot.visited, dst)))
                            elif forward:
                                stats["depth_stops"] += 1
                        elif e.get("amount_usd") is None:
                            record(dst, src, 0.0, path, True)
                            break
            if forward:
                credits.append(((dst, asset), units, lots))
        for key, amount in spent.items():
            if key in balances:
                balances[key].debit(amount)
        for key, units, lots in credits:
            balances[key].credit(units, lots, stats)

    for addr, row in result.items():
        row["share"] = round(min(1.0, row["in_usd"] / total[addr]), 4) if total[addr] else 0.0
        row["in_usd"] = round(row["in_usd"], 2)
        row["path_usd"] = round(row["path_usd"], 2)
        for key in ("direct", "indirect"):
            if key in row:
                for field_name in ("in_usd", "path_usd"):
                    row[key][field_name] = round(row[key][field_name], 2)
        row["parents"] = sorted(row["parents"], key=lambda a: (-row["parents"][a], a))[:3]
    if diagnostics is not None:
        diagnostics.update(stats)
    return result
