"""The daily digest: one quiet message a day so silence has a meaning.

Only CRITICAL and HIGH reach the phone, and that is right — the first trace run
after ntfy went live pushed 24 notices in a minute. But it leaves the operator
unable to tell a quiet day from a dead system, or to see a lead creeping up the
casebook without being paged for it. One low-priority message at a fixed hour
answers the three questions a copy-trader has every morning:

  * Is he still trading from the wallet I follow, and is his silence normal?
  * Which of his wallets are live — the set the owner should be following today?
  * Did anything move — new suspects, a vote gate opening, a watched wallet?
  * Is the system alive — feeds fresh, alerts delivering, data current?

Pure functions over the committed readings; `scripts/send_digest.py` loads the
files, decides whether today's digest is due and sends it once.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src import execution_program as ep

DIGEST_HOUR_UTC = 7
TOP_SUSPECTS = 3
WORLD_TIERS = ("CONFIRMED", "PROBABLE")


def _short(address: str | None) -> str:
    address = str(address or "")
    return f"{address[:10]}…" if len(address) > 12 else address


def _money(value) -> str:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "n/a"
    if abs(value) >= 1e9:
        return f"${value / 1e9:.2f}B"
    if abs(value) >= 1e6:
        return f"${value / 1e6:.1f}M"
    if abs(value) >= 1e3:
        return f"${value / 1e3:.0f}K"
    return f"${value:.0f}"


def _age(stamp, now: datetime) -> str:
    """Human age of an ISO timestamp or epoch ms; 'unknown' when unreadable."""
    when = None
    if isinstance(stamp, (int, float)) and stamp > 0:
        when = datetime.fromtimestamp(float(stamp) / 1000, tz=UTC)
    elif isinstance(stamp, str) and stamp:
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
        except ValueError:
            when = None
    if when is None:
        return "unknown"
    minutes = max(0, int((now - when).total_seconds() // 60))
    if minutes < 90:
        return f"{minutes}m ago"
    hours = minutes / 60
    if hours < 36:
        return f"{hours:.0f}h ago"
    return f"{hours / 24:.1f}d ago"


def due(last_sent_day: str | None, now: datetime, hour_utc: int = DIGEST_HOUR_UTC) -> bool:
    """Once a day, from `hour_utc` on. A day already sent is never sent twice."""
    if now.hour < hour_utc:
        return False
    return last_sent_day != now.strftime("%Y-%m-%d")


def target_section(readings: dict, now: datetime) -> dict:
    dormancy = ((readings.get("dormancy") or {}).get("dormancy")) or {}
    stats = dormancy.get("stats") or {}
    account = readings.get("account_value") or {}
    return {
        "last_fill": _age(readings.get("fills_newest_ms"), now),
        "silent_days": dormancy.get("silent_days"),
        "p90": stats.get("p90"),
        "max_gap": stats.get("max"),
        "unusual": bool(dormancy.get("unusual")),
        "unprecedented": bool(dormancy.get("unprecedented")),
        "value": account.get("total"),
    }


def hunt_section(readings: dict, config: dict | None) -> dict:
    config = config or {}
    known = {str(w).lower() for w in (config.get("known_self_wallets") or []) if isinstance(w, str)}
    known.add(str(config.get("target_wallet") or "").lower())
    roster = readings.get("roster") or {}
    rows = roster.get("wallets") if isinstance(roster.get("wallets"), list) else []
    counts = {"CONFIRMED": 0, "PROBABLE": 0, "POSSIBLE": 0}
    for row in rows:
        if not isinstance(row, dict):
            continue
        tier = row.get("tier")
        if tier in counts and str(row.get("wallet") or "").lower() not in known:
            counts[tier] += 1
    casebook = readings.get("casebook") or {}
    cases = casebook.get("cases") if isinstance(casebook.get("cases"), list) else []
    suspects = []
    for case in cases:
        if not isinstance(case, dict) or case.get("known") or case.get("excluded"):
            continue
        hl = case.get("hl") or {}
        suspects.append({"address": case.get("address"), "p_now": case.get("p_now"),
                         "on_hl": hl.get("on_hl"), "value": hl.get("value"),
                         "headline": str(case.get("headline") or "")[:70]})
        if len(suspects) >= TOP_SUSPECTS:
            break
    watch = readings.get("watchlist") or {}
    watched = watch.get("wallets") if isinstance(watch.get("wallets"), list) else []
    return {"tiers": counts, "suspects": suspects, "watched": len(watched),
            "his_wallets": his_wallets(watched, known),
            "handoffs": len(((readings.get("dormancy") or {}).get("handoffs")) or {})}


def his_wallets(watched: list, known: set) -> list[dict]:
    """The set beyond the target that the owner should be following: his known
    wallets (config) and every roster-CONFIRMED wallet, with what each is doing.

    Read off the close watch, which reads them every run. A wallet under watch as
    a QUESTION (`config.watch_wallets`, source `config` but not known) is not his
    until a tier says so, and is left out.
    """
    out = []
    for row in watched:
        if not isinstance(row, dict):
            continue
        address = str(row.get("address") or "").lower()
        why = str(row.get("why") or "")
        confirmed = row.get("source") == "roster" and why.startswith("roster CONFIRMED")
        if not address or not (address in known or confirmed):
            continue
        out.append({"address": address, "value": row.get("account_value"),
                    "last_fill_ms": row.get("last_fill_ms"),
                    "how": "known" if address in known else "confirmed"})
    out.sort(key=lambda r: -(r.get("last_fill_ms") or 0))
    return out


def execution_section(readings: dict) -> dict:
    census = ep.merge_census(readings.get("census"), readings.get("tape_census"))
    probe = {"clip_match_ratio": 1.0, "clips_compared": 9, "clips_matched": 9}
    gate_open = bool(census and ep.is_discriminating(probe, census))
    report = readings.get("execution") or {}
    matches = report.get("matches") if isinstance(report.get("matches"), list) else []
    tape = readings.get("tape") or {}
    tape_census = readings.get("tape_census") or {}
    return {
        "gate_open": gate_open,
        "ceiling": (census or {}).get("comparable_upper"),
        "attempted": (census or {}).get("attempted"),
        "comparable": (readings.get("census") or {}).get("population"),
        "discriminating": sum(1 for m in matches if isinstance(m, dict) and m.get("discriminating")),
        "read": report.get("wallets_checked"),
        "candidates": report.get("candidates"),
        "sketch_wallets": tape_census.get("sketch_wallets"),
        "tape_ceiling": tape_census.get("comparable_upper"),
        "cadence_matches": len(report.get("cadence_matches") or []),
        "p99": (census or {}).get("ratio_p99")
        if ((census or {}).get("population") or 0) >= ep.MIN_CENSUS_POPULATION else None,
        "p99_population": (census or {}).get("population"),
        "p99_source": (census or {}).get("ratio_p99_source"),
        "tape_hits": len(tape_census.get("hits") or []),
        "newcomer_handoffs": len(tape.get("newcomer_handoffs") or []),
        "tape_source": tape.get("source"),
        "tape_seconds": tape.get("window_seconds"),
        "cofire_hits": int(((tape.get("cofire") or {}).get("hits")) or 0),
        "cofire_his_windows": (tape.get("cofire") or {}).get("his_windows"),
    }


def cofire_history_section(readings: dict) -> dict | None:
    """The co-firing census over his stored sessions (src/cofire_history.py)."""
    doc = readings.get("cofire_history")
    if not isinstance(doc, dict) or not isinstance(doc.get("coverage"), dict):
        return None
    cov, rate = doc["coverage"], doc.get("base_rate") or {}
    controls = [c for c in doc.get("controls") or [] if isinstance(c, dict)]
    return {"sessions_read": cov.get("sessions_read"), "sessions": cov.get("sessions"),
            "hits": len(doc.get("hits") or []),
            "population": rate.get("wallets"), "hit_rate": rate.get("hit_rate"),
            "controls_seen": sum(1 for c in controls if c.get("seen")),
            "controls_hit": sum(1 for c in controls if c.get("hit")),
            "controls": len(controls)}


def replica_section(readings: dict) -> dict | None:
    """His world's action history from the replica feed (scripts/sweep_replica_actions.py)."""
    doc = readings.get("replica")
    if not isinstance(doc, dict) or not isinstance(doc.get("dataset"), dict):
        return None
    ds = doc["dataset"]
    return {"wallets": len(doc.get("users") or []), "agents": doc.get("agents_total"),
            "outside": doc.get("outside_total"), "reused": len(doc.get("agent_reused") or []),
            "behind_blocks": ds.get("behind_blocks"), "backfill_complete": bool(ds.get("backfill_complete")),
            "unread_blocks": ds.get("backfill_unread_blocks"),
            "history_through": ds.get("history_through")}


