# src/feed_health.py
"""Is every detector still producing a reading? Blindness must not look like calm.

The failure this project has rediscovered most often is an absence: the
frontier dead for two days, a trace step killed on its timeout for hours, the
local dispatcher dead on battery, a Circle pool days behind — each presenting
as "nothing happening", indistinguishable from there being nothing to find.
`src/heartbeat.py` watches the collector's index and nothing else.

This reads each detector's own `latest.json` timestamp and reports any older
than its limit. Limits sit well above each feed's MEASURED cadence rather than
its cron (GitHub delivers crons a median of 198 minutes apart here; the local
dispatcher is far faster while the operator's machine is on), so a report means
an outage, not a slow afternoon. A file that cannot be read is reported too —
an unreadable reading is not a fresh one (rule 5).

Checked CROSSWISE: watch.yml checks the feeds trace, scan, analyze and the
collector write, and trace.yml checks the watch's, so a dead workflow is
reported by one that is alive, and both commit their alert cooldowns.
"""

from datetime import UTC, datetime
from pathlib import Path

# name -> (path under data/, timestamp key, max age in minutes)
WATCH_FEEDS = {
    "close watch": ("watchlist/latest.json", "computed_at", 360),
    "deposit-address sentinels": ("deposit_sentinels/latest.json", "computed_at", 360),
    "Circle flows": ("circle_flows/latest.json", "computed_at", 360),
    "boundary attribution": ("boundary/latest.json", "computed_at", 360),
    "X profiles": ("x_watch/latest.json", "computed_at", 360),
    "relay tripwire": ("relays/latest.json", "computed_at", 360),
    "Solana wallet": ("solana/latest.json", "computed_at", 360),
    "Base tip": ("base/latest.json", "computed_at", 360),
}
OTHER_FEEDS = {
    "roster": ("roster/latest.json", "computed_at", 720),
    "HL account surface": ("hl_surface/latest.json", "computed_at", 720),
    "identities": ("identity/latest.json", "computed_at", 720),
    "shared agents": ("agent_links/latest.json", "computed_at", 720),
    "dormancy handoff": ("dormancy/latest.json", "computed_at", 720),
    "behavioural scan": ("scans/latest.json", "scan_time", 720),
    "amount correlation": ("correlations/latest.json", "computed_at", 2_160),
    "migration risk": ("risk/latest.json", "computed_at", 360),
    "public wallet discovery": ("discovery/latest.json", "last_successful_read_ms", 720),
    "funding route index": ("routes/latest.json", "computed_at_ms", 720),
    "successor investigations": ("investigations/latest.json", "computed_at_ms", 720),
    "his perimeter": ("perimeter/latest.json", "computed_at", 720),
    "funding provenance": ("provenance/latest.json", "computed_at", 720),
    "split funding": ("rotations/latest.json", "computed_at", 720),
    "casebook": ("casebook/latest.json", "computed_at", 720),
    "transfer graph": ("transfer_graph/latest.json", "computed_at", 720),
    "bridge destinations": ("bridge_destinations/latest.json", "computed_at", 720),
    "hedge match": ("hedge_match/latest.json", "computed_at", 720),
    # Daily, behind analyze's gate: measured 18-36 h apart (2026-12-09..11).
    "GCR tripwire": ("gcr_wallets/latest.json", "computed_at", 4_320),
    "Base history": ("base_history/latest.json", "computed_at", 360),
    "TWAP mirror": ("twap_mirror/latest.json", "computed_at", 720),
}
GROUPS = {"watch": WATCH_FEEDS, "other": OTHER_FEEDS}

# The Circle-flow cursor can fall behind while its runs still succeed. ~8h of
# HyperEVM blocks.
CIRCLE_MAX_LAG_BLOCKS = 30_000

