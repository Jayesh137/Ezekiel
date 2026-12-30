# src/gcr_wallets.py
"""Watch the addresses that GCR's own words led to, and GCR's Hyperliquid accounts.

Everything else in the GCR material is STYLE: it compares trading habits and can
only ever nudge the operator's 55-75% prior. This is the one part that is FLOW.
An address either transacts with the tracked wallet or it does not, and that
question has an answer rather than a verdict.

The chain, each step read from the chain rather than from an article:

    img163  GCR, 2021-08-27, with a truncated opensea.io/assets/0xabefb... link:
            "Sold my SAD DOGE [KABOSU] NFT for 2 million USDC. Purchase price
             was 15 ETH in June. Hope this nice doggo finds a comfortable home
             to rest with @TwoDollaHotDoge"
    ->      0xabefb... is Zora: Media; the token is 3372
    ->      every Transfer of token 3372, in order
    ->      0x246eA68F... won it in June for 15.6558675 ETH and sold it on
            2021-08-27 for exactly 2,000,000 USDC to the under-bidder

Four public claims -- purchase month, purchase price, sale price, buyer -- land
on one address. That is the confirmation; no single claim would have been enough.

**GCR runs Hyperliquid accounts (found 2026-12-12; this module said otherwise
until then).** 0x398d2824... took $1.0M from the confirmed wallet and registered
ezekielx.eth itself on 2022-03-26 ("Ezekiel X" is GCR's X display name). It and
a sibling consolidated 363 ETH into a Kraken deposit address on 2025-01-19 — and
seven more wallets paid that same deposit address through 2025-11, three of
them Hyperliquid accounts: 0xffbd3e51... (peak $51.4M, $5.86B volume,
2025-07..2026-03), 0x54d796f9... and 0x317fc9cc... (the last two sent 1,111 and
2,222 test amounts before their large sends, GCR's habit across all his
exchange accounts). Two more were reached through his second Binance deposit
address. A CEX deposit address belongs to one account: these are GCR's.

**None of them touches the target.** Over the whole token history on Ethereum
and Arbitrum, 23 GCR-side wallets and 13 wallets of the target's world share no
transfer and no counterparty that is not a contract, a busy service or a spam
airdrop; no deposit address; none of GCR's 40 Hyperliquid agents. And the
habits differ: GCR's wallets send repdigit test amounts (111, 1,111, 2,222) on
L1 and on Hyperliquid, the target's world never once in 4,439 sends (it tests
with 1,000, 5,000 and 10,000). Measured, in data/labels/gcr_addresses.json
("hyperliquid_operation").

So this is still a tripwire: it pages the day any of it moves toward the target,
a known GCR account acts on Hyperliquid again after its recorded baseline, a GCR
address deposits through Bridge2, or a NEW wallet pays one of GCR's exchange
deposit addresses and turns out to be a Hyperliquid account — the reading that
found three of these accounts by hand.

Pure: the network lives in scripts/check_gcr_wallets.py.
"""

import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils import DATA_DIR, save_latest

LABELS_PATH = DATA_DIR / "labels" / "gcr_addresses.json"
WATCH_DIR = DATA_DIR / "gcr_wallets"

# Tiers whose appearance anywhere near the target is worth waking someone for.
#
# A payment to a labelled exchange destination can start an inquiry.
# A broker, third-party payer or customer can also use that destination.
#
# 'lead' is included too. These are weaker attributions and the alert says so,
# but the cost of watching four more addresses is a few API calls, while the
# cost of not watching the one he actually reuses is the whole project. The tier
# travels with every hit so a human can weigh it.
ACTIONABLE_TIERS = {"confirmed", "linked", "exchange_deposit", "lead"}
HL_ROLES = frozenset(("user", "subAccount", "agent", "vault", "missing"))

# Hyperliquid deposits arrive through this Arbitrum contract. Its depositors are
# read from the Bridge2 deposit pool funding provenance owns
# (data/provenance/bridge_deposits.json: complete, 30 days, >= $10K), because
# the per-address Blockscout read this module used answered 403 for every
# address from 2026-10-06 (arbitrum.blockscout.com sits behind Cloudflare), so
# the bridge half of the tripwire was blind for two months while reading
# "unknown" in a file nobody looked at.
HL_BRIDGE = "0x2df1c51e09aecf9cacb7bc98cb1742757f163df7"

# The pool is rewritten by every trace run; older than this, it is not a reading.
POOL_MAX_AGE_HOURS = 48