def treasury_section(readings: dict) -> dict | None:
    """The treasury-session census (scripts/census_treasury_sessions.py)."""
    doc = readings.get("treasury")
    if not isinstance(doc, dict) or not isinstance(doc.get("summary"), dict):
        return None
    known = doc.get("known_wallets") or {}
    return {"sessions_read": doc.get("sessions_read"), "sessions": doc.get("sessions_total"),
            "hits": len(doc.get("hits") or []), "seen": doc["summary"].get("wallets_seen"),
            "controls_present": sum(1 for r in known.values() if (r or {}).get("sessions_with")),
            "controls_hit": sum(1 for r in known.values() if (r or {}).get("hit")),
            "controls": len(known)}


def venue_section(readings: dict) -> dict | None:
    """The venue population sample and the client census (scripts/sample_venue.py,
    scripts/census_client_fingerprint.py)."""
    venue = readings.get("venue")
    client = readings.get("client_census")
    if not isinstance(venue, dict) and not isinstance(client, dict):
        return None
    vs = (venue or {}).get("summary") or {}
    rate = (client or {}).get("base_rate") or {}
    return {"takers": vs.get("wallets"), "outcome_traders": vs.get("outcome_traders"),
            "program_takers": vs.get("program_takers"),
            "outcome_in_sessions": len((venue or {}).get("outcome_in_his_sessions") or []),
            "clients_measured": rate.get("measured"), "his_class": rate.get("his_class"),
            "his_class_upper": rate.get("upper")}


