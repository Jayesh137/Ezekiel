"""Reconcile exact economic routes before asking which unknown account received funds.

This module never infers ownership from amount or timing. A decoded destination
is a route endpoint; only operator-configured cluster members are trusted selves.
"""

import hashlib
import json
import math
import re

from src.boundary import bridge2
from src.boundary.bridge2 import MAX_CREDIT_DELAY_S, usdc
from src.chain.events import failed_or_removed
from src.route_binding import bound_decode

# A near return is a competing explanation. Only a transaction-level
# witness can consume a ledger credit or resolve a payment to the cluster.
ROUNDTRIP_WINDOW_S = 45 * 86400
ROUNDTRIP_TOLERANCE = 0.02


def positive_number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def event_identity(record: dict) -> str:
    if record.get("id"):
        return str(record["id"])
    raw = json.dumps(record, sort_keys=True, default=str, separators=(",", ":"))
    return "transfer:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _deposit_credits(ledger):
    """Identical reads collapse. Inconsistent observations cannot settle anything."""
    by_ref, observations = {}, set()
    for entry in ledger or ():
        delta = entry.get("delta") if isinstance(entry, dict) else None
        if not isinstance(delta, dict) or delta.get("type") != "deposit":
            continue
        ref = str(entry.get("hash") or "").lower()
        ts, amount = positive_number(entry.get("time")), usdc(delta.get("usdc"), ledger=True)
        reading = (int(ts) // 1000, amount, ref) if ts and amount else None
        if reading:
            observations.add(reading)
        if bridge2.transaction_reference(ref) and by_ref.setdefault(ref, reading) != reading:
            by_ref[ref] = None
    return by_ref, sorted(observations)


def _bridge_payments(clean, conflicted, owner):
    """A Bridge2 credit names its transaction. Do not infer the payer from its size."""
    payments = {}
    for identity, row in clean:
        if (row.get("chain") != "arbitrum" or row.get("kind") != "erc20"
                or str(row.get("dst")).lower() != bridge2.BRIDGE
                or str(row.get("token_address")).lower() != bridge2.USDC):
            continue
        ref = str(row.get("tx_hash") or "").lower()
        if (ref in payments or identity in conflicted or str(row.get("src")).lower() != owner
                or failed_or_removed(row) or row.get("is_error")):
            payments[ref] = None
        else:
            payments[ref] = (identity, usdc(row.get("amount")))
    return payments


def _withdrawal(index, delta, ref, owner, amount, ts):
    """A nonce may recur across accounts. Check all available event fields."""
    nonce = delta.get("nonce")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(nonce)) or int(nonce) >= 2**64:
        return None
    saved = (index or {}).get(str(nonce))
    if not isinstance(saved, dict):
        return None
    rows = saved.get("observations", [saved])
    value = usdc(amount, ledger=True)
    if not isinstance(rows, list) or value is None:
        return None
    matches = []
    for row in rows:
        if (not isinstance(row, dict) or not row.get("destination") or failed_or_removed(row)
                or str(row.get("nonce", nonce)) != str(nonce)
                or (bridge2.transaction_reference(ref) or "observations" in saved)
                and not all(row.get(k) for k in ("user", "tx_hash", "usd", "ts"))
                or "tx_hash" in row and str(row["tx_hash"]).lower() != ref
                or owner and "user" in row and str(row["user"]).lower() != owner
                or "usd" in row and usdc(row["usd"]) != value
                or "ts" in row and (not positive_number(row["ts"])
                                     or abs(float(row["ts"]) - ts) > bridge2.LEDGER_LAG_S)):
            continue
        matches.append(row)
    return matches[0] if len(matches) == 1 else None


