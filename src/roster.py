# src/roster.py
"""One investigation roster, retaining each detector's observations and limits.

Reports sharing parent observations are dependent; legacy financial reports
are conservatively grouped. CONFIRMED denotes an operator-configured trusted
seed. Other tiers prioritise investigation and do not confirm ownership.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import behaviour_review
from src import thresholds as th
from src.evidence import aggregate_evidence, vector_observations
from src.utils import (
    DATA_DIR,
    candidate_scored_by_current_scorer,
    load_config,
    save_latest,
)

ROSTER_DIR = DATA_DIR / "roster"

# Named so a tier says WHY, not just how confident. A wallet supported by two
# independent vectors is qualitatively different from one supported twice by the
# same vector, and only the former can reach the top tier.
VECTOR_TRANSFER = "transfer"        # observed on-chain or HL-native movement
VECTOR_LINKAGE = "linkage"          # shared funder or shared deposit address
VECTOR_CORRELATION = "correlation"  # exit amount re-appeared as a deposit
VECTOR_BEHAVIOURAL = "behavioural"  # trades like the target
VECTOR_HL_NATIVE = "hl_native"      # two-way flow entirely inside Hyperliquid
# Reproduces the target's execution PROGRAM — the exact per-coin clip size his
# SDK slicer fires. A behaviour vote (a shared bot/frontend is the confounder,
# rule 9), cast only once the census has measured the match rare (rule 4), so it
# corroborates a financial/protocol vote and never reaches PROBABLE alone.
VECTOR_EXECUTION = "execution_program"
# Explicit shared trading authority; a delegate can serve multiple owners.
VECTOR_AGENT = "shared_agent"
# A protocol-declared relationship, whose precise role stays in evidence.
VECTOR_EXPLICIT = "explicit_link"
# One wallet goes quiet, another is born. The only vector that needs NO
# connection between the two, which is exactly why it has to count: a wallet
# funded from somewhere unobservable leaves nothing else to find it by. It
# fired a CRITICAL alert from the day it was built and cast no vote here, so
# `0xdd53c529` — born two days into a six-day silence, $999 to $51.3M in three
# weeks, and independently an amount-correlation match — sat at POSSIBLE on
# one vector.
VECTOR_DORMANCY = "dormancy_handoff"
# A quiet referral code joining a wallet to a cluster wallet. The code is chosen
# by whoever types it, so it is an association and never stands alone — one
# vote, and only when few accounts use the code (see `hl_surface`).
VECTOR_REFERRAL = "referral"

TIER_CONFIRMED = "CONFIRMED"
TIER_PROBABLE = "PROBABLE"
TIER_POSSIBLE = "POSSIBLE"
TIER_WATCH = "WATCH"
TIER_INFRASTRUCTURE = "INFRASTRUCTURE"

TIER_ORDER = {TIER_CONFIRMED: 0, TIER_PROBABLE: 1, TIER_POSSIBLE: 2,
              TIER_WATCH: 3, TIER_INFRASTRUCTURE: 4}


def linkage_from_first_funders(funders: dict, target: str,
                               excluded: set) -> dict[str, str]:
    """Wallets sharing the target's original funding source → that funder.

    Linkage is the one vector that had no detector file of its own: it was
    readable only off a transfer-graph node, so a wallet the BFS did not reach
    could not carry it however true it was. `0x5b5d5120…` reached the target
    only through an inferred CORRELATION edge, so when that match decayed below
    `min_confidence` the wallet left the graph and the roster lost its linkage
    and transfer vectors in the same run — while the shared funder itself never
    changed and is still on disk. A permanent fact in a volatile container.

    Read from `data/labels/first_funders.json`, which `resolve_first_funders.py`
    maintains, so the fact survives whatever the graph happens to reach today.

    An unresolved funder is "we could not tell", never a match: without the
    explicit None check every wallet with an unresolved funder would match the
    target on None == None and the vector would fire across the whole cache
    (rule 5, and rule 6 by the same argument).

    `excluded` is not optional politeness. A funder that is exchange
    infrastructure links nobody — two Binance hot wallets with 15.8M and 30.5M
    transactions are why `not_gcr` exists — and broadcasting a linkage vector
    to everyone an exchange ever paid out to is rule 9 arriving at the tier
    that feeds the close watch.
    """
    lowered = {(w or "").lower(): (f or "").lower() for w, f in (funders or {}).items()}
    t = (target or "").lower()
    excluded = {(a or "").lower() for a in excluded}
    tf = lowered.get(t)
    # Funded straight out of the target's own wallet is the STRONGER half of
    # the same signal — `linkage.evaluate` pays it 0.15 against 0.12 — so it
    # counts even when the target's own funder is unresolved or excluded.
    direct = {w: f for w, f in lowered.items() if w and w != t and f == t}
    if not tf or tf in excluded:
        return direct
    return direct | {w: f for w, f in lowered.items()
                     if w and w != t and f == tf}


# Real money moved with one of his config wallets, before a hop through that
# wallet may vote. Poisoners move $0; the smallest genuine counterparty of
# `0xf078969e…` measured on 2026-09-17 moved $97,430.
SELF_FLOW_MIN_USD = 1_000.0
# A transfer WITH the target votes from the dust bar up: below it, or unvalued, it is
# the shape of poisoning dust, never money moved with him.
DIRECT_MIN_USD = 1.0


def forgery_reason(address: str, evidence: dict, ground: set) -> str | None:
    """Why `address` is address poisoning, else None. Pure.

    A look-alike of one of his declared wallets (`spam.lookalike_of`) that moved under
    `SELF_FLOW_MIN_USD` of valued money with him. One that moved more stays a lead: it
    might be his own vanity wallet — the very thing this project hunts — or a poisoner
    he paid by mistake, and a human tells those apart, never this rule.
    """
    from src.chain.spam import lookalike_of

    forged = lookalike_of(address, ground)
    if not forged:
        return None
    totals = evidence.get("totals") if isinstance(evidence.get("totals"), dict) else {}
    for value in (totals.get("received_from_target_usd"), totals.get("sent_to_target_usd"),
                  evidence.get("self_flow_usd")):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= SELF_FLOW_MIN_USD:
            return None
    return f"forgery of his wallet {forged[:10]}...: address poisoning"


def transfer_touches_cluster(node: dict, evidence: dict, known_self: set) -> bool:
    """Whether a graph node moved money WITH one of his wallets. Pure.

    The transfer vector used to be `transfer_count > 0`, which is true of every
    node the walk reaches at any depth: a wallet two hops out, through somebody
    else's wallet, with $0 ever moved to or from the target, carried the same
    vote as his treasury. Measured 2026-09-16: 110 roster rows held a transfer
    vote on depth 2 with no direct flow, and two of them were PROBABLE — both
    accounts of a market maker (referral code `MMREFCSI`, agents `XYZ_SET11` and
    `APTS`, 100% client order ids) that the target had paid once, $1M, on
    2026-09-10.

    Counts: an observed transfer with the target in either direction (the
    graph's own `direct_from_target` / `funded_target`, which read observed
    edges only), or at least `SELF_FLOW_MIN_USD` of VALUED flow with one of his
    config wallets (`self_flow_usd`). Adjacency alone does not: 56 of the 72
    wallets beside `0xf078969e…` had moved $0 or dust with it — poisoners,
    including vanity look-alikes of the target — and a hop rule keyed on the
    path voted for every one of them. Config only, never a roster tier: ground
    truth is the operator's, and one inference must not mint another's vote.

    A transfer with the target votes only when it moved a MEASURED amount of at
    least `DIRECT_MIN_USD` (the dust bar): an edge we could not value stays an
    edge, for discovery, but cannot satisfy a vote's bar, as it can never satisfy
    any value threshold. Measured 2026-10-09: `0x1606060b…` and `0x3779a5d7…`
    were POSSIBLE on 1e-7 and 0.0001515 ETH sent to the target, priced never. A $5
    test transfer still votes; that is what a migration's first step looks like.

    A node that is merely reached keeps `graph_reach_only` as evidence: rule 7,
    reach is never thrown away, it just does not vote. `known_self` is kept in
    the signature for the callers that pass it.
    """
    if evidence.get("direct_from_target") or evidence.get("funded_target"):
        totals = node.get("totals") if isinstance(node.get("totals"), dict) else {}
        moved = 0.0
        for key in ("received_from_target_usd", "sent_to_target_usd"):
            try:
                moved += float(totals.get(key) or 0)
            except (TypeError, ValueError):
                continue
        if moved >= DIRECT_MIN_USD:
            return True
    try:
        return float(evidence.get("self_flow_usd") or 0) >= SELF_FLOW_MIN_USD
    except (TypeError, ValueError):
        return False


def funder_exclusions(funders: dict, target: str, cache) -> set:
    """The target's first funder, if it cannot be ownership evidence. Pure given `cache`.

    `linkage_from_first_funders` refuses an excluded funder, and until
    2026-09-16 "excluded" meant only the hand-kept config lists — so a funder
    nobody had named stayed eligible however busy it was. The target's was an
    exchange hot wallet with 2,282,986 Arbitrum transactions, and five wallets
    carried a linkage vote for sharing it. This is rule 9 applied where the
    shared-destination half of linkage already applied it: busy is excluded,
    and unmeasured is excluded until measured.

    `cache` answers `get(address, chain)` and is read without spending lookups
    (the graph step measures the funder before the roster runs). A cache that
    cannot be read is "we could not tell", never "quiet".
    """
    tf = ((funders or {}).get((target or "").lower()) or "").lower()
    if not tf:
        return set()
    try:
        from src.chain.activity import is_busy
        reading = cache.get(tf, "arbitrum") if cache is not None else None
        busy = is_busy(reading)
    except Exception:                                 # noqa: BLE001 - disk, schema
        busy = None
    return set() if busy is False else {tf}


def _read(path: Path, key: str) -> list:
    """A detector's output, or an empty list if it never ran or is unreadable.

    A missing detector must not take down the roster: the point of five vectors
    is that four still say something.
    """
    try:
        with open(path) as f:
            return json.load(f).get(key) or []
    except (OSError, ValueError, AttributeError):
        return []


def assign_tier(vectors: set, confidence: float, is_service: bool,
                known_self: bool, evidence_summary: dict | None = None) -> str:
    """Investigation priority. Only configured trusted seeds are CONFIRMED."""
    if is_service:
        return TIER_INFRASTRUCTURE
    if known_self:
        return TIER_CONFIRMED
    summary = evidence_summary or aggregate_evidence(vector_observations(vectors))
    categories = {c for c, groups in summary['categories'].items() if groups}
    # Multiple detector names or a high graph score are not independent facts.
    # Behaviour only reaches this interface after its separate validation gate.
    support = categories & {'protocol', 'financial', 'behaviour'}
    if summary['independent_groups'] >= 2 and len(support) >= 2 and 'financial' in support:
        return TIER_PROBABLE
    if confidence >= 0.40 or vectors:
        return TIER_POSSIBLE
    return TIER_WATCH


def resolved_behavioural_thresholds(config: dict | None = None) -> dict:
    config = config if config is not None else load_config()
    raw = config.get("alert_thresholds") or load_config()["alert_thresholds"]
    return th.resolve(raw, th.load_backtest_report(DATA_DIR.parent / "profile"))


def behavioural_is_trustworthy() -> bool:
    """Whether the behavioural scorer has proven it can identify the target.

    The self-match backtest scores the trader's own recent window against his
    own fingerprint and ranks it among a fixed held-out cohort of strangers;
    until it passes under the current scoring schema — failed, or inconclusive
    while that cohort accumulates — it is not validated. A scorer that cannot
    pick the target out of a lineup by a clear margin cannot be evidence that
    some other wallet is him.

    Deliberately no snapshot figures here. The margin is a property of the
    LINEUP as much as of the scorer — measured over three consecutive runs with
    the scorer unchanged it went +0.0361, +0.0369, +0.0097 while his own score
    moved 0.0016, because a closer-matching stranger turned up. A number quoted
    in a docstring goes stale within a day and invites exactly the reweighting
    CLAUDE.md rule 4 forbids. Read `profile/backtest.json`.

    So until it passes, behavioural similarity is recorded as context but casts
    no vote. Counting it would be the roster's whole premise inverted: the tiers
    exist to reward INDEPENDENT vectors agreeing, and a vector known to be
    unreliable is not independent evidence, it is noise with a number attached.

    This also removes the need to trust stored candidate records that predate
    the current scorer — one such record carried `vetoes: []` and the tier
    "CONFIRMED_CANDIDATE", which the current threshold scheme does not define,
    for a wallet that scores 0.45 with a style veto when re-scored live.
    """
    try:
        return resolved_behavioural_thresholds().get("policy") in {
            th.SRC_CURRENT_VALIDATED, th.SRC_CARRIED_FORWARD}
    except (OSError, ValueError, AttributeError):
        return False


def pinned_wallets(config: dict | None) -> list[str]:
    """Wallets no cap may ever drop: the operator's watch list, then his own.

    `config.watch_wallets` is a question a human asked by hand, and
    `known_self_wallets` is ground truth. Neither is an inference the roster is
    entitled to rank.
    """
    config = config or {}
    target = ((config.get("target_wallet") or "").strip().lower())
    out, seen = [], {target} if target else set()
    for group in (config.get("watch_wallets") or [],
                  config.get("known_self_wallets") or []):
        for entry in group:
            if isinstance(entry, str):
                entry = {"address": entry}
            if not isinstance(entry, dict):
                continue
            address = (entry.get("address") or "").strip().lower()
            if address and address not in seen:
                seen.add(address)
                out.append(address)
    return out


def services_from_activity(table: dict | None, ground_truth: set | None = None,
                           hl_accounts: set | None = None) -> dict:
    """Addresses the WHOLE CHAIN says cannot be a wallet he trades from.

    Two verdicts, both from `data/labels/address_activity.json`:

      * **busy** — an exchange, bridge or router. Fan degree inside our own
        substrate cannot see this: an exchange the cluster used twice never
        trips it, which is rule 9 and cost this project a false PROBABLE on a
        funder with 2,282,986 transactions.
      * **a contract** — code at the address. Volume says nothing here: a
        GnosisSafeProxy with 35 transactions and a BoringSolver with 284 both
        reached POSSIBLE on the live roster (2026-09-22), and the operator was
        being asked on his phone whether a Merkle distributor might be him.

    `ground_truth` (the target and `known_self_wallets`) is immune, because a
    wallet the operator named outranks a measurement — the rule
    `spam.ground_truth_addresses` already follows.

    `hl_accounts` — addresses Hyperliquid knows as trading users — are exempt
    from the CONTRACT verdict and never from the busy one. An address can be an
    EOA on one chain and a contract on another: `0xb798aef7…` is an EOA on
    Arbitrum, a contract on Ethereum, and holds $9.7M with 2,000 fills on
    Hyperliquid. Code somewhere else does not unmake a trading account, and
    burying one would remove exactly what the mission is for.

    Unmeasured stays absent: not evidence of a service, and not evidence of a
    person either. Pure, so the whole guard is testable without a network.
    """
    from src.chain.activity import is_busy

    ground = {(a or "").lower() for a in (ground_truth or set())}
    trading = {(a or "").lower() for a in (hl_accounts or set())}
    out: dict[str, str] = {}
    for key, reading in (table or {}).items():
        if not isinstance(reading, dict) or ":" not in str(key):
            continue
        address = str(key).split(":", 1)[1].strip().lower()
        if not address or address in ground:
            continue
        if is_busy(reading):
            out[address] = (f"global activity: {int(reading.get('txs') or 0):,} txs, "
                            f"{int(reading.get('token_transfers') or 0):,} token transfers")
        elif (reading.get("is_contract") and address not in out
              and address not in trading):
            name = reading.get("name") or "unnamed"
            out[address] = f"contract: {name}"
    return out


def activity_table() -> dict:
    """The stored whole-chain readings. Missing file is an empty table."""
    try:
        with open(DATA_DIR / "labels" / "address_activity.json") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


# Spec 2026-10-08 §12: the casebook's best suspects, pinned into every per-wallet
# detector after the operator's own pins. A lead whose evidence lapsed from the
# roster (all four of 2026-09's best did) is still read by dormancy, identity,
# agents and the HL surface, because the casebook remembers why it mattered.
CASEBOOK_PINS = 8


TAPE_PINS = 6
TAPE_PINS_CURSOR = "tape_pins_cursor"


def tape_rotation(sketches: dict | None, cursor: int, limit: int) -> tuple[list[str], int]:
    """The next `limit` takers of his markets, round-robin, and the new cursor.

    The tape sketch (`data/tape/sketches.json`, fed continuously since 2026-10-14)
    holds every taker of his markets, which is the reference class a wallet of
    his is likeliest to sit in and which no roster ranking reaches: a taker with
    no vector sorts below every wallet with one. Wallets active on the most of
    his coins come first; the cursor walks the list so every per-wallet detector
    (agents, sub-accounts, identity, dormancy, surface) covers the whole
    population over successive runs. Pure.
    """
    wallets = (sketches or {}).get("wallets") if isinstance(sketches, dict) else None
    if not isinstance(wallets, dict) or not wallets or limit <= 0:
        return [], cursor
    ranked = sorted(wallets.items(),
                    key=lambda kv: (-len((kv[1] or {}).get("c") or {}), kv[0]))
    multi = [w for w, entry in ranked if len((entry or {}).get("c") or {}) >= 2] or [w for w, _ in ranked]
    start = int(cursor or 0) % len(multi)
    picked = [multi[(start + i) % len(multi)] for i in range(min(limit, len(multi)))]
    return picked, (start + len(picked)) % len(multi)


def load_tape_sketches(data_dir=None) -> dict | None:
    """The committed tape sketch for `detector_candidates(tape_sketches=...)`; None
    when missing or unreadable (then no slice is taken: a detector never blocks).
    Callers pass their OWN data directory binding, the one their tests redirect."""
    try:
        with open(Path(data_dir or DATA_DIR) / "tape" / "sketches.json", encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def tape_pins(limit: int = TAPE_PINS, sketches: dict | None = None) -> list[str]:
    """Rotate through the tape population, persisting the cursor. Callers pass the
    sketch explicitly (`load_tape_sketches`), so a detector that does not want the
    slice, and every test, gets none."""
    from src.utils import read_cursor, write_cursor
    if not sketches:
        return []
    try:
        cursor = read_cursor(TAPE_PINS_CURSOR)
    except (OSError, ValueError):
        cursor = 0
    picked, cursor = tape_rotation(sketches, cursor, limit)
    if picked:
        try:
            write_cursor(TAPE_PINS_CURSOR, cursor)
        except OSError:
            pass
    return picked


def casebook_pins(limit: int = CASEBOOK_PINS, index: dict | None = None) -> list[str]:
    """Unknown suspects Hyperliquid knows, best first, whose central estimate beats the
    prior. A missing or unreadable index pins nothing (it never blocks a detector)."""
    from src.casebook.model import PRIOR_LOG10_ODDS

    if index is None:
        from src.casebook.store import read_index
        index = read_index()
    rows = index.get("cases") if isinstance(index, dict) else None
    out: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        if len(out) >= max(0, int(limit)):
            break
        if not isinstance(row, dict) or row.get("known") or row.get("excluded") \
                or row.get("ruling") == "not_him":
            continue
        if (row.get("hl") or {}).get("on_hl") is not True:
            continue
        central = row.get("central")
        if isinstance(central, bool) or not isinstance(central, (int, float)) \
                or central <= PRIOR_LOG10_ODDS:
            continue
        address = str(row.get("address") or "").lower()
        if address and address not in out:
            out.append(address)
    return out


def detector_candidates(config: dict | None, roster: dict | None,
                        limit: int, casebook: dict | None = None,
                        tape_sketches: dict | None = None, *,
                        as_of: datetime | None = None) -> list[str]:
    """The wallets a per-wallet detector should ask about this run.

    The roster ranks by how much evidence a wallet ALREADY has, so taking the
    first N of it to decide where to LOOK for evidence inverts the search. A
    wallet with no vectors sorts below every wallet with one, and a wallet he
    has just migrated to has no vectors by construction — it is the newest,
    quietest, least-connected thing on the list, which is exactly the shape the
    ranking puts last.

    Measured live 2026-09-12: `0xdd53c529…`, the only wallet in
    `config.watch_wallets`, under close watch since the 11th and graded PROBABLE
    on amount and timing, sat at position 166 of 180 non-infrastructure rows and
    was cut by all four detector caps of 40. The cut-off was a wallet carrying
    confidence 0.0311. So dormancy — the vector added FOR that wallet, whose own
    docstring names it — had never once scored it, the shared-agent vector had
    never seen its named agent `0x1e8695b7…`, and both absences read in the
    stored files as a measured "no".

    So the pinned wallets go first and are never trimmed: the cap exists to
    protect an API budget, and silence about a wallet the operator named by hand
    is not a saving. Everything after them keeps roster order, where the ranking
    is doing the job it is good at — spending a bounded budget on the strongest
    of the wallets nobody has vouched for.

    After the operator's pins come up to CASEBOOK_PINS investigation slots.
    Up to two go to current payment leads, one to an overlooked order-aware
    scan, and the rest to the casebook's best suspects, so a lead whose evidence lapsed from the
    roster is still measured, then — when the caller passes `tape_sketches`
    (`load_tape_sketches`) — a rotating slice of TAPE_PINS takers of his markets
    (`tape_rotation`, 2026-10-14), so the HL-native vectors cover that population
    over successive runs. Both count against `limit`; the operator's own pins
    never do.
    """
    picked = pinned_wallets(config)
    seen = set(picked)
    target = ((config or {}).get("target_wallet") or "").strip().lower()
    if target:
        seen.add(target)
    room = max(0, int(limit) - len(picked))
    added = 0
    # Keep two places within the existing cap for deposit leads, even when
    # the recipient has no vote. A lead can later become a measured service.
    rotations = [r for r in (roster or {}).get("wallets") or []
                 if isinstance(r, dict) and any((r.get("evidence") or {}).get(source)
                                               for source in ("split_funding", "bridge_history"))
                 and not r.get("is_service") and r.get("tier") != TIER_INFRASTRUCTURE]
    def deposit_priority(r):
        lead = r["evidence"].get("split_funding") or r["evidence"]["bridge_history"]
        matched = ("bridge_history" in r["evidence"] or (lead.get("settlement") or {}).get("status") == "matched")
        return not matched, not lead.get("corroboration"), -lead.get("first_seen_ts", 0), r["wallet"]

    # Keep the strongest lead. Revisit the others every six hours, using
    # the roster timestamp so all detectors see the same group on replay.
    leads = list(dict.fromkeys(r["wallet"] for r in sorted(rotations, key=deposit_priority)
                               if r["wallet"] not in seen))
    if len(leads) > 2:
        try:
            computed = datetime.fromisoformat(roster["computed_at"])
            slot = int(computed.timestamp() // (6 * 3600)) if computed.tzinfo else 0
        except (ValueError, TypeError, KeyError, OSError, OverflowError):
            slot = 0
        leads[1] = leads[1 + slot % (len(leads) - 1)]
    for address in leads[:min(2, room)]:
        seen.add(address)
        picked.append(address)
        added += 1
    if added < min(CASEBOOK_PINS, room) and (roster or {}).get("behaviour_review"):
        if casebook is None:
            from src.casebook.store import read_index
            casebook = read_index() or {}
        review = behaviour_review.next_review(roster, config or {}, casebook, seen,
                                               as_of=as_of or datetime.now(UTC))
        if review:
            seen.add(review)
            picked.append(review)
            added += 1
    for address in casebook_pins(CASEBOOK_PINS + len(picked), casebook):
        if added >= min(CASEBOOK_PINS, room):
            break
        if address in seen:
            continue
        seen.add(address)
        picked.append(address)
        added += 1
    # Then a rotating slice of the tape population (takers of his markets), so
    # the strongest HL-native vectors eventually ask about every one of them.
    # They count against `limit` like the casebook's pins.
    tape_added = 0
    for address in (tape_pins(TAPE_PINS, sketches=tape_sketches) if tape_sketches else []):
        if tape_added >= min(TAPE_PINS, room - added):
            break
        if address in seen:
            continue
        seen.add(address)
        picked.append(address)
        tape_added += 1
    rows = (roster or {}).get("wallets")
    rows = rows if isinstance(rows, list) else []
    # Wallets Hyperliquid knows go first. The deliverable is an address that
    # trades THERE, so a bounded budget spent on an address HL has never heard
    # of cannot produce one. Measured 2026-09-22: the agent index covered 120
    # wallets and missed 6 of the 13 leads holding HL accounts, while carrying
    # addresses with none — and a shared agent CONFIRMs a wallet alone.
    #
    # Deferred, never dropped: opening an HL account is itself the move this
    # project watches for, and an UNREADABLE role stays with the accounts
    # (rule 5 — a failed read must not silently demote a wallet).
    def _off_hyperliquid(row) -> int:
        if not isinstance(row, dict):
            return 1
        return 1 if ((row.get("evidence") or {}).get("hl_role") == "missing") else 0

    rows = sorted(rows, key=_off_hyperliquid)
    room = max(0, int(limit) - len(picked))
    for row in rows:
        if room <= 0:
            break
        if not isinstance(row, dict):
            continue
        address = (row.get("wallet") or "").strip().lower()
        if not address or address in seen:
            continue
        if row.get("tier") == TIER_INFRASTRUCTURE or row.get("is_service"):
            continue
        seen.add(address)
        picked.append(address)
        room -= 1
    return picked


def load_roster() -> dict:
    """The stored roster, or an empty one. A detector must still run without it."""
    try:
        with open(ROSTER_DIR / "latest.json") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _as_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def evidence_strength(row: dict) -> float:
    """The best score any vector gives this wallet, for RANKING only.

    `confidence` comes from the transfer graph alone, so a wallet reached by any
    other vector carries 0.0 — rule 6 inside the ranking, a missing reading
    priced as zero and invisible to every comparison. Measured live 2026-09-12:
    124 of 181 non-infrastructure wallets sat at exactly 0.0 and 75 of them tied
    inside POSSIBLE, so the sort fell through to the wallet ADDRESS and leading
    hex digits decided which leads a bounded budget looked at. A correlation
    lead at 0.9974 survived the cap because it begins `0x7f`; one at 0.6839 was
    cut at #130, holding 33 live named agents nothing had indexed.

    These are different scales and the maximum of them is NOT a confidence — it
    must never be stored as one or compared against a threshold. It is a chase
    priority: a number whose only job is to put the strongest thing we know
    about a wallet ahead of the weakest thing we know about another.
    """
    evidence = row.get("evidence") or {}
    scores = [_as_float(row.get("confidence")),
              _as_float(evidence.get("correlation_confidence")),
              _as_float((evidence.get("dormancy_handoff") or {}).get("score")),
              _as_float(evidence.get("portfolio_overlap"))]
    return max(scores)


def rank_key(row: dict):
    """Chase priority: tier, then agreeing vectors, then strength, then address.

    Tier and vector COUNT stay primary — independent vectors agreeing is the
    project's whole premise, and one loud score must not outrank two quiet ones
    that corroborate. The address remains last, but only as a deterministic
    tiebreaker between wallets we genuinely know the same amount about.
    """
    return (TIER_ORDER.get(row.get("tier"), 9),
            -int(row.get("vector_count") or 0),
            -evidence_strength(row),
            row.get("wallet") or "")


def attach_rank_strength(rows: list) -> None:
    """Record on each row the strength that decided its position.

    Serialised so the ordering is legible rather than mysterious: a reader
    seeing a correlation lead at rank 2 with no transfer-graph confidence needs
    to be told what put it there. Emphatically NOT a confidence — see
    `evidence_strength`.
    """
    for row in rows:
        row["rank_strength"] = round(evidence_strength(row), 4)


def carry_peak_tier(rows: list, previous: dict | None) -> None:
    """Mark each row with the best tier it has ever held, and any fall from it.

    The roster is rebuilt from scratch every run so that a change inside one
    detector cannot silently move a tier. The cost is that a wallet whose
    evidence LAPSES is rewritten as though it never had any, and nothing in the
    file distinguishes the two.

    Measured live 2026-09-12: `0xdd53c529…` held amount-correlation and dormancy,
    a pool refactor destroyed the bridge pool's stored answer, and the wallet
    fell PROBABLE → WATCH. At WATCH it sorted 166th of 180 and was cut by all
    four detector caps of 40, so dormancy stopped scoring it too and the last
    vector went as well. A wallet under close watch by name became
    indistinguishable from 165 strangers, and no file recorded that anything
    had moved.

    Rule 5 over time: "we no longer have the evidence" is not "there was never
    anything here". Recorded, never alerted — a lost inference is a fact about
    OUR coverage, not a contact with his world.
    """
    prior = {}
    for row in ((previous or {}).get("wallets") or []):
        if not isinstance(row, dict):
            continue
        address = (row.get("wallet") or "").lower()
        if not address:
            continue
        seen = [t for t in (row.get("peak_tier"), row.get("tier")) if t in TIER_ORDER]
        if seen:
            prior[address] = min(seen, key=lambda t: TIER_ORDER[t])

    for row in rows:
        tier = row.get("tier")
        was = prior.get((row.get("wallet") or "").lower())
        best = tier
        if was in TIER_ORDER and tier in TIER_ORDER:
            best = min((was, tier), key=lambda t: TIER_ORDER[t])
        row["peak_tier"] = best
        # Grading a wallet INFRASTRUCTURE is a measurement that outranks every
        # inference — `0xd7a827fb…` was POSSIBLE until its 590,836 Arbitrum
        # transactions were counted. Reporting that as a demotion inverts it.
        dropped = (tier != TIER_INFRASTRUCTURE and best != tier
                   and TIER_ORDER.get(best, 9) < TIER_ORDER.get(tier, 9))
        row["tier_dropped_from"] = best if dropped else None


def read_hl_surface(doc: dict, entry, wallets: dict, target: str) -> dict:
    """Fold what Hyperliquid declares about accounts into the roster.

    Returns the sub-account map for `apply_operator_groups`. See
    `src/hl_surface.py` for how each link was derived and why it counts.
    """
    from src.hl_surface import MIN_SUB_VALUE_USD, QUIET_REFERRALS

    subaccounts = doc.get("subaccounts") if isinstance(doc.get("subaccounts"), dict) else {}
    for link in doc.get("links") or []:
        kind = link.get("kind")
        a, b = (link.get("address") or "").lower(), (link.get("linked_to") or "").lower()
        if not a or not b:
            continue
        if kind in ("subaccount", "referral"):
            vector = VECTOR_EXPLICIT if kind == "subaccount" else VECTOR_REFERRAL
            for side, other in ((a, b), (b, a)):
                if side == target:
                    continue
                e = entry(side)
                e["vectors"].add(vector)
                key = "explicit_links" if kind == "subaccount" else "referral_links"
                e["evidence"].setdefault(key, []).append({"kind": kind, "with": other})
        elif kind == "referral_pair":
            size = link.get("code_accounts")
            if not isinstance(size, int) or size > QUIET_REFERRALS:
                continue
            for side, other, role in ((a, b, "referred"), (b, a, "referrer")):
                if side == target:
                    continue
                entry(side)["evidence"].setdefault("referral_pairs", []).append(
                    {"with": other, "role": role, "code_accounts": size})

    for sub, detail in subaccounts.items():
        sub = (sub or "").lower()
        value = (detail or {}).get("account_value")
        if sub and sub != target and (sub in wallets or (
                isinstance(value, (int, float)) and value >= MIN_SUB_VALUE_USD)):
            entry(sub)["evidence"]["subaccount_of"] = (detail.get("master") or "").lower()

    for wallet, vaults in (doc.get("vault_deposits") or {}).items():
        wallet = (wallet or "").lower()
        if wallet in wallets and vaults:
            wallets[wallet]["evidence"]["vault_deposits"] = list(vaults)[:10]
    return subaccounts


def apply_operator_groups(wallets: dict, subaccounts: dict, entry, target: str) -> None:
    """Share context across explicit account relationships, never ownership.

    Empty enumerated subaccounts remain visible for future observation. A
    service neither lends nor borrows group evidence. Dependence is counted
    after context is combined, so two detector names cannot mint extra votes.
    """
    groups: dict[str, set] = {}
    for sub, detail in subaccounts.items():
        master = ((detail or {}).get("master") or "").lower()
        if master and sub:
            groups.setdefault(master, set()).add(sub.lower())

    for master, subs in groups.items():
        members = [m for m in [master, *sorted(subs)] if m != target]
        if any(wallets.get(m, {}).get("is_service") for m in members):
            continue
        present = [m for m in members if m in wallets]
        if not present:
            continue
        union = set().union(*(wallets[m]["vectors"] for m in present))
        confidence = max(wallets[m]["confidence"] for m in present)
        # An explicitly enumerated empty subaccount is useful future coverage
        # even for a weak lead. Listing it never upgrades ownership confidence.
        for m in members:
            if m not in wallets:
                entry(m)["evidence"]["subaccount_of"] = master
        present = [m for m in members if m in wallets]
        if len(present) < 2:
            continue
        for m in present:
            e = wallets[m]
            e["evidence"]["operator_group"] = {"master": master, "subaccounts": sorted(subs)}
            e["evidence"]["vectors_via_group"] = sorted(union - e["vectors"])
            e["evidence"]["group_confidence"] = confidence
            e["vectors"] |= union


def build_roster(config: dict | None = None, *, as_of: datetime | None = None) -> dict:
    """Merge every detector's output into one ranked roster."""
    config = config or load_config()
    target = (config.get("target_wallet") or "").lower()
    known_self = {(w or "").lower() for w in config.get("known_self_wallets", [])}

    trust_behavioural = behavioural_is_trustworthy()
    behavioural_threshold = th.behavioural_gate(resolved_behavioural_thresholds(config))
    wallets: dict[str, dict] = {}

    def entry(addr: str) -> dict:
        a = (addr or "").lower()
        return wallets.setdefault(a, {
            "wallet": a, "vectors": set(), "confidence": 0.0,
            "classification": None, "reasons": [], "evidence": {},
            "is_service": False, "known_self": a in known_self, '_observations': [],
        })

    for address in known_self:
        if address != target:
            entry(address)

    for node in _read(DATA_DIR / "transfer_graph" / "latest.json", "nodes"):
        a = (node.get("wallet") or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["classification"] = node.get("classification")
        e["confidence"] = max(e["confidence"], float(node.get("confidence") or 0))
        e["reasons"] = list(node.get("confidence_reasons") or [])
        ev = node.get("evidence") or {}
        e["is_service"] = bool(ev.get("is_service"))
        e["evidence"]["service_reason"] = ev.get("service_reason")
        e["evidence"]["totals"] = node.get("totals") or {}
        # The money a two-hop transfer vote rests on, with his config wallets: without
        # it the row reads as a vote on nothing (`totals` holds only the target's).
        e["evidence"]["self_flow_usd"] = ev.get("self_flow_usd")
        e["evidence"]["depth"] = node.get("depth")
        e["evidence"]["chains"] = node.get("chains") or []
        # An inferred correlation edge is not an observed transfer, so it must
        # not count as the transfer vector — that would let one detector supply
        # two supposedly independent votes.
        if ev.get("transfer_count"):
            if transfer_touches_cluster(node, ev, known_self):
                e["vectors"].add(VECTOR_TRANSFER)
            else:
                # Reached, and recorded as such — but being two hops away
                # through someone else's wallet is not money moving with his.
                e["evidence"]["graph_reach_only"] = True
        if (ev.get("shared_deposit_address") or ev.get("shared_funder")
                or ev.get("gas_funded_by_target")):
            e["vectors"].add(VECTOR_LINKAGE)
        if ev.get("hl_native") and ev.get("bidirectional"):
            e["vectors"].add(VECTOR_HL_NATIVE)

    # Linkage from its own source rather than only from a graph node. Runs
    # after the graph loop because that loop ASSIGNS `reasons` where every
    # other block appends, so running earlier would have the reason erased.
    try:
        with open(DATA_DIR / "labels" / "first_funders.json") as f:
            funders = json.load(f)
    except (OSError, ValueError):
        funders = {}
    excluded = set(config.get("excluded_addresses") or [])
    excluded |= set(config.get("known_service_addresses") or [])
    try:
        from src.chain.activity import ActivityCache
        activity = ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                                 max_lookups=0)
    except Exception:                                 # noqa: BLE001
        activity = None
    excluded |= funder_exclusions(funders, target, activity)
    for addr, funder in linkage_from_first_funders(funders, target, excluded).items():
        e = entry(addr)
        e["vectors"].add(VECTOR_LINKAGE)
        e["evidence"]["shared_first_funder"] = funder
        reason = ("First funded directly by the target wallet" if funder == target
                  else "Shares the target's original funding source (same CEX/funder)")
        if reason not in e["reasons"]:
            e["reasons"].append(reason)

    # A quiet payer shared a monitored exchange destination. This is a
    # payment relationship. A broker or a merchant could also receive it.
    try:
        with open(DATA_DIR / "deposit_sentinels" / "latest.json") as f:
            sentinel_report = json.load(f)
    except (OSError, ValueError):
        sentinel_report = {}
    from src.deposit_sentinels import roster_sharers
    for addr, row in roster_sharers(sentinel_report if isinstance(sentinel_report, dict)
                                    else {}).items():
        if not addr or addr == target:
            continue
        e = entry(addr)
        e["vectors"].add(VECTOR_LINKAGE)
        e["evidence"]["shared_private_deposit_address"] = {
            k: row.get(k) for k in ("sentinel", "usd", "count", "first_ts", "last_ts", "chains",
                                    "ownership", "tx_hash")}
        reason = f"Paid a monitored exchange destination {str(row.get('sentinel'))[:10]}..."
        if reason not in e["reasons"]:
            e["reasons"].append(reason)

    # The trace engine's links, from its own file (src/trace/engine.py). Both
    # are shared destinations, so both vote `linkage`: a quiet wallet his wallet
    # also paid within days (the general form of a shared deposit address), and
    # a deposit address INSIDE Hyperliquid that he paid. An HL account his money
    # reached is a route to check, recorded as evidence and never a vote.
    trace_path = DATA_DIR / "trace" / "latest.json"
    for link in _read(trace_path, "links"):
        a = (link.get("wallet") or "").lower() if isinstance(link, dict) else ""
        if not a or a == target or a in known_self:
            continue
        kind = link.get("kind")
        if kind not in ("shared_payee", "shared_hl_deposit"):
            continue
        e = entry(a)
        e["vectors"].add(VECTOR_LINKAGE)
        key = "shared_quiet_payee" if kind == "shared_payee" else "shared_hl_deposit_address"
        e["evidence"][key] = {k: link.get(k) for k in ("via", "hub", "outsider_usd",
                                                       "cluster_usd", "gap_hours", "ts", "tx_hash",
                                                       "anchor", "anchor_tx_hash", "anchor_ts")}
        reason = (f"Paid quiet wallet {str(link.get('via'))[:10]}... which his wallet also paid"
                  if kind == "shared_payee"
                  else f"Paid a shared Hyperliquid forwarding address {str(link.get('via'))[:10]}...")
        if reason not in e["reasons"]:
            e["reasons"].append(reason)
    for row in _read(trace_path, "reached_hl_accounts"):
        a = (row.get("address") or "").lower() if isinstance(row, dict) else ""
        if not a or a == target or a in known_self:
            continue
        entry(a)["evidence"]["trace_reach"] = {k: row.get(k) for k in
                                               ("in_usd", "share", "depth", "parents",
                                                "path", "path_usd")}

    # Review only. A gap can neither establish ownership nor supply a second
    # vote on a transfer already counted by the graph or correlator.
    for f in _read(DATA_DIR / "rotations" / "latest.json", "findings"):
        if not isinstance(f, dict) or f.get("priority") != "review" or f.get("retained_since"):
            continue
        a = str(f.get("wallet") or "").lower()
        if (not a or a == target or a in known_self or f.get("anchor") not in known_self | {target}
                or (config.get("casebook_rulings", {}).get(a) or {}).get("verdict") == "not_him"):
            continue
        entry(a)["evidence"].setdefault("split_funding", f)

    for route in _read(DATA_DIR / "rotations" / "latest.json", "bridge_routes"):
        if not isinstance(route, dict) or route.get("credit_status") != "credited":
            continue
        a = route.get("wallet")
        if (a and a not in known_self | {target} and route.get("anchor") in known_self | {target}
                and (config.get("casebook_rulings", {}).get(a) or {}).get("verdict") != "not_him"):
            entry(a)["evidence"].setdefault("bridge_history", route)

    # This pair may be coordinated. Neither side is linked to the target.
    for p in _read(DATA_DIR / "rotations" / "latest.json", "research_pairs"):
        if not isinstance(p, dict) or p.get("relation") != "orders_and_split_funding":
            continue
        pair = [p.get("wallet"), p.get("peer")]
        if any(not a or a in known_self | {target} or
               (config.get("casebook_rulings", {}).get(a) or {}).get("verdict") == "not_him"
               for a in pair):
            continue
        for a in pair:
            entry(a)["evidence"].setdefault("research_pair", p)

    # A Circle transfer, read from Circle's own events on HyperEVM, between one
    # of his wallets and an account outside the cluster: his wallet funded it,
    # or it paid one of his addresses. An observed transfer — the protocol names
    # both ends — so the `transfer` vote, from this detector's own file.
    try:
        with open(DATA_DIR / "circle_flows" / "latest.json") as f:
            circle = json.load(f)
    except (OSError, ValueError):
        circle = {}
    from src.circle_flows import KIND_FUNDED_OUTSIDE, KIND_OUTSIDE_PAID_HIM
    for row in (circle.get("findings") if isinstance(circle, dict) else None) or []:
        if not isinstance(row, dict) or row.get("kind") not in (KIND_FUNDED_OUTSIDE,
                                                                 KIND_OUTSIDE_PAID_HIM):
            continue
        a = (row.get("hl_account") or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["vectors"].add(VECTOR_TRANSFER)
        e["evidence"].setdefault("circle_flows", []).append(
            {k: row.get(k) for k in ("kind", "direction", "chain", "amount_usd",
                                     "tx_hash", "block")})
        reason = ("Funded by a wallet of his through Circle" if row["kind"] == KIND_FUNDED_OUTSIDE
                  else "Paid one of his addresses through Circle")
        if reason not in e["reasons"]:
            e["reasons"].append(reason)

    # Preserve old event witnesses while rechecking their authority today.
    from src.boundary.perimeter import review_only_members
    watch_labels = review_only_members(DATA_DIR, config)
    boundary_reasons = {
        "outside_account_paid_his_world": "Paid an address of his (protocol record)",
        "his_world_funded_outside_account": "Funded by an address of his (protocol record)",
        "provenance_touches_his_world": "A tracked address appears in its funding history",
        "perimeter_member_active_on_hl": "An address holding his money, active on Hyperliquid",
    }
    for path, subject, key in ((DATA_DIR / "boundary" / "latest.json", "hl_account", "findings"),
                               (DATA_DIR / "provenance" / "latest.json", "account", "findings"),
                               (DATA_DIR / "provenance" / "latest.json", "hl_account",
                                "member_findings")):
        for row in _read(path, key):
            a = (row.get(subject) or "").lower() if isinstance(row, dict) else ""
            if not a or a == target or a in known_self:
                continue
            if row.get("research_only") or (row.get("member") or "").lower() in watch_labels:
                row = {**row, "role": "associate", "vote": None, "severity": None,
                       "research_only": True, "ownership": "unverified"}
            e = entry(a)
            moved = row.get("amount_usd") if row.get("amount_usd") is not None else row.get("usd")
            if "source_usd" in row:
                # A deposit can be much larger than the observed payment.
                moved = row["source_usd"]
            if (row.get("vote") == VECTOR_TRANSFER and moved is not None
                    and float(moved) >= SELF_FLOW_MIN_USD):      # the transfer vote's bar
                e["vectors"].add(VECTOR_TRANSFER)
            elif row.get("vote") == VECTOR_LINKAGE:
                e["vectors"].add(VECTOR_LINKAGE)
            e["evidence"].setdefault("boundary", []).append(
                {"research_only": bool(row.get("research_only")),
                 **{k: row.get(k) for k in ("kind", "severity", "vote", "role", "member", "source",
                                         "chain", "amount_usd", "usd", "ts", "ref", "entry_ref",
                                         "hop", "route", "source_chain", "source_ts", "source_usd",
                                         "source_ref_chain", "source_refs", "partial", "via",
                                         "retro", "reclassified_at", "ownership")}})
            reason = ("Observed contact with a watchlist address. Control remains unverified."
                      if row.get("research_only") else boundary_reasons.get(row.get("kind")))
            if reason and reason not in e["reasons"]:
                e["reasons"].append(reason)

    for party in _read(DATA_DIR / "hl_transfers" / "latest.json", "counterparties"):
        a = (party.get("wallet") or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["evidence"]["hl_out_usd"] = party.get("total_out_usd")
        e["evidence"]["hl_in_usd"] = party.get("total_in_usd")
        if party.get("bidirectional"):
            e["vectors"].add(VECTOR_HL_NATIVE)

    for match in _read(DATA_DIR / "correlations" / "latest.json", "matches"):
        if not isinstance(match, dict):
            continue
        a = (match.get("wallet") or "").lower()
        if not a or a == target or a in known_self:
            continue
        e = entry(a)
        if match.get("research_only") or match.get("ambiguous") or match.get("partial"):
            e["evidence"].setdefault("correlation_context", []).append(
                {k: match.get(k) for k in ("exit_ref", "deposit_ref", "exit_ts", "deposit_ts", "via",
                                           "possible_return", "exit_gap", "alternatives",
                                           "alternative_count", "partial", "ownership")})
            continue
        e["vectors"].add(VECTOR_CORRELATION)
        prev = e["evidence"].get("correlation_confidence") or 0
        if float(match.get("confidence") or 0) > float(prev):
            e["evidence"]["correlation_confidence"] = match.get("confidence")
            e["evidence"]["correlation_gap_hours"] = match.get("gap_hours")
            e["evidence"]["competing_deposits"] = match.get("competing_deposits")

    from src.candidate_registry import iter_candidates
    from src.dormancy import BIRTH_SOURCE

    # The tape's newcomers born inside a silence of his (`collect_tape.judge_newcomers`,
    # the dormancy detector's own rule and alert). Registered only here, so before
    # 2026-12-12 a wallet could page CRITICAL and never reach the casebook.
    tape_handoffs: dict[str, dict] = {}
    candidates = iter_candidates(DATA_DIR)
    for cand in candidates:
        a = (cand.get("wallet") or "").lower()
        if not a or a == target:
            continue
        for o in cand.get("observations") or []:
            detail = o.get("detail") if isinstance(o.get("detail"), dict) else {}
            score = _as_float(detail.get("score"))
            if (o.get("source") == "tape_handoff" and o.get("positive")
                    and o.get("status", "ok") == "ok" and score and score > 0
                    and detail.get("birth_source") == BIRTH_SOURCE
                    and score > (_as_float((tape_handoffs.get(a) or {}).get("score")) or 0)):
                tape_handoffs[a] = detail
        e = entry(a)
        e['_observations'].extend(o for o in cand.get('observations', [])
                                  if o.get('positive') and o.get('status', 'ok') == 'ok'
                                  and o.get('source') in ('funding_route', 'authority_history'))
        score = float(cand.get("latest_score") or 0)
        e["evidence"]["behavioural_score"] = score
        e["evidence"]["behavioural_tier"] = cand.get("latest_tier")
        e["evidence"]["behavioural_scored_at"] = cand.get("last_seen")
        # Recorded either way, so a reader can see WHY a high score is not voting.
        current = candidate_scored_by_current_scorer(cand)
        e["evidence"]["behavioural_scorer_current"] = current
        vetoes = ((cand.get("latest_evidence") or {}).get("vetoes")) or []
        e["evidence"]["style_vetoes"] = vetoes
        # A style veto is a positive finding that this is a DIFFERENT human, so
        # a vetoed wallet must not also cast a behavioural vote for being the
        # same one. And the backtest validates one scorer: a score from any
        # other is history, not evidence.
        e["evidence"]["behavioural_threshold"] = behavioural_threshold
        if score >= behavioural_threshold and not vetoes and trust_behavioural and current:
            e["vectors"].add(VECTOR_BEHAVIOURAL)

    # Wallets sharing an authorised agent with the target.
    try:
        with open(DATA_DIR / "agent_links" / "latest.json") as f:
            linked = json.load(f).get("linked_to_target") or {}
    except (OSError, ValueError, AttributeError):
        linked = {}
    for addr, agents in linked.items():
        a = (addr or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["vectors"].add(VECTOR_AGENT)
        e["evidence"]["shared_agents"] = agents

    # Reproduces his execution program (the SDK slicer's per-coin clip table),
    # read from the detector's own file. A behaviour vote, and only for matches
    # the check script already judged discriminating against the census (rule 4);
    # a shared bot or frontend is the confounder, so this corroborates and never
    # reaches PROBABLE without an independent financial/protocol vector (rule 9).
    try:
        with open(DATA_DIR / "execution_program" / "latest.json") as f:
            execution = json.load(f)
    except (OSError, ValueError):
        execution = {}
    from src.execution_program import voting_wallets
    for addr, match in voting_wallets(execution if isinstance(execution, dict) else {}).items():
        if not addr or addr == target:
            continue
        e = entry(addr)
        e["vectors"].add(VECTOR_EXECUTION)
        e["evidence"]["execution_program"] = {
            k: match.get(k) for k in ("clip_match_ratio", "clips_matched",
                                      "clips_compared", "cadence_agreement", "offset_agreement")}
        reason = (f"Reproduces {match.get('clips_matched')} of his per-coin clip "
                  f"sizes (execution program)")
        if reason not in e["reasons"]:
            e["reasons"].append(reason)

    # The candidate study (scripts/run_study.py, spec 2026-10-06 §9): every studied
    # wallet carries its verdicts as `evidence.study`. A calibrated tooling FOR casts
    # the vote, the existing execution_program one, and so does `mixed` (a calibrated
    # FOR beside a T1 AGAINST). Evidence against is annotation only and never changes a
    # tier or a vector (the operator's decision, 2026-10-06), so it cannot take back a
    # vote a calibrated test gave. Every other verdict (against, neutral, uncalibrated,
    # insufficient, unreadable) casts nothing.
    # This function is shared by every vector, so a malformed file never raises here:
    # a row is skipped, or annotated with what reads, and casts no vote.
    try:
        with open(DATA_DIR / "study" / "latest.json") as f:
            study = json.load(f)
    except (OSError, ValueError):
        study = {}
    studied = study.get("wallets") if isinstance(study, dict) else None
    for row in studied if isinstance(studied, list) else []:
        wallet = row.get("wallet") if isinstance(row, dict) else None
        a = wallet.lower() if isinstance(wallet, str) else ""
        if not a or a == target:
            continue
        e = entry(a)
        families = row.get("families")
        if not isinstance(families, dict):
            families = {}
        e["evidence"]["study"] = {
            "as_of": study.get("computed_at"), "rank": row.get("rank"),
            "coverage_days": row.get("coverage_days"),
            "families": {name: {k: fam.get(k) for k in ("verdict", "lr", "by", "key", "basis")}
                         for name, fam in families.items() if isinstance(fam, dict)}}
        tooling = families.get("tooling")
        if isinstance(tooling, dict) and tooling.get("verdict") in ("for", "mixed"):
            e["vectors"].add(VECTOR_EXECUTION)
            # Same vote either way; the reason says which verdict cast it. `mixed` is a
            # calibrated FOR beside a T1 AGAINST, and "makes orders the way he does" would
            # state only the half that favours the wallet.
            reason = ("Makes orders the way he does (candidate study, calibrated)"
                      if tooling["verdict"] == "for" else
                      "Some of his tooling matches, some contradicts (candidate study, calibrated)")
            if reason not in e["reasons"]:
                e["reasons"].append(reason)

    # Portfolio overlap is recorded but is NOT a vector. A copy-trader holds the
    # same basket in the same direction at the same time by definition, and this
    # project exists because its owner copies this trader by hand — so a high
    # score is exactly as consistent with a copycat as with him. It informs a
    # human reading a lead; it must not promote one.
    try:
        with open(DATA_DIR / "portfolio_overlap" / "latest.json") as f:
            overlaps = json.load(f).get("overlaps") or {}
    except (OSError, ValueError, AttributeError):
        overlaps = {}
    for addr, detail in overlaps.items():
        a = (addr or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["evidence"]["portfolio_overlap"] = detail.get("score")
        e["evidence"]["shared_rare_markets"] = [
            s.get("market") for s in (detail.get("shared_rare") or [])][:5]

    # Hyperliquid's own answers about who an address is: agent owners,
    # sub-account masters, staking links, the current frontend agent, presence
    # and birth. Links to the cluster confirm alone.
    try:
        with open(DATA_DIR / "identity" / "latest.json") as f:
            ident_doc = json.load(f)
    except (OSError, ValueError, AttributeError):
        ident_doc = {}
    for link in ident_doc.get("links") or []:
        for side in ("address", "linked_to"):
            a = (link.get(side) or "").lower()
            if not a or a == target:
                continue
            e = entry(a)
            e["vectors"].add(VECTOR_EXPLICIT)
            e["evidence"].setdefault("explicit_links", []).append(
                {"kind": link.get("kind"), "with": link.get("linked_to")
                 if side == "address" else link.get("address")})
    for a, ident in (ident_doc.get("identities") or {}).items():
        a = (a or "").lower()
        if not a or a == target or a not in wallets:
            continue
        e = entry(a)
        e["evidence"]["hl_role"] = ident.get("role")
        e["evidence"]["hl_account_value"] = ident.get("account_value")
        e["evidence"]["hl_total_value"] = ident.get("total_value")
        e["evidence"]["hl_month_volume"] = ident.get("month_volume")
        e["evidence"]["hl_birth_ms"] = ident.get("birth_ms")
        if ident.get("agent_address"):
            e["evidence"]["frontend_agent"] = ident["agent_address"]

    # A wallet whose FIRST activity lands inside an unusual silence of his.
    # Independent of every other vector by construction: it needs no transfer,
    # no shared address and no style resemblance, so it cannot fail the same
    # way any of them do.
    try:
        with open(DATA_DIR / "dormancy" / "latest.json") as f:
            handoffs = json.load(f).get("handoffs") or {}
    except (OSError, ValueError, AttributeError):
        handoffs = {}
    keys = ("score", "gap_length", "delay_days", "candidate_first_day", "birth_source")
    for a, h in handoffs.items():
        a = (a or "").lower()
        if (not a or a == target or not (h or {}).get("score") or h.get('stale')
                or h.get("birth_source") != BIRTH_SOURCE):
            continue
        e = entry(a)
        e["evidence"]["dormancy_handoff"] = {k: h.get(k) for k in keys}
    # A birth inside his silence is a permanent fact and the registry a permanent
    # container, so the tape's record stands every run; the stronger reading wins.
    for a, h in tape_handoffs.items():
        held = entry(a)["evidence"].get("dormancy_handoff") or {}
        if _as_float(h.get("score")) > (_as_float(held.get("score")) or 0):
            entry(a)["evidence"]["dormancy_handoff"] = {
                **{k: h.get(k) for k in keys}, "source": "tape"}

    # Experimental timing is context; news and shared signals remain confounders.
    try:
        with open(DATA_DIR / "comovement" / "latest.json") as f:
            comove = json.load(f).get("results") or {}
    except (OSError, ValueError, AttributeError):
        comove = {}
    for a, r in comove.items():
        a = (a or "").lower()
        if not a or a == target or r.get("verdict") in (None, "untestable"):
            continue
        e = entry(a)
        e["evidence"]["comovement"] = {k: r.get(k) for k in
                                       ("verdict", "pairs", "lead_share", "excess",
                                        "median_lag_min")}

    # Holds his size on the other side of his book (scripts/check_hedge_match.py).
    # Evidence for the casebook, never a vote: one reading of a sizing habit.
    from src.hedge_match import EVIDENCE_MAX_CHANCE

    for m in _read(DATA_DIR / "hedge_match" / "latest.json", "matches"):
        a = (m.get("address") or "").lower()
        chance = m.get("chance_any")
        if (not a or a == target or m.get("known") or not isinstance(chance, (int, float))
                or chance > EVIDENCE_MAX_CHANCE):
            continue
        held = entry(a)["evidence"].get("hedge_match")
        if held is None or chance < (held.get("chance_any") or float("inf")):
            entry(a)["evidence"]["hedge_match"] = {
                k: m.get(k) for k in ("coin", "side", "basis", "size", "want_size", "deviation",
                                      "chance_any", "pool", "token", "on_hl", "first_seen",
                                      "tracked", "untracked")}

    # Took over a position of his in one trade (scripts/check_handover.py).
    # Read from the detector's own file, so it survives the registry being
    # pruned. Evidence for the casebook, never a vote: one reading.
    for f in _read(DATA_DIR / "handover" / "latest.json", "findings"):
        a = (f.get("counterparty") or "").lower()
        if not a or a in known_self | {target} or f.get("wallet") not in known_self | {target}:
            continue
        held = entry(a)["evidence"].setdefault("position_handover", [])
        if len(held) < 10 and all(any(h.get(k) != f.get(k) for k in ("tid", "coin", "time"))
                                 for h in held):
            held.append({k: f.get(k) for k in ("wallet", "coin", "usd", "size", "his_dir",
                                               "their_dir", "tid", "time", "key", "hash", "at", "baseline")})

    # Took the other side of a TWAP of his, mirrored (scripts/check_twap_mirror.py).
    # The same successor reading as a handover, so it shares that family in the
    # casebook and never sums with it. A pair of two wallets of his is internal.
    for f in _read(DATA_DIR / "twap_mirror" / "latest.json", "findings"):
        a = (f.get("counterparty") or "").lower()
        if (not a or a in known_self | {target} or f.get("internal")
                or f.get("wallet") not in known_self | {target}):
            continue
        held = entry(a)["evidence"].setdefault("twap_mirror", [])
        if len(held) < 10 and all(h.get("key") != f.get("key") for h in held):
            held.append({k: f.get(k) for k in ("key", "wallet", "coin", "usd", "size", "its_size",
                                               "his_side", "minutes", "gap_s", "leader",
                                               "his_time", "its_time", "refs", "baseline", "retrospective",
                                               "asset", "match_state")})

    # His BTC/ETH TWAP-pair habit on another account (same file, `pairs`).
    # Behaviour: evidence for the casebook, never a vote.
    for f in _read(DATA_DIR / "twap_mirror" / "latest.json", "pairs"):
        a = (f.get("wallet") or "").lower()
        if not a or a == target or f.get("his"):
            continue
        held = entry(a)["evidence"].setdefault("twap_pair", [])
        if len(held) < 10 and all(h.get("key") != f.get("key") for h in held):
            held.append({k: f.get(k) for k in ("key", "time", "gap_s", "legs")})

    for acct in _read(DATA_DIR / "hyperevm" / "latest.json", "wallets"):
        a = (acct.get("address") or "").lower()
        if not a or a == target:
            continue
        e = entry(a)
        e["evidence"]["hyperevm_nonce"] = acct.get("nonce")

    # Sub-accounts, referral and vault deposits, as Hyperliquid declares them.
    # After every other vector, because operator groups union what the rest found.
    try:
        with open(DATA_DIR / "hl_surface" / "latest.json") as f:
            surface = json.load(f)
    except (OSError, ValueError):
        surface = {}
    if isinstance(surface, dict):
        subaccounts = read_hl_surface(surface, entry, wallets, target)
        apply_operator_groups(wallets, subaccounts, entry, target)

    # A measured exchange, bridge, router or contract is not a wallet he trades
    # from, whatever flow reached it. Applied here rather than in the graph so
    # traversal keeps its reach (rule 7): this decides who is a CANDIDATE.
    # Hyperliquid's own answer outranks a contract flag read off another chain.
    hl_accounts = {a for a, e in wallets.items()
                   if (e["evidence"].get("hl_role") or "missing") != "missing"}
    measured_services = services_from_activity(activity_table(),
                                               ground_truth={target} | known_self,
                                               hl_accounts=hl_accounts)
    for address, reason in measured_services.items():
        e = wallets.get(address)
        if e is None or e["known_self"]:
            continue
        e["is_service"] = True
        e["evidence"]["service_reason"] = e["evidence"].get("service_reason") or reason

    # An address with no key — a token contract, a precompile, a system address —
    # can never be the wallet the owner follows, and two of the forty detector
    # slots went to token contracts on 2026-10-08 (src/not_wallets.py).
    # Well-formed addresses only: a malformed identifier was never this filter's
    # question, and grading it here would be a new opinion nobody measured.
    from src.not_wallets import ADDRESS, token_registry_addresses
    from src.not_wallets import classify as not_a_wallet
    tokens = token_registry_addresses(DATA_DIR / "labels" / "token_contracts.json")
    for address, e in wallets.items():
        if e["known_self"] or address == target or not ADDRESS.fullmatch(address):
            continue
        reason = not_a_wallet(address, config=config, token_contracts=tokens)
        if reason:
            e["is_service"] = True
            e["evidence"]["service_reason"] = f"not a wallet: {reason}"

    # A look-alike of one of his declared wallets that moved no real money with him is
    # address poisoning, never a lead: `0xf078170f…f19e` reached POSSIBLE on 2026-10-08
    # on spoofed fake-USDC transfers "from" the target and dust, all $0. Its records
    # stay; it just cannot be a candidate.
    from src.chain.spam import ground_truth_addresses
    ground = ground_truth_addresses(config)
    for address, e in wallets.items():
        if e["known_self"] or address in ground or e.get("is_service"):
            continue
        reason = forgery_reason(address, e["evidence"], ground)
        if reason:
            e["is_service"] = True
            e["evidence"]["service_reason"] = reason

    rows = []
    for e in wallets.values():
        e["vectors"] = sorted(e["vectors"])
        e['detector_count'] = len(e['vectors'])
        observations = e.pop('_observations') + vector_observations(e['vectors'])
        for observation in observations:
            if observation.get('source') in ('funding_route', 'authority_history'):
                observation = dict(observation)
                observation['category'] = 'financial' if observation['source'] == 'funding_route' else 'protocol'
            e.setdefault('observations', []).append(observation)
        summary = aggregate_evidence(e.get('observations', []))
        e['evidence_summary'] = summary
        e['vector_count'] = summary['independent_groups']
        e['identity_confirmed'] = e['known_self']
        e['tier_basis'] = 'configured_trusted_seed' if e['known_self'] else 'investigation_priority_not_ownership'
        confidence = max(e["confidence"],
                         float(e["evidence"].get("group_confidence") or 0))
        e["tier"] = assign_tier(set(e["vectors"]), confidence,
                                e["is_service"], e["known_self"], summary)
        rows.append(e)

    carry_peak_tier(rows, load_roster())
    attach_rank_strength(rows)

    rows.sort(key=rank_key)

    # Assign tiers and ranks first. Review ordering must have no effect on them.
    from src.casebook.store import read_index
    computed = as_of or datetime.now(UTC)
    backtest = th.load_backtest_report(DATA_DIR.parent / "profile") or {}
    review = behaviour_review.build_review(
        candidates, rows, config, as_of=computed, cohort=backtest.get("heldout_cohort"),
        casebook=read_index(DATA_DIR))
    for lead in review["leads"]:
        wallets[lead["wallet"]]["evidence"]["behaviour_review"] = lead

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
    demoted = [r for r in rows if r.get("tier_dropped_from")]

    return {
        "computed_at": computed.isoformat(),
        "behaviour_review": review,
        "target": target,
        "wallet_count": len(rows),
        # Recorded so a reader can tell a roster with four working vectors from
        # one with five, rather than wondering why nothing is behavioural.
        "behavioural_counts_as_a_vector": trust_behavioural,
        "tier_counts": counts,
        'tier_semantics': 'CONFIRMED=configured trusted seed; other tiers=investigation priority',
        # A wallet that LOST a vector since the last run. Recorded, not alerted.
        "demoted_count": len(demoted),
        "demoted": [{"wallet": r["wallet"], "tier": r["tier"],
                     "was": r["tier_dropped_from"]} for r in demoted[:20]],
        "wallets": rows,
    }


def main() -> int:
    roster = build_roster()
    save_latest(str(ROSTER_DIR), roster)
    print(f"[roster] {roster['wallet_count']} wallet(s): "
          + ", ".join(f"{k} {v}" for k, v in sorted(
              roster["tier_counts"].items(),
              key=lambda kv: TIER_ORDER.get(kv[0], 9))))
    review = roster["behaviour_review"]
    print(f"[roster] style review {review['status']}, {review['coverage']['comparable']} "
          f"comparable scans, {len(review['leads'])} leads, no votes")
    for lead in review["leads"][:5]:
        print(f"[roster]   review {lead['wallet']} rank {lead['rank']} of {lead['peers'] + 1}, "
              f"scored {lead['scored_at']}, last read {lead['last_read_status']}")
    for d in roster.get("demoted") or []:
        # Not an alert: a lost inference is a fact about our coverage, not about
        # him. It belongs in the run log where a stalled vector shows up.
        print(f"[roster]   DEMOTED {d['wallet'][:14]}... {d['was']} -> {d['tier']} "
              f"(a vector it used to have is no longer supported)")
    shown = 0
    for row in roster["wallets"]:
        if row["tier"] == TIER_INFRASTRUCTURE or shown >= 8:
            continue
        shown += 1
        print(f"[roster]   {row['wallet'][:14]}... {row['tier']:<12} "
              f"conf {row['confidence']:.2f}  "
              f"vectors: {', '.join(row['vectors']) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