def screen_section(readings: dict) -> dict:
    """The day-by-day venue screen for his script (`src/program_screen.py`)."""
    doc = readings.get("program_screen") or {}
    summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    hits = doc.get("hits") if isinstance(doc.get("hits"), dict) else {}
    silent = sorted((w for w, h in hits.items() if isinstance(h, dict) and h.get("silent_days")),
                    key=lambda w: -len(hits[w]["silent_days"]))
    return {"days_read": summary.get("days_read"),
            "silent_days_read": summary.get("silent_days_read"),
            "pending_days": doc.get("pending_days"),
            "hit_wallets": summary.get("hit_wallets"),
            "silent_hit_wallets": silent[:3],
            "target_found_days": summary.get("target_found_days"),
            "target_measurable_days": summary.get("target_measurable_days")}


def discovery_section(readings: dict) -> dict:
    """What the L1 walk did on its last run: the one vector that reaches an
    address nobody has seen, and the one that was dead for a month while every
    run read `ok` (2026-10-13)."""
    expansion = ((readings.get("graph") or {}).get("health") or {}).get("expansion") or {}
    refreshed = set(expansion.get("refreshed_wallets") or [])
    expanded = [w for w in (expansion.get("wallets_expanded") or []) if w not in refreshed]
    return {"status": expansion.get("status"),
            "lookups": expansion.get("lookups"),
            "new_wallets": len(expanded),
            "refreshed": len(refreshed),
            "new_edges": expansion.get("new_edges"),
            "pending": expansion.get("frontier_eligible"),
            "last_expansion_at": expansion.get("last_expansion_at")}