# A sender to one of GCR's exchange deposit addresses counts once it has moved
# this much measured value there. Poisoning is $0 or a forged token (unvalued);
# GCR's own test sends start at 111. Native ETH is counted in ETH, never turned
# into a guessed dollar figure (rule 11): his two 2025-01-19 consolidations
# were 197 and 166.2 ETH, which a stablecoin-only reading would not see. The
# ETH bar is the dollar bar at ~$4,000 ETH; the exchange's own gas top-ups to
# the address are ~0.0002 ETH.
MIN_SHARER_USD = 100.0
MIN_SHARER_ETH = 0.025

# Ledger rows that are the account acting. An airdrop (spotGenesis) or a
# transfer someone else sent it is not: 0x398d2824... holds unsolicited inbound
# spotTransfers and has never traded.
OWN_LEDGER_TYPES = {
    "deposit", "withdraw", "accountClassTransfer", "vaultCreate", "vaultDeposit",
    "vaultWithdraw", "subAccountTransfer", "cStakingTransfer", "liquidation",
    "rewardsClaim",
}


def load_addresses(path: Path | None = None) -> dict:
    try:
        with open(path or LABELS_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def watched(data: dict | None = None, tiers: set | None = None) -> dict:
    """Address -> record, for the tiers worth acting on."""
    data = data if data is not None else load_addresses()
    tiers = tiers if tiers is not None else ACTIONABLE_TIERS
    return {a.lower(): rec
            for a, rec in (data.get("addresses") or {}).items()
            if rec.get("tier") in tiers}


def infrastructure(data: dict | None = None) -> set:
    """Addresses explicitly recorded as shared infrastructure.

    Two of these — Binance hot wallets — ARE counterparties of the target, and
    matching on them would manufacture a link out of nothing. Kept as data so
    the exclusion is auditable rather than a magic list in code.
    """
    data = data if data is not None else load_addresses()
    return {a.lower() for a in (data.get("not_gcr") or {}) if a.startswith("0x")}


def deposit_addresses(data: dict | None = None, venue: str = "l1") -> dict:
    """GCR's exchange deposit addresses on one venue (address -> record):
    "l1" (Ethereum/Arbitrum, read through Etherscan) or "hyperliquid" (an
    exchange's deposit address on HyperCore, read from its own ledger)."""
    return {a: rec for a, rec in watched(data).items()
            if rec.get("tier") == "exchange_deposit"
            and (rec.get("venue") or "l1") == venue}


def check_against_graph(graph_addresses, data: dict | None = None) -> list[dict]:
    """Which watched addresses appear in the target's graph.

    `graph_addresses` is any iterable of addresses the target has touched.
    Infrastructure is removed first — a shared Binance hot wallet is not a link.
    """
    data = data if data is not None else load_addresses()
    infra = infrastructure(data)
    seen = {str(a).lower() for a in (graph_addresses or [])} - infra
    return [{"address": a, "tier": rec.get("tier"), "role": rec.get("role"),
             "why": "appears in the target's transfer graph"}
            for a, rec in watched(data).items() if a in seen]


def own_activity_ms(fills, ledger, address: str, actions=None) -> int | None:
    """When the account last ACTED on Hyperliquid, in ms, or None if never.

    A trade (never the venue's own dust conversion); a ledger row it caused —
    a deposit, a withdrawal, a class transfer, a vault or sub-account move, a
    liquidation of a position it held, or a send it signed; or an L1 action it
    signed, from the explorer (`actions`: its `userDetails` rows), failed ones
    included, because an attempt is the account acting. An airdrop, a transfer
    someone else sent it, or a validator's vote on its deposit is not.

    The actions matter: GCR's accounts approved frontend agents on 2026-08-17
    (two of them two minutes apart), 08-30, 09-09 and 09-19, and one tried a
    UBTC send on 2026-11-15 — months after their last fill or ledger row.
    """
    address = (address or "").lower()
    times = [int(tx["time"]) for tx in actions or []
             if isinstance(tx, dict) and str(tx.get("user") or "").lower() == address
             and isinstance(tx.get("time"), (int, float))]
    for f in fills or []:
        if "dust conversion" in str(f.get("dir", "")).lower():
            continue
        if isinstance(f.get("time"), (int, float)):
            times.append(int(f["time"]))
    for row in ledger or []:
        delta = row.get("delta") or {}
        if not isinstance(row.get("time"), (int, float)):
            continue
        if delta.get("type") in OWN_LEDGER_TYPES \
                or str(delta.get("user") or "").lower() == address:
            times.append(int(row["time"]))
    return max(times) if times else None


def _baseline(addr: str, rec: dict, previous: dict | None) -> int:
    stored = ((previous or {}).get("hl_baselines") or {}).get(addr) or {}
    return max(int(rec.get("hl_baseline_ms") or 0), int(stored.get("last_activity_ms") or 0))


def check_hyperliquid(states: dict, data: dict | None = None,
                      previous: dict | None = None) -> list[dict]:
    """Which watched addresses show real Hyperliquid activity.

    `states` maps address -> {"fills": n, "outbound_ledger": n, "account_value":
    str, "last_activity_ms": int, "role": str, "read_ok": bool}. A failed read
    is NOT absence: `read_ok` False is reported as unknown rather than counted
    as clean, because "we could not tell" and "there is nothing there" are
    different answers.

    A GCR account Hyperliquid already knew when it was labelled (`hl_known`)
    has history by definition, so history is not news: it is reported only
    when it acts AFTER its baseline — the later of the label's
    `hl_baseline_ms` and the last reading's. The label carries a floor so a
    lost reading can never turn months of history into a page, and never
    hides an action taken while the reading was lost.

    Airdrop spam does not count. 0x398d2824... holds three unsolicited inbound
    spotTransfers and one automatic dust conversion, which is not the address
    trading — treating that as GCR on Hyperliquid would be a false positive.
    """
    data = data if data is not None else load_addresses()
    out = []
    for addr, rec in watched(data).items():
        st = (states or {}).get(addr)
        if st is None or not st.get("read_ok", True):
            out.append({"address": addr, "tier": rec.get("tier"),
                        "status": "unknown", "why": "Hyperliquid read failed"})
            continue
        if st.get("role") == "agent":
            out.append({"address": addr, "tier": rec.get("tier"), "status": "ACTIVE",
                        "agent_of": st.get("agent_of"), "account_value": 0.0,
                        "fills": st.get("fills"),
                        "why": (f"watched GCR address is an approved agent of Hyperliquid "
                                f"account {st.get('agent_of')}: it signs for that account")})
            continue
        if rec.get("hl_known"):
            last = st.get("last_activity_ms")
            if last is None:
                out.append({"address": addr, "tier": rec.get("tier"), "status": "unknown",
                            "why": "known Hyperliquid account read with no history"})
                continue
            floor = _baseline(addr, rec, previous)
            if int(last) > floor:
                out.append({"address": addr, "tier": rec.get("tier"), "status": "ACTIVE",
                            "woke": True, "last_activity_ms": int(last),
                            "baseline_ms": floor,
                            "account_value": _float(st.get("account_value")),
                            "fills": st.get("fills"),
                            "why": "GCR's known Hyperliquid account acted again"})
            continue
        # An account can exist without holding a perp position: spot-only, in a
        # vault, under a subaccount, or having authorised an agent. A sweep of
        # the full endpoint surface on 2026-09-10 found none of those for any
        # cluster address, but the shallow check would not have seen them, so
        # the daily watch asks the same wider set.
        traded = int(st.get("fills") or 0) > 0
        moved = int(st.get("outbound_ledger") or 0) > 0
        structural = any(int(st.get(k) or 0) > 0
                         for k in ("vaults", "subaccounts", "agents",
                                   "open_orders", "historical_orders"))
        value = _float(st.get("account_value"))
        volume = _float(st.get("user_volume"))
        if traded or moved or structural or value > 0 or volume > 0:
            out.append({"address": addr, "tier": rec.get("tier"),
                        "status": "ACTIVE", "account_value": value,
                        "fills": st.get("fills"),
                        "volume": volume,
                        "structural": structural,
                        "why": "watched GCR address is live on Hyperliquid"})
    return out


def _float(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def hl_baselines(states: dict, data: dict | None = None,
                 previous: dict | None = None) -> dict:
    """What each known GCR account's baseline is after this reading.

    Only ever moves forward: a failed or empty read keeps the stored value, so
    an outage cannot lower the bar and turn old history into a page later.
    """
    data = data if data is not None else load_addresses()
    out = {}
    for addr, rec in watched(data).items():
        if not rec.get("hl_known"):
            continue
        floor = _baseline(addr, rec, previous)
        st = (states or {}).get(addr) or {}
        last = st.get("last_activity_ms") if st.get("read_ok", True) else None
        out[addr] = {"last_activity_ms": max(floor, int(last or 0))}
    return out


def hl_accounts(data: dict | None = None, previous_baselines: dict | None = None) -> list[dict]:
    """GCR's Hyperliquid accounts, largest first, for the report and the decision queue."""
    rows = []
    for addr, rec in watched(data).items():
        if not rec.get("hl_known"):
            continue
        last = max(int(rec.get("hl_baseline_ms") or 0),
                   int(((previous_baselines or {}).get(addr) or {}).get("last_activity_ms") or 0))
        rows.append({"address": addr, "tier": rec.get("tier"),
                     "peak_usd": rec.get("hl_peak_usd"),
                     "last_activity": (datetime.fromtimestamp(last / 1000, UTC).isoformat()
                                       if last else None),
                     "role": rec.get("role")})
    return sorted(rows, key=lambda r: -(r["peak_usd"] or 0))


def pool_reading(pool: dict | None, now: datetime | None = None) -> tuple[list, str | None]:
    """(deposits, why-unreadable) from the Bridge2 deposit pool file."""
    now = now or datetime.now(UTC)
    if not isinstance(pool, dict) or not isinstance(pool.get("deposits"), list):
        return [], "Bridge2 deposit pool missing"
    try:
        updated = datetime.fromisoformat(str(pool.get("updated_at")).replace("Z", "+00:00"))
    except ValueError:
        return [], "Bridge2 deposit pool has no update time"
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    age = (now - updated).total_seconds() / 3600
    if age < 0:
        return [], "Bridge2 deposit pool update is in the future"
    if age > POOL_MAX_AGE_HOURS:
        return [], f"Bridge2 deposit pool is {age:.0f}h old"
    return pool["deposits"], None


def check_bridge(deposits: list, data: dict | None = None,
                 previous: dict | None = None) -> list[dict]:
    """Bridge2 deposits made by a watched address that no earlier reading reported.

    A Hyperliquid deposit credits whatever ACCOUNT it names, so a GCR wallet can
    open a brand-new account while every endpoint for the wallet itself answers
    "nothing here"; the deposit is where it shows.
    """
    data = data if data is not None else load_addresses()
    mine = watched(data)
    seen = set((previous or {}).get("bridge_seen") or [])
    out = []
    for dep in deposits or []:
        addr = str(dep.get("wallet") or "").lower()
        key = str(dep.get("hash") or "")
        if addr not in mine or not key or key in seen:
            continue
        out.append({"address": addr, "tier": mine[addr].get("tier"), "status": "ACTIVE",
                    "amount": dep.get("amount"), "ts": dep.get("ts"), "hash": key,
                    "chain": "arbitrum",
                    "why": "watched GCR address deposited through the Hyperliquid bridge"})
    return out


def deposit_sharers(inflows: dict, data: dict | None = None) -> list[dict]:
    """Group valued payments by sender and destination for review.

    A payment into custody is observable. Who controlled the credited
    account, and what happened after deposit, can remain unknown.
    """
    data = data if data is not None else load_addresses()
    known = set(watched(data, tiers=set(ACTIONABLE_TIERS) | {"historical"})) | infrastructure(data)
    out = []
    for deposit, rows in sorted((inflows or {}).items()):
        agg, seen = {}, set()
        for row in rows or []:
            src = str(row.get("src") or "").lower()
            if not src or src in known or src == deposit or src == "0x" + "0" * 40:
                continue
            unit = "eth" if row.get("eth") is not None else "usd"
            value, ts = row.get(unit), row.get("ts")
            if (type(value) not in (int, float) or not 0 < value < 10**18 or not math.isfinite(value)
                    or type(ts) not in (int, float) or not 0 < ts < 10**11):
                continue
            tx = str(row.get("tx_hash") or "").lower()
            chain = row.get("chain")
            # Identical explorer rows without a log position cannot
            # establish multiple payments within a transaction.
            key = (src, chain, tx, unit, row.get("asset"), row.get("log_index"), value)
            if tx and key in seen:
                continue
            seen.add(key)
            entry = agg.setdefault(src, {"usd": 0.0, "eth": 0.0, "count": 0, "first_ts": None,
                                         "last_ts": None, "chains": set(), "tx_hash": None})
            entry["count"] += 1
            if chain:
                entry["chains"].add(chain)
            if entry["first_ts"] is None or ts < entry["first_ts"]:
                entry["first_ts"], entry["tx_hash"] = int(ts), tx or None
            entry["last_ts"] = max(entry["last_ts"] or 0, int(ts))
            entry[unit] += value
        for src, e in sorted(agg.items()):
            if e["usd"] < MIN_SHARER_USD and e["eth"] < MIN_SHARER_ETH:
                continue
            out.append({"deposit": deposit, "address": src, "usd": round(e["usd"], 2),
                        "eth": round(e["eth"], 6), "ownership": "unverified", "research_only": True,
                        "count": e["count"], "first_ts": e["first_ts"],
                        "last_ts": e["last_ts"], "chains": sorted(e["chains"]),
                        "tx_hash": e["tx_hash"]})
    return out


def ruled_his(config: dict, data: dict | None = None) -> set:
    """GCR's addresses the operator has made his: in `known_self_wallets` or
    ruled `him`. Any one means the target was ruled GCR (2026-12-12), and the
    tripwire turns from "does GCR touch the target?" to "has a new wallet of his
    appeared on GCR's side?"."""
    data = data if data is not None else load_addresses()
    gcr = {str(a).lower() for a in (data.get("addresses") or {})}
    his = {str(w).lower() for w in config.get("known_self_wallets") or []}
    his |= {str(a).lower() for a, r in (config.get("casebook_rulings") or {}).items()
            if isinstance(r, dict) and r.get("verdict") == "him"}
    return gcr & his


def perimeter_rows(config: dict, data: dict | None = None) -> dict:
    """Preserve the label's role separately from address-specific approval."""
    data = data if data is not None else load_addresses()
    approved = ruled_his(config, data)
    if not approved:
        return {}
    excluded = {a.lower() for a, r in (config.get("casebook_rulings") or {}).items()
                if isinstance(r, dict) and r.get("verdict") == "not_him"}
    out = {}
    for address, rec in (data.get("addresses") or {}).items():
        a = address.lower()
        tier = rec.get("tier")
        if a in excluded or tier not in ("confirmed", "linked", "exchange_deposit"):
            continue
        deposit = tier == "exchange_deposit"
        individual = a in approved and not deposit
        out[a] = {"role": "deposit" if deposit else "identity", "research_only": not individual,
                  "individually_ruled": individual,
                  "why": ("Individual operator ruling" if individual else
                          f"GCR watchlist ({tier}). Ownership unverified.")}
        if deposit and rec.get("venue") == "hyperliquid":
            out[a]["hl_native"] = True
    return out


def build_report(graph_addresses=None, hl_states=None, bridge_pool=None,
                 data: dict | None = None, previous: dict | None = None,
                 sharers: list | None = None, sharer_reads: dict | None = None,
                 sharers_unreadable: list | None = None,
                 now: datetime | None = None, ruled: set | None = None) -> dict:
    """A watched label may explain a search. A ruling applies to that address only."""
    ruled = {str(a).lower() for a in ruled or ()}
    data = data if data is not None else load_addresses()
    now = now or datetime.now(UTC)
    graph = {str(a).lower() for a in (graph_addresses or [])}
    graph_hits = check_against_graph(graph, data)
    hl_hits = check_hyperliquid(hl_states or {}, data, previous)
    deposits, pool_unreadable = pool_reading(bridge_pool, now)
    br_hits = [] if pool_unreadable else check_bridge(deposits, data, previous)
    live = ([h for h in hl_hits if h["status"] == "ACTIVE"] + br_hits)
    unknown = [h for h in hl_hits if h["status"] == "unknown"]
    if not watched(data):
        unknown.append({"address": None, "status": "unknown", "why": "watch labels unavailable"})
    if pool_unreadable:
        unknown.append({"address": None, "status": "unknown", "why": pool_unreadable})
    unknown.extend({"address": deposit, "status": "unknown",
                    "why": "deposit address inflows unreadable"}
                   for deposit in sharers_unreadable or [])

    reads = sharer_reads or {}
    sharers = [{**s, "class": (reads.get(s["address"]) or {}).get("class", "unmeasured"),
                "hl_role": (reads.get(s["address"]) or {}).get("hl_role"),
                "research_only": True, "ownership": "unverified"}
               for s in sharers or []]
    # Preserve every payment relationship, but investigate a sender once.
    accounts, overlap, incomplete = {}, {}, set()
    for s in sorted(sharers, key=lambda r: -(r.get("last_ts") or 0)):
        addr, role = s["address"], s["hl_role"]
        if s["class"] == "unmeasured" or (s["class"] == "quiet" and role not in HL_ROLES):
            incomplete.add(addr)
        if s["class"] != "quiet":
            continue
        if role in ("user", "subAccount"):
            accounts.setdefault(addr, s)
        if addr in graph:
            overlap.setdefault(addr, {**s, "tier": "sharer", "role": "payment to a watched destination",
                                      "why": "A sender also appears in the transfer graph. Control is unknown."})
    hl_sharers = list(accounts.values())
    graph_hits += [s for addr, s in overlap.items() if addr not in {h["address"] for h in graph_hits}]
    unknown.extend({"address": a, "status": "unknown", "why": "sender activity or role unavailable"}
                   for a in sorted(incomplete))
    # A quiet sharer with a Hyperliquid role that no earlier reading reported:
    # new to the deposit address, or seen before without an account and now
    # holding one. The first reading is a baseline, never a page.
    # Cumulative, so a deposit address unreadable for one run cannot make its
    # accounts new again when it returns.
    prior_hl = set((previous or {}).get("sharer_hl_seen") or []) | {
        s.get("address") for s in (previous or {}).get("sharer_hl_accounts") or []}
    first = not previous or "sharers_seen" not in previous
    new_hl = [] if first else [s for s in hl_sharers if s["address"] not in prior_hl]

    seen_bridge = sorted(set((previous or {}).get("bridge_seen") or [])
                         | {h["hash"] for h in br_hits})
    baselines = hl_baselines(hl_states or {}, data, previous)
    active = [h for h in hl_hits if h["status"] == "ACTIVE"]
    # What pages: each hit once. A standing condition — a GCR address in the
    # target's graph, an address live on Hyperliquid with no baseline — would
    # otherwise page every day for ever, which is how a channel gets muted. A
    # woken account moves its baseline forward, a deposit its hash into
    # bridge_seen, a new account into sharer_hl_accounts, so those are new by
    # construction.
    graph_before = set((previous or {}).get("graph_seen") or [])
    hl_before = set((previous or {}).get("hl_active_seen") or [])
    due = {"graph": [] if ruled else [h for h in graph_hits if h["address"] not in graph_before],
           "hyperliquid": [h for h in active
                           if (h.get("woke") or h["address"] not in hl_before)
                           and h["address"] not in ruled],
           "bridge": [h for h in br_hits if h["address"] not in ruled],
           "new_hl_accounts": new_hl}
    return {
        "computed_at": now.isoformat(),
        "watched": len(watched(data)),
        "graph_hits": graph_hits,
        "hyperliquid_hits": active,
        "bridge_hits": br_hits,
        "new_hl_accounts": new_hl,
        "due": due,
        "graph_seen": sorted(graph_before | {h["address"] for h in graph_hits}),
        "hl_active_seen": sorted(hl_before | {h["address"] for h in active
                                               if not h.get("woke")}),
        "unreadable": unknown,
        "clean": not unknown and (not any(due.values()) if ruled else not graph_hits and not live and not new_hl),
        "coverage": "partial" if unknown else "complete",
        "reading": _reading(graph_hits, live, unknown, new_hl, ruled=ruled, due=due),
        "ruled": sorted(ruled),
        "hl_accounts": hl_accounts(data, baselines),
        "hl_baselines": baselines,
        "bridge_seen": seen_bridge[-2000:],
        "sharers": sharers,
        "sharers_seen": sorted({s["address"] for s in sharers}
                               | set((previous or {}).get("sharers_seen") or [])),
        "sharer_hl_accounts": hl_sharers,
        "sharer_hl_seen": sorted(prior_hl | {s["address"] for s in hl_sharers}),
    }


def _reading(graph_hits, live, unknown, new_hl=None, ruled=None, due=None) -> str:
    caveat = (f" {len(unknown)} incomplete checks. This is not a clean result." if unknown else "")
    if ruled:
        note = f"The operator ruled on {len(ruled)} individual watchlist addresses."
        if any((due or {}).values()):
            return f"{note} New activity merits review. Ownership of the other wallets is unverified.{caveat}"
        return f"{note} No new alert from the completed checks.{caveat}"
    if graph_hits:
        return ("A watchlist address appears in the transfer graph. Check the transaction and both "
                "parties. A common service or a third-party payment can explain the overlap." + caveat)
    if live or new_hl:
        return ("A watched address showed Hyperliquid activity or a payer has a Hyperliquid account. "
                "Ownership remains unverified. A third party may have sent the payment." + caveat)
    if unknown:
        return "No hit from the completed checks." + caveat
    return "Quiet. This is not evidence for or against the GCR hypothesis."


def save(report: dict) -> None:
    save_latest(str(WATCH_DIR), report)
