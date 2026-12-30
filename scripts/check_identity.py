#!/usr/bin/env python3
"""Ask Hyperliquid who every address of interest IS, not just what it holds.

Five identity-resolving endpoints (src/hl_identity.py) applied to the target,
his known wallets, every roster candidate and the transfer graph's nodes and
conduits.
What comes out:

  * explicit protocol links touching an anchor, and separately a review queue
    for master accounts and authorising users named by other candidates.
  * the CURRENT frontend agent of every account, which `extraAgents` never
    lists, so the shared-agent check can actually see agents.
  * first positive portfolio samples for subsequent ledger checks.
  * presence, value and 30-day volume on Hyperliquid for the roster's wallets
    and the graph's nodes and conduits, so "trades on HL" is measured for the
    wallets the target funded and for the ones the graph's conduit pass would
    otherwise write off as infrastructure.

Read roles before optional context under load. See docs/role-discovery.md.
"""

import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import review_outcomes
from src.alerts import alert_explicit_link
from src.hl_budget import ReadBudget
from src.hl_identity import (
    IDENTITY_DIR,
    PROFILE,
    ROLE,
    explicit_links,
    parse_role,
    parse_staking_link,
    probe,
    save,
)
from src.roster import TIER_CONFIRMED, TIER_INFRASTRUCTURE, TIER_POSSIBLE, TIER_PROBABLE
from src.utils import DATA_DIR, hl_read, load_config

# The roster's lead tiers: read before anything else outside the cluster.
LEAD_TIERS = (TIER_CONFIRMED, TIER_PROBABLE, TIER_POSSIBLE)
# Maximum additional role requests. A 30-minute schedule can serve at most
# 5,040 per week, fewer than the December 9 queue even without interruptions.
MAX_OTHERS = 15
READ_SECONDS = 150
WEIGHT_PER_MINUTE = 1080
# Re-probe a non-cluster address this many days after its last reading, or at once
# when its row predates the `total_value` field (see _stale).
RECHECK_DAYS = 7


def cluster(config: dict) -> list[str]:
    out = [(config.get("target_wallet") or "").lower()]
    for a in config.get("known_self_wallets", []) or []:
        a = (a or "").lower()
        if a and a not in out:
            out.append(a)
    return out