def health_section(readings: dict, now: datetime) -> dict:
    alerts = readings.get("alerts") or {}
    recent = alerts.get("recent") if isinstance(alerts.get("recent"), list) else []
    since = now - timedelta(hours=24)
    paged = []
    for item in recent:
        if not isinstance(item, dict):
            continue
        try:
            at = datetime.fromisoformat(str(item.get("at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        subject = str(item.get("subject") or "")
        if at >= since and ("] CRITICAL:" in subject or "] HIGH:" in subject):
            paged.append(subject.split("] ", 1)[-1][:60])
    blind = []
    for group in ("feed_other", "feed_watch"):
        blind.extend(sorted(((readings.get(group) or {}).get("blind_since") or {}).keys()))
    return {
        "alerts_healthy": alerts.get("healthy"),
        "undelivered": alerts.get("undelivered"),
        "paged_24h": paged,
        "blind_feeds": blind,
        "stale_feeds": [{"feed": p.get("feed"), "problem": p.get("problem"),
                         "age_minutes": p.get("age_minutes")}
                        for p in (readings.get("stale_feeds") or []) if isinstance(p, dict)],
        "data_age": _age((readings.get("index") or {}).get("last_updated"), now),
        "risk": (readings.get("risk") or {}).get("level"),
        "risk_score": (readings.get("risk") or {}).get("score"),
        "scan_policy": (readings.get("scans") or {}).get("policy"),
    }


def decisions_section(readings: dict, config: dict | None, now: datetime) -> dict:
    """What waits on the operator (src/decisions.py)."""
    from src import decisions
    return decisions.pending(config or {}, readings.get("casebook"), now,
                             gcr=readings.get("gcr_wallets"))


def hedge_section(readings: dict) -> dict | None:
    """Who holds his size on the other side of his book (scripts/check_hedge_match.py).
    None before its first reading."""
    doc = readings.get("hedge_match")
    if not isinstance(doc, dict) or not doc.get("computed_at") and not doc.get("pools"):
        return None
    pools = [p for p in doc.get("pools") or [] if isinstance(p, dict)]
    matches = [m for m in doc.get("matches") or [] if isinstance(m, dict)]
    rarest = sorted(matches, key=lambda m: m.get("chance_any") if m.get("chance_any") is not None
                    else float("inf"))[:2]
    return {"read_ok": doc.get("read_ok"), "error": doc.get("error"),
            "pools": len(pools), "pools_read": sum(1 for p in pools if p.get("read_ok")),
            "recall": doc.get("control_recall") or {}, "counts": doc.get("counts") or {},
            "rarest": [{k: m.get(k) for k in ("address", "coin", "side", "size", "chance_any", "on_hl")}
                       for m in rarest]}


def base_section(readings: dict) -> dict | None:
    """His wallets on Base (scripts/check_base.py): the tip, the history behind
    it, and the relay findings. None before the tip's first reading."""
    tip = readings.get("base")
    if not isinstance(tip, dict) or not tip:
        return None
    history = readings.get("base_history") if isinstance(readings.get("base_history"), dict) else {}
    findings = [f for f in (tip.get("findings") or []) + (history.get("findings") or [])
                if isinstance(f, dict)]
    return {"read_ok": tip.get("read_ok"), "error": tip.get("error"),
            "wallets": len(tip.get("watched") or []), "lag_seconds": tip.get("lag_seconds"),
            "history_read_ok": history.get("read_ok"), "history_error": history.get("error"),
            "history_complete": bool(history.get("complete")),
            "through_day": history.get("through_day"), "findings": len(findings)}


def build(readings: dict, config: dict | None, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    return {
        "day": now.strftime("%Y-%m-%d"),
        "computed_at": now.isoformat(),
        "target": target_section(readings, now),
        "hunt": hunt_section(readings, config),
        "decisions": decisions_section(readings, config, now),
        "execution": execution_section(readings),
        "discovery": discovery_section(readings),
        "cofire_history": cofire_history_section(readings),
        "replica": replica_section(readings),
        "treasury": treasury_section(readings),
        "venue": venue_section(readings),
        "screen": screen_section(readings),
        "hedge": hedge_section(readings),
        "base": base_section(readings),
        "health": health_section(readings, now),
    }


def _stale_line(stale: list[dict]) -> str | None:
    """One line naming what is not updating, oldest first. None when all fresh."""
    if not stale:
        return None
    parts = []
    for row in stale[:4]:
        age = row.get("age_minutes")
        if isinstance(age, (int, float)):
            parts.append(f"{row.get('feed')} {age / 1440:.1f}d" if age >= 2880
                         else f"{row.get('feed')} {age / 60:.0f}h")
        else:
            parts.append(f"{row.get('feed')} ({row.get('problem')})")
    more = f", +{len(stale) - 4} more" if len(stale) > 4 else ""
    return (f"STALE: {len(stale)} feed(s) not updating - {', '.join(parts)}{more}. "
            f"What follows from them is that old.")


def digest_now(digest: dict) -> datetime:
    try:
        return datetime.fromisoformat(digest["computed_at"])
    except (KeyError, TypeError, ValueError):
        return datetime.now(UTC)


def render(digest: dict) -> tuple[str, str]:
    """(title, body) for a phone screen: short lines, the answer first."""
    t, h, e, s = digest["target"], digest["hunt"], digest["execution"], digest["health"]
    if t["unprecedented"]:
        silence = f"UNPRECEDENTED silence {t['silent_days']}d (longest ever {t['max_gap']}d)"
    elif t["unusual"]:
        silence = f"UNUSUAL silence {t['silent_days']}d (his p90 {t['p90']}d)"
    else:
        silence = f"silence {t['silent_days']}d, normal (p90 {t['p90']}d)"
    lines = [
        f"Target: last fill {t['last_fill']}; {silence}; value {_money(t['value'])}.",
    ]
    stale_line = _stale_line(s.get("stale_feeds") or [])
    if stale_line:
        # First, above the target: every line below that comes from one of these
        # feeds is as old as the feed. From 2026-10-28 to 2026-11-13 the roster,
        # casebook, dormancy and six more were 16 days stale while this digest
        # said "feeds fresh" every morning — it looked only for BLIND feeds.
        lines.insert(0, stale_line)
    if h.get("his_wallets"):
        parts = []
        for row in h["his_wallets"]:
            last = row.get("last_fill_ms")
            state = (f"traded {_age(last, digest_now(digest))}" if last else "no fill seen")
            parts.append(f"{_short(row['address'])} {state}, {_money(row['value'])}")
        lines.append("His other wallets: " + "; ".join(parts) + ".")
    tiers = h["tiers"]
    lines.append(f"Hunt: {tiers['CONFIRMED']} confirmed / {tiers['PROBABLE']} probable / "
                 f"{tiers['POSSIBLE']} possible beyond his known wallets; {h['watched']} watched; "
                 f"{h['handoffs']} dormancy handoff(s).")
    if h["suspects"]:
        parts = []
        for row in h["suspects"]:
            p = row.get("p_now")
            pct = f"{100 * p:.2f}%" if isinstance(p, (int, float)) else "n/a"
            where = f"HL {_money(row['value'])}" if row.get("on_hl") else "not on HL"
            parts.append(f"{_short(row['address'])} {pct} ({where})")
        lines.append("Top suspects: " + "; ".join(parts) + ".")
    from src import decisions
    ruling = decisions.render_line(digest.get("decisions") or {}, _short)
    if ruling:
        lines.append(ruling)
    gate = "OPEN" if e["gate_open"] else "closed"
    ceiling = f"{100 * e['ceiling']:.1f}%" if isinstance(e["ceiling"], (int, float)) else "unmeasured"
    measured = ""
    if e.get("p99_population") and e.get("p99") is not None:
        measured = (f"; strangers' p99 match {100 * e['p99']:.0f}% of shared clips over "
                    f"{e['p99_population']} controls ({e.get('p99_source') or 'leaderboard'})")
    lines.append(f"Execution vote gate {gate}: false-match ceiling {ceiling} "
                 f"({e['attempted'] or 0} read, {e['comparable'] or 0} comparable){measured}; "
                 f"{e['discriminating']} rare match(es) among {e['read'] or 0} candidates read; "
                 f"{e.get('cadence_matches') or 0} paced like his script.")
    tape_ceiling = (f"{100 * e['tape_ceiling']:.1f}%" if isinstance(e["tape_ceiling"], (int, float))
                    else "unmeasured")
    covered = (f"{e['tape_seconds'] / 60:.0f} min continuous" if e.get("tape_source") == "sqd"
               and isinstance(e.get("tape_seconds"), (int, float))
               else f"{e.get('tape_seconds') or 0}s sample")
    lines.append(f"Tape ({covered}): {e['sketch_wallets'] or 0} wallets sketched, ceiling "
                 f"{tape_ceiling}, {e['tape_hits']} program hit(s), {e['cofire_hits']} co-firing "
                 f"hit(s), {e['newcomer_handoffs']} newcomer handoff(s).")
    ch = digest.get("cofire_history")
    if ch:
        rate = (f"{100 * ch['hit_rate']:.2f}% of {ch['population']}" if isinstance(ch.get("hit_rate"), (int, float))
                else f"unmeasured over {ch.get('population') or 0}")
        lines.append(f"History co-firing: {ch['sessions_read'] or 0}/{ch['sessions'] or 0} of his sessions "
                     f"read, {ch['hits']} hit(s), base rate {rate}; his known wallets: "
                     f"{ch['controls_seen']}/{ch['controls']} on his tape, {ch['controls_hit']} co-firing.")
    rp = digest.get("replica")
    if rp:
        lag = (f"{rp['behind_blocks'] / 50_400:.0f}h behind" if isinstance(rp.get("behind_blocks"), (int, float))
               else "no cursor")
        left = (f" ({rp['unread_blocks'] / 1e6:.1f}M blocks left to backfill)"
                if isinstance(rp.get("unread_blocks"), (int, float)) and rp["unread_blocks"] > 0 else "")
        hist = ("complete" if rp.get("backfill_complete")
                else f"read through {str(rp['history_through'])[:10]}{left}" if rp.get("history_through")
                else "not read yet")
        lines.append(f"Action history: {rp['wallets']} wallets, {rp['agents'] or 0} agents ever approved, "
                     f"{rp['outside'] or 0} outside destinations, {rp['reused']} agent(s) reused by another "
                     f"account; feed {lag}, history {hist}.")
    tr = digest.get("treasury")
    if tr:
        lines.append(f"Treasury sessions: {tr['sessions_read'] or 0}/{tr['sessions'] or 0} read, "
                     f"{tr['seen'] or 0} accounts seen, {tr['hits']} hit(s); known wallets present in "
                     f"{tr['controls_present']}/{tr['controls']}, {tr['controls_hit']} hit.")
    vn = digest.get("venue")
    if vn:
        upper = (f"{100 * vn['his_class_upper']:.1f}%" if isinstance(vn.get("his_class_upper"), (int, float))
                 else "unmeasured")
        lines.append(f"Venue: {vn['takers'] or 0} takers sampled, {vn['program_takers'] or 0} program-shaped, "
                     f"{vn['outcome_traders'] or 0} outcome traders ({vn['outcome_in_sessions']} in his sessions); "
                     f"clients: {vn['his_class'] or 0}/{vn['clients_measured'] or 0} in his class "
                     f"(ceiling {upper}).")
    d = digest["discovery"]
    sc = digest.get("screen") or {}
    if sc.get("days_read"):
        named = ("; on his SILENT days: " + ", ".join(_short(w) for w in sc["silent_hit_wallets"])
                 if sc.get("silent_hit_wallets") else "")
        lines.append(f"Script screen: {sc['silent_days_read'] or 0} silent + "
                     f"{(sc['days_read'] or 0) - (sc['silent_days_read'] or 0)} active day(s) read "
                     f"({sc.get('pending_days') or 0} to go); {sc.get('hit_wallets') or 0} other "
                     f"wallet(s) with his sizes and cadence{named}; found him on "
                     f"{sc.get('target_found_days') or 0}/{sc.get('target_measurable_days') or 0} "
                     f"of his own days.")
    hd = digest.get("hedge")
    if hd:
        if hd.get("read_ok") is False:
            lines.append(f"Hedge match: unread ({hd.get('error') or 'no pool read'}).")
        else:
            r, c = hd.get("recall") or {}, hd.get("counts") or {}
            named = "; ".join(
                f"{_short(m['address'])} {m['side']} {float(m['size'] or 0):,.0f} {m['coin']} "
                f"({'HL' if m.get('on_hl') else 'not on HL'}, chance {float(m['chance_any'] or 0):.2f})"
                for m in hd.get("rarest") or [])
            lines.append(f"Hedge match: {hd['pools_read']}/{hd['pools']} pools read, his own hedge "
                         f"wallets found {r.get('found') or 0}/{r.get('read') or 0}; "
                         f"{c.get('matches') or 0} match(es), {c.get('hl') or 0} on Hyperliquid, "
                         f"{c.get('hl_rare') or 0} rare there" + (f": {named}." if named else "."))
    bs = digest.get("base")
    if bs:
        if bs.get("read_ok") is False:
            lines.append(f"Base: tip unread ({bs.get('error') or 'no block read'}).")
        else:
            lag = bs.get("lag_seconds")
            behind = "lag unknown" if lag is None else f"{lag / 60:.0f} min behind"
            if bs.get("history_complete"):
                past = "history complete"
            elif bs.get("history_read_ok") is False:
                past = f"history unread ({bs.get('history_error') or 'no block read'})"
            elif bs.get("through_day"):
                past = f"history read through {bs['through_day']}, catching up"
            else:
                past = "history not started"
            lines.append(f"Base: {bs['wallets']} wallet(s) at the tip ({behind}); {past}; "
                         f"{bs['findings']} relay finding(s).")
    if d.get("lookups") is None:
        lines.append("Discovery: no graph reading.")
    else:
        lines.append(f"Discovery: {d['lookups']} lookup(s) last run, {d['new_wallets']} new "
                     f"wallet(s) walked, {d['refreshed']} re-read, {d['new_edges'] or 0} new "
                     f"edge(s), {d['pending'] or 0} pending.")
    health = "healthy" if s["alerts_healthy"] else "FAILING"
    stale = s.get("stale_feeds") or []
    if s["blind_feeds"]:
        blind = f"; BLIND: {', '.join(s['blind_feeds'])}"
    elif stale:
        blind = f"; {len(stale)} feed(s) STALE"
    else:
        blind = "; feeds fresh"
    lines.append(f"System: alerts {health} ({s['undelivered'] or 0} undelivered){blind}; "
                 f"data {s['data_age']}; risk {s['risk']} {s['risk_score']}; "
                 f"behaviour policy {s['scan_policy']}.")
    if s["paged_24h"]:
        lines.append("Paged last 24h: " + " | ".join(s["paged_24h"][:4]) + ".")
    else:
        lines.append("Paged last 24h: nothing.")
    return f"Ezekiel daily {digest['day']}", "\n".join(lines)