# A FRESH file can still be blind: a detector whose every read fails, or whose
# parser no longer understands an endpoint, keeps writing `computed_at` on
# time and reports nothing, which is the staleness check's blind spot. One bad
# run heals itself on the next, so a blind reading is reported only once it
# has lasted this long; an endpoint, key or parser broken for six hours is not
# coming back by itself.
BLIND_HOURS = 6.0
# A graph walk with fewer finished wallets than this may genuinely have nothing
# due; above it, a run that spends no lookup has stopped looking.
GRAPH_MIN_LEDGER = 50
# Below this many wallets a detector's zero is not surprising enough to act on.
MIN_WALLETS = 20
# Whole-chain activity readings a graph run must have tried before half of
# them failing means the reader is refusing, not unlucky.
ACTIVITY_MIN_LOOKUPS = 10
# Bridge transactions a run must have tried to read before half of them failing
# means the readers are refusing, not unlucky.
BRIDGE_MIN_LOOKUPS = 5
# ~50 minutes of HyperEVM blocks. Circle transfers into and out of Hyperliquid
# ran at 26-45 per ~2,400 blocks when this was written, so a read this long
# with none at all is a decoder or a feed that has stopped understanding.
CIRCLE_MIN_BLOCKS_FOR_ZERO = 3_000
# ~1.4h of Arbitrum. Bridge2 paid ~130 withdrawals an hour when this was
# written (826 in 6.26h, 2026-10-06), so a read this long with none is blind.
BOUNDARY_MIN_BLOCKS_FOR_ZERO = 20_000


def _unreadable_share(doc: dict, checked_key: str, unreadable_key: str = "unreadable"):
    checked = doc.get(checked_key)
    unreadable = doc.get(unreadable_key)
    if isinstance(unreadable, list):
        unreadable = len(unreadable)
    if not isinstance(checked, int) or checked < MIN_WALLETS or not isinstance(unreadable, int):
        return None
    if unreadable * 2 >= checked:
        return f"{unreadable} of {checked} reads failed"
    return None


def _agents(doc: dict):
    failed = _unreadable_share(doc, "wallets_checked")
    if failed:
        return failed
    if (doc.get("wallets_checked") or 0) >= MIN_WALLETS and doc.get("agents_seen") == 0:
        return f"0 agents across {doc['wallets_checked']} wallets (214 when this was written)"
    return None


def _surface(doc: dict):
    failed = _unreadable_share(doc, "wallets_checked")
    if failed:
        return failed
    if (doc.get("wallets_checked") or 0) >= MIN_WALLETS and doc.get("subaccounts") == {}:
        return (f"0 sub-accounts across {doc['wallets_checked']} wallets "
                f"(56 when this was written)")
    return None


def _identities(doc: dict):
    return _unreadable_share(doc, "known")


def _watch(doc: dict):
    watched, unreadable = doc.get("watched"), doc.get("unreadable")
    if isinstance(watched, int) and watched > 0 and isinstance(unreadable, list) \
            and len(unreadable) >= watched:
        return f"every one of {watched} watched wallet(s) unreadable"
    return None


def _x_profiles(doc: dict):
    watched, unreadable = doc.get("accounts_watched"), doc.get("unreadable")
    if isinstance(watched, int) and watched > 0 and isinstance(unreadable, list) \
            and len(unreadable) >= watched:
        return f"every one of {watched} X account(s) unreadable on both mirrors"
    return None


def _circle(doc: dict):
    if doc.get("error"):
        return f"reads failing: {str(doc['error'])[:120]}"
    blocks = doc.get("blocks_read")
    if isinstance(blocks, int) and blocks >= CIRCLE_MIN_BLOCKS_FOR_ZERO and \
            (doc.get("deposits_read") or 0) + (doc.get("withdrawals_read") or 0) == 0:
        return f"0 Circle transfers decoded in {blocks:,} blocks"
    return None


# Every Arbitrum deposit into Hyperliquid, three routes: ~300 an hour
# (measured 2026-12-09), so a quarter of an hour with none read is blindness.
RELAY_MIN_BLOCKS_FOR_ZERO = 3_600


def _relays(doc: dict):
    if doc.get("read_ok") is False and doc.get("error"):
        return f"reads failing: {str(doc['error'])[:120]}"
    blocks = doc.get("blocks_read")
    if isinstance(blocks, int) and blocks >= RELAY_MIN_BLOCKS_FOR_ZERO and not doc.get("deposits_read"):
        return f"0 deposits into Hyperliquid read in {blocks:,} Arbitrum blocks"
    return None


def _hedge(doc: dict):
    """The hedge match is blind when it reads nothing, when half its pools go
    unread, or when the pools it did read no longer show HIS OWN hedge wallets
    at his size: the positive control that says the matcher can see him."""
    if doc.get("read_ok") is False:
        return f"reads failing: {str(doc.get('error') or 'no pool read')[:120]}"
    pools = [p for p in doc.get("pools") or [] if isinstance(p, dict)]
    unread = sum(1 for p in pools if not p.get("read_ok"))
    if pools and unread * 2 >= len(pools):
        return f"{unread} of {len(pools)} pools unread"
    recall = doc.get("control_recall") or {}
    if (recall.get("read") or 0) > 0 and not recall.get("found"):
        return f"his own hedge wallets not found in {recall['read']} control pool(s) read"
    expected, read = recall.get("expected") or 0, recall.get("read") or 0
    if expected > read:
        # Not a miss: a positive control nobody read. Reported only once it has
        # lasted BLIND_HOURS, so a pool one run did not reach never pages.
        return f"{expected - read} of {expected} control pool(s) unread"
    return None


