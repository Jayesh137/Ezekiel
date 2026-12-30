"""Spend one existing inspection slot on overlooked order-aware scans.

The comparison set is selected by past investigations. Its ordinal ranks are
only for allocating attention. It must never feed the leaderboard distribution,
self-match backtest, evidence votes, odds or alert gates.
"""

import math
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from src import thresholds as th
from src.not_wallets import ADDRESS


def _date(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _score(value):
    return type(value) in (float, int) and 0 <= value <= 1 and math.isfinite(value)


def _blocked(config, casebook):
    result = {str(config.get("target_wallet")).lower()}
    for field in ("known_self_wallets", "excluded_addresses", "known_service_addresses", "watch_wallets"):
        for item in config.get(field) or []:
            result.add(str(item.get("address") if isinstance(item, dict) else item).lower())
    for wallet, ruling in (config.get("casebook_rulings") or {}).items():
        if isinstance(ruling, dict) and ruling.get("verdict") in ("not_him", "him"):
            result.add(wallet.lower())
    for field in ("cases", "rejected"):
        for row in (casebook or {}).get(field) or []:
            if isinstance(row, dict) and (field == "rejected" or row.get("known") or row.get("excluded")
                                          or row.get("ruling") in ("not_him", "him")):
                result.add(str(row.get("address")).lower())
    return result


def _eligible(row):
    return (row.get("tier") == "WATCH" and not row.get("known_self") and not row.get("vectors")
            and not row.get("is_service") and not (row.get("evidence") or {}).get("style_vetoes"))


def _sample(c, now, window):
    history = c.get("score_history")
    last = history[-1] if isinstance(history, list) and history else None
    if (not isinstance(last, dict) or last.get("scoring_schema") != th.SCORING_SCHEMA
            or c.get("latest_scoring_schema") != th.SCORING_SCHEMA):
        return "missing_or_old_schema"
    scored = _date(last.get("scan_time"))
    checked = _date(c.get("last_checked"))
    if (not scored or scored != _date(c.get("last_scored") or c.get("last_seen"))
            or not now - window < scored <= now
            or (c.get("last_checked") is not None and (not checked or checked > now))):
        return "outside_window_or_inconsistent_time"
    evidence = c.get("latest_evidence")
    if not isinstance(evidence, dict) or evidence.get("vetoes") != []:
        return "veto_or_missing_style_check"
    rarity = evidence.get("market_rarity")
    score = rarity.get("score_without_bonus") if isinstance(rarity, dict) else None
    if (not _score(score) or not _score(last.get("score")) or not _score(c.get("latest_score"))
            or last["score"] != c["latest_score"] or score > last["score"]):
        return "inconsistent_score"
    dims = last.get("dimensions")
    if not isinstance(dims, dict) or dims.get("order_profile") is None:
        return "no_order_profile"
    measured = {k: v for k, v in dims.items() if v is not None}
    if not all(isinstance(k, str) and _score(v) for k, v in measured.items()):
        return "inconsistent_dimensions"
    return {"wallet": c["wallet"].lower(), "score_without_bonus": score, "measured": sorted(measured),
            "scored_at": scored.isoformat(), "expires_at": (scored + window).isoformat(),
            "last_checked": checked.isoformat() if checked else None,
            "last_read_status": c.get("last_read_status") or "unknown", "review_only": True}


def build_review(candidates, rows, config, *, as_of, cohort, casebook=None):
    """Compare the latest documented score per eligible wallet, never its peak."""
    if as_of.tzinfo is None:
        raise ValueError("review cutoff must have a timezone")
    days = (config.get("scanner") or {}).get("fills_lookback_days", 21)
    window = timedelta(days=days)
    coverage = {"retained": len(candidates), "comparable": 0, "undersized": 0, "groups": 0}
    leads = []
    report = {"status": "controls_unavailable", "window_days": days, "schema": th.SCORING_SCHEMA,
              "coverage": coverage, "leads": leads, "min_peers": th.FALLBACK_MIN_POPULATION,
              "min_percent_below": th.FALLBACK_WATCHLIST_PERCENTILE,
              "caveat": "Selected scans only. Shared strategies, bots or markets can produce the same profile."}
    controls = cohort.get("wallets") if isinstance(cohort, dict) else None
    frozen = cohort.get("frozen_at_ms") if isinstance(cohort, dict) else None
    if (not isinstance(controls, list) or not controls or type(frozen) is not int
            or not 0 < frozen <= as_of.timestamp() * 1000
            or any(not ADDRESS.fullmatch(str(w).lower()) for w in controls)):
        return report
    blocked = _blocked(config, casebook) | {w.lower() for w in controls}
    eligible = {r["wallet"].lower() for r in rows if _eligible(r)} - blocked
    groups = defaultdict(list)
    skipped = Counter()
    counts = Counter(str(c.get("wallet")).lower() for c in candidates)
    for c in candidates:
        wallet = str(c.get("wallet")).lower()
        if wallet not in eligible or counts[wallet] != 1 or not ADDRESS.fullmatch(wallet):
            skipped["excluded_or_duplicate"] += 1
            continue
        sample = _sample(c, as_of, window)
        if isinstance(sample, str):
            skipped[sample] += 1
            continue
        groups[tuple(sample["measured"])].append(sample)
    for group in groups.values():
        peers = len(group) - 1
        if peers < th.FALLBACK_MIN_POPULATION:
            coverage["undersized"] += len(group)
            continue
        coverage["comparable"] += len(group)
        coverage["groups"] += 1
        scores = sorted(r["score_without_bonus"] for r in group)
        for sample in group:
            # Strictly lower excludes self and treats every tie as a loss.
            below = bisect_left(scores, sample["score_without_bonus"])
            if 100 * below >= th.FALLBACK_WATCHLIST_PERCENTILE * peers:
                leads.append({**sample, "rank": len(group) - below, "peers": peers})
    # Prefer the best conservative rank fraction, then the unboosted score.
    leads.sort(key=lambda r: (r["rank"] / (r["peers"] + 1), -r["score_without_bonus"], r["wallet"]))
    coverage["skipped"] = dict(skipped)
    report["status"] = "ok" if coverage["groups"] else "insufficient_peers"
    return report


def next_review(roster, config, casebook, seen, *, as_of):
    """Use the roster hour to rotate. Current rulings and wall time can veto a stored lead."""
    report = roster.get("behaviour_review")
    stamp = _date(roster.get("computed_at"))
    if (not isinstance(report, dict) or report.get("status") != "ok" or report.get("schema") != th.SCORING_SCHEMA
            or not stamp or as_of.tzinfo is None or stamp > as_of or not report.get("leads")):
        return None
    blocked = _blocked(config, casebook) | seen
    eligible = {r["wallet"] for r in roster.get("wallets") or [] if isinstance(r, dict) and _eligible(r)}
    options = []
    for item in report["leads"]:
        if not isinstance(item, dict) or item.get("review_only") is not True:
            continue
        wallet = item.get("wallet")
        expiry = _date(item.get("expires_at"))
        scored = _date(item.get("scored_at"))
        if (isinstance(wallet, str) and wallet in eligible and wallet not in blocked
                and scored and expiry and scored <= stamp and as_of < expiry):
            options.append(wallet)
    if not options:
        return None
    hour = int(stamp.timestamp() // 3600)
    if hour % 2 and len(options) > 1:
        return options[1 + (hour // 2) % (len(options) - 1)]
    return options[0]
