#!/usr/bin/env python3
"""Sample the live trade tape for his markets and catch his program running live.

The free-setup recovery of the real-time behavioural net: a bounded websocket
window (a few minutes) on GitHub Actions, driven on the usual cadence. It streams
his markets, finds any wallet running a program-shaped burst at one of his exact
per-coin clip sizes, and registers those wallets as execution-program candidates —
which the census-gated detector then examines fully next trace run. It does not
alert on a clip burst directly (a single-coin live burst is a lead, not proof), so
it adds coverage without a noisy new alert path. Off-leaderboard, off-roster
wallets are reachable here that no per-wallet sweep would find in time.

Since 2026-10-12 every window is also folded into the tape census
(`src/tape_census.py`): a bounded per-wallet sketch of sizes per coin, read for a
second execution census (comparability among the takers of his markets), a
venue-wide screen for his clip table or its rank structure (hits become
candidates), and newcomers in size on his rare markets, whose real birth is read
from `portfolio` and judged against his silences — the dormancy-handoff shape, and
the one alert this script raises, through the dormancy detector's own alert.

Since 2026-10-14 the window is no longer a sample. `src/fills_feed.py` reads EVERY
fill on his markets from SQD's keyless portal between runs (a block cursor in
`data/state/`, never skipping an unread range, bounded per run), so the sketches,
the census, the newcomer check and the co-firing detector (`src/cofire.py`: who
opens his bursts with him, to the second, corrected for chance) see the whole
order flow of his markets rather than 150 s in 20 min. The websocket window is
the fallback when the portal is overloaded or unreadable.

The SQD selector also follows recently active markets where his sizes changed.
This separate timing screen writes only a bounded review file. It never feeds
additional markets to the original clip census or its alerts.

`build_report`/`register_hits`/`judge_newcomers`/`fetch_feed_window`/`fold_cofire`
are pure or injectable and unit-tested; `main` is the network shell (the websocket
fallback needs the optional `websockets` dependency, requirements-stream.txt).
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import adaptive_tape as at
from src import cofire, tape
from src import execution_program as ep
from src import fills_feed as ff
from src import tape_census as tc
from src.utils import (
    DATA_DIR,
    atomic_write_json,
    load_config,
    read_cursor,
    save_latest,
    write_cursor,
)

OUT_DIR = DATA_DIR / "tape"
SKETCH_FILE = OUT_DIR / "sketches.json"
CENSUS_FILE = OUT_DIR / "census.json"
COFIRE_FILE = OUT_DIR / "cofire.json"
REVIEW_FILE = OUT_DIR / "adaptive_review.json"
DEFAULT_SECONDS = 150
WS_URL = "wss://api.hyperliquid.xyz/ws"
# Newcomer birth reads per window: one `portfolio` call each, largest first.
MAX_NEWCOMER_READS = 8
# The fill feed's block cursor. A first run starts FEED_BACKFILL_MINUTES behind
# the head; a run reads at most FEED_MAX_MINUTES of blocks (3x the cadence, so a
# gap is caught up in a few runs) in at most FEED_MAX_REQUESTS requests.
FEED_CURSOR = "sqd_fills_block"
FEED_BACKFILL_MINUTES = 20
FEED_MAX_MINUTES = 60
FEED_MAX_REQUESTS = 40


def target_clip_table():
    """His per-coin clip sizes, from the cached target signature or stored fills."""
    return target_signature().get("clip_table") or {}


def target_signature():
    """His full execution signature (clip table and notionals), cached or rebuilt."""
    try:
        with open(DATA_DIR / "execution_program" / "target.json") as handle:
            sig = json.load(handle)
            if isinstance(sig, dict) and sig.get("clip_table"):
                return sig
    except (OSError, ValueError):
        pass
    from src.execution_program import signature
    from src.fingerprint import load_fills
    return signature(load_fills())


def build_report(trades, target_clips, *, seconds=None, markets=None, orders=None,
                 source="websocket"):
    orders = tape.taker_orders(trades) if orders is None else list(orders)
    hits = tape.program_clip_hits(orders, target_clips)
    return {
        "computed_at": datetime.now(UTC).isoformat(),
        "source": source,
        "window_seconds": seconds,
        "markets_watched": sorted(markets or []),
        "trades_seen": len(trades),
        "taker_orders": len(orders),
        "distinct_takers": len({o["wallet"] for o in orders}),
        "program_hits": hits[:50],
        "hit_count": len(hits),
    }


def register_hits(hits, data_dir=None):
    """Each wallet running his clip program live becomes an execution candidate."""
    from src.candidate_registry import observe_candidate, valid_wallet
    registered = []
    for hit in hits or []:
        try:
            wallet = valid_wallet(hit.get("wallet"))
        except ValueError:
            continue
        observe_candidate(wallet, {
            "source": "execution_program_tape", "positive": True,
            "event_id": f"tape:{wallet}:{hit.get('coin')}",
            "detail": {k: hit.get(k) for k in ("coin", "clip", "orders", "gap_med")},
        }, data_dir=data_dir)
        registered.append(wallet)
    return registered


def register_census_hits(hits, data_dir=None):
    """A sketch reproducing his table (or its rank structure) becomes a candidate.

    The detector reads its real fills next trace run and applies the census gate;
    nothing here mints a vote.
    """
    from src.candidate_registry import observe_candidate, valid_wallet
    registered = []
    for hit in hits or []:
        try:
            wallet = valid_wallet(hit.get("wallet"))
        except ValueError:
            continue
        observe_candidate(wallet, {
            "source": "tape_census", "positive": True,
            "event_id": f"tapecensus:{wallet}",
            "detail": {k: hit.get(k) for k in (
                "clips_matched", "clips_compared", "clip_match_ratio", "clips_matched_coins",
                "notional_structure_rho", "notional_coins_compared")},
        }, data_dir=data_dir)
        registered.append(wallet)
    return registered


def fetch_feed_window(markets, *, head=None, stream=None, cursor=None, write=None,
                      backfill_minutes=FEED_BACKFILL_MINUTES, max_minutes=FEED_MAX_MINUTES,
                      max_requests=FEED_MAX_REQUESTS):
    """Every fill on `markets` since the cursor, as taker orders. Raises FeedError.

    The cursor moves only past blocks read in full (`last_block + 1`); an
    overloaded or empty answer leaves it where it was and raises, so the caller
    falls back to the websocket and the range is read next run.
    """
    head = int(head if head is not None else ff.head())
    stream = stream or ff.stream
    cursor = cursor or (lambda: read_cursor(FEED_CURSOR))
    write = write or (lambda value: write_cursor(FEED_CURSOR, value))
    start = int(cursor() or 0)
    if start <= 0:
        start = head - ff.blocks_for_minutes(backfill_minutes)
    if start > head:
        raise ff.FeedError(f"cursor {start} is ahead of the head {head}")
    to_block = min(head, start + ff.blocks_for_minutes(max_minutes) - 1)
    out = stream(start, to_block, coins=markets, max_requests=max_requests)
    if out.get("last_block") is None:
        raise ff.FeedError(f"no blocks read from {start} to {to_block} "
                           f"({out.get('requests')} request(s), {out.get('overloads')} overloaded)")
    write(int(out["last_block"]) + 1)
    fills = out["fills"]
    times = [f["time"] for f in fills]
    seconds = round((max(times) - min(times)) / 1000.0, 1) if len(times) > 1 else 0.0
    return {"orders": ff.taker_orders(fills), "fills": len(fills), "from_block": start,
            "to_block": to_block, "last_block": out["last_block"], "last_ts": out.get("last_ts"),
            "head": head, "seconds": seconds, "requests": out["requests"],
            "overloads": out["overloads"], "refusals": out.get("refusals", out["overloads"]),
            "bytes": out["bytes"], "complete": out["complete"],
            "behind_blocks": max(0, head - int(out["last_block"]))}


def load_cofire_state():
    """The committed co-firing state, or empty on the first run (strict like the sketch)."""
    try:
        with open(COFIRE_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return cofire.empty_state()
    except ValueError as exc:
        raise ValueError(f"{COFIRE_FILE}: not valid JSON, refusing to restart co-firing: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("wallets"), dict):
        raise ValueError(f"{COFIRE_FILE}: unexpected shape, refusing to restart co-firing")
    return data


def fold_cofire(orders, config, *, state=None, now_ms=None, data_dir=None):
    """Fold the window's orders (his included) into the co-firing state; screen;
    register hits as `tape_cofire` candidates. Writes nothing itself."""
    from src.candidate_registry import observe_candidate, valid_wallet
    state = state if state is not None else cofire.empty_state()
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    excluded = cluster(config)
    window = cofire.fold_window(state, orders, excluded, now_ms)
    cofire.cap(state)
    hits = cofire.screen(state, exclude=excluded)
    registered = []
    for hit in hits:
        try:
            wallet = valid_wallet(hit["wallet"])
        except ValueError:
            continue
        observe_candidate(wallet, {
            "source": "tape_cofire", "positive": True, "event_id": f"cofire:{wallet}",
            "detail": {k: hit.get(k) for k in ("events", "expected", "lift", "z", "lead",
                                               "tie", "follow", "lead_share", "bursts", "coins")},
        }, data_dir=data_dir)
        registered.append(wallet)
    return {"state": state, "hits": hits, "registered": registered, "window": window,
            "summary": cofire.summary(state, hits)}


def load_sketches():
    """The committed sketches, or empty on the very first run.

    Only a missing file is a first run: a file that cannot be parsed stops the
    run (the failure issue carries it) rather than silently restarting a memory
    that the census and the newcomer rule both depend on (rule 5).
    """
    try:
        with open(SKETCH_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return tc.empty_sketches()
    except ValueError as exc:
        raise ValueError(f"{SKETCH_FILE}: not valid JSON, refusing to restart the sketch: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("wallets"), dict):
        raise ValueError(f"{SKETCH_FILE}: unexpected shape, refusing to restart the sketch")
    data.setdefault("prices", {})
    data.setdefault("windows", 0)
    return data


def load_dormancy_state():
    try:
        with open(DATA_DIR / "dormancy" / "latest.json", encoding="utf-8") as handle:
            state = json.load(handle).get("dormancy")
            return state if isinstance(state, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def cluster(config):
    out = {str(config.get("target_wallet") or "").lower()}
    for entry in config.get("known_self_wallets") or []:
        if isinstance(entry, dict):
            entry = entry.get("address")
        if isinstance(entry, str):
            out.add(entry.lower())
    for entry in config.get("excluded_addresses") or []:
        if isinstance(entry, str):
            out.add(entry.lower())
    return out


def review_exclusions(config):
    excluded = cluster(config)
    excluded.update(w.lower() for w in config.get("known_service_addresses") or [])
    excluded.update(w.lower() for w in (config.get("discovery") or {}).get("excluded_wallets") or [])
    for wallet, ruling in (config.get("casebook_rulings") or {}).items():
        if ruling.get("verdict") in ("him", "not_him"):
            excluded.add(wallet.lower())
    return excluded


def update_review(orders, reference, config, markets, *, stamp):
    """One bounded review list. Preserve the most recent evidence across empty runs."""
    try:
        previous = json.loads(REVIEW_FILE.read_text(encoding="utf-8"))["leads"]
    except FileNotFoundError:
        previous = []
    excluded = review_exclusions(config)
    scan = at.review(orders, reference, exclude=excluded)
    leads = at.retain(previous, scan.pop("leads"), exclude=excluded)
    summary = {
        **scan, "retained": len(leads), "reference_before_ms": reference["before_ms"],
        "target_cadence": reference["cadence"], "extra_markets": reference["recent_orders"],
        "deferred_markets": reference["deferred"],
        "unread_markets": sorted(set(reference["markets"]) - set(markets)),
    }
    atomic_write_json(REVIEW_FILE, {
        "computed_at": stamp, "window": summary, "leads": leads,
        "meaning": "Similar pacing and repeated size only. Shared automation can explain both.",
        "next_check": "Verify the cited orders and seek independent funding or account evidence.",
    })
    return summary


def judge_newcomers(rows, target_days, now_day, state, *, fetch, data_dir=None,
                    alert=None, limit=MAX_NEWCOMER_READS):
    """Read each newcomer's real birth and judge it against his silences.

    A newcomer whose first activity landed inside an unusual silence of his — a
    closed one in his history or the one open now — is registered as a
    `tape_handoff` candidate and alerted through the dormancy detector's own
    alert (same cooldown key, so the two never page twice for one wallet). One
    `portfolio` read (capital) and one ledger read (the birth) each, largest
    notional first; an unreadable birth is recorded as unread, never as "not a
    handoff".
    """
    from src.candidate_registry import observe_candidate, valid_wallet
    from src.dormancy import BIRTH_SOURCE, MS_PER_DAY, capital, handoff_severity, operator_birth
    from src.hl_identity import parse_birth, read_birth

    judged, handoffs, unread = [], [], []
    for row in (rows or [])[:limit]:
        try:
            wallet = valid_wallet(row.get("wallet"))
        except ValueError:
            continue
        response = fetch({"type": "portfolio", "user": wallet})
        if not response.get("ok"):
            unread.append({"wallet": wallet, "error": response.get("error")})
            continue
        birth = parse_birth(response.get("data"))
        if not birth:
            unread.append({"wallet": wallet, "error": "no observed portfolio birth"})
            continue
        try:
            # The portfolio point is sampled weekly: the ledger dates the birth.
            birth = read_birth(wallet, fetch, birth)
        except ValueError as exc:
            unread.append({"wallet": wallet, "error": str(exc)[:120]})
            continue
        birth_day = int(birth) // MS_PER_DAY
        verdict = tc.born_in_silence(target_days, birth_day, now_day, state)
        master = None
        if verdict.get("score", 0) > 0:
            # A sub-account is judged on its master's birth (dormancy.operator_birth).
            try:
                operator = operator_birth(wallet, birth, fetch)
            except ValueError as exc:
                unread.append({"wallet": wallet, "error": str(exc)[:120]})
                continue
            master = operator["master"]
            if master:
                birth_day = int(operator["birth_ms"]) // MS_PER_DAY
                verdict = tc.born_in_silence(target_days, birth_day, now_day, state)
        judged.append({**row, "birth_day": birth_day, **verdict})
        if verdict.get("score", 0) > 0:
            detail = {**verdict, "birth_day": birth_day, "notional_usd": row.get("notional_usd"),
                      "rare_markets": row.get("rare_markets"), **capital(response.get("data")),
                      "master": master, "birth_source": BIRTH_SOURCE}
            detail["severity"] = handoff_severity(detail)
            observe_candidate(wallet, {
                "source": "tape_handoff", "positive": True,
                "event_id": f"tapehandoff:{wallet}", "detail": detail,
            }, data_dir=data_dir)
            handoffs.append({"wallet": wallet, **detail})
            if alert is not None:
                alert(wallet, detail)
    return {"judged": judged, "handoffs": handoffs, "unread": unread,
            "deferred": max(0, len(rows or []) - limit)}


REJUDGE_PER_RUN = 10


def _stored_peak(row: dict) -> float:
    best = 0.0
    for o in row.get("observations") or []:
        value = ((o.get("detail") or {}) if isinstance(o.get("detail"), dict) else {}).get("peak_value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            best = max(best, float(value))
    return best


def grid_birth_backlog(rows) -> list[dict]:
    """Registry candidates whose tape handoff was judged on `portfolio`'s weekly
    point (no `birth_source`) and not yet re-judged on the ledger, largest
    capital first: the order the casebook would want them back in."""
    from src.dormancy import BIRTH_SOURCE
    out = []
    for row in rows or []:
        obs = [o for o in row.get("observations") or [] if o.get("source") == "tape_handoff"]
        old = [o for o in obs if o.get("positive")
               and ((o.get("detail") or {}).get("birth_source") != BIRTH_SOURCE)]
        done = any(o.get("event_id") == f"tapehandoff-birth:{row.get('wallet')}" for o in obs)
        if old and not done:
            out.append(row)
    return sorted(out, key=lambda r: (-_stored_peak(r), r.get("wallet") or ""))


def rejudge_grid_births(target_days, now_day, state, *, fetch, data_dir=None,
                        limit: int = REJUDGE_PER_RUN) -> dict:
    """Re-judge, on the ledger birth, the tape handoffs registered before 2026-12-16.

    Their old reading was judged on a weekly sampling date and the roster no
    longer reads it, so without this a wallet that really was born in one of his
    silences would lose its evidence. Each re-judgement is recorded under its own
    event id, positive or not, so it is done once. Never paged: the birth is
    history, and the casebook ranks it. An unreadable wallet is left for a later
    run."""
    from src.candidate_registry import iter_candidates, observe_candidate
    from src.dormancy import BIRTH_SOURCE, MS_PER_DAY, capital, handoff_severity, operator_birth
    from src.hl_identity import parse_birth, read_birth

    backlog = grid_birth_backlog(iter_candidates(data_dir))
    done, kept, unread = [], [], []
    for row in backlog[:limit]:
        wallet = row["wallet"]
        try:
            response = fetch({"type": "portfolio", "user": wallet})
            if not response.get("ok"):
                raise ValueError(response.get("error") or "portfolio unreadable")
            birth = read_birth(wallet, fetch, parse_birth(response.get("data")))
            verdict = tc.born_in_silence(target_days, int(birth) // MS_PER_DAY, now_day, state)
            master = None
            if verdict.get("score", 0) > 0:
                operator = operator_birth(wallet, birth, fetch)
                master = operator["master"]
                if master:
                    verdict = tc.born_in_silence(target_days, int(operator["birth_ms"]) // MS_PER_DAY,
                                                 now_day, state)
        except ValueError as exc:
            unread.append({"wallet": wallet, "error": str(exc)[:120]})
            continue
        positive = verdict.get("score", 0) > 0
        detail = {**verdict, "birth_day": int(birth) // MS_PER_DAY, **capital(response.get("data")),
                  "master": master, "birth_source": BIRTH_SOURCE, "rejudged": True}
        detail["severity"] = handoff_severity(detail)
        observe_candidate(wallet, {"source": "tape_handoff", "positive": positive,
                                   "event_id": f"tapehandoff-birth:{wallet}", "detail": detail},
                          data_dir=data_dir)
        done.append(wallet)
        if positive:
            kept.append({"wallet": wallet, **detail})
    return {"rejudged": done, "handoffs": kept, "unread": unread,
            "backlog": max(0, len(backlog) - len(done))}


def stream_trades(markets, seconds, *, connect=None):
    from websockets.sync.client import connect as ws_connect
    connect = connect or ws_connect
    trades, deadline = [], time.time() + seconds
    with connect(WS_URL, max_size=2**24, open_timeout=15, close_timeout=5) as socket:
        for coin in markets:
            socket.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": coin}}))
        while time.time() < deadline:
            try:
                message = json.loads(socket.recv(timeout=max(0.1, min(10, deadline - time.time()))))
            except TimeoutError:
                continue
            if message.get("channel") == "trades" and isinstance(message.get("data"), list):
                trades.extend(t for t in message["data"] if isinstance(t, dict))
    return trades


def fold_and_census(trades, target_sig, config, *, now_ms=None, fetch=None, alert=None,
                    data_dir=None, sketches=None, state=None, target_days=None, orders=None):
    """Fold the window into the sketches; census, screen and judge newcomers.

    Returns the census and what the window contributed; writes nothing itself.
    `orders` (the feed's taker orders) replaces grouping `trades` when given.
    """
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    sketches = sketches if sketches is not None else tc.empty_sketches()
    exclude = cluster(config)
    target_coins = set((target_sig.get("clip_table") or {}).keys())
    orders = tape.taker_orders(trades) if orders is None else list(orders)
    orders = [o for o in orders if o["wallet"] not in exclude]
    window = tc.fold_window(sketches, orders, now_ms)
    counts = tc.market_counts(sketches)
    fresh = tc.newcomers(window, counts, target_coins, exclude=exclude)
    census = tc.census(sketches, target_sig, exclude=exclude)
    census["computed_at"] = datetime.now(UTC).isoformat()
    tc.cap(sketches, target_coins=target_coins)
    judged = None
    if fresh and fetch is not None:
        judged = judge_newcomers(fresh, target_days or [], now_ms // 86_400_000, state,
                                 fetch=fetch, data_dir=data_dir, alert=alert)
    return {"sketches": sketches, "census": census, "window": window, "newcomers": fresh,
            "judged": judged, "rare_markets": tc.rare_markets(counts, target_coins),
            "rare_bar": tc.rare_bar(counts, target_coins)}


def main():
    import argparse

    from src.fingerprint import load_fills
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=DEFAULT_SECONDS)
    args = parser.parse_args()

    target_sig = target_signature()
    clips = target_sig.get("clip_table") or {}
    if not clips:
        print("[tape] no target clip table yet; collect fills first")
        return None
    config = load_config()
    fills = load_fills()
    target_orders = ep.reconstruct_orders(fills)
    today = int(time.time() * 1000) // at.DAY_MS * at.DAY_MS
    reference = at.reference(target_orders, today)
    markets = sorted(set(clips) | set(reference["extra"]))
    sketches = load_sketches()   # before the stream: a damaged memory fails fast
    cofire_state = load_cofire_state()
    feed, feed_error, trades = None, None, []
    try:
        # Commit the cursor only after the reports and detector state have been saved.
        feed = fetch_feed_window(markets, write=lambda _next: None)
        print(f"[tape] feed: {feed['fills']} fills on {len(markets)} markets, blocks "
              f"{feed['from_block']}-{feed['last_block']} ({feed['seconds']}s of tape) in "
              f"{feed['requests']} request(s), {feed['overloads']} overloaded, "
              f"{feed['behind_blocks']} block(s) behind the head")
    except Exception as exc:  # noqa: BLE001 - the portal may be overloaded or unreadable
        feed_error = f"{type(exc).__name__}: {exc}"
        print(f"[tape] feed unavailable, falling back to the websocket: {feed_error}")
    if feed is not None:
        # Preserve the original stream for the exact detector, census, and co-firing.
        # Extra markets would break a consecutive run or change the newcomer queue.
        orders = [o for o in feed["orders"] if o["coin"] in clips]
        seconds, source, now_ms = feed["seconds"], "sqd", feed["last_ts"]
    else:
        markets = sorted(clips)  # the fallback has no order IDs for the timing screen
        try:
            trades = stream_trades(markets, args.seconds)
        except Exception as exc:  # noqa: BLE001 - the optional dep or the socket may be unavailable
            print(f"[tape] stream unavailable: {type(exc).__name__}: {exc}")
            report = build_report([], clips, seconds=args.seconds, markets=markets)
            report["stream_error"] = str(exc)[:200]
            report["feed_error"] = feed_error
            save_latest(str(OUT_DIR), report)
            return report
        orders, seconds, source, now_ms = tape.taker_orders(trades), args.seconds, "websocket", None
    report = build_report(trades, clips, seconds=seconds, markets=markets, orders=orders,
                          source=source)
    report["feed"] = ({k: feed[k] for k in ("fills", "from_block", "to_block", "last_block",
                                            "head", "requests", "overloads", "bytes",
                                            "complete", "behind_blocks")}
                      if feed is not None else None)
    report["feed_error"] = feed_error
    if feed is not None:
        report["feed"]["refusals"] = feed.get("refusals", feed["overloads"])
        # A delayed cursor can reach into an earlier UTC day. Never measure
        # those orders against a profile containing them or subsequent trades.
        if feed["orders"] and feed["orders"][0]["t"] < today:
            cutoff = int(feed["orders"][0]["t"]) // at.DAY_MS * at.DAY_MS
            reference = at.reference(target_orders, cutoff)
        report["adaptive_review"] = update_review(
            feed["orders"], reference, config, markets, stamp=report["computed_at"])
        report["adaptive_review"]["extra_orders"] = len(feed["orders"]) - len(orders)
    else:
        report["adaptive_review"] = {"unread": "websocket has no order IDs"}
    register_hits(report["program_hits"])

    from src.alerts import alert_dormancy_handoff
    from src.dormancy import active_days
    from src.utils import hl_read
    target_days = active_days(fills)
    folded = fold_and_census(trades, target_sig, config, fetch=hl_read,
                             alert=alert_dormancy_handoff, sketches=sketches,
                             state=load_dormancy_state(), target_days=target_days,
                             orders=orders, now_ms=now_ms)
    census = folded["census"]
    registered = register_census_hits(census.get("hits"))
    try:
        rejudged = rejudge_grid_births(target_days, (now_ms or int(time.time() * 1000)) // 86_400_000,
                                       load_dormancy_state(), fetch=hl_read)
    except Exception as exc:  # noqa: BLE001 - a backlog read never costs the tape its reading
        rejudged = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    cof = fold_cofire(orders, config, state=cofire_state, now_ms=now_ms)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(SKETCH_FILE, folded["sketches"], sort_keys=True, compact=True)
    atomic_write_json(CENSUS_FILE, census)
    atomic_write_json(COFIRE_FILE, cof["state"], sort_keys=True, compact=True)
    report["cofire"] = {**cof["summary"], "window": cof["window"], "registered": cof["registered"],
                        "top": cof["hits"][:10]}
    judged = folded["judged"] or {}
    report["census"] = {k: census.get(k) for k in (
        "attempted", "population", "comparable_rate", "comparable_upper", "sketch_wallets",
        "windows", "ratio_p99", "rho_p99")}
    report["census_hits"] = len(census.get("hits") or [])
    report["census_registered"] = registered
    report["newcomers"] = folded["newcomers"][:20]
    report["newcomer_handoffs"] = judged.get("handoffs") or []
    report["newcomers_unread"] = judged.get("unread") or []
    report["rare_markets"] = folded["rare_markets"]
    report["rare_bar"] = folded["rare_bar"]
    report["birth_rejudged"] = rejudged
    save_latest(str(OUT_DIR), report)
    if feed is not None:
        write_cursor(FEED_CURSOR, int(feed["last_block"]) + 1)
    print(f"[tape] {source}: {report['taker_orders']} taker orders, {report['distinct_takers']} "
          f"takers, {report['hit_count']} program hits at his clips over {seconds}s")
    c = report["cofire"]
    print(f"[tape-cofire] his orders this window={c['window']['his_orders']} events="
          f"{c['window']['events']}; state: {c['his_windows']}/{c['windows']} windows with him, "
          f"{c['wallets_with_events']} wallets with events, {c['hits']} hit(s)")
    for h in c["top"][:5]:
        print(f"  COFIRE {h['wallet']} events={h['events']} lift={h['lift']} z={h['z']} "
              f"lead_share={h['lead_share']} bursts={h['bursts']} on {','.join(h['coins'][:6])}")
    for h in report["program_hits"][:10]:
        print(f"  {h['wallet']} {h['coin']} clip={h['clip']} orders={h['orders']} gap_med={h['gap_med']}")
    print(f"[tape-census] sketches={census.get('sketch_wallets')} windows={census.get('windows')} "
          f"judgeable={census.get('attempted')} comparable={census.get('population')} "
          f"ceiling={census.get('comparable_upper')} hits={report['census_hits']} "
          f"newcomers={len(folded['newcomers'])} handoffs={len(report['newcomer_handoffs'])} "
          f"unread={len(report['newcomers_unread'])}")
    for h in report["newcomer_handoffs"]:
        print(f"  HANDOFF {h['wallet']} score={h.get('score')} born day {h.get('birth_day')} "
              f"{'(open silence)' if h.get('open') else ''} on {h.get('rare_markets')}")
    if "error" in rejudged:
        print(f"[tape-birth] re-judgement failed: {rejudged['error']}")
    else:
        print(f"[tape-birth] re-judged {len(rejudged['rejudged'])} grid-birth handoff(s) on the "
              f"ledger: {len(rejudged['handoffs'])} still a handoff, {len(rejudged['unread'])} unread, "
              f"{rejudged['backlog']} left")
    return report


if __name__ == "__main__":
    main()
    time.sleep(0)