def _gcr(doc: dict):
    """The GCR tripwire (scripts/check_gcr_wallets.py) is blind when half its
    Hyperliquid reads fail, when the Bridge2 deposit pool it reads is missing
    or stale, or when half of GCR's deposit addresses cannot be read. Its
    bridge half was blind from 2026-10-06 (Blockscout 403) to 2026-12-12 with
    a fresh timestamp on every reading."""
    unknown = [u for u in doc.get("unreadable") or [] if isinstance(u, dict)]
    pool = [u for u in unknown if "Bridge2" in str(u.get("why"))]
    if pool:
        return str(pool[0]["why"])[:120]
    hl = sum(1 for u in unknown if "Hyperliquid" in str(u.get("why")))
    watched = int(doc.get("watched") or 0)
    if watched and hl * 2 >= watched:
        return f"{hl} of {watched} Hyperliquid reads failed"
    deps = doc.get("deposit_reads") or {}
    total, bad = int(deps.get("total") or 0), int(deps.get("unreadable") or 0)
    if total and bad * 2 >= total:
        return f"{bad} of {total} deposit addresses unreadable"
    return None


# His Base wallets read at the tip (scripts/check_base.py --mode tip): a
# portal that answers but leaves the cursor an hour behind is blind to him now.
BASE_MAX_LAG_SECONDS = 3_600


def _base_tip(doc: dict):
    if doc.get("read_ok") is False:
        return f"reads failing: {str(doc.get('error') or 'no block read')[:120]}"
    lag = doc.get("lag_seconds")
    if isinstance(lag, (int, float)) and lag >= BASE_MAX_LAG_SECONDS:
        return f"{lag / 3600:.1f} h behind Base's tip"
    return None


def _base_history(doc: dict):
    # A backlog reader: a run that advanced and then met an overload streak made
    # progress, and progress is not blindness (2026-12-12). One that read nothing
    # is blind whatever its error says.
    if doc.get("read_ok") is False and not doc.get("blocks_read"):
        return f"reads failing: {str(doc.get('error') or 'no block read')[:120]}"
    if not doc.get("complete") and not doc.get("blocks_read"):
        return "read nothing of his Base past this run"
    return None


def _solana(doc: dict):
    wallets = [w for w in doc.get("wallets") or [] if isinstance(w, dict)]
    if wallets and all(w.get("read_ok") is False for w in wallets):
        return f"every one of {len(wallets)} Solana address(es) unreadable"
    held = doc.get("pending") or []
    if len(held) >= 5:
        return f"{len(held)} Solana transaction(s) held unread"
    return None


def _scan(doc: dict):
    return "scanned 0 wallets" if doc.get("wallets_scanned") == 0 else None


def _correlation(doc: dict):
    return "0 candidate deposits considered" if doc.get("candidates_considered") == 0 else None


def _roster(doc: dict):
    return "the roster holds no wallets" if doc.get("wallet_count") == 0 else None


def _dormancy(doc: dict):
    return "0 candidates scored" if doc.get("candidates_scored") == 0 else None


def _discovery(doc: dict):
    run = doc.get('last_run') or {}
    if run.get('status') == 'error':
        return 'every requested public market read failed'
    if run.get('rejected', 0) and not (run.get('inserted', 0) or run.get('duplicates', 0)):
        return 'public market rows could not be ingested'
    return None