def load_graph() -> dict | None:
    """The stored transfer graph document, or None with one logged line.

    A missing, unparseable or non-object file gives None: the sweep carries on without
    the graph's wallets and never raises over them. The file is ~35 MB and parses in over
    a second, so `candidates` reads it once and hands it to both readers below.
    """
    path = DATA_DIR / "transfer_graph" / "latest.json"
    try:
        with open(path) as f:
            doc = json.load(f)
        if not isinstance(doc, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        print(f"[identity] could not read the transfer graph {path.parent.name}/{path.name}: {exc}")
        return None
    return doc


def graph_nodes(graph: dict | None = None) -> list[str]:
    """Wallets of the transfer graph's `nodes`, lower-cased, in the file's order.

    The graph sorts its nodes most promising first (classification rank, a migration
    candidate before an operational counterparty before a service, then confidence), so
    the file's order is kept. A row that is not an object or has no string `wallet` is
    skipped. An unreadable graph, or one with no `nodes` list, gives [] and one logged
    line. Pass the document `load_graph` returned to avoid parsing the file again.
    """
    if graph is None:
        graph = load_graph()
        if graph is None:
            return []
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        print("[identity] the transfer graph has no `nodes` list; no nodes queued")
        return []
    out = []
    for row in nodes:
        wallet = row.get("wallet") if isinstance(row, dict) else None
        if isinstance(wallet, str) and wallet.strip():
            out.append(wallet.strip().lower())
    return out


def graph_conduits(graph: dict | None = None) -> list[str]:
    """Addresses the transfer graph classified as conduits, lower-cased and sorted.

    The graph's `services` map names every address it will not follow and why, and a
    conduit's reason starts "conduit: forwards ...". An unreadable graph, or one with no
    `services` map, gives [] and one logged line. Pass the document `load_graph`
    returned to avoid parsing the file again.
    """
    if graph is None:
        graph = load_graph()
        if graph is None:
            return []
    services = graph.get("services")
    if not isinstance(services, dict):
        print("[identity] the transfer graph has no `services` map; no conduits queued")
        return []
    return sorted({address.lower() for address, reason in services.items()
                   if isinstance(address, str) and isinstance(reason, str)
                   and reason.lower().startswith("conduit")})


def candidates(config: dict) -> list[str]:
    """Who the sweep reads after the cluster, in the order it reads them.

    1. The roster's leads (CONFIRMED, PROBABLE, POSSIBLE), in roster order.
    2. The transfer graph's nodes not already listed, in the graph's order, whatever the
       roster says of them. Whether a wallet the target funded now trades on Hyperliquid
       is `transfer_graph`'s `trades_on_hl`, and it can only be judged on an address this
       sweep has read (measured 2026-10-07: 182 of the graph's 299 nodes had never been
       probed).
    3. The graph's conduits not already listed, likewise whatever the roster says of
       them. The roster files a conduit as INFRASTRUCTURE or does not hold it at all, yet
       a conduit that trades on Hyperliquid is the migration the conduit pass's exemption
       exists to keep, and that exemption sees only an address this sweep has read
       (measured 2026-10-07: 9 of 145 conduits traded $196.5M in 30 days).
    4. Every other non-INFRASTRUCTURE roster wallet, in roster order.

    The cluster is never listed: it is read on every run. An address qualifying under
    several headings is listed once, at the first. Only the order is decided here:
    `main` skips what a fresh reading already covers and probes `MAX_OTHERS` a run.
    """
    seen = set(cluster(config))
    out: list[str] = []

    def queue(wallet) -> None:
        a = (wallet or "").lower()
        if a and a not in seen:
            seen.add(a)
            out.append(a)

    try:
        with open(DATA_DIR / "roster" / "latest.json") as f:
            rows = json.load(f).get("wallets", [])
    except (OSError, ValueError, AttributeError):
        rows = []
    for row in rows:
        if row.get("tier") in LEAD_TIERS:
            queue(row.get("wallet"))
    graph = load_graph()
    if graph is not None:
        for address in graph_nodes(graph):
            queue(address)
        for address in graph_conduits(graph):
            queue(address)
    for row in rows:
        if row.get("tier") != TIER_INFRASTRUCTURE:
            queue(row.get("wallet"))
    return out


def _doc(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stamp(raw):
    try:
        value = datetime.fromisoformat(raw)
        return value.astimezone(UTC) if value.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def _stale(ident: dict, now: datetime) -> bool:
    """Legacy snapshots used checked_at for all five reads."""
    if not isinstance(ident, dict):
        return True
    if "role_attempted_at" not in ident and "total_value" not in ident:
        return True
    last = _stamp(ident.get("role_attempted_at", ident.get("checked_at")))
    delay = timedelta(hours=6) if ident.get("role_error") else timedelta(days=RECHECK_DAYS)
    return last is None or last > now or now - last >= delay


def select_due(ordered, previous, now, pending=(), *, reopened=()):
    """Reserve urgent, FIFO first-look and oldest-attempt slots. Refill unused slots."""
    due = [w for w in ordered if w in reopened or _stale(previous.get(w), now)]
    unseen = {w for w in due if w not in previous}
    cold = list(dict.fromkeys(w for w in (*pending, *due) if w in unseen))

    def age(w):
        row = previous[w]
        return _stamp(row.get("role_attempted_at", row.get("checked_at"))) or datetime.min.replace(tzinfo=UTC)

    old = sorted((w for w in due if w not in unseen), key=age)
    urgent = due[:3]
    remaining = [w for w in cold if w not in urgent]
    refreshes = [w for w in old if w not in urgent]
    chosen = urgent + remaining[:6] + refreshes[:6] + remaining[6:] + refreshes[6:]
    return chosen[:MAX_OTHERS], cold


def _wallet(value):
    return (isinstance(value, str) and bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", value))
            and int(value, 16) > 0)


def investigation_queue(tape, trace, previous, tiers, config, now, *, routes=None):
    """Use independent observations to choose a role check, never to award a vote."""
    from src.trace.counterparties import review_rows

    blocked = set(cluster(config))
    blocked.update(w.lower() for name in ("known_service_addresses", "excluded_addresses")
                   for w in config.get(name, []))
    blocked.update(w.lower() for w in config.get("discovery", {}).get("excluded_wallets", []))
    blocked.update(w.lower() for w, r in config.get("casebook_rulings", {}).items()
                   if r.get("verdict") in ("him", "not_him"))
    blocked.update(w for w, tier in tiers.items() if tier == TIER_INFRASTRUCTURE)
    items = {}

    def fresh(doc):
        stamp = _stamp(doc.get("computed_at"))
        return stamp and timedelta(0) <= now - stamp <= timedelta(days=1)

    if fresh(trace):
        for row in review_rows(trace.get("counterparty_review") or {}):
            if not isinstance(row, dict):
                continue
            w = row.get("wallet")
            for conflict in row.get("activity_conflicts") or []:
                if isinstance(conflict, dict) and _wallet(conflict.get("address")):
                    blocked.add(conflict["address"].lower())
            if (not _wallet(w) or row.get("activity_conflicts") or row.get("needs_refresh") != []
                    or row.get("research_only") is not True or row.get("payment_check") != "direct"
                    or not row.get("anchors") or not set(row["anchors"]) <= set(cluster(config))
                    or not row.get("parent_event_ids")):
                continue
            item = items.setdefault(w.lower(), {})
            item["payment_refs"] = row["parent_event_ids"]
            if type(row.get("first_match_ts")) is int:
                item["payment_ms"] = row["first_match_ts"] * 1000

    routes = routes or {}
    route_time = routes.get("computed_at_ms")
    now_ms = int(now.timestamp() * 1000)
    if type(route_time) is int and 0 <= now_ms - route_time <= 86_400_000:
        for row in (routes.get("circle_review") or {}).get("leads") or []:
            if not isinstance(row, dict):
                continue
            w, ts = row.get("wallet"), row.get("credit_ms")
            credits = row.get("credits")
            if (not _wallet(w) or row.get("research_only") is not True or row.get("anchor") not in cluster(config)
                    or row.get("relation") not in ("anchor_payment", "anchor_message_sender", "shared_sender")
                    or type(ts) is not int or not 0 <= now_ms - ts <= 86_400_000 or ts > route_time
                    or not isinstance(credits, list) or not credits or not isinstance(credits[-1], dict)
                    or credits[-1].get("wallet") != w or credits[-1].get("credit_ms") != ts
                    or not credits[-1].get("ledger_hash") or not row.get("parent_event_ids")):
                continue
            items.setdefault(w.lower(), {}).update(circle_ms=ts, circle_refs=row["parent_event_ids"],
                                                   circle_relation=row["relation"])

    if fresh(tape):
        for row in tape.get("leads") or []:
            if not isinstance(row, dict) or not _wallet(row.get("wallet")):
                continue
            last = row.get("last")
            if not isinstance(last, dict) or not last.get("oid") or not last.get("hash"):
                continue
            ts = last.get("time_ms")
            if type(ts) is not int or not 0 <= now.timestamp() * 1000 - ts <= 86400000:
                continue
            items.setdefault(row["wallet"].lower(), {})["order"] = last

    ranked = []
    for w, evidence in items.items():
        if w in blocked:
            continue
        prior = previous.get(w) or {}
        checked = _stamp(prior.get("role_attempted_at", prior.get("checked_at")))
        # A new order or a credited deposit can contradict a cached missing role.
        last_ms = max(evidence.get("order", {}).get("time_ms", 0), evidence.get("circle_ms", 0))
        reopen = bool(prior.get("role") == "missing" and not prior.get("role_error")
                      and checked and checked.timestamp() * 1000 < last_ms)
        ranked.append({"wallet": w, **evidence, "reopened": reopen,
                       "due": reopen or _stale(prior, now)})
    return sorted(ranked, key=lambda r: (
        not r["due"], not ("order" in r and ("payment_refs" in r or "circle_refs" in r)),
        -max(r.get("order", {}).get("time_ms", 0), r.get("circle_ms", 0)), r["wallet"]))


def role_review(identities, tiers, config, subaccounts, now):
    """One step out from reviewed children. A returned parent is never a new seed."""
    anchors = set(cluster(config))
    blocked = {w.lower() for name in ("known_service_addresses", "excluded_addresses")
               for w in config.get(name, [])}
    blocked.update(w.lower() for w, r in config.get("casebook_rulings", {}).items()
                   if r.get("verdict") == "not_him")
    blocked.update(w for w, tier in tiers.items() if tier == TIER_INFRASTRUCTURE)
    rows = []
    for child, ident in identities.items():
        if child not in tiers or child in anchors or child in blocked or not _wallet(child):
            continue
        role = ident.get("role")
        if role not in ("subAccount", "agent"):
            continue
        sub = role == "subAccount"
        parent = ident.get("master" if sub else "owner")
        if not _wallet(parent) or parent in blocked or parent in anchors or parent == child:
            continue
        observed = ident.get("role_checked_at", ident.get("checked_at"))
        stamp = _stamp(observed)
        enumeration = (subaccounts.get(child) or {}).get("master")
        if ident.get("role_error") or not stamp:
            status = "unreadable"
        elif stamp > now or now - stamp >= timedelta(days=RECHECK_DAYS):
            status = "stale"
        elif enumeration and (not sub or enumeration != parent):
            status = "conflict"
        else:
            status = "observed"
        rows.append({"address": child, "linked_to": parent, "kind": "subaccount" if sub else "agent",
                     "observed_at": observed, "source": "userRole", "status": status,
                     "enumerated_master": enumeration, "confirms_owner": False})
    rows.sort(key=lambda r: (r["status"] != "observed", tiers[r["address"]] not in LEAD_TIERS,
                             r["linked_to"], r["address"]))
    parents = list(dict.fromkeys(r["linked_to"] for r in rows if r["status"] == "observed"))
    return {"rows": rows[:1000], "counts": dict(Counter(r["status"] for r in rows)),
            "truncated": max(0, len(rows) - 1000),
            "parents": parents,
            "follow_up": [p for p in parents if _stale(identities.get(p), now)],
            "interpretation": "Review context only. A subaccount names its master. An agent names "
                              "an authorising account, potentially a delegated service. Check the "
                              "master's subAccounts and dated activity independently."}


def strict_read(body):
    response = hl_read(body)
    if not response.get("ok"):
        raise ValueError(response.get("error") or "unavailable")
    data = response.get("data")
    kind = body["type"]
    if kind == "userRole":
        parsed = parse_role(data)
        role = parsed["role"]
        valid = role in ("user", "vault", "missing")
        if role in ("subAccount", "agent"):
            peer = parsed["owner"] or parsed["master"]
            valid = _wallet(peer) and peer != body["user"]
    elif kind == "webData2":
        valid = isinstance(data, dict) and ("agentAddress" in data or "clearinghouseState" in data)
        if valid and data.get("agentAddress") is not None:
            valid = _wallet(data["agentAddress"])
    elif kind == "userFees":
        valid = isinstance(data, dict) and "stakingLink" in data and "error" not in data
        if valid and data.get("stakingLink") is not None:
            raw = data["stakingLink"]
            if isinstance(raw, dict) and raw.get("type") == "requested":
                valid = _wallet(raw.get("stakingUser"))
            else:
                link = parse_staking_link(data, body["user"])
                valid = bool(link and all(map(_wallet, link.values())))
    elif kind == "portfolio":
        valid = isinstance(data, list) and all(isinstance(pair, list) and len(pair) == 2
                and isinstance(pair[1], dict) and isinstance(pair[1].get("accountValueHistory", []), list)
                for pair in data)
    else:
        valid = isinstance(data, list) and all(isinstance(entry, dict) and entry.get("validator")
                                               for entry in data)
    if not valid:
        raise ValueError(f"invalid {kind} response")
    return data


PROFILE_FIELDS = {
    "webData2": ("agent_address", "agent_valid_until", "leading_vaults", "is_vault", "account_value"),
    "userFees": ("staking_link",),
    "delegations": ("delegations",),
    "portfolio": ("birth_ms", "total_value", "month_volume"),
}


def refresh(wallet, previous, endpoints):
    """Retain last good fields on error. Attempts and observations have separate clocks."""
    options = {} if endpoints == ROLE + PROFILE else {"endpoints": endpoints}
    result = probe(wallet, strict_read, **options)
    errors = result.get("errors", [])
    row = {**previous, "address": wallet}
    when = result["checked_at"]
    row.setdefault("role_checked_at", previous.get("checked_at"))
    if "userRole" in endpoints:
        row["role_attempted_at"] = when
        row["role_error"] = next((e for e in errors if e.startswith("userRole:")), None)
        if not row["role_error"]:
            row["role_checked_at"] = when
            row.update({k: result.get(k) for k in ("role", "master", "owner")})
            if row["role"] == "missing":
                row.pop("profile_due_since", None)
            else:
                row.setdefault("profile_due_since", when)
    if "portfolio" in endpoints:
        row["profile_attempted_at"] = when
        row["profile_errors"] = [e for e in errors if not e.startswith("userRole:")]
        row["profile_observed_at"] = dict(previous.get("profile_observed_at", {}))
        for kind, fields in PROFILE_FIELDS.items():
            if not any(e.startswith(kind + ":") for e in errors):
                row.update({k: result.get(k) for k in fields})
                row["profile_observed_at"][kind] = when
        if not row["profile_errors"]:
            row["checked_at"] = when
            row.pop("profile_due_since", None)
        else:
            # Rotate failed profiles behind the rest. A broken endpoint must
            # not monopolise spare capacity or overwrite a good observation.
            row["profile_due_since"] = when
    row["errors"] = ([row["role_error"]] if row.get("role_error") else []) + row.get("profile_errors", [])
    row["read_ok"] = not row["errors"]
    return row


def run_batch(rows, core, todo, eligible, budget):
    """Roles first under load. Use spare weight to revisit pending profiles."""
    planned = core + todo
    ceiling = READ_SECONDS * WEIGHT_PER_MINUTE // 60
    full = 140 * len(planned) <= ceiling
    attempted, profiles = [], []
    for w in planned:
        if not budget.can_continue():
            break
        rows[w] = refresh(w, rows.get(w, {}), ROLE + PROFILE if full else ROLE)
        attempted.append(w)
        if full:
            profiles.append(w)

    def due(w):
        row = rows.get(w) or {}
        role = row.get("role_checked_at")
        return bool(role and not row.get("role_error") and row.get("role") != "missing"
                    and (row.get("profile_due_since") or role > (row.get("checked_at") or "")))

    def oldest(w):
        row = rows[w]
        return row.get("profile_due_since") or row["role_checked_at"]

    anchors = sorted((w for w in core if due(w) and w not in profiles), key=oldest)
    outside = sorted((w for w in eligible if due(w) and w not in profiles), key=oldest)
    # The target stays first. Rotate the other anchors and reserve capacity
    # for unprofiled accounts even when all anchors are active.
    first = [w for w in core[:1] if w in anchors]
    context = list(dict.fromkeys([*first, *anchors[:3], *outside, *anchors]))
    for w in context:
        if not budget.can_continue() or budget.weight + 80 > ceiling:
            break
        rows[w] = refresh(w, rows[w], PROFILE)
        profiles.append(w)
    return {"roles_attempted": len(attempted), "roles_deferred": len(planned) - len(attempted),
            "profiles_attempted": len(profiles),
            "profiles_deferred": sum(due(w) for w in set(context) | set(profiles)),
            "budget": budget.report()}


def main() -> int:
    config = load_config()
    core = cluster(config)
    last = _doc(IDENTITY_DIR / "latest.json")
    previous = last.get("identities") or {}
    now = datetime.now(UTC)
    tiers = {r["wallet"].lower(): r["tier"] for r in _doc(DATA_DIR / "roster" / "latest.json").get("wallets", [])
             if r.get("wallet") and r.get("tier")}
    subs = _doc(DATA_DIR / "hl_surface" / "latest.json").get("subaccounts") or {}
    queue = candidates(config)
    tape = _doc(DATA_DIR / "tape" / "adaptive_review.json")
    trace = _doc(DATA_DIR / "trace" / "latest.json")
    routes = _doc(DATA_DIR / "routes" / "latest.json")
    inquiries = investigation_queue(tape, trace, previous, tiers, config, now, routes=routes)
    leads = [r["wallet"] for r in inquiries]
    for w in leads:
        tiers.setdefault(w, "REVIEW")
    before = role_review(previous, tiers, config, subs, now)
    priority = [r["wallet"] for r in inquiries if r["due"]][:1]
    eligible = list(dict.fromkeys([*priority, *before["follow_up"][:1], *queue]))
    todo, cold = select_due(eligible, previous, now, last.get("pending_first_reads", []),
                            reopened=priority)
    identities = dict(previous)
    with ReadBudget(READ_SECONDS, WEIGHT_PER_MINUTE, sleep=time.sleep) as budget:
        coverage = run_batch(identities, core, todo, [*eligible, *before["parents"], *leads], budget)
    done = datetime.now(UTC)
    review = role_review(identities, tiers, config, subs, done)
    coverage.update({"eligible": len(eligible), "unseen": sum(w not in identities for w in eligible),
                     "due": sum(_stale(identities.get(w), done) for w in eligible)})
    links = explicit_links(identities, set(core))
    known_links = {(r["kind"], r["address"], r["linked_to"]) for r in last.get("links", [])}
    outcomes = review_outcomes.observe(
        last.get("review_outcomes", {}), inquiries, identities, config.get("casebook_rulings", {}),
        ranked_at=now, completed_at=done, tape=tape, trace=trace, routes=routes)
    report = {
        "computed_at": done.isoformat(), "cluster": core, "coverage": coverage,
        "pending_first_reads": [w for w in cold if w not in identities], "role_review": review,
        "investigation_queue": {"ranked_at": now.isoformat(), "priority": priority, "rows": inquiries},
        "review_outcomes": outcomes,
        "probed_this_run": coverage["roles_attempted"], "known": len(identities),
        "unreadable": sorted(a for a, i in identities.items() if not i.get("read_ok", False)),
        "links": links,
        "frontend_agents": {a: i.get("agent_address") for a, i in identities.items()
                            if i.get("agent_address") and not any(
                                e.startswith("webData2:") for e in i.get("profile_errors", []))},
        "identities": identities,
    }
    save(report)
    print(f"[identity] coverage {coverage}, relationship review {review['counts']}")
    for link in links:
        key = (link["kind"], link["address"], link["linked_to"])
        if key not in known_links:
            alert_explicit_link(link["kind"], link["address"], link["linked_to"], link["why"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
