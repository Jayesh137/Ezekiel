"""Review grants and upper bounds on their lifetime, never infer continuous control.

Input is historical own_actions rows, *before* replica_sweep's broad block
deduplication. A successful command supplies one grant observation. An account
can lose funding, replace its key off-window or grant it again later.
"""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime

KINDS = frozenset({"approveAgent", "convertToMultiSigUser", "multiSig"})
ZERO = "0x" + "0" * 40
MAX_EXPIRY = 180 * 86_400_000


def _address(value):
    if not isinstance(value, str) or not re.fullmatch("0x[0-9a-f]{40}", value.lower()):
        raise ValueError("address")
    return value.lower()


def _agent_change(account, payload, row, time):
    agent = _address(payload.get("agentAddress"))
    if agent == account or agent != _address(row.get("destination")):
        raise ValueError("agent")
    name = payload.get("agentName")
    name = "" if name is None else name
    if not isinstance(name, str):
        raise ValueError("slot")
    expiry = None
    if "valid_until" in name:
        match = re.fullmatch(r"(.*) valid_until ([0-9]{13})", name)
        if not match or "valid_until" in match[1]:
            raise ValueError("expiry")
        name, expiry = match[1], int(match[2])
        if not time < expiry <= time + MAX_EXPIRY:
            raise ValueError("expiry")
    return {"kind": "agent", "slot": name, "members": [] if agent == ZERO else [agent],
            "expiry": expiry, "threshold": None}


def _policy_change(account, payload, wrapped):
    data = json.loads(payload["signers"])
    if wrapped and (data is None or isinstance(data, dict) and data.get("authorizedUsers") == []):
        return {"kind": "multisig", "slot": None, "members": [], "expiry": None, "threshold": None}
    if not isinstance(data, dict) or not isinstance(data.get("authorizedUsers"), list):
        raise ValueError("policy")
    users = sorted(_address(w) for w in data["authorizedUsers"])
    threshold = data.get("threshold")
    if (type(threshold) is not int or not 1 <= threshold <= len(users) <= 10
            or len(set(users)) != len(users) or ZERO in users or account in users):
        raise ValueError("policy")
    return {"kind": "multisig", "slot": None, "members": users, "expiry": None,
            "threshold": threshold}


def _decode(wallet, row):
    account, payload = _address(row["user"]), row["action"]
    ref, block, ts = row["hash"], row["block"], row["time"]
    if (account != wallet or account == ZERO or not isinstance(payload, dict)
            or row["type"] != payload.get("type") or row.get("vault_address")
            or row.get("vaultAddress") or not isinstance(ref, str)
            or type(block) is not int or block <= 0 or type(ts) is not int or ts <= 0):
        raise ValueError("unbound")
    index = None
    if ref.startswith("replica:"):
        match = re.fullmatch(rf"replica:{block}:([0-9]+)", ref)
        if not match:
            raise ValueError("reference")
        index = int(match[1])
    elif not re.fullmatch(r"0x[0-9a-fA-F]{64}", ref) or int(ref, 16) == 0:
        raise ValueError("reference")
    wrapped = payload["type"] == "multiSig"
    if wrapped:
        inner = payload["payload"]
        if not isinstance(inner, dict) or _address(inner["outerSigner"]) != account:
            raise ValueError("leader")
        account = _address(inner["multiSigUser"])
        payload = inner["action"]
        if (account in (wallet, ZERO) or not row["action"].get("signatures")
                or not isinstance(payload, dict) or payload.get("type") != "convertToMultiSigUser"):
            raise ValueError("wrapper")
    nonce = payload.get("nonce")
    if (payload.get("hyperliquidChain") != "Mainnet" or type(nonce) is not int or nonce <= 0
            or row.get("nonce") not in (None, nonce)):
        raise ValueError("network or nonce")
    change = (_agent_change(account, payload, row, ts) if payload["type"] == "approveAgent"
              else _policy_change(account, payload, wrapped))
    return {**change, "account": account, "start_ms": ts, "block": block, "index": index,
            "nonce": nonce, "refs": [ref], "start_ref": ref,
            "source": "replica_ok" if index is not None else "explorer_no_error"}