def _graph(doc: dict):
    """The L1 walk wrote a graph but looked at nothing.

    From ~2026-09-18 to 2026-10-13 every run read `ok` with 0 lookups: the
    frontier queue had drained and could not refill, and the refresh slice was
    held by services that were never recorded as checked. A walk with a budget
    and a ledger of finished wallets that spends no lookup for six hours is not
    up to date, it is blind — its ~2,000 ledger wallets come due for a re-read
    every three days, so some are always waiting.
    """
    expansion = (doc.get("health") or {}).get("expansion") or {}
    status = expansion.get("status")
    if status == "failed":
        return f"expansion failed: {str(expansion.get('error') or '')[:120]}"
    # Whole-chain activity is what tells a service from a person (rule 9). On
    # 2026-12-08 three Blockscout hosts refused every reading and nothing said
    # so: the walk swept bots as people and the substrate tripled. Readings are
    # taken whether or not the walk runs, so this is asked first.
    activity = expansion.get("activity_readings") or {}
    lookups, failed = activity.get("lookups"), activity.get("failed")
    partial = activity.get("partial", 0)
    if (isinstance(lookups, int) and lookups >= ACTIVITY_MIN_LOOKUPS
            and isinstance(failed, int) and isinstance(partial, int) and partial > 0
            and (failed + partial) * 2 >= lookups):
        sample = [str(k) for k in activity.get("partial_sample") or []][:3]
        return (f"{failed + partial} of {lookups} whole-chain activity readings incomplete "
                f"({failed} failed, {partial} inconclusive without full counters)"
                + (f" (e.g. {', '.join(sample)})" if sample else ""))
    if (isinstance(lookups, int) and lookups >= ACTIVITY_MIN_LOOKUPS
            and isinstance(failed, int) and failed * 2 >= lookups):
        sample = [str(k) for k in activity.get("failed_sample") or []][:3]
        return (f"{failed} of {lookups} whole-chain activity readings failed"
                + (f" (e.g. {', '.join(sample)})" if sample else ""))
    if status in (None, "disabled", "skipped_no_api_key", "not_attempted"):
        return None
    ledger = len(expansion.get("expanded_ledger") or [])
    if (expansion.get("lookup_budget") and ledger >= GRAPH_MIN_LEDGER
            and not expansion.get("lookups")):
        return (f"0 lookups with {ledger} wallets in the ledger, "
                f"{expansion.get('frontier_eligible') or 0} eligible")
    return None


def _boundary(doc: dict):
    if doc.get("read_error") and not doc.get("withdrawals_read"):
        return f"Bridge2 reads failing: {str(doc['read_error'])[:120]}"
    blocks = doc.get("blocks_read")
    if (isinstance(blocks, int) and blocks >= BOUNDARY_MIN_BLOCKS_FOR_ZERO
            and not doc.get("withdrawals_read")):
        return f"0 Bridge2 withdrawals decoded in {blocks:,} blocks"
    return None


def _perimeter(doc: dict):
    return None if (doc.get("counts") or {}).get("core") else "the perimeter holds no core wallet"


def _provenance(doc: dict):
    attempted = doc.get("attempted")
    if isinstance(attempted, int) and attempted >= 5 and not doc.get("resolved"):
        return f"0 of {attempted} accounts resolved"
    if isinstance(attempted, int) and attempted >= 5 and doc.get("retrying") == attempted:
        return f"all {attempted} accounts cut short by failed reads (each must retry)"
    if doc.get("read_error") and not doc.get("deposits_read"):
        return f"Bridge2 deposit reads failing: {str(doc['read_error'])[:120]}"
    return None


def _casebook(doc: dict):
    counts, run = doc.get("counts") or {}, doc.get("run") or {}
    rows = run.get("rows")
    if counts.get("cases") == 0 and isinstance(rows, int) and rows > 0:
        return f"0 cases while the roster held {rows} rows"
    probes = run.get("probes") or {}
    attempted, failed = probes.get("attempted"), probes.get("failed")
    if isinstance(attempted, int) and attempted >= MIN_WALLETS and isinstance(failed, int) \
            and failed * 2 >= attempted:
        return f"{failed} of {attempted} Hyperliquid probes failed"
    return None


def _bridges(doc: dict):
    """2026-12-09: arbitrum.blockscout.com refused every read and Monad has no
    Blockscout host, so his newest Circle burns sat `unreadable` for two
    months while this file stayed fresh."""
    spent, unreadable = doc.get("lookups_spent"), doc.get("unreadable")
    if (isinstance(spent, int) and spent >= BRIDGE_MIN_LOOKUPS
            and isinstance(unreadable, int) and unreadable * 2 >= spent):
        return f"{unreadable} of {spent} bridge transactions unreadable"
    return None


# Six hours of replica blocks (840 a minute): a TWAP-mirror cursor this far
# behind the dataset head is not keeping up, however fresh its file.
TWAP_MIRROR_MAX_BEHIND_BLOCKS = 6 * 60 * 840


def _twap_mirror(doc: dict):
    """The venue places ~900 twapOrders an hour (measured 2026-12-05 and 12-16),
    so half an hour of chain that answers none is a read that no longer works."""
    run = doc.get("run") or {}
    if doc.get("blind"):
        return f"0 twapOrders in {run.get('blocks_read') or 0:,} replica blocks"
    behind = doc.get("behind_blocks")
    if isinstance(behind, int) and behind > TWAP_MIRROR_MAX_BEHIND_BLOCKS:
        return f"cursor {behind:,} blocks behind the replica head"
    return None


