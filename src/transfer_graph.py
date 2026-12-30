# src/transfer_graph.py
"""Persistent, bounded transfer graph for linked-wallet discovery.

The three detection vectors (L1 tracing, HL-native ledger analysis, deposit
correlation) each produced their own findings file with its own shape, so a
wallet reachable by two weak paths looked no stronger than one reachable by a
single hop. This module normalises every transfer into one edge type, walks the
graph outward from the target under an explicit budget, and scores each
discovered wallet from the accumulated evidence.

Design rules that matter:

* A transfer is NOT ownership. One wallet sending funds to another is evidence of
  a relationship, nothing more. Classification is deliberately graded, and
  `MIGRATION_CANDIDATE` requires corroboration from an independent vector
  (behavioural similarity, or HL-native two-way flow, or amount correlation) —
  never a transfer alone.
* Negative evidence is first-class. Exchanges, bridges, contracts and mixers all
  receive funds from the target; a high fan-in/fan-out address is a service, and
  services can never be linked wallets no matter how much flows through them.
* Every edge keeps enough provenance to audit the conclusion after the fact.

The pure functions (normalise_*, build_graph, classify_node, score_confidence)
take plain data and do no I/O, matching the pattern in ledger_analyzer.py and
correlator.py, so the traversal and scoring are unit-testable without network.
"""

import hashlib
import json
import math
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import continuity as ct
from src import thresholds as th
from src.utils import (
    DATA_DIR,
    atomic_write_json,
    candidate_current_score,
    candidate_scored_by_current_scorer,
    load_all_records,
    load_config,
    now_ms,
    redact_secrets,
    save_latest,
    write_cursor,
)


def _resolved_thresholds() -> dict:
    """The thresholds in force, resolved the same way the scanner resolves them.

    Looked up lazily so the pure scoring functions below stay callable with just
    their evidence, while build_graph resolves once and passes the same set to
    every node rather than re-reading per wallet.
    """
    report = th.load_backtest_report(DATA_DIR.parent / "profile")
    return th.resolve(load_config()["alert_thresholds"], report)

# --- chains / sources -----------------------------------------------------------

CHAIN_ARBITRUM = "arbitrum"
CHAIN_HYPERLIQUID = "hyperliquid"

SRC_L1 = "l1_transfer"
SRC_HL_LEDGER = "hl_ledger"
SRC_BRIDGE_DEPOSIT = "bridge_deposit"
SRC_BRIDGE_WITHDRAW = "bridge_withdraw"
SRC_GAS_FUNDING = "gas_funding"
SRC_CORRELATION = "amount_correlation"

# Not a chain. A correlation edge records that an exit and a later deposit
# matched in amount and time, which is a relationship inferred from two
# observations rather than a transfer anyone made.
CHAIN_INFERRED = "inferred"

# --- classifications (ordered weakest -> strongest) -----------------------------

CLASS_SERVICE = "SERVICE"                      # exchange / bridge / contract / mixer
CLASS_DIRECT_RECIPIENT = "DIRECT_RECIPIENT"    # received funds, nothing more known
# No transfer between this wallet and the target was ever observed. It is here
# because an exit re-appeared as a same-size deposit — the CEX-gap case, where
# an on-chain link is not merely missing but expected to be missing. Kept
# distinct from DIRECT_RECIPIENT, which asserts a receipt that did not happen.
CLASS_CORRELATION_LEAD = "CORRELATION_LEAD"
CLASS_OPERATIONAL = "OPERATIONAL_COUNTERPARTY"  # repeated/two-way relationship
CLASS_POSSIBLE_LINKED = "POSSIBLE_LINKED_WALLET"
CLASS_MIGRATION_CANDIDATE = "MIGRATION_CANDIDATE"

CLASS_ORDER = {
    CLASS_SERVICE: 0,
    CLASS_DIRECT_RECIPIENT: 1,
    CLASS_CORRELATION_LEAD: 1,
    CLASS_OPERATIONAL: 2,
    CLASS_POSSIBLE_LINKED: 3,
    CLASS_MIGRATION_CANDIDATE: 4,
}

# --- traversal budget defaults (overridable via config.json) --------------------

DEFAULTS = {
    "max_depth": 4,
    "max_nodes": 300,
    "max_branching": 8,
    "max_expansions": 40,     # Etherscan-backed hop expansions per run
    "time_budget_seconds": 150,
    "min_edge_usd": 1000.0,
    "dust_usd": 1.0,
    # Fan degree at/above which an address is treated as a service, not a wallet.
    "service_fanout": 25,
    "service_fanin": 25,
}

# Hard ceilings on the state the graph carries between runs, so a hub address
# cannot grow latest.json without bound. Truncation is always reported.
#
# Sizing evidence (live graph, 2026-07-29: 8.1 MB file, 17,405 edges):
#   frontier entry ~70 B -> 2000 entries = 137 KB = 1.7% of the file, against
#   6.2 MB of edges (77%). The previous cap of 200 saved 0.17% while discarding
#   1,168 of 1,368 pending wallets, so it was costing chase coverage to protect
#   nothing. Ranking the full frontier costs 0.019 s with EdgeIndex (was 4.4 s).
MAX_FRONTIER_QUEUE = 2000
MAX_EXPANDED_LEDGER = 20000
# The most wall clock ONE frontier lookup may hold.
#
# Measured in production 2026-09-12 (run 34680963132): lookups 1-8 finished in
# 33.7s, then lookup 9 started and never returned, and the step died on its
# 6-minute cap 326 seconds later. The frontier had handed that wallet every
# second left in the walk, and nothing could take it back — an internal budget
# is checked BETWEEN calls and cannot interrupt one that never returns.
#
# The cost of that is not one slow wallet. The walk stops, so the other 195
# queued wallets get nothing; and the STEP is killed, so the graph is never
# written and the frontier never advances past the wallet that hung it. It is
# then retried on every subsequent run, forever.
#
# 45s is comfortably above the 1.3-7s a healthy lookup took in that same run
# and small enough that three pathological wallets still leave the walk time to
# finish and persist. The walk's own budget stays the outer bound.
LOOKUP_SECONDS = 45.0

# The share of the walk's time budget that re-sweeps of already-explored wallets
# may spend before new wallets get the rest. Half: the schedule and the frontier
# both have more work than any run can finish, and neither may starve the other.
REFRESH_TIME_SHARE = 0.5


def lookup_seconds(remaining: float) -> float:
    """The slice for the next lookup: never more than what the walk has left.

    Near the end of the walk the slice shrinks to whatever remains, so slicing
    can only ever make the walk finish sooner, never extend it past its
    deadline.
    """
    return max(0.0, min(LOOKUP_SECONDS, float(remaining)))


def lookup_call_budget(chains: list[dict]) -> int:
    """The calls one frontier lookup may spend: every chain's whole plan.

    A frontier sweep costs more than one call per record kind. Each Etherscan
    chain is probed first (one call) and then read kind by kind; each Blockscout
    chain reads every kind and then checks the newest block of each, because a
    short page there does not prove the history ended. On top of that plan, one
    further page per kind, so a wallet with more than a page of history is not
    budget-starved on the first chain it meets.

    This replaced `len(chains) * 3`, which priced only the pages. With Base and
    Optimism on Blockscout (2026-09-26/27) five chains spent all 21 calls before
    BSC was probed, so BSC and Monad were budget-exhausted on EVERY wallet.
    Exhaustion is not a plan refusal, so they read as degraded, every wallet was
    deferred, and the frontier expanded nothing from 2026-09-29 until this fix.
    The ceiling still binds: a wallet with endless history (an unlabelled
    exchange, as the frontier sees one) stops at this many calls.
    """
    from src.chain.collect import KINDS

    kinds = len(KINDS)
    total = 0
    for chain in chains:
        if chain.get("reader") == "blockscout":
            total += kinds * 2            # one page + one completeness check each
        else:
            total += 1 + kinds            # activity probe + one page each
        total += kinds                    # one further page per kind
    return max(1, total)


# `decisions` is unbounded in practice — 1,409 entries / 225 KB on the live
# graph, already larger than a full frontier queue — and grows with the frontier.
MAX_DECISIONS = 3000