def reconcile_movements(records: list[dict], ledger: list[dict], cluster: set[str],
                        bridge_decodes: dict, min_amount: float = 0,
                        withdrawal_destinations: dict | None = None, *, ledger_owner: str = "") -> dict:
    """Recover exact credits and withdrawals. Keep possible returns as competing evidence."""
    ledger_owner = ledger_owner.lower()
    cluster = {str(wallet).lower() for wallet in cluster if wallet}
    movements, seen, clean, conflicted = [], {}, [], set()
    coverage = {"unpriced_or_invalid": 0, "ignored_spam": 0, "bridge_credit_pairs": 0,
                "possible_returns": 0, "exact_withdrawal_pairs": 0, "basis": "stored_observations_only"}
    for row in records or []:
        if not isinstance(row, dict):
            continue
        if row.get("spam"):
            coverage["ignored_spam"] += 1
            continue
        identity = event_identity(row)
        if identity in seen:
            if row != seen[identity]:
                conflicted.add(identity)
            continue
        seen[identity] = row
        clean.append((identity, row))
    credits, deposits = _deposit_credits(ledger)
    payments = _bridge_payments(clean, conflicted, ledger_owner)
    coverage["conflicting_records"] = len(conflicted)

    exact_payouts = {}
    for identity, row in clean:
        reference = row.get("withdrawal_hash") or row.get("hl_withdrawal_hash")
        if reference:
            exact_payouts.setdefault(str(reference).lower(), []).append((identity, row))
    ledger_seen = set()
    for entry in ledger or []:
        if not isinstance(entry, dict):
            continue
        delta = entry.get("delta") or {}
        if not isinstance(delta, dict) or delta.get("type") != "withdraw":
            continue
        ref = str(entry.get("hash") or "").lower()
        if not ref or ref in ledger_seen:
            continue
        ledger_seen.add(ref)
        amount = positive_number(delta.get("usdc"))
        ts = positive_number(entry.get("time"))
        if amount is None or ts is None:
            coverage["unpriced_or_invalid"] += 1
            continue
        pairs = exact_payouts.get(ref, [])
        destinations = {str(row.get("dst") or "").lower() for _, row in pairs}
        owner = str(delta.get("user") or ledger_owner).lower()
        exact = _withdrawal(withdrawal_destinations, delta, ref, owner, delta.get("usdc"), int(ts) // 1000)
        if exact:
            destinations.add(str(exact.get("destination")).lower())
        if delta.get("destination"):
            destinations.add(str(delta["destination"]).lower())
        conflict = len(destinations) > 1
        destination = next(iter(destinations)) if len(destinations) == 1 else None
        resolved = bool(destination and destination in cluster and not conflict)
        if resolved:
            coverage["exact_withdrawal_pairs"] += 1
        movements.append({"id": f"hl-withdraw:{ref}", "ref": ref, "source": "hl_withdraw",
                          "source_wallet": owner or (exact or {}).get("user") or "",
                          "destination": destination or None, "amount": amount,
                          "ts": int(ts) // 1000, "event_ids": [f"hl:{ref}", *[p[0] for p in pairs]],
                          "resolution": ("conflicting_payouts" if conflict else
                                         "withdrawal_to_cluster" if resolved else "unresolved"),
                          "route_resolved": resolved, "known_self": resolved})

    for identity, row in clean:
        source = str(row.get("src") or "").lower()
        if source not in cluster:
            continue
        destination = str(row.get("dst") or "").lower()
        amount, ts = positive_number(row.get("amount_usd")), positive_number(row.get("ts"))
        if amount is None or ts is None:
            coverage["unpriced_or_invalid"] += 1
            continue
        ref = str(row.get("tx_hash") or "").lower()
        decoded = bound_decode(row)
        resolution, endpoint = "unresolved", destination or None
        credit = credits.get(ref)
        paired = bool(credit and source == ledger_owner and not decoded
                      and payments.get(ref) == (identity, credit[1])
                      and 0 <= credit[0] - int(ts) <= MAX_CREDIT_DELAY_S)
        if destination in cluster:
            resolution = "cluster_internal"
        elif paired:
            resolution, endpoint = "bridge_to_cluster", source
            coverage["bridge_credit_pairs"] += 1
        elif decoded and not decoded.get("heuristic") and not decoded.get("error"):
            recipient = str(decoded.get("hl_account") or decoded.get("recipient") or "").lower()
            if recipient in cluster:
                resolution, endpoint = "bridge_to_cluster", recipient
            elif decoded.get("hl_account") and re.fullmatch(r"0x[0-9a-f]{40}", recipient):
                resolution, endpoint = "bridge_to_account", recipient
        movements.append({"id": identity, "ref": ref, "source": "l1_outbound",
                          "source_wallet": source, "destination": endpoint,
                          "immediate_destination": destination, "chain": row.get("chain"),
                          "amount": amount, "ts": int(ts),
                          "event_ids": [identity, f"hl:{ref}"] if paired else [identity],
                          **({"return_deposit_ts": credit[0], "return_deposit_ref": ref} if paired else {}),
                          "resolution": resolution, "route_resolved": resolution != "unresolved",
                          "known_self": resolution in {"cluster_internal", "bridge_to_cluster"},
                          "decoded_route": decoded or None})

    confirmed = {m["return_deposit_ref"] for m in movements if m.get("return_deposit_ref")}
    for mv in movements:
        if mv["route_resolved"] or mv["source"] != "l1_outbound":
            continue
        for ts, amount, ref in deposits:
            if ts > mv["ts"] + ROUNDTRIP_WINDOW_S:
                break
            if ts <= mv["ts"] or abs(float(amount) - mv["amount"]) > ROUNDTRIP_TOLERANCE * mv["amount"]:
                continue
            mv["possible_return"] = {"ts": ts, "ref": ref or None, "amount": float(amount),
                                     "basis": "similar_amount_only"}
            if ref in confirmed and credits.get(ref) == (ts, amount, ref):
                mv["possible_return"]["observed_payer"] = ledger_owner
            coverage["possible_returns"] += 1
            break

    movements.sort(key=lambda item: (item["ts"], item["id"]))
    resolved = [row for row in movements if row["route_resolved"]]
    unresolved = [row for row in movements if not row["route_resolved"] and row["amount"] >= min_amount]
    return {"movements": movements, "resolved": resolved, "unresolved_exits": unresolved,
            "coverage": coverage,
            "totals": {"route_resolved_usd": round(sum(row["amount"] for row in resolved), 2),
                       "unresolved_exit_usd": round(sum(row["amount"] for row in unresolved), 2),
                       "note": "Gross observed movements, not distinct capital or ownership proof."}}