def _sentinels(doc: dict):
    missing = (doc.get("substrate_files") or {}).get("unreadable") or []
    return f"{len(missing)} unreadable transfer files in deposit watch" if missing else None


# feed name -> a function answering "is this fresh reading blind?" with a reason.
BLIND_CHECKS = {
    "deposit-address sentinels": _sentinels,
    "casebook": _casebook,
    "close watch": _watch,
    "X profiles": _x_profiles,
    "Circle flows": _circle,
    "relay tripwire": _relays,
    "Solana wallet": _solana,
    "roster": _roster,
    "HL account surface": _surface,
    "identities": _identities,
    "shared agents": _agents,
    "dormancy handoff": _dormancy,
    "behavioural scan": _scan,
    "amount correlation": _correlation,
    "public wallet discovery": _discovery,
    "boundary attribution": _boundary,
    "his perimeter": _perimeter,
    "funding provenance": _provenance,
    "split funding": lambda d: None if d.get("status") == "ok" else (
        "split funding incomplete, " + ", ".join((d.get("coverage") or {}).get("issues", [])[:2])),
    "transfer graph": _graph,
    "bridge destinations": _bridges,
    "hedge match": _hedge,
    "GCR tripwire": _gcr,
    "Base tip": _base_tip,
    "Base history": _base_history,
    "TWAP mirror": _twap_mirror,
}


def _age_minutes(stamp, now: datetime) -> float | None:
    try:
        when = (datetime.fromtimestamp(stamp / 1000, UTC) if isinstance(stamp, (int, float))
                and not isinstance(stamp, bool) else datetime.fromisoformat(str(stamp)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now - when).total_seconds() / 60.0


def assess(feeds: dict, data_dir: Path, now: datetime | None = None) -> list[dict]:
    """Every feed in `feeds` that is stale, missing or unreadable. Pure given the files."""
    import json

    now = now or datetime.now(UTC)
    problems = []
    for name, (rel, key, limit) in feeds.items():
        path = Path(data_dir) / rel
        try:
            with open(path) as f:
                doc = json.load(f)
        except FileNotFoundError:
            problems.append({"feed": name, "problem": "never written", "path": rel})
            continue
        except (OSError, ValueError) as exc:
            problems.append({"feed": name, "problem": f"unreadable: {type(exc).__name__}",
                             "path": rel})
            continue
        age = _age_minutes((doc or {}).get(key) if isinstance(doc, dict) else None, now)
        if age is None:
            problems.append({"feed": name, "problem": f"no readable {key}", "path": rel})
        elif age > limit:
            problems.append({"feed": name, "problem": f"last reading {age / 60:.1f}h ago "
                             f"(limit {limit / 60:.0f}h)", "path": rel,
                             "age_minutes": round(age, 1)})
        if name == "Circle flows" and isinstance(doc, dict):
            lag = doc.get("lag_blocks")
            if isinstance(lag, int) and lag > CIRCLE_MAX_LAG_BLOCKS:
                problems.append({"feed": name, "problem": f"cursor {lag:,} blocks behind "
                                 f"the chain head", "path": rel})
    return problems


def blind(feeds: dict, data_dir: Path, since: dict | None,
          now: datetime | None = None) -> tuple[list[dict], dict]:
    """Fresh readings that have been blind for `BLIND_HOURS`. Pure given the files.

    `since` maps feed -> when its blindness was first seen, as returned by the
    previous run; the updated map is returned for the caller to store. A feed
    that reads normally again is dropped from it, so the clock restarts.
    """
    import json

    now = now or datetime.now(UTC)
    since = dict(since or {})
    problems, still = [], {}
    for name, (rel, _key, _limit) in feeds.items():
        check = BLIND_CHECKS.get(name)
        if check is None:
            continue
        try:
            with open(Path(data_dir) / rel) as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue          # assess() reports a missing or unreadable file
        reason = check(doc) if isinstance(doc, dict) else None
        if not reason:
            continue
        first = since.get(name) or now.isoformat()
        still[name] = first
        hours = (_age_minutes(first, now) or 0.0) / 60.0
        if hours >= BLIND_HOURS:
            problems.append({"feed": name, "path": rel,
                             "problem": f"writing on time but blind for {hours:.1f}h: {reason}"})
    return problems, still