# A wallet that both sends to and receives from the target this many times is
# operationally entangled with it rather than a one-off recipient.
REPEATED_TRANSFER_MIN = 3
# Withdrawal -> new-wallet deposit/trading within this window is suggestive.
FAST_REENTRY_HOURS = 72.0
# Transfer evidence ages: a wallet funded three years ago is weaker evidence of a
# migration happening now. Flat for FRESH_DAYS, then linear to FLOOR — the floor
# keeps a genuinely linked old wallet visible rather than erasing it. Only the
# transfer-derived score decays; behaviour and address reuse do not.
RECENCY_FRESH_DAYS = 90.0
RECENCY_DECAY_DAYS = 365.0
RECENCY_FLOOR = 0.4
# Split-transfer detection: fragments summing to within this fraction of an exit.
SPLIT_TOLERANCE = 0.05


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(ts_seconds: float | int | None) -> str | None:
    if not ts_seconds:
        return None
    try:
        return datetime.fromtimestamp(float(ts_seconds), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _shared(value: str) -> str:
    """One string object per distinct value.

    Measured 2026-10-27: 5.2M edges (3.4M on 2026-10-18, the last run that
    finished) held two fresh 42-character address strings each plus fresh
    copies of the chain, asset and kind names, since `.lower()` and the JSON
    decoder mint a new string per occurrence. `sys.intern` makes equal strings
    one object, which is also what makes the graph's per-wallet dict lookups
    cheap. Addresses are already lowercased by the callers.
    """
    return sys.intern(value) if isinstance(value, str) else value


def files_touched_since(root, since_ts: float) -> list:
    """The stored substrate files modified at or after `since_ts`, oldest chain
    first - what a sweep made during this run can have written to. `root`
    None means the substrate the sweeps write to (`collect.TRANSFERS_DIR`,
    read at call time so a redirected substrate is the one read).

    A frontier lookup used to read the WHOLE substrate for the wallet it had
    just swept (`records_for`), a full re-parse per lookup once the substrate
    outgrew its cache: 60-90s each by 2026-10-27, so the walk's 150s managed
    two or three lookups a run against a 213,759-wallet frontier. The sweep's
    new records land in today's file per chain; every older record is already
    an edge from `collect_known_edges`. (One class is deferred a run by this:
    an UNPRICED record stored earlier whose sender was first swept in this
    run becomes an edge at the next run's load, when that sender is in
    `_swept_for_graph`.)
    """
    from src.chain import collect

    root = Path(collect.TRANSFERS_DIR if root is None else root)
    if not root.exists():
        return []
    touched = []
    for chain_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in collect.substrate_files(chain_dir):
            try:
                if path.stat().st_mtime >= since_ts:
                    touched.append(path)
            except OSError:
                continue
    return touched


def edge_id(src: str, dst: str, chain: str, ref: str, ts: int = 0) -> str:
    """Stable identity so re-ingesting the same transfer never double-counts.

    Keyed on chain + reference + direction, and deliberately NOT on the timestamp.
    One transfer reaches this module through several paths — the raw
    l1_transactions table carries the block timeStamp while a fund_flows finding
    carries its own detected_at — so including ts minted two ids for one real
    movement and doubled `transfer_count`, inflating the "repeated transfers"
    signal from a single transaction.

    Direction stays in the key because one tx hash can carry several token
    transfers between different pairs, and one ledger hash appears on both sides
    of an internal transfer.
    """
    raw = f"{chain}|{(ref or '').lower()}|{src.lower()}|{dst.lower()}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


# --- normalisation --------------------------------------------------------------

def normalise_l1_transfer(tx: dict, decimals: int = 6) -> dict | None:
    """Normalise an Etherscan tokentx row into a graph edge."""
    src = (tx.get("from") or "").lower()
    dst = (tx.get("to") or "").lower()
    if not src or not dst or src == dst:
        return None
    try:
        amount = int(tx.get("value", 0) or 0) / (10 ** decimals)
        ts = int(tx.get("timeStamp", 0) or 0)
    except (TypeError, ValueError):
        return None
    ref = tx.get("hash", "")
    return {
        "id": edge_id(src, dst, CHAIN_ARBITRUM, ref, ts),
        "src": _shared(src),
        "dst": _shared(dst),
        "chain": CHAIN_ARBITRUM,
        "asset": _shared(tx.get("tokenSymbol") or "USDC"),
        "amount_usd": round(amount, 2),
        "ref": ref,
        "ts": ts,
        "discovery_source": SRC_L1,
    }



# An in-memory edge carries at most TEN keys. CPython sizes a dict's table by
# key count and steps from 272 to 464 bytes at the eleventh key (3.12): with
# 6.23M edges on 2026-11-13 and the runner's graph step peaking at 6.8 GB,
# that one key was ~1.2 GB. The ISO `timestamp` every constructor used to add
# is `ts` rendered as text, so it is derived where text is needed
# (`edge_time`: stored edges, hop records, alert bodies) and never held.
# `tests/test_graph_memory.py` pins the bound for every constructor.
MAX_EDGE_KEYS = 10


def edge_time(edge: dict) -> str | None:
    """The edge's time as ISO text, from `ts`. None when undated."""
    if edge.get("timestamp"):
        return edge["timestamp"]
    ts = edge.get("ts")
    return _iso(ts) if ts else None


def edge_passes_dust(edge: dict, dust_usd: float) -> bool:
    """Is this edge above the dust bar — or simply unmeasured?

    Dust means MEASURED and tiny: a poisoning transfer that moved no funds.
    An edge we could not value is a different statement, and collapsing the two
    deletes from the graph precisely the records the substrate now keeps, one
    function after it kept them.

    So an unknown value passes. It still cannot satisfy a value threshold
    anywhere else, because it stays None and every threshold reads `or 0` —
    which is the correct reading for a minimum and the wrong one here.
    """
    usd = edge.get("amount_usd")
    if usd is None:
        return True
    return float(usd) >= dust_usd

def _swept_for_graph() -> set:
    """Wallets whose own sweep we hold — the senders an unpriced edge may name."""
    from src.linkage import swept_wallets

    return swept_wallets(load_config())


def normalise_transfer_record(rec: dict, swept: set | None = None) -> dict | None:
    """A src/chain normalised record into a graph edge.

    Quarantined records are dropped here rather than filtered by the caller, so
    there is exactly one place that decides what the graph is allowed to reason
    over. A poisoning forgery must never become a node.

    An UNPRICED record is kept, carrying `amount_usd: None`. "We could not
    value it" is not "it did not happen": the movement and the two addresses
    are observed facts, and discovery — the only vector that reaches an address
    nobody has seen — runs on edges, not on dollars. The invariant that made
    dropping them look necessary is preserved instead by the value itself
    staying None, so an unpriced edge can never SATISFY a value threshold;
    every comparison here reads `or 0`, which is exactly right for a minimum
    and exactly wrong for the dust filter (see edge_passes_dust).

    But an unpriced token's movement is only observed when we observed its
    SENDER act. An ERC-20 Transfer event's `from` is whatever the token contract
    writes, and for a token we know nothing about that is the contract's claim,
    not a fact (rule 2). Spam contracts write famous addresses: on the first
    trace run after unpriced records were kept, the Ethereum USDC contract,
    vitalik.eth and Polygon's USDT/USDC/WETH contracts became "counterparties",
    and 129 zero-confidence nodes hung off inbound airdrops to one CONFIRMED
    wallet — 161 of 299 graph nodes replaced. So when `swept` is given, an
    `unpriced` record is an edge only if its sender is a wallet we swept: that
    wallet's own outbound. An airdrop pushed at a swept wallet by an address we
    never read stays in the substrate and becomes an edge the day its sender is
    swept. `price_unavailable` is a major we could not value — real money,
    whoever sent it — and is never gated.

    The edge id is chain-scoped and hash-scoped, so a movement that arrives both
    from data/l1_transactions and from data/transfers collapses to one edge.
    """
    if rec.get("spam"):
        return None
    amount_usd = rec.get("amount_usd")
    src = (rec.get("src") or "").lower()
    dst = (rec.get("dst") or "").lower()
    if not src or not dst or src == dst:
        return None
    if (swept is not None and rec.get("value_basis") == "unpriced"
            and src not in swept):
        return None
    chain = rec.get("chain") or CHAIN_ARBITRUM
    ref = rec.get("tx_hash", "")
    try:
        ts = int(rec.get("ts", 0) or 0)
    except (TypeError, ValueError):
        ts = 0
    kind = rec.get("kind")
    return {
        "id": edge_id(src, dst, chain, ref, ts),
        # Interned (see _shared): millions of edges repeat the same addresses
        # and names, and `.lower()` / json each mint a fresh string.
        "src": _shared(src),
        "dst": _shared(dst),
        "chain": _shared(chain),
        "asset": _shared(rec.get("asset") or "UNKNOWN"),
        # None stays None. A 0.0 here would read as a real transfer worth
        # nothing and sink below every threshold silently (rule 6).
        "amount_usd": None if amount_usd is None else round(float(amount_usd), 2),
        "ref": ref,
        "ts": ts,
        "discovery_source": SRC_L1,
        "kind": _shared(kind) if isinstance(kind, str) else kind,
    }


def normalise_hl_ledger_entry(entry: dict) -> dict | None:
    """Normalise a Hyperliquid non-funding ledger update into a graph edge.

    Covers send / internalTransfer / spotTransfer (wallet-to-wallet inside HL) and
    deposit / withdraw (bridge crossings), which the L1 tracer cannot see as
    wallet-to-wallet events.
    """
    delta = entry.get("delta") or {}
    dtype = delta.get("type")
    try:
        ts = int(entry.get("time", 0) or 0)
    except (TypeError, ValueError):
        return None
    ref = entry.get("hash", "")

    def _usd() -> float:
        """Dollar value of the delta. A token QUANTITY is never a dollar figure.

        This used to fall through to `amount` when `usdcValue` was "0.0", so a
        spotTransfer of 1,030,689,918 MAX — a token Hyperliquid itself values at
        nothing — entered the graph as $1,030,689,918 received from
        0x207700bd..., which made that wallet a POSSIBLE lead on money that
        does not exist. `usdcValue` is the venue's own valuation; zero is a
        real answer. Only USDC's own quantity may stand in for its value.
        """
        seen_value = False
        for key in ("usdc", "usdcValue"):
            v = delta.get(key)
            if v in (None, ""):
                continue
            try:
                f = abs(float(v))
            except (TypeError, ValueError):
                continue
            seen_value = True
            if f > 0:
                return f
        if seen_value:
            return 0.0
        if (delta.get("token") or "").strip().upper() == "USDC":
            try:
                return abs(float(delta.get("amount") or 0))
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    if dtype in ("send", "internalTransfer", "spotTransfer"):
        src = _shared((delta.get("user") or "").lower())
        dst = _shared((delta.get("destination") or "").lower())
        if not src or not dst or src == dst:
            return None
        return {
            "id": edge_id(src, dst, CHAIN_HYPERLIQUID, ref, ts),
            "src": src,
            "dst": dst,
            "chain": CHAIN_HYPERLIQUID,
            "asset": delta.get("token") or "USDC",
            "amount_usd": round(_usd(), 2),
            "ref": ref,
            "ts": ts // 1000,
            "discovery_source": SRC_HL_LEDGER,
            "ledger_type": dtype,
        }

    if dtype in ("deposit", "withdraw"):
        # Bridge crossings have no HL counterparty wallet; they are recorded
        # against the account itself so entry/exit timing can be correlated.
        return {
            "id": edge_id(dtype, dtype, CHAIN_HYPERLIQUID, ref, ts),
            "src": dtype,
            "dst": dtype,
            "chain": CHAIN_HYPERLIQUID,
            "asset": "USDC",
            "amount_usd": round(_usd(), 2),
            "ref": ref,
            "ts": ts // 1000,
            "discovery_source": (SRC_BRIDGE_DEPOSIT if dtype == "deposit"
                                 else SRC_BRIDGE_WITHDRAW),
            # No `ledger_type`: it repeated `src` and took the edge to eleven keys
            # (see MAX_EDGE_KEYS). Nothing read it.
            "bridge_event": True,
        }
    return None


def normalise_gas_funding(wallet: str, funder: str, ts: int,
                          amount_eth: float = 0.0) -> dict:
    """A first-gas relationship: whoever paid a fresh wallet's first gas.

    Kept as an edge (not just a linkage flag) so it shows up in the path a
    conclusion was drawn from.
    """
    src, dst = funder.lower(), wallet.lower()
    return {
        "id": edge_id(src, dst, CHAIN_ARBITRUM, f"gas:{dst}", ts),
        "src": src,
        "dst": dst,
        "chain": CHAIN_ARBITRUM,
        "asset": "ETH",
        "amount_usd": 0.0,
        "amount_native": amount_eth,
        "ref": f"gas:{dst}",
        "ts": ts,
        "discovery_source": SRC_GAS_FUNDING,
    }


def dedupe_edges(edges: list[dict]) -> list[dict]:
    """Collapse re-ingested duplicates by edge id, keeping the widest seen range.

    The collectors re-read overlapping windows every run, so the same transfer
    arrives many times; without this the confidence signals that count repeated
    transfers would inflate from a single real movement.
    """
    by_id: dict[str, dict] = {}
    # Copy-on-write. Copying every edge up front (`dict(e)`) held a second copy
    # of all of them while the caller's list was still alive — ~2.9 GB at 6.2M
    # edges, at the graph step's peak. Only an edge that a duplicate actually
    # changes is copied, so the caller's edges are still never mutated.
    copied: set = set()
    for e in edges:
        if not e:
            continue
        prev = by_id.get(e["id"])
        if prev is None:
            by_id[e["id"]] = e
            continue
        ts = min(prev["ts"], e["ts"]) if prev["ts"] and e["ts"] else (prev["ts"] or e["ts"])
        if ts == prev["ts"]:
            continue
        if e["id"] not in copied:
            prev = by_id[e["id"]] = dict(prev)
            prev.pop("timestamp", None)
            copied.add(e["id"])
        prev["ts"] = ts
    return sorted(by_id.values(), key=lambda e: (e["ts"], e["id"]))


# --- service detection ----------------------------------------------------------

def detect_services(edges: list[dict], known_services: set,
                    fanout: int = DEFAULTS["service_fanout"],
                    fanin: int = DEFAULTS["service_fanin"],
                    reasons: dict | None = None,
                    never_services: set | None = None) -> dict:
    """Identify addresses that behave like infrastructure rather than wallets.

    Two sources: explicitly configured addresses (bridge, known CEX deposit
    addresses), and observed many-to-many behaviour. An exchange receives from
    hundreds of unrelated wallets; treating one as a "linked wallet" because the
    target withdrew to it is the classic false positive this guards against.

    Fan degree counts only counterparties that are NOT already known
    infrastructure. A personal wallet that uses Aave, Paraswap, Socket and CCTP
    has dozens of contract counterparties and none of them make it a hub;
    measured 2026-09-10, `0xf078969e...` (an EOA, 35 Arbitrum transactions)
    was graded a service on 84 senders / 130 recipients that were mostly
    protocols, and so the wallet sharing the target's real Binance deposit
    address scored 0.0 and was never traversed.

    `never_services` are addresses measured to be quiet EOAs on the whole
    chain (src/chain/activity.py). Fan degree inside our substrate cannot
    overrule that measurement; only a configured or globally-busy address is a
    service.
    """
    known = {(a or "").lower() for a in (known_services or set())}
    never = {(a or "").lower() for a in (never_services or set())}
    out_deg: dict[str, set] = {}
    in_deg: dict[str, set] = {}
    for e in edges:
        if e.get("bridge_event"):
            continue
        src, dst = e["src"].lower(), e["dst"].lower()
        if dst not in known:
            out_deg.setdefault(src, set()).add(dst)
        if src not in known:
            in_deg.setdefault(dst, set()).add(src)
        # A known service still needs an entry so it is reported below.
        out_deg.setdefault(src, set())
        in_deg.setdefault(dst, set())

    services = {}
    for addr in set(out_deg) | set(in_deg):
        a = addr.lower()
        if a in known:
            # A measured reason beats the generic label. An address detected by
            # HL fan-out arrives here indistinguishable from one typed into
            # config, and "configured service address" would hide the evidence
            # that actually excluded it.
            services[a] = (reasons or {}).get(a) or \
                "configured service address (exchange/bridge/contract)"
            continue
        if a in never:
            continue
        o, i = len(out_deg.get(addr, ())), len(in_deg.get(addr, ()))
        if o >= fanout and i >= fanin:
            services[a] = f"many-to-many flow ({i} senders, {o} recipients)"
        elif i >= fanin * 2:
            services[a] = f"high fan-in ({i} distinct senders)"
        elif o >= fanout * 2:
            services[a] = f"high fan-out ({o} distinct recipients)"
    return services


# --- confidence scoring ---------------------------------------------------------

def recency_factor(age_days: float | None) -> float:
    """Weight for how recently the transfer relationship was active.

    A wallet the target funded three years ago is weaker evidence of a migration
    happening now than one funded last week. Decay applies only to the
    transfer-derived portion of the score: behavioural similarity and address
    reuse are independent of when money moved and are not aged.

    Flat for FRESH_DAYS, then linear to a floor — the floor keeps a genuinely
    linked old wallet on the board rather than erasing it.
    """
    if age_days is None:
        return 1.0
    if age_days <= RECENCY_FRESH_DAYS:
        return 1.0
    decayed = 1.0 - (age_days - RECENCY_FRESH_DAYS) / RECENCY_DECAY_DAYS
    return max(RECENCY_FLOOR, min(1.0, decayed))


def score_confidence(ev: dict, thresholds: dict | None = None) -> tuple[float, list[str]]:
    """Combine evidence into a 0-1 linkage confidence plus readable reasons.

    Pure: `ev` is a plain dict of already-measured facts. Negative evidence
    short-circuits — a service address is never a linked wallet.

    Two buckets. `relationship` is everything derived from money moving, and is
    aged by recency_factor(). `corroboration` is independent evidence — behaviour,
    amount correlation, address reuse, gas funding — which does not decay.
    """
    reasons: list[str] = []

    if ev.get("is_service"):
        return 0.0, [f"Excluded: {ev.get('service_reason', 'service address')}"]

    t = thresholds if thresholds is not None else _resolved_thresholds()
    relationship = 0.0
    corroboration = 0.0

    if ev.get("correlation_only"):
        reasons.append("No transfer to or from the target was ever observed "
                       "(re-linked across a gap by amount and timing alone)")

    if ev.get("direct_from_target"):
        relationship += 0.15
        reasons.append("Received funds directly from the target wallet")
    if ev.get("funded_target"):
        relationship += 0.08
        reasons.append("Sent funds to the target wallet")

    transfers = int(ev.get("transfer_count", 0) or 0)
    if transfers >= REPEATED_TRANSFER_MIN:
        relationship += 0.15
        reasons.append(f"Repeated transfers ({transfers} separate movements)")

    if ev.get("bidirectional"):
        relationship += 0.20
        reasons.append("Two-way flow — funds move both to and from this wallet")

    if ev.get("hl_native"):
        relationship += 0.12
        reasons.append("Transfer happened entirely inside Hyperliquid (no L1 trace)")

    if ev.get("shared_funder"):
        corroboration += 0.12
        reasons.append("Shares the target's original funding source")
    if ev.get("shared_deposit_address"):
        corroboration += 0.18
        reasons.append("Sends to the same deposit address as the target (address reuse)")
    if ev.get("gas_funded_by_target"):
        corroboration += 0.15
        reasons.append("First gas paid by the target wallet")

    gap = ev.get("reentry_gap_hours")
    if gap is not None and gap <= FAST_REENTRY_HOURS:
        corroboration += 0.15
        reasons.append(f"Began depositing/trading {gap:.1f}h after a target exit")

    if ev.get("amount_correlation"):
        conf = float(ev.get("amount_correlation") or 0)
        corroboration += 0.15 * min(1.0, conf)
        detail = "split across multiple transfers" if ev.get("split_transfer") else "single amount"
        reasons.append(f"Exit amount re-appears as a deposit ({detail}, "
                       f"{conf * 100:.0f}% match confidence)")

    behavioural = ev.get("behavioural_score")
    if behavioural is not None:
        b = float(behavioural)
        # Gate and scale on the thresholds in force, not a literal 0.65. The band
        # keeps its original shape — a wallet at the gate contributes 40% of this
        # weight, rising to all of it — but the top now anchors on the proven
        # self-match ceiling rather than an unreachable 1.0.
        if b >= th.behavioural_gate(t):
            strength = th.behavioural_strength(b, t)
            corroboration += 0.25 * (0.4 + 0.6 * strength)
            reasons.append(f"Trades like the target (behavioural similarity {b * 100:.0f}%)")
        elif b > 0:
            reasons.append(f"Behavioural similarity only {b * 100:.0f}% — weak on its own")

    if ev.get("trades_on_hl"):
        corroboration += 0.08
        reasons.append("Actively trading on Hyperliquid after receiving funds")

    age = ev.get("age_days")
    factor = recency_factor(age)
    if factor < 1.0:
        relationship *= factor
        reasons.append(f"Last movement {age:.0f} days ago — transfer evidence "
                       f"aged to {factor * 100:.0f}%")

    score = relationship + corroboration

    # Distance penalty: every extra hop admits an unrelated intermediary.
    depth = int(ev.get("depth", 1) or 1)
    if depth > 1:
        score *= max(0.35, 1.0 - 0.25 * (depth - 1))
        reasons.append(f"Reached at {depth} hops from target — confidence discounted")

    if ev.get("only_single_transfer") and not ev.get("behavioural_score"):
        reasons.append("Single transfer with no corroborating evidence — "
                       "relationship unproven, NOT treated as same owner")

    return round(max(0.0, min(1.0, score)), 4), reasons


def classify_node(ev: dict, confidence: float, thresholds: dict | None = None) -> str:
    """Grade a wallet from its evidence. Deliberately conservative.

    MIGRATION_CANDIDATE requires an independent corroborating vector, so a large
    transfer alone can never reach it.
    """
    if ev.get("is_service"):
        return CLASS_SERVICE

    t = thresholds if thresholds is not None else _resolved_thresholds()
    corroborated = bool(
        (ev.get("behavioural_score") or 0) >= th.behavioural_gate(t)
        or ev.get("amount_correlation")
        or ev.get("shared_deposit_address")
        or ev.get("gas_funded_by_target")
        or (ev.get("bidirectional") and ev.get("hl_native"))
    )

    if confidence >= 0.60 and corroborated:
        return CLASS_MIGRATION_CANDIDATE
    if confidence >= 0.40 and corroborated:
        return CLASS_POSSIBLE_LINKED
    if ev.get("bidirectional") or int(ev.get("transfer_count", 0) or 0) >= REPEATED_TRANSFER_MIN:
        return CLASS_OPERATIONAL
    if ev.get("correlation_only"):
        # Nothing was received, so "recipient" would be a claim about a transfer
        # that does not exist.
        return CLASS_CORRELATION_LEAD
    return CLASS_DIRECT_RECIPIENT


# --- split-transfer correlation -------------------------------------------------

def find_split_correlation(exit_amount: float, inbound: list[dict],
                           tolerance: float = SPLIT_TOLERANCE,
                           max_parts: int = 4) -> dict | None:
    """Detect an exit re-entering as several smaller deposits.

    A migrator who splits $1.2M into four ~$300k deposits defeats the
    single-amount matcher in correlator.py. Greedy largest-first accumulation is
    enough here and stays linear — this runs per candidate, not per pair.
    """
    if exit_amount <= 0 or not inbound:
        return None
    # An unpriced deposit cannot be part of an AMOUNT match: there is no amount.
    parts = sorted((d for d in inbound
                    if d.get("amount_usd") is not None
                    and float(d["amount_usd"]) > 0),
                   key=lambda d: -float(d["amount_usd"]))[:max_parts * 3]

    best = None
    for start in range(len(parts)):
        total = 0.0
        used = []
        for d in parts[start:]:
            amt = float(d["amount_usd"])
            if total + amt > exit_amount * (1 + tolerance):
                continue
            total += amt
            used.append(d)
            if len(used) > max_parts:
                break
            diff = abs(exit_amount - total) / exit_amount
            if diff <= tolerance and len(used) >= 2:
                cand = {"parts": len(used), "total_usd": round(total, 2),
                        "diff_pct": round(diff * 100, 3),
                        "confidence": round(1.0 - diff / tolerance, 4),
                        "refs": [u.get("ref") for u in used]}
                if best is None or cand["confidence"] > best["confidence"]:
                    best = cand
    return best


# --- graph construction ---------------------------------------------------------

# How many edges per node survive into the STORED graph. Nothing reads the
# stored array back — `collect_known_edges()` rebuilds every edge from
# `data/transfers/` on each run — and its only consumers are the alert body (the
# earliest 15 of a node's edges, taken from the in-memory graph before the save)
# and the dashboard (a node's edges newest-first, 40 shown). The file was
# carrying 212,457 edges to serve a maximum of 40, reached 107 MB, and GitHub
# refuses anything over 100 MiB — so from 2026-09-12 09:27 UTC every trace run
# computed the graph and lost it at the push, the pre-receive hook declining the
# whole job. 200 is five times what any consumer asks for and takes the live
# file to 8.4 MB.
PERSISTED_EDGES_PER_NODE = 200

SCHEMA_VERSION = 2


def migrate_graph(graph: dict | None) -> dict:
    """Read any historical transfer_graph document as schema v2.

    The live production file is v1: no `schema_version`, no `chains`, and no
    per-node `lifecycle`/`continuity`. Migration is ADDITIVE and idempotent —
    every historical node, edge, service and evidence reference is preserved
    untouched; only absent v2 containers are filled in with empty defaults.
    Nothing is recomputed here, because a stored v1 document has no hop
    evidence to score and inventing one would fabricate history.
    """
    if not isinstance(graph, dict):
        return {}
    out = dict(graph)
    version = int(out.get("schema_version") or 1)
    out["schema_version"] = SCHEMA_VERSION
    if version < 2:
        out["migrated_from_schema"] = version

    out.setdefault("chains", [])
    out.setdefault("chain_count", len(out.get("chains") or []))
    out.setdefault("undelivered_alerts", [])
    out.setdefault("alerted_paths", [])
    out.setdefault("alerted_lifecycle", {})

    health = dict(out.get("health") or {})
    expansion = dict(health.get("expansion") or {})
    expansion.setdefault("status", "not_attempted")
    expansion.setdefault("frontier_queue", [])
    expansion.setdefault("expanded_ledger", [])
    expansion.setdefault("frontier_truncated", 0)
    expansion.setdefault("frontier_eligible", len(expansion.get("frontier_queue") or []))
    expansion.setdefault("frontier_retained", len(expansion.get("frontier_queue") or []))
    expansion.setdefault("frontier_cap", 0)
    expansion.setdefault("decisions_truncated", 0)
    expansion.setdefault("partial_failures", [])
    health["expansion"] = expansion
    out["health"] = health

    nodes = []
    for n in out.get("nodes") or []:
        m = dict(n)
        m.setdefault("continuity", None)
        m.setdefault("lifecycle", None)
        m.setdefault("signals", [])
        m.setdefault("chain_id", None)
        m.setdefault("value_retained", None)
        m.setdefault("traced_value_usd", None)
        m.setdefault("path_truncated", False)
        nodes.append(m)
    out["nodes"] = nodes
    return out


def build_chains(target: str, nodes: list, edges: list, parents: dict,
                 services: dict, now_ts: float) -> list:
    """Assemble ordered, evidence-carrying paths from the target to each wallet.

    The previous model kept only `path: [addr, addr]` — a bare address list with
    no per-hop amount, timing or reference, so a conclusion could not be audited
    and value flow could not be measured. Each hop here retains its full evidence.
    """
    by_pair = {}
    for e in edges:
        if e.get("bridge_event"):
            continue
        key = (e["src"], e["dst"])
        prev = by_pair.get(key)
        # Keep the largest transfer as the representative hop for the pair.
        if prev is None or float(e.get("amount_usd", 0) or 0) > float(
                prev.get("amount_usd", 0) or 0):
            by_pair[key] = e

    relay_cache: dict[str, dict] = {}

    def is_relay(addr: str) -> bool:
        if addr not in relay_cache:
            relay_cache[addr] = _relay_profile(addr, edges)
        return relay_cache[addr]["relay"]["is_relay"]

    chains = []
    for node in nodes:
        addr = node["wallet"]
        walk = node.get("path") or []
        if len(walk) < 2:
            continue
        hops = []
        breaks = []
        relay_hops = []
        for a, b in zip(walk, walk[1:], strict=False):
            e = by_pair.get((a, b))
            if e is None:
                # A hop with no recorded directed transfer TRUNCATES the chain.
                # Skipping it and carrying on spliced two unconnected hops into
                # one "ordered path" and measured value_retained between them —
                # a wallet reached only by a reverse edge could therefore show a
                # contiguous path retaining 100% of value it never received.
                breaks.append({
                    "at": a,
                    "reason": f"no recorded transfer {a[:10]}… -> {b[:10]}…",
                    "type": ct.BREAK_INCOMPLETE})
                break
            hops.append({
                "src": e["src"], "dst": e["dst"], "chain": e["chain"],
                "asset": e.get("asset"), "amount_usd": e.get("amount_usd"),
                "ts": e.get("ts"), "timestamp": edge_time(e),
                "ref": e.get("ref"), "discovery_source": e.get("discovery_source"),
            })
            if b in services:
                breaks.append({"at": b, "reason": services[b], "type": ct.BREAK_SERVICE})
                break  # value entering a service leaves observable custody
            if is_relay(b):
                relay_hops.append(b)
        if not hops:
            continue
        chain = ct.build_path(hops, breaks=breaks, relay_hops=relay_hops)
        # The endpoint is wherever the traced value actually got to. Forcing it
        # to the node address claimed reach the hops do not support.
        chain["endpoint"] = hops[-1]["dst"]
        chain["requested_endpoint"] = addr
        chain["complete"] = (chain["endpoint"] == addr and not breaks)
        chains.append(chain)
    return chains


def _continuity_for(node: dict, chain: dict | None, evidence: dict,
                    disposition_alert: bool = False,
                    thresholds: dict | None = None) -> dict:
    """Translate node evidence + its best chain into continuity signals, a score
    and a lifecycle state. Kept thin: all judgement lives in src/continuity.py."""
    hops = chain["hop_count"] if chain else 1
    retained = chain["value_retained"] if chain else 1.0
    breaks = chain["breaks"] if chain else []

    signals = {}
    if evidence.get("direct_from_target"):
        signals["direct_from_target"] = True
    if evidence.get("gas_funded_by_target"):
        signals["first_gas"] = True
    if evidence.get("transfer_count", 0) >= 3:
        signals["repeated_transfers"] = True
    if evidence.get("bidirectional"):
        signals["two_way_flow"] = True
    if evidence.get("hl_native"):
        signals["hl_native"] = True
    if evidence.get("shared_deposit_address") or evidence.get("shared_funder"):
        signals["shared_route"] = True
    if evidence.get("amount_correlation"):
        signals["amount_similarity"] = float(evidence["amount_correlation"])
    gap = evidence.get("reentry_gap_hours")
    if gap is not None:
        signals["temporal_proximity"] = ct.temporal_proximity(gap)
    b = evidence.get("behavioural_score")
    if b is not None and float(b) >= th.behavioural_gate(
            thresholds if thresholds is not None else _resolved_thresholds()):
        signals["behavioural"] = float(b)
    # "Funded by the target" must mean target money REACHED this wallet, whether
    # directly or along an unbroken chain — tying it to a direct edge made every
    # multi-hop endpoint permanently ineligible, which defeats the whole point of
    # following funds through intermediaries.
    reached_by_target_funds = bool(
        evidence.get("direct_from_target")
        or (chain and not breaks and retained >= 0.5)
    )
    if evidence.get("trades_on_hl") and reached_by_target_funds:
        signals["funded_before_trading"] = True
    if chain and chain.get("value_retained", 0) >= 0.7 and hops > 1:
        signals["value_retained"] = chain["value_retained"]
    if evidence.get("split_merge"):
        signals["split_merge"] = float(evidence["split_merge"])
    if evidence.get("bridge_correlated"):
        signals["bridge_correlated"] = float(evidence["bridge_correlated"])
    if evidence.get("rotation"):
        signals["rotation"] = float(evidence["rotation"])

    scored = ct.score_continuity(
        signals,
        hop_count=hops,
        value_retained=retained,
        age_days=evidence.get("age_days"),
        is_service=evidence.get("is_service", False),
        vetoes=evidence.get("vetoes"),
        breaks=breaks,
    )
    life = ct.lifecycle_state(
        is_service=evidence.get("is_service", False),
        on_path=bool(chain),
        transfer_count=int(evidence.get("transfer_count", 0) or 0),
        runs_seen=int(evidence.get("runs_seen", 1) or 1),
        funded_by_target=reached_by_target_funds,
        has_unbroken_path=bool(chain) and not breaks,
        trades_after_funding=bool(evidence.get("trades_on_hl")),
        confidence=scored["confidence"],
        families=scored["families"],
        vetoes=evidence.get("vetoes"),
        breaks=breaks,
        days_inactive=evidence.get("age_days"),
        disposition_alert=disposition_alert,
    )
    return {"signals": signals, "continuity": scored, "lifecycle": life}


def build_graph(edges: list[dict], target: str, *,
                known_services: set | None = None,
                service_reasons: dict | None = None,
                not_exits: set | None = None,
                behavioural: dict | None = None,
                hl_active: set | None = None,
                linkage: dict | None = None,
                correlations: dict | None = None,
                max_depth: int = DEFAULTS["max_depth"],
                max_nodes: int = DEFAULTS["max_nodes"],
                dust_usd: float = DEFAULTS["dust_usd"],
                now_ts: float | None = None,
                expansion: dict | None = None,
                thresholds: dict | None = None,
                never_services: set | None = None,
                self_wallets: set | None = None) -> dict:
    """Walk outward from the target, classifying and scoring every wallet reached.

    Pure function — every external input is passed in, so traversal and scoring
    are fully testable offline. `thresholds` is resolved once here and handed to
    every node rather than re-read per wallet. `never_services` are addresses
    measured to be quiet EOAs on the whole chain, which fan degree may not
    overrule (see detect_services).
    """
    target = target.lower()
    thresholds = thresholds if thresholds is not None else _resolved_thresholds()
    now_ts = now_ts if now_ts is not None else time.time()
    # His config wallets other than the target. What a node moved WITH them is
    # recorded per node, so the roster's transfer vote can require real money
    # rather than mere adjacency: measured 2026-09-17, 56 of the 72 wallets
    # adjacent to `0xf078969e…` moved $0 or dust with it — address poisoners,
    # including vanity look-alikes of the target himself.
    self_wallets = {(w or "").lower() for w in (self_wallets or ())} - {target, ""}
    known_services = {a.lower() for a in (known_services or set())}
    not_exits = {a.lower() for a in (not_exits or set())}
    behavioural = {k.lower(): v for k, v in (behavioural or {}).items()}
    hl_active = {a.lower() for a in (hl_active or set())}
    linkage = {k.lower(): v for k, v in (linkage or {}).items()}
    correlations = {k.lower(): v for k, v in (correlations or {}).items()}

    edges = dedupe_edges(edges)
    services = detect_services(edges, known_services, reasons=service_reasons,
                               never_services=never_services)

    # Money in transit is not a destination. Conduits are found AFTER services,
    # because "forwards to infrastructure" is only meaningful once we know what
    # infrastructure is, and they are folded in so a wallet downstream of a
    # conduit is not scored as though the target had paid it directly.
    # ONE pass, deliberately. Iterating to a fixed point does resolve conduit
    # chains — the head of a three-link chain stays an unexplained lead
    # otherwise — but it also swallows legitimate intermediaries: marking a
    # conduit as a service stops the frontier traversing it, and cascading the
    # rule cost a whole hop of reachability in
    # test_l1_expansion_runs_from_fixtures_and_reaches_depth_two. Losing depth
    # to tidy a row is a bad trade for a system whose job is to follow money.
    conduits = detect_conduits(
        edges, set(services),
        # Depositing to the Hyperliquid bridge is entering the arena, not
        # exiting; and a wallet that trades there is a participant, never a
        # conduit. Without these two, the migration this system exists to catch
        # is reclassified as infrastructure and disappears.
        not_exits=frozenset(not_exits or ()),
        never=frozenset(hl_active))
    if conduits:
        services.update(conduits)

    # Adjacency over real wallet-to-wallet movement only.
    adj: dict[str, list[dict]] = {}
    wallet_edges = []
    for e in edges:
        if e.get("bridge_event"):
            continue
        if not edge_passes_dust(e, dust_usd) and e["discovery_source"] != SRC_GAS_FUNDING:
            continue  # address-poisoning dust moves no funds
        wallet_edges.append(e)
        adj.setdefault(e["src"], []).append(e)
        if e["dst"] != e["src"]:
            adj.setdefault(e["dst"], []).append(e)

    # BFS from the target. Services are recorded but never expanded through:
    # everything is reachable via an exchange, so traversing one would make the
    # graph meaningless.
    depths: dict[str, int] = {target: 0}
    parents: dict[str, tuple[str, dict]] = {}
    order: list[str] = []
    frontier = [target]
    while frontier and len(depths) < max_nodes:
        # Offer every unseen neighbour of this level first, then admit them in
        # order of the value that moved between them and the level: when the
        # node budget binds, that order decides who gets in. Admitting in
        # adjacency order let FILE order decide — measured 2026-09-16, of the
        # depth-2 wallets carrying $1M+ of flow 3 were admitted and 89 were not,
        # while $0 airdrop senders held places. An edge we could not value ranks
        # after one we could; the address only breaks ties. Each wallet's parent
        # is the largest edge that reached it, so its path follows the money.
        offers: dict[str, dict] = {}
        for node in frontier:
            if depths[node] >= max_depth:
                continue
            if node != target and node.lower() in services:
                continue
            for e in adj.get(node, []):
                other = e["dst"] if e["src"] == node else e["src"]
                if other in depths or other == target:
                    continue
                usd = e.get("amount_usd")
                offer = offers.setdefault(other, {"usd": 0.0, "valued": False,
                                                  "best": -1.0, "parent": (node, e)})
                value = float(usd or 0)
                offer["usd"] += value
                offer["valued"] = offer["valued"] or usd is not None
                if value > offer["best"]:
                    offer["best"] = value
                    offer["parent"] = (node, e)
        nxt = []
        for other, offer in sorted(offers.items(),
                                   key=lambda kv: (not kv[1]["valued"], -kv[1]["usd"], kv[0])):
            if len(depths) >= max_nodes:
                break
            parent = offer["parent"]
            depths[other] = depths[parent[0]] + 1
            parents[other] = parent
            order.append(other)
            nxt.append(other)
        frontier = nxt

    def path_to(addr: str) -> list[str]:
        path = [addr]
        seen = {addr}
        cur = addr
        while cur in parents:
            cur = parents[cur][0]
            if cur in seen:
                break
            seen.add(cur)
            path.append(cur)
        return list(reversed(path))

    nodes = []
    for addr in order:
        # Each node's own edges, in wallet_edges order. This was a scan of every
        # edge per node - 299 nodes x 16.7M edges on 2026-12-08, minutes of a
        # step already over its cap - for exactly what `adj` holds.
        incident = adj.get(addr, [])
        # A correlation edge exists to make the wallet a node and to carry its
        # evidence; it is not money anyone moved. Every fact below that means
        # "a transfer happened" — direct receipt, volume, counts, timestamps —
        # reads observed edges only. Counting an inference among them made a
        # wallet with NO on-chain link to the target report "Received funds
        # directly from the target wallet", which is simply false, and would
        # have added its inferred amount to the target's outbound volume.
        observed = [e for e in incident if not e.get("inferred")]
        from_target = [e for e in observed if e["src"] == target and e["dst"] == addr]
        to_target = [e for e in observed if e["src"] == addr and e["dst"] == target]
        gas = [e for e in incident
               if e["discovery_source"] == SRC_GAS_FUNDING and e["dst"] == addr]

        # Valued edges only. An unpriced edge is COUNTED in edge_count and
        # never valued — folding it in as 0 would report a total that omits
        # real money while looking complete, which is the posture
        # accounting.py's `unpriced` bucket already takes.
        out_usd = round(sum(float(e["amount_usd"]) for e in from_target
                            if e.get("amount_usd") is not None), 2)
        in_usd = round(sum(float(e["amount_usd"]) for e in to_target
                           if e.get("amount_usd") is not None), 2)
        unvalued = sum(1 for e in from_target + to_target
                       if e.get("amount_usd") is None)
        with_self = [e for e in observed
                     if (e["src"] in self_wallets and e["dst"] == addr)
                     or (e["dst"] in self_wallets and e["src"] == addr)]
        self_usd = round(sum(float(e["amount_usd"]) for e in with_self
                             if e.get("amount_usd") is not None), 2)
        stamps = [e["ts"] for e in observed if e["ts"]]
        link = linkage.get(addr, {})
        corr = correlations.get(addr, {})
        age_days = ((now_ts - max(stamps)) / 86400.0) if stamps else None

        ev = {
            "depth": depths[addr],
            "is_service": addr in services,
            "service_reason": services.get(addr),
            "direct_from_target": bool(from_target),
            "funded_target": bool(to_target),
            # Valued flow with his other config wallets, either direction.
            "self_flow_usd": self_usd,
            "bidirectional": bool(from_target and to_target),
            "transfer_count": len(observed),
            "only_single_transfer": len(observed) == 1,
            "hl_native": any(e["chain"] == CHAIN_HYPERLIQUID for e in observed),
            # No observed transfer at all: this wallet is here purely because an
            # exit re-appeared as a deposit. Says so plainly rather than letting
            # a reader infer a link that was never seen on-chain.
            "correlation_only": not observed,
            "shared_funder": bool(link.get("shared_funder")),
            "shared_deposit_address": bool(link.get("shared_deposit_addresses")),
            "gas_funded_by_target": any(e["src"] == target for e in gas),
            "behavioural_score": behavioural.get(addr),
            "trades_on_hl": addr in hl_active,
            "amount_correlation": corr.get("confidence"),
            "split_transfer": corr.get("split", False),
            "reentry_gap_hours": corr.get("gap_hours"),
            "age_days": round(age_days, 1) if age_days is not None else None,
        }
        confidence, reasons = score_confidence(ev, thresholds)
        classification = classify_node(ev, confidence, thresholds)

        nodes.append({
            "wallet": addr,
            "classification": classification,
            "confidence": confidence,
            "confidence_reasons": reasons,
            "depth": depths[addr],
            "path": path_to(addr),
            "multi_hop": depths[addr] > 1,
            "totals": {
                "received_from_target_usd": out_usd,
                "sent_to_target_usd": in_usd,
                "edge_count": len(incident),
                # The two USD figures above omit transfers of tokens we do not
                # price. Saying how many, rather than folding them in as zero,
                # is the posture accounting.py's `unpriced` bucket takes:
                # counted, never valued, and never silently absent.
                "unvalued_edge_count": unvalued,
            },
            "chains": sorted({e["chain"] for e in incident}),
            "assets": sorted({e["asset"] for e in incident if e.get("asset")}),
            "discovery_sources": sorted({e["discovery_source"] for e in incident}),
            "first_seen": _iso(min(stamps)) if stamps else None,
            "last_seen": _iso(max(stamps)) if stamps else None,
            "edge_ids": [e["id"] for e in incident],
            "evidence": ev,
        })

    # Ordered evidence-carrying paths, then continuity scoring and lifecycle.
    chains = build_chains(target, nodes, wallet_edges, parents, services, now_ts)
    # Scoring is keyed on where value ACTUALLY arrived, never on where a walk
    # was headed. A truncated chain scores its real endpoint and leaves the
    # unreached wallet with no chain — which is the honest outcome.
    chain_by_endpoint = {}
    truncated_for = {}
    for ch in chains:
        if not ch.get("complete"):
            truncated_for.setdefault(ch["requested_endpoint"], ch)
        prev = chain_by_endpoint.get(ch["endpoint"])
        if prev is None or ch["value_retained"] > prev["value_retained"]:
            chain_by_endpoint[ch["endpoint"]] = ch
    for n in nodes:
        ch = chain_by_endpoint.get(n["wallet"])
        if ch is not None and ch["endpoint"] != n["wallet"]:
            ch = None
        cont = _continuity_for(n, ch, n["evidence"], thresholds=thresholds)
        n["continuity"] = cont["continuity"]
        n["lifecycle"] = cont["lifecycle"]
        n["signals"] = sorted(cont["signals"])
        n["chain_id"] = ch["id"] if ch else None
        n["value_retained"] = ch["value_retained"] if ch else None
        n["traced_value_usd"] = ch["value_end_usd"] if ch else None
        trunc = truncated_for.get(n["wallet"])
        n["path_truncated"] = bool(trunc) and ch is None
        n["path_truncated_at"] = (
            (trunc["breaks"][0].get("at") if trunc.get("breaks") else None)
            if n["path_truncated"] else None)

    nodes.sort(key=lambda n: (-CLASS_ORDER[n["classification"]], -n["confidence"]))

    all_stamps = [e["ts"] for e in wallet_edges if e["ts"]]
    reached_depth = max(depths.values()) if depths else 0
    # A frontier is incomplete when the walk stopped for a reason other than
    # running out of graph: budget exhausted, node cap hit, or depth cap reached
    # while expandable nodes remained.
    at_node_cap = len(depths) >= max_nodes
    # Always emit the full expansion shape. A caller that ran no expansion still
    # has to produce the fields the dashboard and the next run's resume logic
    # read, or they silently become "undefined" rather than "zero".
    expansion = {
        "status": "not_attempted", "lookups": 0, "lookup_budget": 0,
        "new_edges": 0, "wallets_expanded": [], "frontier_size": 0,
        "frontier_remaining": 0, "frontier_queue": [], "frontier_truncated": 0,
        "frontier_eligible": 0, "frontier_retained": 0, "frontier_cap": 0,
        "decisions_truncated": 0,
        "expanded_ledger": [], "skipped_already_expanded": 0,
        "partial_failures": [], "decisions": [], "deepest_expanded": 0,
        "degraded_sources": [], "unsupported_sources": [], "error": None,
        **(expansion or {}),
    }
    sources = sorted({e["discovery_source"] for e in wallet_edges})

    return {
        "schema_version": SCHEMA_VERSION,
        "computed_at": utc_now(),
        "target": target,
        "chains": chains,
        "chain_count": len(chains),
        "node_count": len(nodes),
        "edge_count": len(wallet_edges),
        "service_count": len(services),
        "max_depth_reached": reached_depth,
        "services": services,
        "nodes": nodes,
        "edges": wallet_edges,
        # Graph health: enough to tell "nothing out there" from "we stopped looking".
        "health": {
            "expansion": expansion,
            "nodes_explored": len(depths),
            "edges_explored": len(wallet_edges),
            "max_depth_configured": max_depth,
            "max_depth_reached": reached_depth,
            "node_budget": max_nodes,
            "node_budget_exhausted": at_node_cap,
            "depth_limited": reached_depth >= max_depth,
            # Anything other than a clean "ok" expansion means the graph may be
            # smaller than reality. A skipped expansion is NOT the same as
            # "nothing further exists" — that ambiguity is exactly what the
            # depth-1 graph looked like before these diagnostics existed.
            "frontier_incomplete": bool(
                at_node_cap
                or reached_depth >= max_depth
                or expansion.get("status") != "ok"
            ),
            "discovery_sources": sources,
            "degraded_sources": expansion.get("degraded_sources", []),
            # Not folded into `degraded_sources`, and deliberately NOT part of
            # `frontier_incomplete`: a chain off our API plan is a permanent
            # limit on coverage, reported so nobody mistakes it for an absence,
            # but it can never be cleared and so must not mark every run
            # incomplete forever.
            "unsupported_sources": expansion.get("unsupported_sources", []),
            "oldest_evidence": _iso(min(all_stamps)) if all_stamps else None,
            "newest_evidence": _iso(max(all_stamps)) if all_stamps else None,
        },
    }


# --- alerting -------------------------------------------------------------------

def alert_key(node: dict) -> str:
    """Cooldown key that changes when the finding materially changes, so a
    strengthened conclusion re-alerts but a re-scan of the same state does not."""
    band = int(node["confidence"] * 10)
    return f"tg_{node['wallet'].lower()}_{node['classification']}_{band}"


def select_alerts(graph: dict, previous: dict | None = None,
                 min_confidence: float = 0.40) -> list[dict]:
    """Decide which discoveries are worth an email.

    Fires on: a genuinely new wallet, a new multi-hop path to a known wallet, a
    funded wallet that has started trading, a lifecycle promotion, a
    classification upgrade, or a material confidence increase. Everything else
    stays on the dashboard.

    Every trigger is a TRANSITION against the previous saved graph, so rebuilding
    an unchanged graph sends nothing.
    """
    prev_nodes = {n["wallet"].lower(): n for n in (previous or {}).get("nodes", [])}
    # Discoveries selected on a previous run but never delivered (SMTP down, auth
    # rejected). They must be re-selected even though the node itself is unchanged,
    # otherwise advancing the saved graph silently retires an undelivered alert.
    undelivered = {w.lower() for w in (previous or {}).get("undelivered_alerts", [])}
    # Route signatures already alerted on. A resumed frontier rediscovers the
    # same route with fresh transaction ids, which changes the path id but not
    # the route — without this the same chain re-alerts on every resume.
    alerted_paths = set((previous or {}).get("alerted_paths") or [])
    prev_lifecycle = dict((previous or {}).get("alerted_lifecycle") or {})
    chains_by_id = {c["id"]: c for c in (graph.get("chains") or [])}

    out = []
    for node in graph.get("nodes", []):
        if node["classification"] == CLASS_SERVICE:
            continue
        wallet = node["wallet"].lower()
        life = (node.get("lifecycle") or {}).get("state")
        # A service can never alert, whichever vocabulary named it one.
        if life == ct.LIFECYCLE_REJECTED_SERVICE:
            continue
        prev = prev_nodes.get(wallet)
        reasons = []

        # Resolved before the retry branch: a retry that finally lands must mark
        # its route delivered too, or the same multi-hop chain alerts again on
        # the following run.
        chain = chains_by_id.get(node.get("chain_id"))
        signature = chain.get("signature") if chain else None
        new_route = bool(signature) and signature not in alerted_paths

        if wallet in undelivered:
            out.append({"node": node, "path_signature": signature,
                        "trigger_reasons": ["retry: previously selected but not delivered"]})
            continue

        if prev is None:
            if node["confidence"] < min_confidence and not node["evidence"].get("direct_from_target"):
                continue
            reasons.append("newly discovered wallet" if node["depth"] == 1
                           else f"newly discovered via {node['depth']}-hop path")
        else:
            if CLASS_ORDER[node["classification"]] > CLASS_ORDER.get(
                    prev.get("classification", CLASS_DIRECT_RECIPIENT), 0):
                reasons.append(f"upgraded from {prev['classification']} "
                               f"to {node['classification']}")
            if node["confidence"] - float(prev.get("confidence", 0)) >= 0.15:
                reasons.append(f"confidence rose {prev.get('confidence')} -> {node['confidence']}")
            if node["depth"] < int(prev.get("depth", 99)):
                reasons.append(f"shorter path found ({prev.get('depth')} -> {node['depth']} hops)")
            if node["evidence"].get("trades_on_hl") and not (
                    prev.get("evidence") or {}).get("trades_on_hl"):
                reasons.append("wallet funded by the target has started trading on Hyperliquid")
            # Lifecycle promotion is the continuity tracker's material event.
            # Without this a wallet could walk all the way to
            # HIGH_CONFIDENCE_SUCCESSOR without ever sending an email.
            #
            # The baseline is the delivered high-water mark when we have one, and
            # otherwise the state the previous graph recorded for this node.
            # Reading only `alerted_lifecycle` made every wallet look newly
            # promoted on any graph that predates that field — including every
            # schema-v1 file in production — which would have emailed the whole
            # graph on the first run after deploy.
            was = prev_lifecycle.get(wallet) or (prev.get("lifecycle") or {}).get("state")
            if (life and ct.LIFECYCLE_ORDER.get(life, 0)
                    > ct.LIFECYCLE_ORDER.get(was, -99)):
                reasons.append(f"continuity lifecycle {was or 'new'} -> {life}")
            if new_route and node["depth"] > 1:
                reasons.append(
                    f"new {chain['hop_count']}-hop route retaining "
                    f"{chain['value_retained']:.0%} of traced value")
            if not reasons:
                continue

        if node["confidence"] < min_confidence and node["classification"] in (
                CLASS_DIRECT_RECIPIENT,):
            # A bare recipient with no corroboration is watchlist material only.
            continue
        out.append({"node": node, "trigger_reasons": reasons,
                    "path_signature": signature})

    out.sort(key=lambda a: -a["node"]["confidence"])
    return out


def annotate_changes(graph: dict, previous: dict | None) -> None:
    """Record what moved since the last run, in place on `graph`.

    build_graph is pure and sees only the current edges, so "confidence rose 12
    points" cannot be computed there. Without it the dashboard can show a
    number but not whether that number is climbing — which is the part that
    matters when watching for a migration in progress.
    """
    prev_nodes = {n["wallet"].lower(): n for n in (previous or {}).get("nodes") or []}
    for n in graph.get("nodes") or []:
        prev = prev_nodes.get(n["wallet"].lower())
        cont = (n.get("continuity") or {}).get("confidence")
        if prev is None:
            n["is_new"] = True
            n["confidence_delta"] = None
            n["continuity_delta"] = None
            n["previous_lifecycle"] = None
            continue
        prev_cont = (prev.get("continuity") or {}).get("confidence")
        n["is_new"] = False
        n["confidence_delta"] = round(
            float(n["confidence"]) - float(prev.get("confidence") or 0.0), 4)
        n["continuity_delta"] = (
            round(float(cont) - float(prev_cont), 4)
            if cont is not None and prev_cont is not None else None)
        n["previous_lifecycle"] = (prev.get("lifecycle") or {}).get("state")


def advance_alert_state(graph: dict, previous: dict | None,
                        alerts: list[dict], undelivered: list[str]) -> None:
    """Record what was actually DELIVERED, in place on `graph`.

    Delivery state advances only for alerts that were sent. A wallet whose email
    failed keeps its previous lifecycle/route marks, so the retry on the next run
    still reads as a transition rather than as already-reported.
    """
    failed = {w.lower() for w in undelivered}
    graph["alerted_paths"] = sorted(set((previous or {}).get("alerted_paths") or []))
    lifecycle_state = dict((previous or {}).get("alerted_lifecycle") or {})

    delivered_paths = set(graph["alerted_paths"])
    for a in alerts:
        wallet = a["node"]["wallet"].lower()
        if wallet in failed:
            continue
        if a.get("path_signature"):
            delivered_paths.add(a["path_signature"])
        state = (a["node"].get("lifecycle") or {}).get("state")
        if state:
            lifecycle_state[wallet] = state
    graph["alerted_paths"] = sorted(delivered_paths)
    graph["alerted_lifecycle"] = lifecycle_state


def _format_path(path: list[str]) -> str:
    return "\n    -> ".join(path) if path else "(unknown)"


def fire_alerts(graph: dict, alerts: list[dict]) -> tuple[int, list[str], int]:
    """Send one email per meaningful discovery, with the full audit trail.

    Returns (delivered_count, undelivered_wallets, withheld_count). The caller
    MUST persist the undelivered list: the graph state advances on every run, so
    a discovery that was selected but not delivered would otherwise look
    "already reported" on the next run and be lost permanently.

    Withheld is counted apart from delivered rather than folded into it. An
    INFO discovery is routed to no channel on purpose, so it is disposed of and
    must leave the retry queue — but nothing left the process, and calling that
    "delivered" is the same lie as the old "0/4 alert(s) sent".
    """
    from src.alerts import alert_transfer_graph_discovery, discovery_withheld

    edges_by_id = {e["id"]: e for e in graph.get("edges", [])}
    delivered = 0
    withheld = 0
    undelivered = []
    for a in alerts:
        node = a["node"]
        edges = [edges_by_id[i] for i in node["edge_ids"] if i in edges_by_id]
        edges.sort(key=lambda e: e["ts"] or 0)
        if alert_transfer_graph_discovery(node, a["trigger_reasons"], edges):
            if discovery_withheld(node["classification"]):
                withheld += 1
            else:
                delivered += 1
        else:
            undelivered.append(node["wallet"].lower())
            print(f"[graph] alert NOT delivered for {node['wallet'][:12]}... "
                  f"({node['classification']}) — queued for retry next run")
    return delivered, undelivered, withheld


# --- I/O wrapper ----------------------------------------------------------------

HL_TRADING_ROLES = ("user", "subAccount")


def _number(x) -> bool:
    """True for a finite int or float: not a bool, a string, NaN or infinity, and not
    an int past float's range (`math.isfinite` raises OverflowError on one)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:
        return False


def trades_on_hl(identity: dict) -> bool:
    """A Hyperliquid trading account that is trading: it traded in the 30 days
    before the identity row was read (`checked_at`; `portfolio`'s month volume) or
    held perp margin when it was read.

    A snapshot of that reading, not of now: a row can be days old, and the month it
    carries ended when it was read.

    Perp margin alone (webData2's `accountValue`) misses every account whose
    collateral sits in spot — measured 2026-10-07: five accounts in the target's
    graph traded $2K-$111M in 30 days while their perp margin read 0. Holding value
    without trading is not trading: the CONFIRMED config wallet 0x1419e75330... holds
    $56.7M with no volume. Perp margin is kept in the union so no account the old
    rule called active stops being protected from the conduit pass."""
    if not isinstance(identity, dict) or not identity.get("read_ok"):
        return False
    if identity.get("role") not in HL_TRADING_ROLES:
        return False
    volume, perp = identity.get("month_volume"), identity.get("account_value")
    traded = _number(volume) and volume > 0
    margin = _number(perp) and perp > 0
    return traded or margin


def _load_behavioural_scores() -> tuple[dict, set]:
    """Behavioural similarity per wallet, and which wallets are actively trading."""
    scores: dict[str, float] = {}
    active: set = set()
    from src.candidate_registry import iter_candidates

    if (DATA_DIR / "candidates").exists():
        try:
            payload = {"candidates": iter_candidates(DATA_DIR)}
            # save_latest writes dict OR list, and data/portfolio/latest.json
            # really is a list — a wrongly shaped file used to raise
            # AttributeError past the except clause and kill the whole job.
            if not isinstance(payload, dict):
                raise ValueError(f"expected an object, got {type(payload).__name__}")
            for c in payload.get("candidates", []):
                if not isinstance(c, dict):
                    continue
                w = (c.get("wallet") or "").lower()
                if not w:
                    continue
                # Current score, not the all-time high-water mark: the graph
                # asserts "Trades like the target (behavioural similarity
                # X%)" inside a CRITICAL email, so X has to be true now — and
                # true of the scorer the backtest validates, not one retired.
                if candidate_scored_by_current_scorer(c):
                    scores[w] = candidate_current_score(c)
                if c.get("status") == "ACTIVE":
                    active.add(w)
        except (OSError, ValueError) as e:
            print(f"[graph] could not read candidates: {e}")
    # Wallets the graph found itself were never leaderboard candidates, so
    # `trades_on_hl` could not be true for them. The identity pass asks
    # Hyperliquid directly, and `trades_on_hl()` judges the answer on TRADING (volume in
    # the 30 days before the row was read, or perp margin when it was read), never on
    # holding value and never on perp margin alone, which reads 0 for an account whose
    # collateral sits in spot.
    ident = DATA_DIR / "identity" / "latest.json"
    if ident.exists():
        try:
            with open(ident) as f:
                for w, i in (json.load(f).get("identities") or {}).items():
                    if trades_on_hl(i):
                        active.add((w or "").lower())
        except (OSError, ValueError, AttributeError) as e:
            print(f"[graph] could not read identities: {e}")
    return scores, active


def _load_linkage_evidence() -> dict:
    """Shared-funder / address-reuse evidence already gathered by the scanner."""
    out: dict[str, dict] = {}
    from src.candidate_registry import iter_candidates

    for c in iter_candidates(DATA_DIR):
        link = (c.get("latest_evidence") or {}).get("linkage")
        if link:
            out[c["wallet"].lower()] = link
    return out


def _substrate_linkage(target: str, edges: list[dict], config: dict) -> dict:
    """Linkage the substrate can establish for graph wallets, at no call cost.

    `_load_linkage_evidence` reads what the scanner stored for LEADERBOARD
    candidates. Graph nodes are a different population and were never in that
    file, so two of the five vectors `classify_node` accepts as corroboration
    could never be true for a wallet the graph discovered itself.
    """
    addresses = set()
    for e in edges:
        for side in ("src", "dst"):
            a = (e.get(side) or "").lower()
            if a and a != target:
                addresses.add(a)
    if not addresses:
        return {}
    try:
        from src.linkage import substrate_linkage
        return substrate_linkage(target, addresses, config)
    except Exception as exc:                          # noqa: BLE001
        # Evidence we could not gather, not a reason to lose the graph.
        print(f"[graph] substrate linkage unavailable: {type(exc).__name__}: {exc}")
        return {}


def _load_correlations() -> dict:
    """Deposit/withdrawal amount correlations from correlator.py."""
    out: dict[str, dict] = {}
    path = DATA_DIR / "correlations" / "latest.json"
    if path.exists():
        try:
            with open(path) as f:
                for m in json.load(f).get("matches", []):
                    if m.get("research_only") or m.get("ambiguous") or m.get("partial"):
                        continue
                    w = (m.get("wallet") or "").lower()
                    if w:
                        # Keep the strongest match per wallet: a wallet can
                        # correlate several times and the best one is what the
                        # evidence is worth.
                        prev = out.get(w)
                        if prev and (prev.get("confidence") or 0) >= (m.get("confidence") or 0):
                            continue
                        out[w] = {"confidence": m.get("confidence"),
                                  "gap_hours": m.get("gap_hours"),
                                  "deposit_amount_usd": m.get("deposit_amount_usd"),
                                  "deposit_ts": m.get("deposit_ts"),
                                  "competing_deposits": m.get("competing_deposits"),
                                  "split": False}
        except (OSError, ValueError):
            pass
    return out


def collect_known_edges() -> list[dict]:
    """Build edges from data already on disk — no API calls, no budget needed."""
    edges = []

    # Multi-chain substrate written by src/chain/collect.py. Read before the
    # legacy table so the richer record wins on any field the two share (dedupe_edges
    # keeps the first-seen edge for a given id); the legacy reader stays live because
    # data/l1_transactions is the only copy of history collected before the substrate
    # existed.
    # Read through the substrate's own reader, not load_all_records: a sealed
    # day is stored gzipped and `*.json` would see it as absent. Measured the
    # moment compaction landed — a chain directory of seven sealed days plus
    # today returned 26,001 records instead of ~300,000, silently, which would
    # have rebuilt this graph from one day of history and reported it healthy.
    # `record_key` returns None for a chain directory, so load_all_records was
    # deduping nothing here and the swap loses no behaviour; edges are deduped
    # downstream by `dedupe_edges` on their id, as they always were.
    from src.chain.collect import read_records, substrate_files

    transfers_root = DATA_DIR / "transfers"
    if transfers_root.exists():
        swept = _swept_for_graph()
        for chain_dir in sorted(p for p in transfers_root.iterdir() if p.is_dir()):
            for path in substrate_files(chain_dir):
                for rec in read_records(path):
                    e = normalise_transfer_record(rec, swept)
                    if e:
                        edges.append(e)

    for tx in load_all_records(str(DATA_DIR / "l1_transactions")):
        e = normalise_l1_transfer(tx)
        if e:
            edges.append(e)

    for entry in load_all_records(str(DATA_DIR / "ledger")):
        e = normalise_hl_ledger_entry(entry)
        if e:
            edges.append(e)

    # Fund-flow findings carry hops the raw tables don't (2- and 3-hop traces).
    ff = DATA_DIR / "fund_flows" / "latest.json"
    if ff.exists():
        try:
            with open(ff) as f:
                for finding in json.load(f).get("findings", []):
                    src = (finding.get("source") or "").lower()
                    dst = (finding.get("destination") or "").lower()
                    if not src or not dst or src == dst:
                        continue
                    ts = 0
                    try:
                        ts = int(datetime.fromisoformat(
                            finding["detected_at"]).timestamp())
                    except (KeyError, TypeError, ValueError):
                        pass
                    # A finding written before src/tracer.py threaded asset/chain
                    # through (or one built by the hop-2/hop-3 paths, which are
                    # still genuinely Arbitrum USDC) has neither key, so the
                    # fallback here is the same one build_finding itself defaults
                    # to — not a fresh assumption. A finding that DOES carry its
                    # own asset/chain must win: hardcoding this unconditionally
                    # mislabelled every non-Arbitrum, non-USDC finding as
                    # Arbitrum USDC, and — since edge_id is chain-scoped — also
                    # broke dedup against that same transfer's own substrate edge
                    # for any chain other than Arbitrum.
                    chain = finding.get("chain") or CHAIN_ARBITRUM
                    asset = finding.get("asset") or "USDC"
                    edges.append({
                        "id": edge_id(src, dst, chain,
                                      finding.get("tx_hash", ""), ts),
                        "src": src, "dst": dst, "chain": chain,
                        "asset": asset,
                        "amount_usd": round(float(finding.get("amount_usdc_raw", 0) or 0), 2),
                        "ref": finding.get("tx_hash", ""),
                        "ts": ts,
                        "discovery_source": SRC_L1,
                        "hop_count": finding.get("hop_count", 1),
                    })
        except (OSError, ValueError) as e:
            print(f"[graph] could not read fund_flows: {e}")

    return edges


def detect_conduits(edges: list[dict], services: set,
                    min_forwarded_share: float = 0.9,
                    min_usd: float = 1_000_000.0,
                    not_exits: frozenset = frozenset(),
                    never: frozenset = frozenset()) -> dict:
    """Wallets that pass money straight through to infrastructure.

    A conduit receives and forwards; it is money in transit, not a destination.
    It never looks like a service to `detect_services` because its fan degree is
    small — one or two senders, one or two recipients — so it sits in the roster
    as an unexplained lead holding millions.

    Measured 2026-09-10, this was every remaining lead. All three wallets
    holding the $63,337,937 the accounting could not explain turned out to be
    the same shape:

        0x8570c2ae   $58.3M in   -> 3 destinations, all infrastructure
        0x499662e0   $13.2M in   -> out equals in EXACTLY, to Binance + 1
        0x373d7f33  $172.0M in   -> 99% of outbound to one Binance address

    Requires BOTH a high forwarded share and a real amount, so a wallet that
    happens to have made one small onward payment is not swept up. Conservative
    on purpose: calling a genuine destination a conduit ends the trail at the
    wallet we are looking for.

    Two exemptions exist because without them this destroys the scenario the
    whole project is built to catch — funds leave the target, land on a fresh
    wallet, and that wallet deposits to Hyperliquid and starts trading:

      `not_exits`  destinations whose receipt is not an exit. The Hyperliquid
                   bridge above all: depositing there is entering the arena the
                   target trades in, not cashing out of it.
      `never`      wallets that trade on Hyperliquid. A conduit does nothing
                   with the money; a wallet that trades is a participant, and
                   the most interesting one this system can find.
    """
    sent = {}
    received = {}
    to_services = {}
    for e in edges:
        if e.get("bridge_event") or e.get("inferred"):
            continue
        usd = float(e.get("amount_usd") or 0)
        if usd <= 0:
            continue
        src, dst = e.get("src"), e.get("dst")
        if src:
            sent[src] = sent.get(src, 0.0) + usd
            if dst in services and dst not in not_exits:
                to_services[src] = to_services.get(src, 0.0) + usd
        if dst:
            received[dst] = received.get(dst, 0.0) + usd

    out = {}
    for addr, total_out in sent.items():
        if addr in services or addr in never:
            continue
        total_in = received.get(addr, 0.0)
        if total_in < min_usd:
            continue
        forwarded = to_services.get(addr, 0.0)
        # Share of what it RECEIVED, not of what it sent. Against total_out, a
        # wallet that took $58,000,000 and forwarded $1,000,000 scores 100% —
        # it kept $57,000,000 and is a destination, not a conduit.
        share = forwarded / total_in
        if share < min_forwarded_share:
            continue
        # And it must be passing money THROUGH, not spending its own.
        if total_out > total_in * 1.5:
            continue
        out[addr] = (f"conduit: forwards {share:.0%} of the ${total_in:,.0f} "
                     f"it receives straight to infrastructure")
    return out


def _hl_native_services(known_services: set, cfg: dict) -> set:
    """Probe the target's ranked HL counterparties for infrastructure behaviour.

    Reads the counterparties src/ledger_analyzer.py already ranked, skips the ones
    we can name from config or labels, and asks HL about the rest, highest
    relevance first — those are the addresses a mislabel would hurt most.
    """
    path = DATA_DIR / "hl_transfers" / "latest.json"
    if not path.exists():
        return set()
    try:
        with open(path) as f:
            parties = json.load(f).get("counterparties", [])
    except (OSError, ValueError):
        return set()

    todo = [p["wallet"].lower() for p in parties
            if p.get("wallet") and p["wallet"].lower() not in known_services]
    if not todo:
        return set()

    from src.ledger_analyzer import probe_hl_services
    services, errors = probe_hl_services(
        todo,
        fanout=cfg["service_fanout"],
        fanin=cfg["service_fanin"],
        max_probes=int(cfg.get("hl_service_probes", 25)),
    )
    for addr, reason in services.items():
        print(f"[graph] HL infrastructure: {addr[:12]}... {reason}")
    if errors:
        # Named, not swallowed: these addresses stay eligible as leads, which is
        # the safe direction, but a run where every probe failed must not look
        # like a run that found no services.
        print(f"[graph] {len(errors)} HL service probe(s) failed — "
              f"those addresses remain unclassified this run")
    return services


def gas_funding_edges(target: str, funders: dict) -> list[dict]:
    """Edges for wallets whose FIRST funder was the target.

    `normalise_gas_funding` has existed and been unit-tested since the graph was
    written, and nothing in production ever called it — so `gas_funded_by_target`,
    one of the five vectors `classify_node` accepts as corroboration and worth
    0.15 of confidence, could never be true. Measured 2026-09-10: zero
    gas_funding edges in a 100,000-edge graph.

    Whoever paid a fresh wallet's very first gas is strong ownership evidence:
    the wallet could not transact at all before it, so the funder was there at
    its creation. Kept as an edge rather than a bare flag so it appears in the
    path a conclusion was drawn from.
    """
    src = (target or "").lower()
    out = []
    for wallet, funder in (funders or {}).items():
        w = (wallet or "").lower()
        if not w or w == src or (funder or "").lower() != src:
            continue
        out.append(normalise_gas_funding(w, src, 0))
    return out


def correlation_edges(target: str, correlations: dict) -> list[dict]:
    """Synthetic edges for wallets re-linked across a CEX gap.

    The correlator exists precisely for the case where there IS no on-chain
    link: the target exits to an exchange and a fresh wallet re-enters with the
    same amount. But build_graph attaches correlation evidence to NODES, and
    nodes come from edges — so a wallet with no on-chain edge never became a
    node, and its correlation evidence was loaded and then silently dropped.

    The two vectors built to defeat an on-chain break therefore could not
    combine, because combining happened in a structure made of on-chain links.
    Measured on live data: a wallet with three correlation matches AND a 0.6867
    behavioural score was absent from a 59-node graph entirely.

    These edges carry `inferred: True` and a chain of "inferred" so nothing can
    mistake them for an observed transfer. They are excluded from traversal —
    there is no money to follow through an inference — and they change no
    threshold. They only let evidence reach rules that already know what to do
    with it: `classify_node` still requires independent corroboration for the
    top tiers, so a correlation alone cannot promote a wallet.
    """
    src = (target or "").lower()
    out = []
    for wallet, corr in (correlations or {}).items():
        dst = (wallet or "").lower()
        if not dst or dst == src:
            continue
        ts = int(corr.get("deposit_ts") or 0)
        out.append({
            "id": edge_id(src, dst, CHAIN_INFERRED, f"corr:{dst}", ts),
            "src": src,
            "dst": dst,
            "chain": CHAIN_INFERRED,
            "asset": "USD",
            "amount_usd": round(float(corr.get("deposit_amount_usd") or 0), 2),
            "ref": f"corr:{dst}",
            "ts": ts,
            "discovery_source": SRC_CORRELATION,
            # Never an observed transfer. Read by _expandable_edges to keep the
            # frontier from walking through an inference, and by anything else
            # that must not treat this as money having moved.
            "inferred": True,
        })
    return out


def _positive_int(value: object, fallback: int) -> int:
    """A configured ceiling, or the default when absent/invalid.

    Backward compatibility: configs written before these keys existed simply
    omit them. A zero or negative value would mean "keep nothing", which is
    never the intent, so it falls back too.
    """
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return n if n > 0 else fallback


class EdgeIndex:
    """Inbound/outbound edges bucketed by wallet, built once.

    _relay_profile used to filter the whole edge list per wallet, so ranking the
    frontier was O(wallets x edges): on the live graph (17,405 edges) that is
    3.2 ms per wallet, or 4.4 s to rank a 1,368-wallet frontier — which is why
    only a truncated slice was ever ranked. Indexing costs 7.7 ms once and drops
    the per-wallet cost to 0.008 ms, making it affordable to rank the ENTIRE
    frontier before deciding what to keep.
    """

    __slots__ = ("inbound", "outbound")

    def __init__(self, edges: list[dict]):
        self.inbound: dict[str, list[dict]] = {}
        self.outbound: dict[str, list[dict]] = {}
        for e in edges:
            if e.get("bridge_event"):
                continue
            self.inbound.setdefault(e["dst"], []).append(e)
            self.outbound.setdefault(e["src"], []).append(e)

    def of(self, wallet: str) -> tuple[list[dict], list[dict]]:
        return self.inbound.get(wallet, []), self.outbound.get(wallet, [])


def _relay_profile(wallet: str, edges: "list[dict] | EdgeIndex") -> dict:
    """Measure pass-through behaviour for one wallet from the edges we hold.

    Accepts a prebuilt EdgeIndex or a raw edge list, so existing callers and
    tests keep working unchanged.
    """
    if isinstance(edges, EdgeIndex):
        inbound, outbound = edges.of(wallet)
    else:
        inbound = [e for e in edges if e["dst"] == wallet and not e.get("bridge_event")]
        outbound = [e for e in edges if e["src"] == wallet and not e.get("bridge_event")]
    recv = sum(float(e.get("amount_usd", 0) or 0) for e in inbound)
    fwd = sum(float(e.get("amount_usd", 0) or 0) for e in outbound)
    dests = {e["dst"] for e in outbound}
    in_ts = [e["ts"] for e in inbound if e.get("ts")]
    out_ts = [e["ts"] for e in outbound if e.get("ts")]
    hours = max(0.0, (min(out_ts) - min(in_ts)) / 3600.0) if (in_ts and out_ts) else None
    return {
        "received_usd": recv,
        "forwarded_usd": fwd,
        "destination_count": len(dests),
        "hours_to_forward": hours,
        "relay": ct.classify_relay(recv, fwd, hours, len(dests)),
        "likelihood": ct.relay_likelihood(recv, fwd, hours, len(dests)),
        "last_seen_ts": max(out_ts + in_ts) if (out_ts or in_ts) else 0,
    }


def _frontier_rank_key(wallet: str, depth: int, priority: float,
                       prof: dict) -> tuple:
    """Total ordering for frontier retention, strongest first.

    The wallet address is the LAST field and breaks nothing but an exact tie on
    every meaningful signal. Sorting by (depth, wallet) — as truncation used to —
    discarded chase targets alphabetically: on the live graph that threw away
    1,168 of 1,368 pending wallets on address order alone.
    """
    return (
        -round(float(priority), 6),                    # composite chase priority
        depth,                                         # shorter path first
        -round(float(prof.get("received_usd", 0.0)), 2),   # traced value
        -round(float(prof.get("likelihood", 0.0)), 6),     # relay likelihood
        -int(prof.get("last_seen_ts", 0) or 0),        # recency
        wallet,                                        # deterministic tie-break only
    )


# Where the value signal stops distinguishing. A billion, not a million: the
# point is to keep ranking meaningful across the whole range the target actually
# moves, and he has sent half a billion dollars to a single address.
VALUE_SATURATION_USD = 1_000_000_000.0


def _frontier_priority(wallet: str, depth: int, edges: "list[dict] | EdgeIndex",
                       now_ts: float) -> tuple:
    """Rank a candidate by traced value x relay likelihood x recency.

    Budget is finite, so it must go where a chain is most likely to continue. A
    relay ranks high here even though its OWNERSHIP confidence is low - holding
    nothing is exactly what a relay does, which is why confidence is the wrong
    signal for deciding what to chase.
    """
    prof = _relay_profile(wallet, edges)
    value = prof["received_usd"]
    # Log scale, not a linear cap at $1M. Traced value spans orders of
    # magnitude, and the cap made every destination above $1,000,000 score
    # exactly 1.0 — so the largest single outflow this project has ever seen,
    # $509,366,847 to 0xf076c336..., ranked identically to a $1,000,000 one and
    # lost the remaining budget on tie-breaks. It was never expanded, and its
    # 109 records showed one sender and no recipients: not a dead end, just a
    # wallet nobody had looked at.
    value_score = (min(1.0, math.log10(1.0 + value) / math.log10(1.0 + VALUE_SATURATION_USD))
                   if value > 0 else 0.0)
    age_days = ((now_ts - prof["last_seen_ts"]) / 86400.0
                if prof["last_seen_ts"] else 999.0)
    recency = ct.age_decay(age_days)
    depth_penalty = 0.85 ** max(0, depth - 1)
    score = (0.45 * value_score + 0.35 * prof["likelihood"]
             + 0.20 * recency) * depth_penalty
    return round(score, 4), prof


def _expandable_edges(edges: list[dict], dust_usd: float) -> list[dict]:
    """The edges the frontier is allowed to walk.

    Matched build_graph's filter exactly until 2026-09-16. When it did not, the
    frontier seeded itself from raw edges while build_graph discarded sub-dust
    ones, so lookups were spent on address-poisoning clones that never entered
    the graph: on the live 2026-07-28 run, 6 of 11 lookups went to six such
    addresses (770 of the target's 874 recorded out-edges are sub-dollar
    poisoning transfers) and one contributed zero edges to the finished graph.

    **They match again, and an UNVALUED edge is now walkable** (operator
    decision, 2026-09-16). They diverged for one day on the argument that
    walking an edge spends a lookup while merely keeping it costs nothing.

    What settled it: 260,006 of the 277,208 unvalued edges are ETH/WETH, and
    **99.8% of those fall outside CoinGecko's free 365-day window** — measured,
    every ETH miss in the price cache is dated 2020-07-25 to 2025-09-14 and
    every date inside the window is priced. They are therefore permanently
    unvaluable, not temporarily so, and refusing to walk them meant refusing to
    follow the target's ETH history at all.

    Both filters admit exactly the same edges again, which is what this
    docstring has always asked for.
    """
    keep = []
    for e in edges:
        if e.get("bridge_event"):
            continue
        if e.get("inferred"):
            # A correlation is a relationship, not a transfer. There is no money
            # to follow through it, and spending lookups on its far side would
            # chase a wallet we reached by inference as though it had been paid.
            continue
        if (not edge_passes_dust(e, dust_usd)
                and e.get("discovery_source") != SRC_GAS_FUNDING):
            continue
        keep.append(e)
    return keep



def _walk_depths(walkable: list[dict], target: str, max_depth: int) -> dict:
    """Shortest hop count from the target to every wallet reachable over
    `walkable` edges, up to `max_depth`. Pure; O(edges)."""
    adjacency: dict[str, set] = {}
    for e in walkable:
        adjacency.setdefault(e["src"], set()).add(e["dst"])
    depths = {target: 0}
    level = [target]
    while level and depths[level[0]] < max_depth:
        following = []
        for src in level:
            for dst in adjacency.get(src, ()):
                if dst not in depths:
                    depths[dst] = depths[src] + 1
                    following.append(dst)
        level = following
    return depths


def _ledger_children(walkable: list[dict], target: str, done: set,
                     refresh_state: dict, max_depth: int,
                     service_parents=frozenset()) -> list[tuple[int, str]]:
    """Every unexplored recipient of a wallet already expanded, with its depth.

    The frontier's own definition, computed from the edges rather than read
    from the persisted queue: a wallet is pending exactly when some finished
    wallet paid it and it has not itself been expanded. A parent's depth comes
    from the walk over expandable edges, falling back to the depth recorded by
    its refresh schedule (a wallet reached through a gas-funding or HL-ledger
    edge may have no path over walkable edges). Parents with neither are
    skipped rather than guessed at. Pure.

    A child of a DEFINITIVE service (`service_parents`: configured, labelled,
    measured busy, or bytecode) is not pending: the walk never goes through a
    service, and an explored one's counterparties are its users, not his. On
    2026-12-08 they were 2,039,963 of the frontier's entries, ranked every run
    to keep 2,000, from wallets swept before they were known to be services.
    """
    depths = _walk_depths(walkable, target, max_depth)
    out = []
    for e in walkable:
        src, dst = e["src"], e["dst"]
        if src not in done or dst in done or dst == target or src in service_parents:
            continue
        depth = depths.get(src)
        if depth is None:
            depth = (refresh_state.get(src) or {}).get("depth")
        if depth is None or depth + 1 > max_depth:
            continue
        out.append((depth + 1, dst))
    return out


def _canonical(config: dict) -> dict:
    """Canonical token contracts, so a token merely CALLED "USDC" is not priced
    as USDC. See src/chain/assets.is_impostor."""
    from src.chain.assets import load_canonical_contracts
    return load_canonical_contracts(
        config, DATA_DIR / "labels" / "token_contracts.json")


def _par_contracts() -> set:
    """Contracts the registry declares dollar-par. Rule 2, affirmatively: par
    attaches to the verified contract, never to the ticker a sender chooses.
    See src/chain/assets.load_par_contracts."""
    from src.chain.assets import load_par_contracts
    return load_par_contracts(DATA_DIR / "labels" / "token_contracts.json")


def expand_frontier(edges: list[dict], target: str, budget: dict,
                    resume: list | None = None,
                    now_ts: float | None = None,
                    known_services: set | None = None,
                    already_expanded: list | None = None,
                    never_services: set | None = None,
                    refresh_state: dict | None = None) -> tuple[list[dict], dict]:
    """Iteratively widen the graph, level by level, under a hard budget.

    Replaces a single round that only looked up the target's DIRECT recipients:
    that revealed hop-2 edges but never expanded hop-2 wallets, so hop-3 and
    beyond were structurally unreachable regardless of max_depth. The live graph
    sat at depth 2 of 3 with 11 of 40 lookups unused.

    Unfinished frontier is returned in `frontier_queue` so the next run resumes
    rather than restarting the traversal.

    Returns (edges, diagnostics). Diagnostics record, per wallet, whether it was
    expanded / deferred / suppressed and why.
    """
    import os

    now_ts = now_ts if now_ts is not None else time.time()
    # Wall clock at the start of the walk, minus the filesystem's timestamp
    # granularity: a file a sweep writes during this walk has mtime >= this.
    run_started_wall = time.time() - 2.0
    diag = {
        "status": "not_attempted",
        "attempted_at": utc_now(),
        "lookups": 0,
        "lookup_budget": budget["max_expansions"],
        "time_budget_seconds": budget["time_budget_seconds"],
        "max_depth": budget.get("max_depth", DEFAULTS["max_depth"]),
        "new_edges": 0,
        "wallets_expanded": [],
        "frontier_size": 0,
        "frontier_remaining": 0,
        "frontier_queue": [],
        "frontier_truncated": 0,
        "frontier_eligible": 0,
        "frontier_retained": 0,
        "frontier_cap": 0,
        "decisions_truncated": 0,
        "expanded_ledger": [],
        "skipped_already_expanded": 0,
        "decisions": [],
        "deepest_expanded": 0,
        "degraded_sources": [],
        # Chains Etherscan's free tier will not serve at all. Kept apart from
        # `degraded_sources` because they call for opposite handling: a degraded
        # chain is re-read next run, an unsupported one never can be. Recorded
        # every run so the walk's real coverage stays legible — a wallet marked
        # explored was explored on the chains we can reach, not on all six.
        "unsupported_sources": [],
        "partial_failures": [],
        "error": None,
    }

    from src.chain.budget import CallBudget
    from src.chain.chains import enabled_chains
    from src.chain.collect import records_for, sweep_wallet
    from src.chain.spam import ground_truth_addresses as spam_ground_truth
    from src.surveillance import record_refresh, schedule_refreshes

    # Services are decided BEFORE the refresh schedule draws its slice, because a
    # service holding a refresh slot is never swept and never recorded as
    # checked, so it stays due and holds the same slot on every run after. That
    # is how the schedule re-swept nothing from at least 2026-10-07 to 10-13
    # with all 2,232 of its wallets overdue (docs/incident-log.md).
    services = detect_services(edges, {(a or "").lower()
                                       for a in (known_services or set())},
                               never_services=never_services)
    # Every definitive service is skipped, not only those still in an edge:
    # scripts/prune_substrate.py removes a swept service's service-only
    # records, and one with none left must not be re-swept to bring them back.
    due, refreshes = schedule_refreshes(
        already_expanded or [], edges, target, refresh_state or {}, now_ts,
        max(1, budget["max_expansions"] // 4) if budget["max_expansions"] else 0,
        skip=set(services) | {(a or "").lower() for a in (known_services or set())}
        | {target.lower()})
    diag["refresh_state"] = refreshes
    diag["refreshed_wallets"] = []
    diag["frontier_reseeded"] = 0

    sweep_chains = enabled_chains(load_config())
    # Expansion spans every enabled chain. "arbitrum_l1" was the honest label
    # when collection read one asset on one chain; naming it now would report
    # five chains as healthy on a run that read none of them.
    all_chain_names = [c["name"] for c in sweep_chains]

    def decide(wallet, depth, action, reason, priority=None):
        diag["decisions"].append({"wallet": wallet, "depth": depth,
                                  "action": action, "reason": reason,
                                  "priority": priority})

    def degrade(names):
        """Merge chain names into diag['degraded_sources'], order-stable.

        Merge, never assign: a later failure must not erase the record of an
        earlier one, and one wallet's failing chain is not the whole run's.
        """
        for name in names:
            if name and name not in diag["degraded_sources"]:
                diag["degraded_sources"].append(name)

    def uncovered(names):
        """Merge chain names into diag['unsupported_sources'], order-stable."""
        for name in names:
            if name and name not in diag["unsupported_sources"]:
                diag["unsupported_sources"].append(name)

    if not os.environ.get("ETHERSCAN_API_KEY") and not any(c.get("reader") == "blockscout" for c in sweep_chains):
        diag["status"] = "skipped_no_api_key"
        degrade(all_chain_names)
        print("[graph] ETHERSCAN_API_KEY absent - L1 frontier expansion SKIPPED. "
              "Graph is limited to locally recorded edges (typically depth 1).")
        return edges, diag

    # The frontier's own ceiling, expressed in the units the substrate spends.
    # max_expansions counted wallet lookups when one wallet cost one call; a
    # wallet now costs a probe and several calls per chain, so the budget has
    # to be denominated in calls or the ceiling silently means something else —
    # see lookup_call_budget for the four days that cost.
    # Per-LOOKUP, not per-walk: see LOOKUP_SECONDS. A single budget shared
    # across every lookup lets the first slow wallet hold every second the walk
    # has left, which is exactly what killed the graph step.
    sweep_calls = lookup_call_budget(sweep_chains)

    prepared_at = time.monotonic()
    # `started`/`deadline` are set again just before the first lookup: the walk's
    # time budget is for LOOKUPS. Rebuilding the frontier from ~1.5M edges takes
    # tens of seconds, and when that ran on the lookup clock the first replay
    # deferred every lookup as "time budget exhausted" having made none.
    started = prepared_at
    deadline = started + budget["time_budget_seconds"]
    max_calls = budget["max_expansions"]
    max_depth = budget.get("max_depth", DEFAULTS["max_depth"])
    branching = budget.get("max_branching", DEFAULTS.get("max_branching", 8))
    target = target.lower()

    edges = list(edges)
    known_ids = {e["id"] for e in edges}
    swept_now = _swept_for_graph()
    dust_usd = budget.get("dust_usd", DEFAULTS["dust_usd"])
    # Configurable, but never unbounded: a missing or nonsensical config value
    # falls back to the module default rather than disabling the ceiling.
    max_queue = _positive_int(budget.get("max_frontier_queue"), MAX_FRONTIER_QUEUE)
    max_decisions = _positive_int(budget.get("max_decisions"), MAX_DECISIONS)
    max_ledger = _positive_int(budget.get("max_expanded_ledger"), MAX_EXPANDED_LEDGER)

    # Chains this API key is refused on, learned once and shared by every
    # wallet in the walk. The frontier stops on TIME, not on its lookup budget,
    # so a call spent re-confirming a permanent refusal is a wallet nobody
    # reaches.
    plan_refused: dict = {}

    # Wallets fully expanded on an earlier run. Without this the frontier
    # re-walked the target's direct recipients every single run, so the lookup
    # budget was consumed by hop 1 forever and the deeper queue never drained.
    done = {(w or "").lower() for w in (already_expanded or []) if w}
    # An ORDERED set: insertion order is the ledger's age record, and the cap
    # below evicts by it. A plain set would lose that, and `sorted()` on write
    # would convert "how old" into "how low the address is" — which is the
    # defect this ordering exists to prevent (see `expanded_ledger` below).
    explored = dict.fromkeys((w or "").lower()
                             for w in (already_expanded or []) if w)
    due_order = {row["wallet"]: i for i, row in enumerate(due)}
    for wallet in due_order:
        explored.pop(wallet, None)
    calls = 0
    added = []
    stopped_reason = None

    # Seed: resumed work first, then the target's direct recipients, then every
    # unexplored recipient of a wallet already expanded. All are drawn from
    # expandable edges only, so the frontier and build_graph agree on what
    # counts as a real transfer.
    walkable = _expandable_edges(edges, dust_usd)
    queue = []
    queue.extend((item["depth"], item["wallet"]) for item in due)
    queue.extend((int(item.get("depth", 1)), w)
                 for item in (resume or [])
                 if (w := (item.get("wallet") or "").lower()) and w != target)
    queue.extend((1, e["dst"]) for e in walkable if e["src"] == target)

    # The frontier is REBUILT from the edges every run, not merely resumed from
    # the persisted queue. Until 2026-10-13 a wallet at depth 2 or deeper could
    # enter the walk only through `frontier_queue`, written by the run that
    # expanded its parent; the parent then sat in the ledger for ever and
    # nothing ever re-queued its children. So the queue could only shrink, and
    # once it hit zero — truncation, a lost file, a schema migration, a cap
    # trimmed by hand — depth-2+ discovery was dead for good while every run
    # reported `ok`. Measured on production: the queue read 0 from at least
    # 2026-10-07 while the stored edges alone named 182 unexplored, non-service
    # recipients of explored wallets, $53.8M and $51.5M at the top. Here the
    # ledger says what is finished and the edges say what finished work leads
    # to; the persisted queue is now a cache of this, never the only copy.
    seeded_before = {w for _d, w in queue}
    definitive = {(a or "").lower() for a in (known_services or set())} - {target}
    for d, w in _ledger_children(walkable, target, done, refreshes, max_depth,
                                 service_parents=definitive):
        if w in services:
            continue
        queue.append((d, w))
        if w not in seeded_before:
            seeded_before.add(w)
            diag["frontier_reseeded"] += 1
    if diag["frontier_reseeded"]:
        print(f"[graph] frontier rebuilt from the edges: "
              f"{diag['frontier_reseeded']} unexplored recipient(s) of explored "
              f"wallets were not in the persisted queue")

    # Indexed ONCE for the walk's own priority calls. `_frontier_priority` over a
    # raw edge list is O(edges) per wallet; with the frontier rebuilt from the
    # edges a level can hold thousands of wallets against ~1.4M edges, which is
    # hours of work per run (measured 2026-10-13: an offline replay had not
    # finished its first level after 20 minutes). Edges found during this walk
    # are not in the index; they are ranked by the full index at the end.
    walk_index = EdgeIndex(walkable)

    diag["prepare_seconds"] = round(time.monotonic() - prepared_at, 1)
    started = time.monotonic()
    deadline = started + budget["time_budget_seconds"]
    print(f"[graph] frontier prepared in {diag['prepare_seconds']}s; "
          f"{len(queue)} queued entries before ranking", flush=True)

    expanded_now = set()
    try:
        passes = [(r["depth"], r["wallet"]) for r in due if r["depth"] <= max_depth]
        passes.extend((depth, None) for depth in range(1, max_depth + 1))
        for depth, refresh_wallet in passes:
            if (refresh_wallet
                    and time.monotonic() - started
                    > budget["time_budget_seconds"] * REFRESH_TIME_SHARE):
                # Refreshes run first and a lookup costs ~20-40 s across seven
                # chains, so ten of them can spend the whole walk before a
                # single NEW wallet is looked at — the first live run after the
                # frontier was rebuilt made 4 lookups, all refreshes, and left
                # 70,235 pending wallets untouched (2026-10-13). A due wallet
                # deferred here stays due and comes first next run.
                decide(refresh_wallet, depth, "deferred",
                       f"refresh share of the walk's time ({REFRESH_TIME_SHARE:.0%}) spent")
                continue
            level = [(d, w) for d, w in queue
                     if d == depth and w not in explored and w != target
                     and (w == refresh_wallet if refresh_wallet else w not in due_order)]
            if not level:
                continue
            added_before_pass = len(added)

            ranked = []
            for d, w in sorted(set(level)):
                if w in services:
                    decide(w, d, "suppressed", f"service address: {services[w]}")
                    explored[w] = None
                    if w in due_order:
                        # A service never takes a lookup, so its refresh must
                        # still be recorded or it stays due and blocks the slice
                        # for ever (the schedule skips services; this is the
                        # same rule at the other end of the pair).
                        record_refresh(refreshes, w, now_ts, d)
                    continue
                pr, prof = _frontier_priority(w, d, walk_index, now_ts)
                ranked.append((pr, w, d, prof))
            # Deterministic: address breaks priority ties so two runs over the
            # same data expand the same wallets in the same order.
            ranked.sort(key=lambda x: (due_order.get(x[1], len(due_order)), -x[0], x[1]))

            for pr, wallet, d, prof in ranked[:branching]:
                if calls >= max_calls:
                    stopped_reason = f"lookup budget ({max_calls}) exhausted"
                    decide(wallet, d, "deferred", stopped_reason, pr)
                    continue
                if time.monotonic() > deadline:
                    stopped_reason = (f"time budget "
                                      f"({budget['time_budget_seconds']}s) exhausted")
                    decide(wallet, d, "deferred", stopped_reason, pr)
                    continue
                calls += 1
                # One line per lookup, with the clock. A step that goes silent
                # for six minutes cannot be diagnosed, only guessed at: the
                # graph step failed on its cap four runs running having printed
                # nothing at all between the seed counts and the timeout, so
                # 369s against a 150s budget could not be attributed to
                # network, disk or local compute without bisecting by hand.
                # Costs one line per lookup and answers the question directly.
                print(f"[graph]   lookup {calls}/{max_calls} {wallet} "
                      f"depth {d} — {time.monotonic() - started:.1f}s elapsed",
                      flush=True)
                found = 0
                sweep_budget = CallBudget(
                    max_calls=sweep_calls,
                    seconds=lookup_seconds(deadline - time.monotonic()))
                try:
                    # Deliberately no price_lookup: this sweeps a FRONTIER
                    # candidate, not the target, and this job (transfer_graph's
                    # own 150s time_budget_seconds) runs inside the same
                    # trace.yml job as src/tracer.py's cluster sweep, which
                    # already spends part of that job's ~39s of slack pricing
                    # the target's own transfers -- the ones that can actually
                    # fire alert_fund_movement. Giving this lower-value sweep
                    # a second, independent CoinGecko budget would double that
                    # worst-case cost in the tightest-margin job in the
                    # system. Frontier majors stay price_unavailable (as they
                    # are today) and so stay out of _expandable_edges; if a
                    # frontier wallet is later confirmed and promoted to
                    # known_self_wallets, backfill's cluster sweep prices it
                    # properly. See docs/superpowers/price-source-report.md
                    # for the full arithmetic and the repricing-pass gap this
                    # leaves (out of scope here; recorded as a follow-up).
                    sweep = sweep_wallet(
                        wallet, sweep_chains, sweep_budget,
                        canonical=_canonical(load_config()),
                        cluster=False,
                        plan_refused=plan_refused,
                        protected=spam_ground_truth(load_config()),
                        par_contracts=_par_contracts())
                    # Only the files this run's sweeps wrote to; see
                    # files_touched_since for why not the whole substrate.
                    rows = records_for(wallet, paths=files_touched_since(
                        None, run_started_wall))
                except Exception as exc:
                    record_refresh(refreshes, wallet, now_ts, d, error=str(exc))
                    # One address failing must not abandon the rest of the walk.
                    # The wallet stays OUT of `explored` so it is retried next
                    # run rather than being recorded as finished.
                    diag["partial_failures"].append(
                        {"wallet": wallet, "depth": d, "error": str(exc)[:120],
                         "chains": list(all_chain_names)})
                    degrade(all_chain_names)
                    decide(wallet, d, "deferred", f"lookup failed: {str(exc)[:80]}", pr)
                    continue

                # sweep_wallet does not raise on degradation — probe_activity
                # and fetch_kind catch BudgetExhausted and return an error
                # string instead — so the except branch above cannot see it, and
                # discarding the return value made the branch that exists to
                # keep a wallet retryable unreachable for the failure that
                # actually happens. `sweep_budget` is built with the graph's
                # 150s time budget; at etherscan_get's 0.25s sleep plus round
                # trip that exhausts near 300 calls, well before the 720-call
                # ceiling, so a wallet whose sweep starts late gets some chains
                # read and the rest budget-exhausted. Marking it explored is
                # permanent — `explored` persists as expanded_ledger and is
                # re-seeded as `done` — and the diagnostics would read
                # "expanded, 0 new edge(s)", identical to a wallet that
                # genuinely has nothing.
                degraded = list((sweep or {}).get("degraded_sources") or [])
                status = (sweep or {}).get("status", "ok")
                unsupported = list((sweep or {}).get("unsupported_sources") or [])
                # A chain our API plan does not serve is a permanent, KNOWN gap,
                # not a failed read. Deferring the wallet over it waits for a
                # retry that can never succeed: measured on production
                # 2026-09-10/11, every run reported `failed` with 0 wallets
                # explored and 0 new edges, while arbitrum, ethereum and polygon
                # had been read successfully each time and were thrown away.
                # Recorded, never forgiven silently.
                uncovered(unsupported)
                # The chains this lookup actually READ. A sweep that reports no
                # per-chain result read nothing we can vouch for.
                read = [name for name in ((sweep or {}).get("chains") or {})
                        if name not in degraded and name not in unsupported]
                partial = None
                if degraded or status != "ok":
                    named = ", ".join(degraded) or "unknown chain(s)"
                    diag["partial_failures"].append(
                        {"wallet": wallet, "depth": d,
                         "error": f"sweep {status}: could not read {named}",
                         "chains": degraded,
                         "errors": _chain_errors(sweep, degraded)})
                    degrade(degraded)
                    if status != "ok" or not read:
                        record_refresh(refreshes, wallet, now_ts, d,
                                       error=f"sweep {status}")
                        decide(wallet, d, "deferred",
                               f"sweep {status}; could not read {named}", pr)
                        continue
                    # The same failure arriving the second way. Deferring a
                    # wallet because ONE chain failed threw away the chains that
                    # were read, kept its recipients out of the walk, and — when
                    # the failure was deterministic (2026-09-29: BSC and Monad
                    # budget-exhausted on every wallet) — deferred every wallet
                    # forever. What was read is kept and walked; the unread
                    # chains come back within the hour through the refresh
                    # schedule, and the run still reports them degraded.
                    partial = f"partial: could not read {named}"
                explored[wallet] = None
                record_refresh(refreshes, wallet, now_ts, d, error=partial)
                if wallet in due_order:
                    diag["refreshed_wallets"].append(wallet)
                expanded_now.add(wallet)
                diag["deepest_expanded"] = max(diag["deepest_expanded"], d)
                # The wallet just swept is a sender we observed; see
                # normalise_transfer_record for why an unpriced edge needs one.
                swept_now.add(wallet)
                for rec in rows:
                    e = normalise_transfer_record(rec, swept_now)
                    if not e or e["id"] in known_ids:
                        continue
                    known_ids.add(e["id"])
                    added.append(e)
                    edges.append(e)
                    found += 1
                    if (float(e.get("amount_usd", 0) or 0) < dust_usd
                            and e.get("discovery_source") != SRC_GAS_FUNDING):
                        continue  # poisoning dust is never worth a lookup
                    walkable.append(e)
                    if e["src"] == wallet and d + 1 <= max_depth:
                        queue.append((d + 1, e["dst"]))
                decide(wallet, d, "expanded",
                       f"{found} new edge(s); relay={prof['relay']['is_relay']} "
                       f"({prof['relay']['reason']})"
                       + (f"; {partial}" if partial else ""), pr)

            for pr, wallet, d, _p in ranked[branching:]:
                decide(wallet, d, "deferred",
                       f"beyond branching limit ({branching}) at depth {d}", pr)
            # A wallet that just turned into a high-fan-degree hub must be
            # suppressed before its recipients are walked, not after. Only when
            # this pass added edges: services depend on nothing else, and the
            # recount walks every edge (~1.5M) each time it runs.
            if len(added) != added_before_pass:
                services = detect_services(edges, {(a or "").lower()
                                                   for a in (known_services or set())},
                                           never_services=never_services)
    except Exception as exc:  # partial results must survive a mid-run failure
        diag["status"] = "failed"
        diag["error"] = str(exc)[:200]
        degrade(all_chain_names)
        print(f"[graph] frontier expansion FAILED after {calls} lookup(s): {exc}")

    # One entry per wallet at its SHALLOWEST outstanding depth. Keying on
    # (depth, wallet) counted a wallet reachable at two depths as two units of
    # remaining work, which both overstated `frontier_remaining` and re-queued
    # the same address twice.
    shallowest: dict[str, int] = {}
    for d, w in queue:
        if w in explored or w in due_order or w == target or w in services:
            continue
        if d > max_depth:
            continue
        if w not in shallowest or d < shallowest[w]:
            shallowest[w] = d

    # Rank the COMPLETE deduplicated frontier before the cap is applied, so what
    # survives truncation is the strongest chase target rather than whatever
    # sorted earliest by address. Ranking is affordable because the edge index
    # above makes it O(frontier) instead of O(frontier x edges).
    rank_index = EdgeIndex(walkable)
    scored = []
    for w, d in shallowest.items():
        pr, prof = _frontier_priority(w, d, rank_index, now_ts)
        scored.append((_frontier_rank_key(w, d, pr, prof), w, d, pr))
    scored.sort(key=lambda x: x[0])
    pending = [{"wallet": w, "depth": d, "priority": pr} for _k, w, d, pr in scored]

    diag["lookups"] = calls
    diag["new_edges"] = len(added)
    diag["wallets_expanded"] = sorted(expanded_now)
    diag["skipped_already_expanded"] = len(done)
    # Everything ever expanded, so the next run does not repeat finished work.
    # Kept NEWEST-LAST and trimmed from the front, so a full ledger forgets the
    # work finished longest ago. Sorting here instead — as this did until
    # 2026-09-12 — makes retention alphabetical: the live ledger saturated at
    # 2,000 entries topping out at `0x7bfa…` and every one of the nine wallets
    # expanded that run sorted above it, so all nine were dropped and re-walked
    # on the next run, and on every run after that. The frontier spent its
    # whole budget re-doing the upper half of the address space.
    historical = dict.fromkeys((w or "").lower() for w in (already_expanded or []) if w)
    for wallet in expanded_now:
        historical.pop(wallet, None)
    historical.update(explored)
    diag["expanded_ledger"] = list(historical)[-max_ledger:]
    diag["refresh_state"] = {w: refreshes[w] for w in diag["expanded_ledger"] if w in refreshes}
    diag["frontier_size"] = len(explored) + len(pending)
    # Eligible = deduplicated, in-depth, not already expanded, not a service.
    diag["frontier_eligible"] = len(pending)
    diag["frontier_remaining"] = len(pending)
    diag["frontier_queue"] = pending[:max_queue]
    diag["frontier_retained"] = len(diag["frontier_queue"])
    diag["frontier_cap"] = max_queue
    # Truncation has to be visible: silently dropping the tail of the queue
    # while still reporting the full remaining count makes lost work look done.
    # Until 2026-10-13 anything dropped here was dropped PERMANENTLY — a queued
    # wallet was known only because its parent had been expanded, and the
    # parent sat in the ledger never to be expanded again. The frontier is now
    # rebuilt from the edges on every run (`_ledger_children`), so a truncated
    # wallet comes back the moment the queue has room; the count still matters
    # because it says how far behind the walk is.
    diag["frontier_truncated"] = max(0, len(pending) - max_queue)
    # `decisions` is per-wallet-per-level and grows with the frontier, so it has
    # to be bounded too or raising the queue cap inflates the file indirectly.
    if len(diag["decisions"]) > max_decisions:
        diag["decisions_truncated"] = len(diag["decisions"]) - max_decisions
        diag["decisions"] = diag["decisions"][:max_decisions]
    else:
        diag["decisions_truncated"] = 0

    failures = len(diag["partial_failures"])
    if diag["status"] != "failed":
        if failures and not expanded_now:
            # Every attempted lookup failed: that is an outage, not a partial
            # result, and must not read as a successful-but-thin expansion.
            diag["status"] = "failed"
            diag["error"] = diag["partial_failures"][0]["error"]
            # Merge, not assign: the per-wallet handlers have already named the
            # chains that actually failed, and overwriting would discard them.
            degrade(all_chain_names)
        elif stopped_reason or pending or failures:
            if stopped_reason:
                diag["status"] = "budget_exhausted"
                diag["stopped_reason"] = stopped_reason
            elif failures:
                diag["status"] = "partial"
                # Not "re-queued" any more: a lookup that read some chains is
                # kept and its unread chains come back through the refresh
                # schedule; only a lookup that read nothing is re-queued.
                diag["stopped_reason"] = (
                    f"{failures} lookup(s) left chains unread; those are retried")
            else:
                diag["status"] = "partial"
                diag["stopped_reason"] = "frontier not fully drained"
        else:
            diag["status"] = "ok"
        diag["completed_at"] = utc_now()

    print(f"[graph] L1 expansion {diag['status']}: {calls} lookup(s) to depth "
          f"{diag['deepest_expanded']}, {len(added)} new edge(s), "
          f"{len(pending)} wallet(s) queued for next run")
    print(f"[graph] frontier: {diag['frontier_eligible']} eligible, "
          f"{diag['frontier_retained']} retained (cap {max_queue}), "
          f"{diag['frontier_truncated']} truncated — retained by chase priority")
    # NB: the expansion cursor is written by run_transfer_graph, not here.
    # Writing it from inside the traversal meant every unit test that called
    # expand_frontier mutated data/state/ in the working tree — a dry run must
    # never leave a production file behind.
    return edges, diag


# How long the frontier may go without moving before it is worth waking someone.
#
# Not a guess. This workflow's schedule is best-effort: measured over its last 73
# scheduled runs GitHub started it a median of 198 minutes apart, never under 99,
# up to 337 (5.6h). Twelve hours is roughly two consecutive worst-case gaps, set
# the same way heartbeat.STALE_AFTER_MINUTES was set above ITS observed maximum —
# tighter, and ordinary scheduling luck alone pages the operator.
STALL_HOURS = 12.0


def expansion_progress(expansion: dict | None, previous: dict | None) -> str | None:
    """When the frontier last actually moved, or None if it never has.

    Keyed on wallets expanded, NOT on status. `ok` requires the frontier to
    drain completely, which a graph with more work than budget never does — the
    healthy steady state here is `partial` with wallets explored and more
    queued. Reading liveness off the status would therefore report a permanent
    stall on a perfectly healthy walk, and `last_successful` (which does key on
    status) is kept only for the dashboard's "last complete pass" line.

    None means "never moved", never a stand-in timestamp: a stall clock started
    from an invented now reads healthy on exactly the run that first breaks.
    """
    if (expansion or {}).get("wallets_expanded"):
        return (expansion or {}).get("completed_at") or utc_now()
    if (previous or {}).get("last_expansion_at"):
        return previous["last_expansion_at"]
    # Cold start only. A graph written before this field existed carries no
    # clock, so a frontier already broken at deploy time would never start one
    # and this alert could never fire — the exact silence it exists to end.
    # `last_successful` timestamps a run that completed, which is a conservative
    # lower bound, and a real expansion always outranks it above.
    return (expansion or {}).get("last_successful") or (previous or {}).get("last_successful")


def stalled_hours(last_expansion_at: str | None, now_iso: str) -> float | None:
    """Hours since the frontier last moved. None when that cannot be read.

    Unknown is None rather than 0.0 or a large number: one would claim the
    frontier is fine and the other would alert on a fresh checkout, and both
    would be a reading we do not have.
    """
    try:
        then = datetime.fromisoformat(last_expansion_at)
        now = datetime.fromisoformat(now_iso)
    except (TypeError, ValueError):
        return None
    # A naive stamp from an older graph is UTC by construction (utc_now()).
    then = then if then.tzinfo else then.replace(tzinfo=UTC)
    now = now if now.tzinfo else now.replace(tzinfo=UTC)
    return (now - then).total_seconds() / 3600.0


def trim_edges_for_storage(graph: dict, cap: int = PERSISTED_EDGES_PER_NODE) -> dict:
    """A copy of `graph` holding only the edges worth storing. Pure.

    Keeps, per node, the `cap` most RECENT of its edges — newest-first is the
    order the dashboard shows — and drops any edge no node references at all.

    Two things are deliberately left ALONE, because they are facts rather than
    storage decisions: `edge_count` and each node's `totals.edge_count`. A
    reader asking "how many transfers were observed" must get the true answer,
    and only the list of edge DETAIL is abridged. That the abridgement happened
    is stated in the file — a truncated list that looks complete is rule 5, and
    this one would understate a wallet's activity, which is the direction that
    loses a migration.

    A node's stored `edge_ids` name only the edges that ARE stored (the true
    number stays in `totals.edge_count`, and `edge_ids_total` says how many
    ids there were). They used to be kept whole "as a fact", but an id whose
    edge is not in the file can be resolved by nobody — the dashboard maps ids
    through the stored edges and drops the rest — and the ids alone were
    53.9 MB of a 96 MB file on 2026-10-27 (299 nodes, up to hundreds of
    thousands of ids each). The file crossed 100 MiB on 2026-10-28 and every
    trace run lost its whole reading at the push for sixteen days.

    Never mutates the input: `fire_alerts` runs before the save and builds its
    alert bodies from the full in-memory graph.
    """
    by_id = {e.get("id"): e for e in graph.get("edges") or [] if isinstance(e, dict)}
    keep: dict[str, dict] = {}
    nodes: list[dict] = []
    truncated = False
    for node in graph.get("nodes") or []:
        ids = [i for i in (node.get("edge_ids") or []) if i in by_id]
        if len(ids) > cap:
            truncated = True
            # `or 0` rather than a bare key: an edge whose time could not be read
            # must not sort above every dated one.
            ids.sort(key=lambda i: by_id[i].get("ts") or 0, reverse=True)
            ids = ids[:cap]
        for i in ids:
            # Stored edges keep the text time readers of the file have always had.
            keep[i] = {**by_id[i], "timestamp": edge_time(by_id[i])}
        total = len(node.get("edge_ids") or [])
        nodes.append({**node, "edge_ids": ids, "edge_ids_total": total}
                     if len(ids) < total else node)
    if len(keep) < len(by_id):
        truncated = True
    return {**graph,
            "nodes": nodes,
            "edges": list(keep.values()),
            "edges_stored": len(keep),
            "edges_per_node_cap": cap,
            "edges_truncated": truncated}


def _read_previous_graph() -> dict:
    """Load the last saved graph, tolerating absence and a corrupt file.

    A truncated latest.json must degrade to "no history" rather than crash the
    run — losing the frontier is recoverable, losing the whole run is not.
    """
    path = DATA_DIR / "transfer_graph" / "latest.json"
    if not path.exists():
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        print(f"[graph] previous graph unreadable ({exc}) — starting from empty "
              f"history; frontier and delivered-alert state are reset")
        return {}


# One cached eth_getCode call per address, ever, persisted to
# data/labels/code_cache.json — but a first run over a wide graph would still
# be hundreds of calls inside a job that already spends its budget on
# expansion. Capped per run; the cache drains the backlog over a few runs and
# the steady-state cost is zero.
#
# The wall-clock ceiling is deliberately small. The trace workflow's job
# timeout is 600s and every budget inside it adds up: collection 150 +
# TRACE_BUDGET_SECONDS 240 + expansion 150 + this. At etherscan_get's 0.25s
# rate-limit sleep, 25 calls cost ~7s of sleeping, so 20s absorbs slow
# responses without meaningfully moving that total.
MAX_CODE_LOOKUPS_PER_RUN = 25
CODE_LOOKUP_SECONDS = 20


def label_contracts(edges: list[dict], known_services: set, config: dict,
                    dust_usd: float, cache=None) -> dict[str, str]:
    """Add every graph address that has bytecode to `known_services`.

    Enforces the binding constraint that an address with bytecode is not a
    person and can never be graded MIGRATION_CANDIDATE. Before this, the
    curated registry was the only tier that reached the running system:
    classify_address, infer_deposit_addresses, CodeCache and fetch_code had
    zero production call sites, so a fresh contract receiving the target's
    funds could still be graded a personal wallet.

    Scope: the destination of every expandable (non-dust, non-bridge) edge that
    is not already a known service. That is exactly the set build_graph can
    grade — a node only exists because value reached it — and it excludes the
    sub-dollar poisoning clones that make up most raw edges. Each address is
    checked on the chain its largest edge was observed on, because a contract
    at an address on one chain need not exist at the same address on another.

    A failed lookup returns None and marks nothing: absence of evidence is not
    evidence of an externally owned account. CodeCache does not cache it
    either, so a rate-limited run is retried rather than remembered wrong.
    """
    from src.chain.budget import CallBudget
    from src.chain.chains import enabled_chains
    from src.chain.client import fetch_code
    from src.chain.labels import CodeCache

    chains = {c["name"]: c for c in enabled_chains(config)}
    if not chains:
        return {}

    # Largest edge per candidate address decides which chain to ask on.
    best: dict[str, tuple[float, str]] = {}
    for e in _expandable_edges(edges, dust_usd):
        dst = (e.get("dst") or "").lower()
        if not dst or dst in known_services:
            continue
        usd = float(e.get("amount_usd", 0) or 0)
        chain = e.get("chain") or CHAIN_ARBITRUM
        if chain not in chains:
            continue
        if dst not in best or usd > best[dst][0]:
            best[dst] = (usd, chain)

    if not best:
        return {}

    budget = CallBudget(max_calls=MAX_CODE_LOOKUPS_PER_RUN,
                        seconds=CODE_LOOKUP_SECONDS)
    if cache is None:
        cache = CodeCache(DATA_DIR / "labels" / "code_cache.json",
                          lambda addr, chain: fetch_code(addr, chain, budget))

    found: dict[str, str] = {}
    # Highest value first: if the cap bites, the addresses closest to being
    # graded are the ones that got checked.
    for addr, (_usd, chain) in sorted(best.items(), key=lambda kv: -kv[1][0]):
        if cache.has_code(addr, chains[chain]) is True:
            known_services.add(addr)
            found[addr] = chain
    if found:
        print(f"[graph] {len(found)} address(es) have bytecode and are not "
              f"people: {sorted(found)[:3]}{'...' if len(found) > 3 else ''}")
    return found


def fan_verdicts(fan_services: dict, readings: dict) -> tuple[dict, set]:
    """Judge fan-detected services against whole-chain activity. Pure.

    `fan_services` maps address -> the fan reason detect_services gave.
    `readings` maps address -> an activity reading (or None when unavailable).

    Returns (busy, persons): `busy` carries the measured reason for addresses
    the chain confirms are shared infrastructure; `persons` are quiet EOAs the
    fan rule must not mark. An address with no reading keeps the fan verdict
    — unmeasured is not evidence of a person, and traversal stays conservative.
    """
    from src.chain.activity import is_busy

    busy: dict[str, str] = {}
    persons: set = set()
    for addr in (fan_services or {}):
        reading = readings.get(addr)
        verdict = is_busy(reading)
        if verdict is None:
            continue
        if verdict:
            busy[addr] = (f"global activity: {int(reading.get('txs') or 0):,} txs, "
                          f"{int(reading.get('token_transfers') or 0):,} token transfers")
        elif not reading.get("is_contract"):
            persons.add(addr)
    return busy, persons


# Whole-chain activity readings per run. Cached forever once taken, so the
# backlog drains over a few runs and the steady state costs nothing.
ACTIVITY_LOOKUPS_PER_RUN = 30

# ...and a WALL CLOCK bound on them, which is what was missing. One reading is
# two HTTP requests at a 30s timeout, so 30 lookups is up to half an hour in a
# step that takes 64-202s when Blockscout is healthy. Measured 2026-09-12: this
# phase blew a 15-minute JOB ceiling and then a 6-minute STEP cap on
# consecutive runs, and a killed step takes the graph, roster, accounting,
# dormancy, identity and agents with it. An address left unmeasured is already
# a first-class state here — it is never treated as quiet — so stopping early
# is safe in the right direction, and the backlog drains next run.
ACTIVITY_SECONDS_PER_RUN = 120.0


def persons_on_record() -> set:
    """Addresses already measured as quiet EOAs, from the activity cache."""
    from src.chain.activity import ActivityCache, is_busy
    try:
        cache = ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                              max_lookups=0)
    except Exception:                                 # noqa: BLE001
        return set()
    out: set = set()
    for key, reading in (cache._table or {}).items():
        if is_busy(reading) is False and not reading.get("is_contract"):
            out.add(key.split(":", 1)[-1].lower())
    return out


def busy_on_record() -> dict:
    """Addresses already measured as globally busy -> the measured reason.

    Fan degree only sees our substrate, so an exchange hot wallet the target
    used twice never trips it — measured 2026-09-10, three unlabelled EOAs
    with 0.8M–2.8M transactions each graded OPERATIONAL_COUNTERPARTY. A busy
    reading is a service verdict whatever the substrate shows.
    """
    from src.chain.activity import ActivityCache, is_busy
    try:
        cache = ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                              max_lookups=0)
    except Exception:                                 # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    for key, reading in (cache._table or {}).items():
        if is_busy(reading):
            addr = key.split(":", 1)[-1].lower()
            out[addr] = (f"global activity: {int(reading.get('txs') or 0):,} txs, "
                         f"{int(reading.get('token_transfers') or 0):,} token transfers"
                         + (f" ({reading['name']})" if reading.get("name") else ""))
    return out


def cached_contracts() -> set:
    """Addresses the code cache has seen bytecode at, on any chain. No calls."""
    try:
        table = json.loads((DATA_DIR / "labels" / "code_cache.json").read_text())
    except (OSError, ValueError):
        return set()
    return {key.split(":", 1)[-1].lower() for key, has in (table or {}).items() if has is True}


def walk_services(known_services: set, config: dict) -> set:
    """What the frontier walk must never sweep, refresh, or walk through.

    Everything already known, plus every address MEASURED busy and every address
    with cached bytecode - both read from caches, so it costs nothing. Until
    2026-12-08 these were merged into the services set only after the walk, so
    the walk kept re-sweeping them: the substrate grew from 6.23M records to
    17.8M, 67% of it held only because a definitive service had been swept.
    His own wallets are never services, whatever a reading says.
    """
    cluster = {(config.get("target_wallet") or "").lower()}
    cluster |= {(w or "").lower() for w in config.get("known_self_wallets") or []}
    out = {(a or "").lower() for a in known_services or ()}
    out |= set(busy_on_record()) | cached_contracts()
    return out - cluster - {""}


# Addresses measured per run beyond the fan-flagged ones, ranked by the value
# they move with the cluster. Cached forever, so the backlog drains in a few
# runs and the steady state costs nothing.
VALUE_READINGS_PER_RUN = 12


def _chain_errors(sweep: dict | None, chains: list[str]) -> dict[str, str]:
    """What each unread chain answered, short: a rate limit, a spent budget and
    an outage look identical as a list of chain names (2026-12-11)."""
    out = {}
    for name in chains:
        result = ((sweep or {}).get("chains") or {}).get(name) or {}
        kinds = {k: v for k, v in (result.get("errors_by_kind") or {}).items() if v}
        text = "; ".join(f"{k}: {v}" for k, v in kinds.items()) or str(result.get("error") or "")
        # Committed to a public repo: never the key a failed URL carried.
        out[name] = redact_secrets(text)[:160] or "no error recorded"
    return out


def value_ranked_unmeasured(edges: list[dict], known_services: set,
                            already: dict, cache=None, skip=None) -> list[str]:
    """The highest-value addresses nobody has measured yet. Pure given `cache`.

    A reading is taken once per address, ever, so this only has to pick the
    ones whose answer would change a tier soonest — and value moved with the
    cluster is exactly that ordering.
    """
    from src.chain.activity import ActivityCache

    if cache is None:
        try:
            cache = ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                                  max_lookups=0)
        except Exception:                             # noqa: BLE001
            return []
    seen = set(getattr(cache, "_table", {}) or {})
    measured = {key.split(":", 1)[-1].lower() for key in seen}
    # The target is on every edge and is never a service.
    measured |= {(a or "").lower() for a in (skip or set())}

    totals: dict[str, float] = {}
    for e in edges:
        if e.get("bridge_event") or e.get("inferred"):
            continue
        usd = float(e.get("amount_usd") or 0)
        if usd <= 0:
            continue
        for side in ("src", "dst"):
            a = (e.get(side) or "").lower()
            if a and a not in known_services and a not in already and a not in measured:
                totals[a] = totals.get(a, 0.0) + usd
    return sorted(totals, key=lambda a: -totals[a])[:VALUE_READINGS_PER_RUN]


def _activity_order(fan, best, cache, slot, valuable=()):
    """Interleave readers so one refusing host cannot monopolise the budget.

    Rotate the starting address each half-hour even when every lookup fails.
    Cached and unsupported entries have no network cost. Keep them out of
    the rotation so they cannot absorb a turn.
    """
    due = {}
    priority = set(valuable)
    needs_lookup = getattr(cache, "needs_lookup", None)
    for addr in fan:
        if addr not in best:
            continue
        chain = best[addr][1]
        if needs_lookup and not needs_lookup(addr, chain):
            yield addr
        else:
            due.setdefault((chain, addr in priority), []).append(addr)
    queues = []
    for _, wallets in sorted(due.items()):
        wallets.sort()
        # Move about a batch each run, with a one-place shift on a
        # completed cycle so a slow endpoint cannot hide a fixed suffix.
        stride = max(1, ACTIVITY_LOOKUPS_PER_RUN // len(due))
        wraps, offset = divmod(slot * stride, len(wallets))
        start = (offset + wraps) % len(wallets)
        queues.append(iter(wallets[start:] + wallets[:start]))
    if queues:
        start = slot % len(queues)
        queues = queues[start:] + queues[:start]
    while queues:
        remaining = []
        for queue in queues:
            addr = next(queue, None)
            if addr is not None:
                yield addr
                remaining.append(queue)
        queues = remaining


def verify_fan_services(edges: list[dict], known_services: set, cfg: dict,
                        cache=None, skip=None, stats=None) -> tuple[dict, set]:
    """Measure every fan-detected service against the chain it was seen on.

    Returns (busy, persons). `busy` also carries every address already on
    record as globally busy, fan-flagged or not.
    """
    from src.chain.activity import ActivityCache
    from src.chain.chains import enabled_chains

    on_record = busy_on_record()
    fan = {a: r for a, r in detect_services(
        edges, known_services, fanout=cfg["service_fanout"],
        fanin=cfg["service_fanin"]).items() if a not in known_services}

    # Fan degree is not the only way to be infrastructure. An exchange address
    # the cluster used a handful of times never trips it, so it was never
    # measured and stayed a lead: `0xd7a827fb…` sat at POSSIBLE while carrying
    # 590,571 transactions on Arbitrum, and it is the address that funded the
    # watched wallet with $43.1M. Whoever moves the most value through this
    # graph is worth one reading each, ranked, bounded, and cached forever.
    valuable = value_ranked_unmeasured(edges, known_services, fan, cache, skip=skip)
    fan.update(dict.fromkeys(valuable, "high value moved with the cluster"))
    if not fan:
        return on_record, persons_on_record()

    chains = {c["name"] for c in enabled_chains(load_config())}
    # The chain each address moved the most value on decides where to ask.
    best: dict[str, tuple[float, str]] = {}
    for e in edges:
        if e.get("bridge_event") or e.get("inferred"):
            continue
        chain = e.get("chain") or CHAIN_ARBITRUM
        if chain not in chains:
            continue
        usd = float(e.get("amount_usd", 0) or 0)
        for side in ("src", "dst"):
            a = (e.get(side) or "").lower()
            if a in fan and (a not in best or usd > best[a][0]):
                best[a] = (usd, chain)

    cache = cache or ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                                   max_lookups=ACTIVITY_LOOKUPS_PER_RUN,
                                   seconds=ACTIVITY_SECONDS_PER_RUN)
    order = _activity_order(fan, best, cache, int(time.time() // 1800), valuable)
    readings = {a: cache.get(a, best[a][1]) for a in order}
    busy, persons = fan_verdicts(fan, readings)
    unmeasured = [a for a in fan if readings.get(a) is None]
    if stats is not None:
        # What this run could and could not measure. A reader that refuses
        # every request looks, from the verdicts alone, like a run with nothing
        # new to measure; feed health reads these counts (2026-12-08).
        stats.update(asked=len(readings),
                     measured=sum(1 for r in readings.values() if r is not None),
                     unmeasured=len(unmeasured),
                     lookups=int(getattr(cache, "lookups", 0) or 0),
                     failed=int(getattr(cache, "failed", 0) or 0),
                     failed_sample=list(getattr(cache, "failed_keys", None) or [])[:12],
                     partial=int(getattr(cache, "partial", 0) or 0),
                     partial_sample=list(getattr(cache, "partial_keys", None) or [])[:12],
                     out_of_time=bool(getattr(cache, "out_of_time", False)))
    if busy:
        print(f"[graph] {len(busy)} fan-detected address(es) confirmed busy on-chain")
    if persons:
        print(f"[graph] {len(persons)} fan-detected address(es) are quiet EOAs — "
              f"people, not services: {sorted(persons)[:3]}")
    if unmeasured:
        print(f"[graph] {len(unmeasured)} fan-detected address(es) still unmeasured "
              f"— kept as services until the chain says otherwise")
    return {**on_record, **busy}, persons | persons_on_record()


def _peak_rss_mb() -> float | None:
    """Peak resident memory of this process, where the platform can say (Linux
    runners). The graph died of memory on every trace run from 2026-10-19 and
    no line in the log said so; now each phase reports it."""
    try:
        import resource
    except ImportError:
        return None
    try:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except (OSError, ValueError, AttributeError):
        return None


def _phase(name: str):
    """Time one phase of the graph run and say so, however it ends.

    The graph step runs expansion, bytecode labelling, whole-chain activity
    verification and deposit inference; three of the four make external calls
    under separate budgets. When it hit trace.yml's 6-minute cap four runs
    running there was no line to say which of them had the time, so a budget
    overrun was indistinguishable from a hang. `finally` rather than a plain
    exit because the phase most likely to be killed is the slow one.

    Substrate linkage was added to this list on 2026-09-16, having been left
    out because it makes no external calls — and it was then the phase that
    failed the step, at 344-472s of a 600s cap while the four measured phases
    together cost ~130s. For eight minutes the log said nothing at all, which
    is the exact condition this helper exists to prevent; the original scoping
    rule quietly assumed slow means network. **Time a phase because it can be
    slow, not because it can block.**
    """
    @contextmanager
    def _timed():
        start = time.monotonic()
        print(f"[graph] -> {name}", flush=True)
        try:
            yield
        finally:
            peak = _peak_rss_mb()
            print(f"[graph] <- {name} [{time.monotonic() - start:.1f}s]"
                  + (f" peak rss {peak:,.0f} MB" if peak else ""), flush=True)
    return _timed()


def run_transfer_graph(expand: bool = True) -> dict:
    """Full pipeline: gather edges, traverse, score, persist, alert."""
    config = load_config()
    target = config["target_wallet"].lower()
    cfg = {**DEFAULTS, **(config.get("transfer_graph") or {})}

    known_services = {a.lower() for a in config.get("excluded_addresses", [])}
    known_services.add(config["hl_bridge_contract"].lower())
    known_services.add(config["usdc_contract_arbitrum"].lower())
    known_services |= {a.lower() for a in config.get("known_service_addresses", [])}

    from src.chain.labels import load_registry, service_addresses
    known_services |= service_addresses(load_registry(DATA_DIR / "labels" / "entities.json"))

    # detect_services counts degrees among edges we have already collected, so an
    # address reads as infrastructure only after it has been swept. The target's
    # HL-native counterparties are exactly the population where that fails: money
    # arrives from an exchange we never swept, and it grades as a wallet.
    #
    # Live case: 0x6b9e7731... sent the target ~$45M over five weeks and graded
    # OPERATIONAL_COUNTERPARTY at 35%. Its own ledger shows 583 destinations and
    # no trades. One free HL call per address settles it, and costs no Etherscan
    # budget. Probes that fail are reported, never treated as "ordinary wallet".
    hl_services = _hl_native_services(known_services, cfg)
    known_services |= set(hl_services)

    # Loaded ONCE, before expansion, and migrated to the current schema: it
    # carries the unfinished frontier, the ledger of finished expansions and the
    # delivered-alert state that the whole run depends on.
    previous_graph = migrate_graph(_read_previous_graph())

    edges = collect_known_edges()
    print(f"[graph] {len(edges)} edge(s) from local data")
    if expand:
        prev_expansion = ((previous_graph.get("health") or {})
                          .get("expansion") or {})
        resume = prev_expansion.get("frontier_queue") or []
        already = prev_expansion.get("expanded_ledger") or []
        if resume:
            print(f"[graph] resuming {len(resume)} wallet(s) queued by the "
                  f"previous run")
        if already:
            print(f"[graph] {len(already)} wallet(s) already expanded on an "
                  f"earlier run — not repeating")
        with _phase("frontier expansion"):
            edges, expansion = expand_frontier(
                edges, target, cfg, resume=resume,
                known_services=walk_services(known_services, config),
                already_expanded=already,
                never_services=persons_on_record(),
                refresh_state=prev_expansion.get("refresh_state") or {})
        write_cursor("transfer_graph_last_expansion_ms", now_ms())
    else:
        from src.chain.chains import enabled_chains
        expansion = {"status": "disabled",
                     "degraded_sources": [c["name"] for c in enabled_chains(config)],
                     "attempted_at": utc_now()}
    # After expansion, before grading: build_graph is where a node is classified,
    # so this is where "an address with bytecode can never be graded
    # MIGRATION_CANDIDATE" has to be true. Running it here also covers the
    # addresses expansion just discovered, which a pre-expansion pass would miss
    # for a whole run.
    try:
        with _phase("bytecode labelling"):
            label_contracts(edges, known_services, config, cfg["dust_usd"])
    except Exception as exc:  # noqa: BLE001 - labelling must never break the graph
        print(f"[graph] bytecode labelling failed: {type(exc).__name__}: {exc}")

    # Whole-chain activity decides what fan degree may not: an address our
    # substrate shows as a hub is a service only if the chain agrees it is
    # busy, and a quiet EOA is a person however many protocols it touches.
    never_services: set = set()
    activity_stats: dict = {}
    expansion["activity_readings"] = activity_stats
    try:
        with _phase("whole-chain activity verification"):
            busy_reasons, never_services = verify_fan_services(
                edges, known_services, cfg, skip={target}, stats=activity_stats)
        known_services |= set(busy_reasons)
        hl_services.update(busy_reasons)
    except Exception as exc:  # noqa: BLE001 - verification must never break the graph
        print(f"[graph] activity verification failed: {type(exc).__name__}: {exc}")

    # Exchange deposit addresses inferred from behaviour: receive, then forward
    # nearly everything to a known hot wallet. Specified and implemented long
    # ago, never called. They stop traversal (money entering an exchange cannot
    # be followed) and are the destinations whose co-senders share an account.
    try:
        from src.chain.labels import infer_deposit_addresses
        # Named hot wallets plus every address measured busy on the whole
        # chain: an exchange's sweep contracts are rarely labelled, and a
        # deposit address forwarding into one is the same signature.
        hot = service_addresses(load_registry(DATA_DIR / "labels" / "entities.json"),
                                categories={"cex_hot"}) | set(busy_on_record())
        with _phase("deposit-address inference"):
            inferred_deposits = infer_deposit_addresses(edges, hot)
        for addr, info in inferred_deposits.items():
            if addr not in known_services:
                known_services.add(addr)
                hl_services[addr] = (f"inferred exchange deposit address: forwards "
                                     f"{info.get('forward_ratio', 0):.0%} to "
                                     f"{str(info.get('forwarded_to'))[:12]}...")
        atomic_write_json(DATA_DIR / "labels" / "inferred_deposits.json", {
            "computed_at": utc_now(), "count": len(inferred_deposits),
            "addresses": inferred_deposits})
        if inferred_deposits:
            print(f"[graph] {len(inferred_deposits)} inferred exchange deposit address(es)")
    except Exception as exc:  # noqa: BLE001
        print(f"[graph] deposit-address inference failed: {type(exc).__name__}: {exc}")

    # Carry the previous successful expansion forward so the dashboard can show
    # "last successful L1 expansion" even on a run where it was skipped.
    prev_health = (previous_graph.get("health") or {}).get("expansion") or {}
    if expansion.get("status") == "ok":
        expansion["last_successful"] = expansion.get("completed_at")
    elif prev_health.get("status") == "ok":
        expansion["last_successful"] = prev_health.get("completed_at")
    elif prev_health.get("last_successful"):
        expansion["last_successful"] = prev_health["last_successful"]

    # When the frontier last actually MOVED, which is not the same question as
    # when it last completed. Discovery is the only vector that can reach an
    # address nobody has seen, and when it dies the graph keeps rebuilding from
    # known edges — so nothing else in the system looks any different.
    expansion["last_expansion_at"] = expansion_progress(expansion, prev_health)
    stalled = stalled_hours(expansion.get("last_expansion_at"), utc_now())
    if stalled is not None and stalled >= STALL_HOURS:
        queue = expansion.get("frontier_queue") or prev_health.get("frontier_queue") or []
        try:
            from src.alerts import alert_discovery_stalled
            alert_discovery_stalled(
                hours=stalled,
                last_expansion_at=expansion.get("last_expansion_at"),
                status=expansion.get("status"),
                error=expansion.get("error") or prev_health.get("error"),
                queued=int(expansion.get("frontier_remaining")
                           or prev_health.get("frontier_remaining") or len(queue)),
                top_queued=(queue[0] or {}).get("wallet") if queue else None)
        except Exception as exc:  # noqa: BLE001 — a diagnostic must never kill the run
            print(f"[graph] could not raise the discovery-stall alert: "
                  f"{type(exc).__name__}: {exc}")
    # A run that did not expand must not erase what earlier runs finished.
    if expansion.get("status") in ("disabled", "skipped_no_api_key"):
        expansion["expanded_ledger"] = prev_health.get("expanded_ledger") or []
        expansion["frontier_queue"] = prev_health.get("frontier_queue") or []
        expansion.setdefault("refresh_state", prev_health.get("refresh_state") or {})

    correlations = _load_correlations()
    # Correlation-derived nodes. Without these a wallet re-linked across a CEX
    # gap never enters the graph at all, so its correlation evidence and its
    # behavioural score can never meet — which is the exact case the correlator
    # was built for. Appended after collect_known_edges so an observed transfer
    # always wins the dedupe on a shared id.
    inferred = correlation_edges(target, correlations)

    # Wallets the target paid the first gas for. Read from the same permanent
    # first-funder cache the linkage pass uses, so one bounded set of lookups
    # feeds both vectors.
    from src.linkage import load_first_funders
    gas = gas_funding_edges(target, load_first_funders())
    if gas:
        edges = edges + gas
        print(f"[graph] {len(gas)} wallet(s) first funded by the target")

    if inferred:
        edges = edges + inferred
        print(f"[graph] {len(inferred)} correlation-derived node(s) admitted "
              f"(inferred, never traversed)")

    # Scanner-stored linkage covers leaderboard candidates only; the substrate
    # pass adds the graph's own wallets for free. Scanner evidence wins on a
    # clash: it is the only source that can establish a first funder, which
    # needs a live lookup the substrate pass deliberately does not make.
    with _phase("substrate linkage"):
        linkage_evidence = _substrate_linkage(target, edges, config)
        scanner_linkage = _load_linkage_evidence()
        linkage_evidence.update(scanner_linkage)
    if linkage_evidence:
        print(f"[graph] linkage evidence for {len(linkage_evidence)} wallet(s) "
              f"({len(scanner_linkage)} from the scanner)")

    behavioural, hl_active = _load_behavioural_scores()
    graph = build_graph(
        edges, target,
        known_services=known_services,
        service_reasons=hl_services,
        # The Hyperliquid bridge: money going in is entering the arena the
        # target trades in, so forwarding there is not an exit.
        not_exits={config["hl_bridge_contract"].lower()},
        behavioural=behavioural,
        hl_active=hl_active,
        linkage=linkage_evidence,
        correlations=correlations,
        max_depth=cfg["max_depth"],
        max_nodes=cfg["max_nodes"],
        dust_usd=cfg["dust_usd"],
        expansion=expansion,
        never_services=never_services,
        self_wallets=set(config.get("known_self_wallets") or []),
    )

    previous = previous_graph or None
    annotate_changes(graph, previous)

    alerts = select_alerts(graph, previous)
    if alerts:
        sent, undelivered, withheld = fire_alerts(graph, alerts)
    else:
        sent, undelivered, withheld = 0, [], 0
    advance_alert_state(graph, previous, alerts, undelivered)
    graph["alerts_fired"] = sent
    # Disposed of without being sent: routed to no channel at their severity.
    # Kept separate from `alerts_fired` so neither number has to be read as
    # the other.
    graph["alerts_withheld"] = withheld
    graph["pending_alerts"] = len(alerts)
    # Persisted so the next run re-selects these. Without it the saved graph
    # advances as though the alert had been delivered, select_alerts sees no
    # change, and the discovery is silently dropped forever — which is exactly
    # what happened to a MIGRATION_CANDIDATE after an SMTP auth failure.
    graph["undelivered_alerts"] = undelivered
    if undelivered:
        print(f"[graph] {len(undelivered)} alert(s) undelivered and queued for retry")

    # Trimmed at the SAVE only: every consumer above this line — `fire_alerts`
    # in particular — has already read the complete in-memory graph.
    save_latest(str(DATA_DIR / "transfer_graph"), trim_edges_for_storage(graph))

    by_class: dict[str, int] = {}
    for n in graph["nodes"]:
        by_class[n["classification"]] = by_class.get(n["classification"], 0) + 1
    print(f"[graph] {graph['node_count']} node(s), {graph['edge_count']} edge(s), "
          f"{graph['service_count']} service(s), depth {graph['max_depth_reached']}")
    for cls in sorted(by_class, key=lambda c: -CLASS_ORDER[c]):
        print(f"[graph]   {cls}: {by_class[cls]}")
    if alerts:
        # Never say "sent" for a delivery that failed. The old
        # "0/4 discovery alert(s) sent" read as a send having happened, when in
        # fact nothing left the process and four alerts were sitting in the
        # retry queue.
        attempted = len(alerts)
        delivered = graph["alerts_fired"]
        failed = len(graph["undelivered_alerts"])
        print(f"[graph] alerts: {attempted} attempted, {delivered} delivered, "
              f"{graph['alerts_withheld']} withheld (INFO, not routed), "
              f"{failed} failed, {len(graph['undelivered_alerts'])} queued for retry")
    return graph


def main():
    run_transfer_graph()


if __name__ == "__main__":
    main()