def _events(histories, cutoff, rejected, conflicts):
    groups, failed_refs = defaultdict(list), set()
    for wallet, rows in histories.items():
        for row in rows:
            if not isinstance(row, dict) or row.get("type") not in KINDS:
                continue
            if type(row.get("time")) is int and row["time"] > cutoff:
                continue
            ref = row.get("hash")
            status = row.get("replica_status")
            if str(ref).startswith("replica:") and status is None:
                reason = ("failed" if row.get("error") and row["error"] != "unverified replica status"
                          else "unknown_status")
                rejected[reason].add(str(ref))
                continue
            if "error" not in row:
                rejected["unknown_status"].add(str(ref))
                continue
            if row["error"] is not None or status not in (None, "ok"):
                rejected["failed"].add(str(ref))
                if isinstance(ref, str):
                    failed_refs.add(ref)
                continue
            try:
                event = _decode(wallet, row)
            except (TypeError, KeyError, ValueError, OverflowError):
                rejected["malformed_or_unsupported"].add(str(ref))
                continue
            groups[event["account"], event["nonce"]].append(event)

    # One user-signed approval should have one body and one chain position,
    # even when both explorer and replica carry it. Never break a tie by hash.
    events, claims = [], defaultdict(set)
    for key, group in groups.items():
        for e in group:
            claims[e["start_ref"]].add(key)
    for group in groups.values():
        refs = sorted({e["start_ref"] for e in group})
        head = max(group, key=lambda e: e["index"] is not None)
        fields = ("start_ms", "block", "kind", "members", "slot", "expiry", "threshold")
        if (any(ref in failed_refs or len(claims[ref]) != 1 for ref in refs)
                or any(e[k] != head[k] for e in group for k in fields)
                or len({e["index"] for e in group if e["index"] is not None}) > 1
                or len({e["start_ref"] for e in group if e["index"] is None}) > 1):
            conflicts.append({"reason": "inconsistent_claim", "refs": refs})
            continue
        events.append({**head, "refs": refs})

    by_slot = defaultdict(list)
    for e in events:
        by_slot[e["account"], e["kind"], e["slot"], e["block"]].append(e)
    ordered = []
    for group in by_slot.values():
        if len(group) > 1 and (any(e["index"] is None for e in group)
                               or len({e["start_ms"] for e in group}) != 1):
            conflicts.append({"reason": "unresolved_order", "refs": sorted(e["start_ref"] for e in group)})
            continue
        ordered.extend(group)
    return sorted(ordered, key=lambda e: (e["block"], e["index"] or 0, e["start_ref"]))


def _bound(interval, when, ref, reason):
    if (when is not None and when >= interval["start_ms"]
            and (interval["end_ms"] is None or when < interval["end_ms"])):
        interval.update(end_ms=when, end_ref=ref, end_reason=reason)


def agent_witnesses(histories, anchors, as_of_ms):
    """Latest unambiguous report per historical key, including replaced keys.

    Select independently of the display limit. One read per key is sufficient
    even if multiple anchors used it at different times.
    """
    out = {}
    for event in _events(histories, as_of_ms, defaultdict(set), []):
        if event["account"] in anchors and event["kind"] == "agent" and event["members"]:
            out[event["members"][0]] = event
    return out


def _frontends(identities, cutoff):
    for wallet, row in identities.items():
        if not isinstance(row, dict) or row.get("read_ok") is not True or not row.get("agent_address"):
            continue
        try:
            stamp = row.get("profile_observed_at", {}).get("webData2", row.get("checked_at"))
            moment = datetime.fromisoformat(stamp)
            if not moment.tzinfo:
                continue
            ts = round(moment.timestamp() * 1000)
            agent, account = _address(row["agent_address"]), _address(wallet)
            expiry = row.get("agent_valid_until")
            if (0 < ts <= cutoff and agent != account and ZERO not in (agent, account)
                    and type(expiry) is int and ts < expiry <= ts + MAX_EXPIRY):
                yield agent, account, ts, expiry
        except (AttributeError, TypeError, ValueError, OverflowError, OSError):
            continue


