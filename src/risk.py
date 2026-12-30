# src/risk.py
"""Unified Migration Risk Score.

Turns every scattered signal into one 0-100 posture so the user has a single
number that answers "how likely is it the trader is migrating right now, and do we
have a lead?". High score = act now: check the top candidate.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import thresholds as th
from src.utils import (
    DATA_DIR,
    account_value_components,
    candidate_current_score,
    candidate_scored_by_current_scorer,
    load_all_records,
    load_config,
    now_ms,
    read_cursor,
    save_latest,
    write_cursor,
)

# Points each signal contributes at full strength (sum = 100).
WEIGHTS = {
    "silence": 18,          # target stopped trading
    "drawdown": 12,         # account value collapsed (wiped -> fresh start)
    "l1_outbound": 8,       # USDC left on Arbitrum
    "hl_native_outbound": 10,   # funds moved inside HL to a non-self wallet
    "top_candidate": 22,    # a wallet trades like the target
    "correlation": 15,      # exit amount re-appeared as a fresh bridge deposit
    "linkage": 10,          # shared funder / address reuse with a candidate
    "xyz_abandoned": 5,     # stopped trading the signature HIP-3 markets
}


# Fund-movement signals only count as "migrating right now" for this long.
# Without a bound, one outbound transfer ever contributes points forever.
RECENT_SIGNAL_DAYS = 21


def _detected_ts(finding: dict) -> float:
    """Unix seconds for a fund-flow finding's detection time. Unparseable or
    missing timestamps are treated as ancient so they cannot latch a signal on."""
    raw = finding.get("detected_at")
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _level(score: float) -> str:
    if score >= 75:
        return "CRITICAL"
    if score >= 50:
        return "ELEVATED"
    if score >= 25:
        return "GUARDED"
    return "LOW"


def _resolved_thresholds() -> dict:
    """The thresholds actually in force, same resolution the scanner uses."""
    report = th.load_backtest_report(DATA_DIR.parent / "profile")
    return th.resolve(load_config()["alert_thresholds"], report)


def compute_risk_score(signals: dict, thresholds: dict | None = None) -> dict:
    """Pure scoring. `signals` carries normalized inputs; returns score + factors.

    `thresholds` must be a resolved set from thresholds.resolve(); when omitted it
    is loaded, so a direct caller still scores against the thresholds in force
    rather than a literal.
    """
    if thresholds is None:
        thresholds = _resolved_thresholds()
    factors = []

    def add(key, fraction, label):
        pts = round(WEIGHTS[key] * max(0.0, min(1.0, fraction)), 1)
        if pts > 0:
            factors.append({"signal": key, "points": pts, "label": label})
        return pts

    total = 0.0
    days_silent = signals.get("days_silent", 0) or 0
    total += add("silence", days_silent / 10.0, f"Target silent {days_silent:.1f}d")

    drawdown = signals.get("drawdown_pct", 0) or 0
    total += add("drawdown", drawdown / 0.5, f"Account down {drawdown*100:.0f}% from high-water")

    if signals.get("l1_outbound"):
        total += add("l1_outbound", 1.0, "Outbound USDC on Arbitrum L1")

    if signals.get("hl_native_outbound"):
        total += add("hl_native_outbound", 1.0, "Funds sent to a new wallet inside Hyperliquid")

    # Scaled between the resolved gate and the proven self-match ceiling. The old
    # (top - 0.65) / 0.35 band reached full weight only at a similarity of 1.0,
    # which no wallet can attain: the trader scores 0.7163 against his own
    # history. A candidate at the CONFIRMED threshold therefore earned 2.9 of 22
    # points, and the single strongest signal the system has was worth almost
    # nothing in the number it reports.
    top = signals.get("top_candidate_score", 0) or 0
    strength = th.behavioural_strength(top, thresholds)
    if strength > 0:
        total += add("top_candidate", strength, f"Behavioral candidate at {top*100:.0f}%")

    corr = signals.get("correlation_confidence", 0) or 0
    if corr > 0:
        total += add("correlation", corr, f"Deposit/withdrawal correlation {corr*100:.0f}%")

    if signals.get("linkage_hit"):
        total += add("linkage", 1.0, "Shared funder / address reuse with a candidate")

    if signals.get("xyz_abandoned"):
        total += add("xyz_abandoned", 1.0, "Stopped trading signature HIP-3 (xyz:) markets")

    score = round(min(100.0, total), 1)
    factors.sort(key=lambda f: f["points"], reverse=True)
    return {
        "score": score,
        "level": _level(score),
        "factors": factors,
        "top_candidate_wallet": signals.get("top_candidate_wallet"),
    }


def _xyz_abandoned(fills: list[dict], days: float = 10, holds_xyz: bool | None = None) -> bool:
    """True if the target used to trade xyz: markets but has not in `days` days.

    Never while he still HOLDS an xyz: book in this account: holding is not
    leaving. Measured 2026-09-17: last xyz fill 2026-08-14, while four xyz
    positions (~$13.2M notional, $6.67M margin) sat open, so the factor added
    5 migration points for a book he had not moved. `holds_xyz` None (the
    account reading could not be understood) keeps the fill-only answer.
    """
    if holds_xyz:
        return False
    xyz_times = [f.get("time", 0) for f in fills if str(f.get("coin", "")).startswith("xyz:")]
    if not xyz_times:
        return False
    last_xyz = max(xyz_times)
    age_days = (now_ms() - last_xyz) / 86_400_000
    return age_days >= days


def _holds_xyz(account) -> bool | None:
    """Whether data/account/latest.json shows an open xyz: position. None if unreadable.

    The collector stores a HIP-3 dex only when it carries value or positions,
    so a readable `hip3` map without `xyz` is a real "none".
    """
    hip3 = account.get("hip3") if isinstance(account, dict) else None
    if not isinstance(hip3, dict):
        return None
    state = hip3.get("xyz")
    if state is None:
        return False
    positions = state.get("assetPositions") if isinstance(state, dict) else None
    if not isinstance(positions, list):
        return None
    for entry in positions:
        try:
            if float(((entry or {}).get("position") or {}).get("szi") or 0) != 0:
                return True
        except (TypeError, ValueError, AttributeError):
            continue
    return False


def _his_wallets() -> set:
    """The target, `known_self_wallets` and every roster CONFIRMED wallet."""
    config = load_config()
    his = {(config.get("target_wallet") or "").lower()}
    his |= {(w or "").lower() for w in config.get("known_self_wallets") or []}
    try:
        with open(DATA_DIR / "roster" / "latest.json") as f:
            rows = json.load(f).get("wallets") or []
        his |= {(r.get("wallet") or "").lower() for r in rows
                if isinstance(r, dict) and r.get("tier") == "CONFIRMED" and not r.get("is_service")}
    except (OSError, ValueError, AttributeError):
        pass
    his.discard("")
    return his


def _gather_signals() -> dict:
    signals = {}

    # Silence
    last_fill = read_cursor("last_fill_time")
    signals["days_silent"] = (now_ms() - last_fill) / 86_400_000 if last_fill else 0

    # Drawdown vs the true high-water mark. This must NOT read
    # prev_account_value_cents: the collector resets that cursor when it fires a
    # drop alert, which drove drawdown_pct to 0.0 precisely when the account had
    # just collapsed. account_high_water_cents only ever ratchets upward.
    hw_cents = read_cursor("account_high_water_cents") or read_cursor("prev_account_value_cents")
    # A drawdown of 0.0 must mean "measured, no drawdown" — never "could not read
    # the file". This swallowed an AttributeError for as long as
    # account/latest.json held a stale portfolio payload (a list), pinning the
    # signal at 0.0 and quietly forfeiting its 12 points.
    cur = 0.0
    acct_path = DATA_DIR / "account" / "latest.json"
    if acct_path.exists():
        try:
            with open(acct_path) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise TypeError(
                    f"expected an object with a 'perp' key, got {type(data).__name__}")
            # The whole account, for the same reason the drop alert reads it:
            # perp alone reported a 52% collapse on 2026-09-11 when the money
            # had moved to spot and the total was flat.
            cur = account_value_components(data)["total"] or 0.0
        except Exception as e:
            print(f"[risk] WARNING: could not read account value from {acct_path}: {e}. "
                  f"Drawdown cannot be measured and is reported as 0.0 — this is a "
                  f"missing signal, not an absence of drawdown.")
    if hw_cents and hw_cents > 0 and cur > 0:
        hw = hw_cents / 100.0
        signals["drawdown_pct"] = max(0.0, (hw - cur) / hw)
    else:
        signals["drawdown_pct"] = 0.0

    # Fund movement (L1 + HL-native). Both are time-bounded: fund_flows/latest.json
    # keeps the last 100 findings with no expiry, so an unbounded `any()` latched
    # this signal on permanently after a single historical transfer.
    ff_path = DATA_DIR / "fund_flows" / "latest.json"
    if ff_path.exists():
        try:
            findings = json.load(open(ff_path)).get("findings", [])
            cutoff = datetime.now(UTC).timestamp() - RECENT_SIGNAL_DAYS * 86400
            # Money moving to a wallet that is provably his has not left him.
            # Measured 2026-09-16: of 21 recent findings, the factor was held on
            # by transfers to `0xf078969e…` (CONFIRMED) and the treasury and by
            # two-hop paths back to the target — the Circle round trip that
            # parks idle capital in Aave on Monad and returns it to the same HL
            # account. A factor that is always on reports nothing. Exchanges and
            # strangers still count: a CEX deposit is where the gap route begins.
            his = _his_wallets()
            signals["l1_outbound"] = any(
                f.get("amount_usdc_raw", 0) and _detected_ts(f) >= cutoff
                and (f.get("destination") or "").lower() not in his
                for f in findings
            )
        except Exception:
            signals["l1_outbound"] = False

    hl_path = DATA_DIR / "hl_transfers" / "latest.json"
    if hl_path.exists():
        try:
            cps = json.load(open(hl_path)).get("counterparties", [])
            recent_cut = now_ms() - RECENT_SIGNAL_DAYS * 86_400_000
            signals["hl_native_outbound"] = any(
                (not c.get("known_self")) and c.get("total_out_usd", 0) >= 50_000
                and c.get("last_seen_ms", 0) >= recent_cut
                for c in cps
            )
        except Exception:
            signals["hl_native_outbound"] = False

    # Top behavioral candidate
    from src.candidate_registry import iter_candidates

    if (DATA_DIR / "candidates").exists():
        try:
            cands = iter_candidates(DATA_DIR)
            # A score from a scorer the backtest does not validate is history,
            # not a present-tense match. Measured 2026-09-16: the top candidate
            # here was a single scan from 2026-06-30, paid 22 points.
            cands = [c for c in cands if candidate_scored_by_current_scorer(c)]
            # Rank on the CURRENT score, not the all-time best. This question is
            # present-tense — "is he migrating right now" — and best_score only
            # ratchets up, so it both named the wrong strongest lead and quoted a
            # peak the wallet had already left (live: 0.7505 reported, 0.6117 now).
            cands.sort(key=candidate_current_score, reverse=True)
            if cands:
                signals["top_candidate_score"] = candidate_current_score(cands[0])
                signals["top_candidate_wallet"] = cands[0].get("wallet")
                signals["linkage_hit"] = any(
                    c.get("latest_evidence", {}).get("linkage", {}).get("shared_funder")
                    or c.get("latest_evidence", {}).get("linkage", {}).get("shared_deposit_addresses")
                    for c in cands
                )
        except Exception:
            pass

    # Deposit/withdrawal correlation
    corr_path = DATA_DIR / "correlations" / "latest.json"
    if corr_path.exists():
        try:
            with open(corr_path) as handle:
                matches = [m for m in json.load(handle).get("matches", [])
                           if not m.get("research_only") and not m.get("ambiguous") and not m.get("partial")]
            if matches:
                signals["correlation_confidence"] = float(matches[0].get("confidence", 0))
        except Exception:
            pass

    # xyz: signature-market abandonment
    try:
        with open(DATA_DIR / "account" / "latest.json") as f:
            holds = _holds_xyz(json.load(f))
    except (OSError, ValueError):
        holds = None
    signals["xyz_abandoned"] = _xyz_abandoned(load_all_records(str(DATA_DIR / "fills")),
                                              holds_xyz=holds)
    return signals


def run_risk() -> dict:
    """Compute and persist the risk score; alert when the level rises."""
    from src.alerts import alert_risk_level

    eff = _resolved_thresholds()
    signals = _gather_signals()
    result = compute_risk_score(signals, eff)
    result["computed_at"] = datetime.now(UTC).isoformat()
    # Publish the band the behavioural signal was scored against, so the number
    # can be audited against the thresholds that were actually in force.
    result["behavioural_band"] = {
        "gate": th.behavioural_gate(eff),
        "full_strength_at": eff.get("self_match_ceiling") or eff["high"],
        "policy": eff.get("policy"),
    }
    result["signals"] = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in signals.items()}
    save_latest(str(DATA_DIR / "risk"), result)

    print(f"[risk] Migration risk: {result['score']}/100 ({result['level']})")
    for f in result["factors"]:
        print(f"[risk]   +{f['points']} {f['label']}")

    # Alert only when the level increases (e.g. GUARDED -> ELEVATED), with cooldown.
    order = {"LOW": 0, "GUARDED": 1, "ELEVATED": 2, "CRITICAL": 3}
    prev = read_cursor("risk_level_ord")
    cur_ord = order[result["level"]]
    if cur_ord > (prev or 0) and cur_ord >= order["ELEVATED"]:
        if alert_risk_level(result["score"], result["level"], result["factors"],
                            result.get("top_candidate_wallet")):
            write_cursor("risk_level_ord", cur_ord)
    else:
        write_cursor("risk_level_ord", cur_ord)

    return result


def main():
    run_risk()


if __name__ == "__main__":
    main()
