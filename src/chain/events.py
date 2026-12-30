"""Identities for explorer transfer rows, including unindexed ERC-20 feeds.

An Etherscan tokentx response can omit logIndex. transactionIndex identifies
the whole transaction. A payload match can then establish only a lower bound
of one occurrence, never an event position or the number of identical logs.
"""

import hashlib


def position(value) -> int | None:
    value = str(value).strip().lower() if value is not None else ""
    if not value:
        return None
    if len(value) > 18 or "_" in value or value[0] in "-+":
        return None
    try:
        index = int(value, 16 if value.startswith("0x") else 10)
    except ValueError:
        return None
    return index if index >= 0 else None


def stored_log_index(rec: dict) -> int | None:
    if rec.get("kind") != "erc20":
        return None
    if "log_index" in rec:
        return position(rec["log_index"])
    # Before log_index was persisted, a real nonzero log was recorded
    # in the ID. The :0 suffix was also the fallback for an absent log.
    prefix = f'{rec.get("chain")}:{rec.get("tx_hash")}:erc20:'
    key = str(rec.get("id") or "")
    if key.startswith(prefix):
        return position(key[len(prefix):]) or None
    return None


def failed_or_removed(row: dict) -> bool:
    # Empty receipt status is common on older rows and means unknown.
    return (str(row.get("isError", "")).lower() in ("1", "true", "0x1")
            or str(row.get("removed", "")).lower() in ("1", "true", "0x1")
            or str(row.get("txreceipt_status", "")).lower() in ("0", "false", "0x0"))


def _digest(contract, src, dst, units) -> str:
    fields = (contract, src, dst, units)
    payload = "\0".join(str(v or "").lower() for v in fields)
    return hashlib.blake2b(payload.encode(), digest_size=16).hexdigest()


def unindexed_id(rec: dict) -> str:
    # Raw integer units remain exact even for amounts beyond float precision.
    key = _digest(rec["token_address"], rec["src"], rec["dst"], rec["raw_value"])
    return f'{rec["chain"]}:{rec["tx_hash"]}:erc20:u-{key}'


def _legacy_alias(rec: dict) -> str | None:
    # Historical records have only the scaled float. Use this approximation
    # strictly to associate old observations, never to merge new raw events.
    try:
        key = _digest(rec["token_address"], rec["src"], rec["dst"], float(rec["amount"]).hex())
        return f'{rec["chain"]}:{rec["tx_hash"]}:erc20:legacy-{key}'
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def legacy_zero(rec: dict) -> bool:
    return ("log_index" not in rec and rec.get("kind") == "erc20"
            and str(rec.get("id")).endswith(":erc20:0"))


def storage_key(rec: dict):
    """The old writer used :0 both for a real first log and for no index."""
    if legacy_zero(rec):
        return _legacy_alias(rec) or rec.get("id")
    return rec.get("id")


def already_held(rec: dict, held: set) -> bool:
    if storage_key(rec) in held:
        return True
    return rec.get("log_index", -1) is None and _legacy_alias(rec) in held


def prefer_indexed(rows: list[dict]) -> list[dict]:
    """Resolve aliases across days or providers, independent of read order.

    The input is already deduplicated by storage key. Retain every distinct
    real log, then payloads without such a log, then unmatched old :0 rows.
    No archive is rewritten. The fast path covers wholly historical reads.
    """
    if not any("log_index" in r for r in rows):
        return rows
    legacy = {storage_key(r) for r in rows if legacy_zero(r)}
    provisional = {r["id"] for r in rows if r.get("log_index", -1) is None and r.get("id")}
    if not legacy and not provisional:
        return rows

    superseded = set()
    old_indexed = set()
    for r in rows:
        if r.get("kind") != "erc20" or legacy_zero(r):
            continue
        if legacy and "log_index" in r and (alias := _legacy_alias(r)) in legacy:
            superseded.add(alias)
        if provisional and r.get("log_index", -1) is not None:
            if "raw_value" in r:
                if (key := unindexed_id(r)) in provisional:
                    superseded.add(key)
            elif "log_index" not in r and stored_log_index(r) is not None:
                # An older nonzero index is real but has no raw integer.
                # Compare it only with unindexed observations.
                if alias := _legacy_alias(r):
                    old_indexed.add(alias)
    if not superseded and not old_indexed:
        return rows
    return [r for r in rows if storage_key(r) not in superseded
            and not (r.get("log_index", -1) is None and _legacy_alias(r) in old_indexed)]