def review(histories, *, anchors, as_of_ms, owner_readings=None, identities=None):
    """Use event-time cutoffs. No claim about when the collector learned these facts."""
    rejected, conflicts = defaultdict(set), []
    events = _events(histories, as_of_ms, rejected, conflicts)
    intervals, slots, evidence = [], {}, defaultdict(dict)
    for event in events:
        account, kind, members = event["account"], event["kind"], event["members"]
        slot = account, kind, event["slot"]
        prior = slots.get(slot, [])
        if any(row["start_ms"] > event["start_ms"] for row in prior):
            conflicts.append({"reason": "block_time_regression", "refs": event["refs"]})
            continue
        reason = "slot_replaced"
        if not members:
            reason = "zero_address_replacement" if kind == "agent" else "multisig_cleared"
        for row in prior:
            _bound(row, event["start_ms"], event["start_ref"], reason)
        slots[slot] = []
        for authority in members:
            item = {k: v for k, v in event.items() if k not in ("members", "expiry")}
            item.update(authority=authority, end_ms=None, end_ref=None, end_reason=None,
                        confirms_owner=False)
            _bound(item, event["expiry"], event["start_ref"], "expiry")
            slots[slot].append(item)
            intervals.append(item)
            evidence[kind, authority][account] = {"ref": event["start_ref"], "time_ms": event["start_ms"]}

    # A later read is a point observation. It cannot prove uninterrupted
    # permission between observations or identify an exact revocation time.
    last = {(r["authority"], r["account"]): r for r in intervals if r["kind"] == "agent"}
    for agent, account, ts, expiry in _frontends(identities or {}, as_of_ms):
        if ("agent", agent) not in evidence:
            continue
        ref = f"webData2:{account}:{ts}"
        evidence["agent", agent].setdefault(account, {"ref": ref, "time_ms": ts})
        item = last.get((agent, account))
        if item and item["slot"] == "" and ts >= item["start_ms"]:
            if item["end_ms"] and item["end_ms"] <= ts:
                conflicts.append({"reason": "frontend_after_bound", "refs": [item["start_ref"], ref]})
            else:
                _bound(item, expiry, ref, "frontend_expiry")
                item["frontend_observation"] = ref
    for (agent, account), item in last.items():
        role = (owner_readings or {}).get(agent) or {}
        if not isinstance(role, dict):
            continue
        ts = role.get("checked_ms")
        if (role.get("read_ok") is not True or type(ts) is not int
                or not item["start_ms"] <= ts <= as_of_ms):
            continue
        ref = f"userRole:{agent}:{ts}"
        if role.get("role") == "agent":
            try:
                owner = _address(role["owner"])
            except (KeyError, ValueError):
                continue
            if owner in (agent, ZERO):
                continue
            evidence["agent", agent].setdefault(owner, {"ref": ref, "time_ms": ts})
            if owner == account:
                if item["end_ms"] and item["end_ms"] <= ts:
                    conflicts.append({"reason": "role_after_bound", "refs": [item["start_ref"], ref]})
                else:
                    item["role_observation"] = ref
                continue
        elif role.get("role") not in ("missing", "user", "vault", "subAccount"):
            continue
        _bound(item, ts, ref, "no_longer_assigned_by_read")

    leads = [{"kind": kind, "authority": key, "accounts": sorted(points), "witnesses": points,
              "confirms_owner": False, "overlap": "unproven"}
             for (kind, key), points in evidence.items() if anchors.intersection(points)
             and set(points) - anchors]
    return {"as_of_ms": as_of_ms, "accepted_events": len(events), "interval_count": len(intervals),
            "sources": dict(Counter(e["source"] for e in events)),
            "rejected": {k: len(v) for k, v in rejected.items()},
            "rejected_refs": {k: sorted(v)[:20] for k, v in rejected.items()},
            "conflict_count": len(conflicts), "conflicts": conflicts[:100],
            "intervals": intervals[-500:], "review_count": len(leads), "review": leads[:100],
            "limits": "Ends are upper bounds. Missing ends are unknown. Explorer reports lack "
                      "independent execution proof. Reuse can reflect a shared service."}
