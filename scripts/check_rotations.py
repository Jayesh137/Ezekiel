"""Replay split funding from the trace job's ledgers and two deposit pools.

The trace workflow owns the report and compact daily deposit shards.
Offline by default. Optional verification checks one episode per run.
No pages for inferred transfers across a custody gap.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import (  # noqa: E402
    bridge_history,
    candidate_registry,
    not_wallets,
    rotation,
    settlement_reader,
    twap_history,
    utils,
    venue_relays,
)
from src.boundary import bridge2  # noqa: E402
from src.chain import labels  # noqa: E402
from src.route_resume import RouteProgress  # noqa: E402
from src.trace import engine, store  # noqa: E402

DAY = 86400
REPLAY_DAYS = 180
ARCHIVE_AGE = 5 * DAY
STALE_S = 6 * 3600


def _read(path):
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"expected object in {path}")
    return obj


def _fresh(stamp, now):
    try:
        parsed = datetime.fromisoformat(str(stamp))
        return parsed.tzinfo is not None and 0 <= now - parsed.timestamp() <= STALE_S
    except ValueError:
        return False


def _deposits(data, out, now, issues):
    """Retain observations before the producers' 30-day windows roll off.

    Never replace a corrupt archive with an empty day. Overlap a live pool
    and its archive by event identity, including conflicts for the matcher.
    """
    oldest = now - REPLAY_DAYS * DAY
    by_day = defaultdict(list)
    seen = {}
    for via, file in (("bridge", "provenance/bridge_deposits.json"),
                      ("cctp", "correlations/cctp_pool.json")):
        try:
            pool = _read(data / file)
            if not isinstance(pool.get("deposits"), list):
                raise ValueError("missing deposits")
            if not _fresh(pool.get("updated_at"), now) or pool.get("read_error"):
                issues.append(f"{via} feed stale or incomplete")
            if via == "cctp" and now - int(pool.get("cursor_ms") or 0) // 1000 > STALE_S:
                issues.append("Circle cursor behind")
            seen[via] = {"updated_at": pool.get("updated_at"), "events": len(pool["deposits"]),
                         "cursor": pool.get("cursor_ms", pool.get("cursor"))}
            if via == "cctp":
                seen[via]["forwarder"] = pool.get("forwarder")
            for r in pool["deposits"]:
                if (not isinstance(r, dict) or r.get("via") != via
                        or type(r.get("ts")) is not int or not 0 < r["ts"] <= now):
                    issues.append(f"{via} invalid event")
                    continue
                if r["ts"] >= oldest:
                    by_day[r["ts"] // DAY].append(r)
        except (OSError, TypeError, ValueError) as exc:
            issues.append(f"{via} pool unavailable ({type(exc).__name__})")

    directory = out / "deposits"
    result = []
    for day in range(oldest // DAY, now // DAY + 1):
        path = directory / (datetime.fromtimestamp(day * DAY, UTC).date().isoformat() + ".json")
        old = []
        if path.exists():
            old = _read(path)["deposits"]
        observations = by_day[day]
        if old or observations:
            unique = {json.dumps(e, sort_keys=True): e for e in old + observations}
            merged = sorted(unique.values(), key=lambda e: (e["ts"], str(e.get("hash"))))
            if (day + 1) * DAY <= now - ARCHIVE_AGE and old != merged:
                utils.atomic_write_json(path, {"deposits": merged}, compact=True)
            result.extend(r for r in merged if oldest <= r["ts"] <= now)
    return result, seen


def _corroboration(evidence, row, now, issues):
    """Record independent modalities only for the same pair and episode."""
    out = []
    start, stop = row["exits"][0]["ts"] - 3600, min(now, row["match_ts"] + DAY)
    for folder, kind in (("twap_mirror", "twap_mirror"), ("handover", "position_handover")):
        events = evidence.get(folder, {}).get("findings") or []
        if not isinstance(events, list):
            issues.append(f"invalid {folder} findings")
            continue
        for event in events:
            if not isinstance(event, dict):
                issues.append(f"invalid {folder} finding")
                continue
            if (event.get("wallet") != row["anchor"] or event.get("counterparty") != row["wallet"]
                    or event.get("internal") or event.get("match_state", "closed") != "closed"):
                continue
            try:
                ts = int(event.get("his_time") or event.get("time") or 0) // 1000
                other = int(event.get("its_time") or 0) // 1000
            except (TypeError, ValueError, OverflowError):
                issues.append(f"invalid {folder} finding")
                continue
            ref = event.get("key") or event.get("tid")
            if ref and start <= ts <= stop and (not other or start <= other <= stop):
                out.append({"kind": kind, "ref": str(ref)})
                break  # one explanation per modality, never a count of orders
    return out


def _refs(row):
    return sorted(set(row["parent_event_ids"]) | set((row.get("settlement") or {}).get("parent_event_ids", [])))


def _research(pairs, findings, previous, data, stamp):
    """Independent of the anchor queue. Only register a pair with all three
    observations, including a non-competing funding window on that episode.
    """
    old = {(p["peer"], p["wallet"], p["start_ms"]): p for p in previous.get("research_pairs", [])}
    by_pair = defaultdict(list)
    for r in findings:
        if r["priority"] == "review":
            by_pair[r["anchor"], r["wallet"]].append(r)
    registered = 0
    for p in pairs:
        peer, w = p["peer"], p["wallet"]
        refs = set(p["credit_refs"])
        row = next((r for r in by_pair[peer, w] if any(d["hash"] in refs for d in r["deposits"])), None)
        if not row:
            continue
        p.update(relation="orders_and_split_funding", funding=row)
        if p == old.get((peer, w, p["start_ms"])):
            continue
        for address in (w, peer):
            candidate_registry.observe_candidate(address, {
                "source": "research_pair", "category": "context", "research_only": True,
                "event_id": f"unlinked:{peer}:{w}:{p['start_ms']}", "observed_at": stamp,
                "parent_event_ids": _refs(row) + p["order_refs"],
                "positive": True, "detail": p,
            }, data)
            registered += 1
    return registered


def run(data: Path, config: dict, now_ts: int, *, output: Path | None = None, verify=None, follow=None):
    started = time.monotonic()
    out = (output or data) / "rotations"
    latest = out / "latest.json"
    previous = _read(latest) if latest.exists() else {}
    stamp = datetime.fromtimestamp(now_ts, UTC).isoformat()
    anchors = {config["target_wallet"].lower(), *(w.lower() for w in config.get("known_self_wallets", []))}
    refused = {w.lower() for w, v in config.get("casebook_rulings", {}).items()
               if v.get("verdict") == "not_him"}
    issues, exits = [], []
    shards = {}

    def record(address):
        shard = address[2:4]
        if shard not in shards:
            path = data / "trace" / "registry" / f"{shard}.json"
            shards[shard] = _read(path) if path.exists() else {}
        return shards[shard].get(address) or {}

    complete = 0
    for address in sorted(anchors):
        hl = record(address).get("hl") or {}
        if (hl.get("incomplete") or not hl.get("read_ok") or not hl.get("exits_indexed")
                or not _fresh(hl.get("read_at"), now_ts)):
            issues.append(f"anchor {address} ledger unavailable, stale or incomplete")
        else:
            complete += 1
        exits.extend({**r, "wallet": address} for r in hl.get("exit_history") or [])

    deposits, sources = _deposits(data, out, now_ts, issues)
    tokens = not_wallets.token_registry_addresses(data / "labels" / "token_contracts.json")
    services = labels.service_addresses(labels.load_registry(data / "labels" / "entities.json"))
    services.add(str(sources.get("cctp", {}).get("forwarder") or "").lower())

    def blocked(w):
        state = record(w)
        hl = state.get("hl") or {}
        return (w in anchors or w in refused or w in services or engine.is_system(w)
                or not_wallets.classify(w, config=config, token_contracts=tokens)
                or state.get("class") in engine.BOUNDARY_CLASSES
                or hl.get("hub") or hl.get("deposit_hub") or (state.get("l1") or {}).get("busy_history"))

    evidence = {}
    for name in ("twap_mirror", "handover"):
        path = data / name / "latest.json"
        if path.exists():
            try:
                evidence[name] = _read(path)
            except (OSError, ValueError):
                issues.append(f"invalid {name} file")
    mirror = evidence.get("twap_mirror") or {}
    try:
        past = twap_history.for_deposits(data / "twap_mirror/history", deposits, now_ts * 1000)
        archive = twap_history.merge([*(mirror.get("archive") or []), *past])
        pairs = [p for p in rotation.episodes(archive, deposits, cutoff_s=now_ts)
                 if not blocked(p["peer"]) and not blocked(p["wallet"])]
    except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
        issues.append("invalid TWAP archive")
        pairs = []
    # One pass over the full deposit universe. Unlinked peers compete for
    # the same credits but can never supply a trusted anchor.
    queue, indexed = [], set()
    for p in pairs:
        peer = p["peer"]
        hl = record(peer).get("hl") or {}
        try:
            updated = datetime.fromisoformat(hl.get("read_at") or "").timestamp()
        except (ValueError, TypeError):
            updated = 0
        if (not hl.get("read_ok") or not hl.get("exits_indexed") or hl.get("incomplete")
                or updated < p["end_ms"] / 1000):
            if peer not in queue:
                queue.append(peer)
        elif peer not in indexed:
            indexed.add(peer)
            exits.extend({**r, "wallet": peer} for r in hl.get("exit_history") or [])
    report = rotation.find(exits, deposits, cutoff_s=now_ts, exclude=anchors | refused,
                           exclude_senders=False)
    coverage = report["coverage"]
    if coverage["invalid"] or coverage["conflicts"]:
        issues.append("invalid or conflicting event identities")
    coverage.update(sources=sources, indexed=complete,
                    configured=len(anchors), deposits=len(deposits), replay_days=REPLAY_DAYS,
                    first_deposit_ts=min((r["ts"] for r in deposits), default=None),
                    last_deposit_ts=max((r["ts"] for r in deposits), default=None))
    coverage.update(research_ledgers=len(indexed), research_pending=len(queue),
                    mirror_status=mirror.get("status") or "unavailable",
                    mirror_at=mirror.get("computed_at"))
    joined = utils.joined_his_set(config)
    old = {(f["anchor"], f["wallet"], f.get("episode_ref") or f["exits"][0]["hash"]): f
           for f in previous.get("findings", [])}
    current = {}
    suppressed = 0
    candidates = []
    unlinked = defaultdict(set)
    for p in pairs:
        unlinked[p["peer"], p["wallet"]].update(p["credit_refs"])
    for row in report["findings"]:
        a, w = row["anchor"], row["wallet"]
        if a not in anchors:
            refs = unlinked.get((a, w), set())
            if refs.intersection(d["hash"] for d in row["deposits"]):
                candidates.append(row)
            continue
        if blocked(w):
            suppressed += 1
            continue
        key = a, w, row["episode_ref"]
        prior = old.get(key, {})
        row["first_seen_ts"] = prior.get("first_seen_ts", now_ts)
        row["historical"] = row["first_match_ts"] < joined.get(a, 0)
        row["corroboration"] = _corroboration(evidence, row, now_ts, issues)
        current[key] = row
        candidates.append(row)

    coverage["verification"] = settlement_reader.attach(candidates, previous, now_ts, verify)
    registered = _research(pairs, report["findings"], previous, output or data, stamp)
    # A reverse lookup can nominate an unlinked pair, or prioritise an
    # already-enrolled payer's own history. Keep both evidence stores apart.
    cohort = data / "newborn" / "seen.json"
    accounts = data / "provenance" / "accounts"
    relays, relay_stats, ready, requests = [], {"status": "missing"}, [], []
    if cohort.exists() and accounts.is_dir():
        try:
            def history_input(name):
                path = data / name
                return _read(path) if path.exists() else {}

            denied = venue_relays.infrastructure(history_input)
            relays, relay_stats = venue_relays.nominate(
                store.load(accounts), _read(cohort), now=now_ts, anchors=anchors,
                blocked=lambda address: address in denied or blocked(address))
            ready, requests = venue_relays.plan(relays, record, now_ts)
            relay_stats["status"] = "ok"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            issues.append("invalid reverse payment archive")
            relays, relay_stats = [], {"status": "invalid"}
    priority = {(e["wallet"], e["hash"]) for e in ready if e["wallet"] in anchors}
    # Prefer live route checks. All route readers share one slot per run.
    history_file = out / "bridge_history.json"
    prior = _read(history_file) if history_file.exists() else {}
    bridge_routes, cache, stats = bridge_history.follow(
        [e for e in exits if e["wallet"] in anchors], prior,
        now=now_ts, blocked=blocked, record=record,
        priority=priority,
        covered=bridge_history.covered_exits(current.values()),
        reader=None if coverage["verification"]["attempted"] else follow)
    if stats["attempted"]:
        utils.atomic_write_json(history_file, cache, compact=True)
    coverage["bridge_history"] = stats
    # Only a spare history slot can launch a check for unrelated accounts.
    # Never publish such a route in the anchored results, casebook or alerts.
    standalone = [r for r in relays if not r["payer_enrolled"]]
    if standalone:
        file = out / "venue_rechecks.json"
        prior = _read(file) if file.exists() else {}
        busy = coverage["verification"]["attempted"] or stats["attempted"]
        paths, windows, sub = bridge_history.follow(
            [e for e in ready if e["wallet"] not in anchors], prior, now=now_ts, blocked=blocked,
            record=record, reader=None if busy else follow)
        if sub["attempted"]:
            utils.atomic_write_json(file, windows, compact=True)
        relay_stats["checks"] = sub
        venue_relays.attach_paths(standalone, paths, windows["windows"])
    coverage["venue_relays"] = relay_stats
    old_routes = {r["deposit"]["event_id"]: r for r in previous.get("bridge_routes", [])}
    for r in bridge_routes:
        w = r["wallet"]
        if r["credit_status"] == "pending" and w not in queue:
            queue.append(w)
        ref = r["deposit"]["event_id"]
        if r["credit_status"] != "credited" or r == old_routes.get(ref):
            continue
        candidate_registry.observe_candidate(w, {
            "event_id": f"bridge_history:{ref}", "observed_at": stamp,
            "source": "bridge_history", "category": "financial", "research_only": True,
            "parent_event_ids": r["parent_event_ids"], "positive": True, "detail": r,
        }, output or data)
        registered += 1
    for (a, w, ref), row in current.items():
        if row == old.get((a, w, ref)) or row["priority"] != "review":
            continue
        candidate_registry.observe_candidate(w, {
            "event_id": f"split:{a}:{ref}", "observed_at": stamp,
            "source": "split_funding", "category": "financial", "research_only": True,
            "parent_event_ids": _refs(row), "positive": True, "detail": row,
        }, output or data)
        registered += 1
    if issues:
        # Keep prior evidence visible, without feeding a claim that could
        # not be reproduced (including a now-conflicting event) to detectors.
        for key, row in old.items():
            a, w, _ = key
            if key not in current and a in anchors and not blocked(w):
                current[key] = dict(row, retained_since=row.get("retained_since", now_ts))
    coverage["retained"] = sum("retained_since" in row for row in current.values())
    findings = sorted(current.values(), key=lambda r: (
        "retained_since" in r, r["priority"] == "ambiguous", (r.get("settlement") or {}).get("status") != "matched",
        not r["corroboration"], -r["first_seen_ts"],
        not r.get("interleaved"), r.get("other_amount_recipients", 0),
        -len(r["parent_event_ids"]), r["wallet"], r["anchor"]))
    coverage["issues"] = sorted(set(issues))
    # At most one spare ledger nomination per pass. Respect the existing
    # two-slot limit even with more urgent mirror or historical requests.
    if len(queue) < 2:
        requests = [w for w in requests if w not in anchors and w not in queue]
        if requests:
            queue.append(min(requests, key=lambda w: (record(w).get("hl") or {}).get("read_at") or ""))
    coverage["research_pending"] = len(queue)
    report.update(schema="rotations/1", computed_at=stamp, findings=findings,
                  venue_relays=standalone,
                  research_pairs=pairs, ledger_queue=queue, bridge_routes=bridge_routes,
                  status="partial" if issues else "ok", registered=registered, suppressed=suppressed,
                  seconds=round(time.monotonic() - started, 3),
                  limitation="Amount and time alone cannot trace custody. Another explanation is unrelated deposits or an intermediary.")
    utils.atomic_write_json(latest, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", type=Path, metavar="DIR", help="write only to an isolated folder")
    parser.add_argument("--verify-routes", action="store_true", help="check one route with bounded public reads")
    parser.add_argument("--bridge-history", action="store_true",
                        help="use a free verification slot for one old Bridge2 or Circle withdrawal")
    args = parser.parse_args(argv)
    now = int(time.time())
    progress = RouteProgress((args.dry_run or utils.DATA_DIR) / "rotations/route_progress.json", now)
    doc = run(utils.DATA_DIR, utils.load_config(), now, output=args.dry_run,
              verify=partial(settlement_reader.read, progress=progress) if args.verify_routes else None,
              follow=partial(bridge_history.read, progress=progress, payout_lookback=bridge2.LEDGER_LAG_S)
              if args.bridge_history else None)
    c = doc["coverage"]
    print(f"Split funding {doc['status']}, {c['indexed']}/{c['configured']} anchor ledgers, "
          f"{c['recipients']} observed depositors, {len(doc['findings'])} leads, "
          f"{len(doc['research_pairs'])} unlinked pairs, {len(doc['ledger_queue'])} ledgers queued, "
          f"{doc['registered']} new or updated, {doc['seconds']}s")
    print("Cross-chain verification", c["verification"])
    print("Bridge history", c["bridge_history"])
    for issue in c["issues"]:
        print(f"  {issue}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
