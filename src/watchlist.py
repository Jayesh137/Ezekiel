# src/watchlist.py
"""Close watch on a wallet that is probably his but is not confirmed.

The roster tiers wallets; it does not follow them. `0xdd53c529…` sits at
PROBABLE on two independent vectors — it opened at zero two days into a
six-day silence of the target's and ran to $51.3M in three weeks, and it
matches his exits on amount and timing — and until now nothing in this system
watched it specifically. It had never been swept on L1, had no action ledger,
no account-value series and no HyperEVM nonce. A withdrawal from it to an
address the target also uses is the strongest evidence this project can
produce, and it would have passed unseen.

A watched wallet is NOT a `known_self_wallet`. That list is operator ground
truth and outranks measurement; this one is a question being kept under
observation. Keeping them separate is what stops a lead quietly promoting
itself into the cluster it is being compared against.

Two kinds of finding come out of a watch, and they are not the same:

  * CONTACT — the wallet touched the target's world: him, a wallet believed
    to be his, or one of his private deposit addresses. That is an observed
    connection, a third vector, and the thing worth waking someone for.
  * CHANGE — it emptied, doubled, went quiet, approved an agent, created a
    sub-account, or started using HyperEVM. Evidence about what it is doing,
    reported once per change.

Everything here is pure: `snapshot` turns readings into a record, `changes`
diffs two records, `contacts` intersects counterparties with the target's
world. scripts/check_watchlist.py does the I/O.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils import DATA_DIR, save_latest

WATCHLIST_DIR = DATA_DIR / "watchlist"

# A move of this share of account value, either way, is worth saying out loud.
# Chosen to match the existing account-drop alert rather than invent a second
# notion of "a lot".
VALUE_MOVE = 0.40
# Below this the wallet has effectively been emptied, whatever the ratio says.
EMPTY_USD = 10_000.0
# It trades continuously — 164 decisions in a day when this was written — so a
# silence of days is a change of state, not a quiet weekend.
QUIET_DAYS = 3.0

# How much bigger than the target a watched wallet must be before its size is
# news. A migration shows up as capital LEAVING him and appearing elsewhere, so
# the relative size of the two accounts is the plainest reading of how far one
# has gone — and nothing here compared them until 2026-09-12.
#
# The comparison that motivated this was done BY HAND and was wrong, which is
# the best argument for it existing in code. Summing his perp and `xyz` from
# `data/account/latest.json` gave $24.1M against the watched wallet's $53.2M —
# "more than twice the account it is a candidate for". It omitted **$44.7M of
# spot USDC**. Read properly, both sides through one function, he is worth
# $62.5M and the watched wallet $54.1M: **0.86x, and nothing fires.** Whoever
# next reaches for a quick ratio from the stored account file: that file is
# perp + hip3 + spot in three separate places, and leaving one out moves the
# answer by a factor of three.
#
# A band, not parity, because both are live trading books: he fell 42% in a
# single day on a $138M notional short while `withdrawable` stayed $0.00, which
# is the market marking him, not money moving. At parity the pair would flap
# across the line on noise like that; 15% clear of it takes a real difference.
OUTGREW_TARGET = 1.15


def _ratio(value, target):
    """`value` as a multiple of `target`, or None if either is not a reading.

    Rule 6: never price a missing value as 0.0. A target of zero is not a
    wallet infinitely outgrown, it is a wallet with nothing in it, and dividing
    by it would report the largest ratio the system can express.
    """
    if not isinstance(value, (int, float)) or not isinstance(target, (int, float)):
        return None
    if target <= 0:
        return None
    return round(value / target, 4)


# The cap exists to protect the CADENCE, which is the whole value of this
# watch. Measured 2026-09-12: a run reads roughly a dozen endpoints per wallet
# and took 60-73s for one, against an 8-minute job ceiling and a 10-minute
# dispatch interval. A wallet's first L1 sweep can spend the full
# SWEEP_SECONDS=45 budget; afterwards it resumes from a cursor and costs
# ~20-30s. Measured 2026-12-09 on the runner: three wallets in 4.6 minutes
# under a 15-minute step cap. Eight is the five wallets config calls his plus
# the operator's question plus ROSTER_QUESTION_SLOTS.
MAX_WATCHED = 8

# The roster's open questions keep this many slots however many wallets config
# already names as his. On 2026-12-09 three rulings took config to five known
# wallets beside the operator's question: with the old cap of six and known
# wallets admitted first, the watch would have read no roster question at all.
ROSTER_QUESTION_SLOTS = 2

# Tiers worth a per-run read, strongest first. POSSIBLE is deliberately out:
# there are 140 of them and the tier is an inference from a single weak vector,
# so spending the fast job on them would cost the wallets that matter.
WATCHED_TIERS = ("CONFIRMED", "PROBABLE")


def watched(config: dict, roster: dict | None = None) -> list[dict]:
    """Every wallet the close watch should read this run.

    Two sources, and the order matters. `config.watch_wallets` is the
    operator's own list and always comes first. The roster supplies the rest:
    any wallet it grades CONFIRMED or PROBABLE is a wallet we believe is his,
    and until 2026-09-12 nothing read those per-wallet at all — `0xf078969e…`
    sat CONFIRMED at 0.84, two-way with him at $155M/$135M and sharing his
    Binance deposit address, while no job asked it for an agent, a sub-account,
    a withdrawal destination or a HyperEVM nonce.

    Auto-added wallets are marked `source: "roster"`. That keeps the
    distinction this project insists on: being watched is a QUESTION under
    observation, never ground truth, and nothing here may leak into
    `known_self_wallets` or the cluster.

    Every wallet config names as his (`known_self_wallets`) is read too, as a
    settled wallet, straight after the operator's list. Until 2026-12-09 they
    reached the watch only through the roster's ranking, so a ruling did not
    by itself put a wallet under watch. Config entries are never capped: the
    operator bounds that list. The roster fills what is left of
    MAX_WATCHED, and never fewer than ROSTER_QUESTION_SLOTS.

    The target himself is never included — the collector reads him every run,
    and watching him too would put a second writer on `data/actions/`.
    """
    out, seen = [], set()
    target = ((config or {}).get("target_wallet") or "").strip().lower()
    # Operator ground truth. A wallet on this list is already his, so a contact
    # with his world settles nothing — see `contacts_are_news`.
    known_self = {(w or "").strip().lower()
                  for w in (config or {}).get("known_self_wallets") or [] if w}

    for entry in (config or {}).get("watch_wallets") or []:
        if isinstance(entry, str):
            entry = {"address": entry}
        if not isinstance(entry, dict):
            continue
        address = (entry.get("address") or "").strip().lower()
        if address and address != target and address not in seen:
            seen.add(address)
            out.append({**entry, "address": address,
                        "settled": address in known_self})

    rulings = (config or {}).get("casebook_rulings") or {}
    for address in sorted(known_self):
        if not address or address == target or address in seen:
            continue
        seen.add(address)
        note = ((rulings.get(address) or {}).get("note") or "").strip()
        out.append({"address": address, "source": "config:known_self", "settled": True,
                    "why": "config: known_self_wallets" + (f" - ruled his: {note}" if note else "")})

    fixed = len(out)
    limit = fixed + max(MAX_WATCHED - fixed, ROSTER_QUESTION_SLOTS)

    rows = (roster or {}).get("wallets")
    candidates = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        address = (row.get("wallet") or "").strip().lower()
        tier = row.get("tier")
        if not address or address == target or address in seen:
            continue
        if tier not in WATCHED_TIERS or row.get("is_service"):
            continue
        candidates.append(row)

    # One slot per OPERATOR. A master and its sub-accounts share one vector set
    # by construction (`roster.apply_operator_groups`), so a PROBABLE group of
    # five filled five of six slots on 2026-09-16 while the watch already reads
    # every master's sub-accounts itself. A sub-account is skipped only when its
    # master is a candidate too; an orphaned one keeps its own slot.
    candidate_addresses = {(r.get("wallet") or "").strip().lower() for r in candidates}

    def _grouped_under_another(row: dict) -> bool:
        group = (row.get("evidence") or {}).get("operator_group") or {}
        master = (group.get("master") or "").strip().lower()
        address = (row.get("wallet") or "").strip().lower()
        return bool(master) and master != address and master in candidate_addresses

    # The roster's own chase priority — tier, then agreeing vectors, then the
    # strongest reading any vector gives — so the cap drops the weakest
    # evidence. It used to sort on graph `confidence`, which is 0.0 by
    # construction for a wallet found by any other vector: the ranking defect
    # `roster.evidence_strength` was written to fix, left standing here.
    from src.roster import rank_key
    for row in sorted(candidates, key=rank_key):
        if len(out) >= limit:
            break
        if _grouped_under_another(row):
            continue
        address = (row.get("wallet") or "").strip().lower()
        tier = row.get("tier")
        reasons = [r for r in (row.get("reasons") or []) if isinstance(r, str)]
        why = f"roster {tier} ({row.get('confidence')})"
        if reasons:
            why += ": " + "; ".join(reasons[:3])
        seen.add(address)
        # CONFIRMED is an answer; PROBABLE is still a question, and a contact
        # with his world is exactly what would settle it.
        out.append({"address": address, "why": why, "source": "roster",
                    "tier": tier,
                    "settled": tier == "CONFIRMED" or address in known_self})

    return out[:limit]


# The actions that move money out of an account to a named address.
# sendToEvmWithData is the native Circle withdrawal: it names a recipient on
# any CCTP chain, and the ledger cannot show it.
WITHDRAWAL_KINDS = ("withdraw3", "sendToEvmWithData", "usdSend", "spotSend", "sendAsset")


def stored_withdrawal_destinations(rows: list) -> dict:
    """Every address the account withdrew or sent to, from its stored actions
    (data/actions/<wallet>/: the explorer's rows and the replica sweep's, in
    one shape), each with the time (ms) of the earliest action naming it, None
    when no row carries one. Its own address counts, as it always has in the
    window: a withdraw3 to its own L1 address is a withdrawal. Pure."""
    out: dict = {}
    for r in rows or []:
        if not isinstance(r, dict) or r.get("type") not in WITHDRAWAL_KINDS:
            continue
        dest = (r.get("destination") or "").lower()
        if not dest:
            continue
        t = r.get("time")
        t = int(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else None
        if dest not in out:
            out[dest] = t
        elif t is not None and (out[dest] is None or t < out[dest]):
            out[dest] = t
    return out


def _iso_ms(value) -> int | None:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def fold_destinations(previous: dict | None, current: dict,
                      stored) -> tuple[dict | None, dict]:
    """(previous to diff against, current to store) with withdrawal
    destinations read from the complete history, not only the explorer window.

    The explorer answers the last 300 actions, so on a wallet trading hard a
    withdrawal rolls out of it within hours: 0xdd53c529 sent $81M through Circle
    to one address from 2026-10-31 to 12-09 and every reading said []. The set
    is cumulative, so a destination leaving the window is kept and never
    announced again. History the store held before the watch first read it
    (`destinations_history` absent from the previous reading) is adopted
    silently, once, as a first reading is: the old payees of a settled wallet
    are not news it just made.

    History can also reach the store AFTER that first reading: the replica
    sweep's catch-up reads a wallet newly added to his world back to January,
    days after the watch began. `history_since` keeps the moment the watch first
    held the wallet's history; a destination whose earliest stored action is
    older than that is the wallet's past however late it arrives, and is adopted
    silently. A destination dated after it, or undated, is news as before: the
    replica tip lags the chain by hours, and its rows must still page.
    `stored` maps destination -> earliest action ms (a plain set is undated).
    Pure.
    """
    dated = stored if isinstance(stored, dict) else {d: None for d in stored or ()}
    dated = {(d or "").lower(): t for d, t in dated.items() if d}
    window = {(d or "").lower() for d in current.get("withdrawal_destinations") or [] if d}
    found = window | set(dated)
    since = current.get("checked_at")
    if previous:
        before = {(d or "").lower() for d in previous.get("withdrawal_destinations") or [] if d}
        if not previous.get("destinations_history"):
            before |= found - window
        else:
            # A reading stored before `history_since` existed held the history
            # as of its own time.
            since = previous.get("history_since") or previous.get("checked_at") or since
            since_ms = _iso_ms(since)
            if since_ms is not None:
                before |= {d for d, t in dated.items()
                           if t is not None and t < since_ms and d not in window}
        previous = {**previous, "withdrawal_destinations": sorted(before)}
        found |= before
    current = {**current, "withdrawal_destinations": sorted(found), "destinations_history": True,
               "history_since": since}
    return previous, current


def snapshot(address: str, *, account_value=None, last_fill_ms=None,
             agents=None, subaccounts=None, withdrawal_destinations=None,
             hyperevm_nonce=None, role=None, master=None, owner=None,
             staking_link=None, vaults_led=None, dexes=None,
             target_value=None, read_ok: bool = True, errors=None) -> dict:
    """One reading of a watched wallet. Absent fields stay None, never 0.

    `master`, `owner` and `staking_link` are the fields that can NAME another
    account: Hyperliquid answering that this address is somebody's sub-account,
    somebody's agent, or paired with a staking wallet. Each is an act its owner
    performed, so each confirms on its own — and none of them was being stored,
    let alone diffed, until 2026-09-11.

    `target_value` is what the TARGET was worth at the same moment, read the
    same way, so `size_ratio` compares like with like. It stays None whenever
    either side could not be read: a ratio against an unreadable account is
    "we could not tell", never "he has nothing".
    """
    return {
        "address": (address or "").lower(),
        "checked_at": datetime.now(UTC).isoformat(),
        "read_ok": bool(read_ok),
        "errors": list(errors or []),
        "role": role,
        "account_value": account_value,
        "last_fill_ms": last_fill_ms,
        "agents": sorted({(a or "").lower() for a in (agents or []) if a}),
        "subaccounts": sorted({(s or "").lower() for s in (subaccounts or []) if s}),
        "withdrawal_destinations": sorted(
            {(d or "").lower() for d in (withdrawal_destinations or []) if d}),
        "hyperevm_nonce": hyperevm_nonce,
        "master": (master or "").lower() or None,
        "owner": (owner or "").lower() or None,
        "staking_link": (staking_link or "").lower() or None,
        # None, not [], when the field was not read: an empty list would say
        # "it leads no vaults" and the next reading would look like news.
        "vaults_led": None if vaults_led is None else sorted(
            {(v or "").lower() for v in vaults_led if v}),
        "dexes": None if dexes is None else sorted(
            {str(d).lower() for d in dexes if d}),
        "target_value": target_value,
        "size_ratio": _ratio(account_value, target_value),
    }


def changes(previous: dict | None, current: dict, now_ms: int | None = None) -> list[dict]:
    """What is materially different since the last reading. Pure.

    Returns [] on the first ever reading: a baseline is not news. A field that
    could not be read this time is skipped rather than compared, so an outage
    never manufactures a change.
    """
    if not current.get("read_ok"):
        return []
    previous = previous or {}
    # A first reading is a baseline for every field BUT the size ratio, which
    # carries its own rule (below): an absent previous ratio counts as below the
    # band rather than as a reading to skip. That rule was written for an absent
    # FIELD on a known wallet, and since the roster began feeding the watch a
    # wallet can ARRIVE already above the band — then the absent thing is the
    # whole record, and returning early here skipped the one exception.
    # Measured live 2026-09-12: `0x5b5d5120…` was promoted to PROBABLE, entered
    # the watch on its first read at $230,394,643 against his $61,084,699 — 3.77x
    # against a band of 1.15 — and nothing was reported.
    first_reading = not previous
    out: list[dict] = []

    before, after = previous.get("account_value"), current.get("account_value")
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        if before > EMPTY_USD and after <= EMPTY_USD:
            out.append({"kind": "emptied", "detail": f"${before:,.0f} -> ${after:,.0f}"})
        elif before > 0:
            move = (after - before) / before
            if abs(move) >= VALUE_MOVE:
                direction = "grew" if move > 0 else "fell"
                out.append({"kind": "value_move",
                            "detail": f"{direction} {abs(move):.0%}: "
                                      f"${before:,.0f} -> ${after:,.0f}"})

    # Outgrowing him. Reported on the crossing only, like every other change
    # here — but an ABSENT previous ratio counts as below the band rather than
    # as a first reading to be skipped. The wallet crossed weeks before this
    # was built and no stored record carries the field, so treating it the way
    # `vaults_led` treats a first reading would mean the operator is never
    # told at all. The cost of the other error is bounded: `alert_watchlist_change`
    # cools down 24h on the same kind, so a re-read after an outage repeats at
    # most once a day, while a missed crossing is the mission failing quietly.
    was_ratio, now_ratio = previous.get("size_ratio"), current.get("size_ratio")
    if isinstance(now_ratio, (int, float)) and now_ratio >= OUTGREW_TARGET:
        if not (isinstance(was_ratio, (int, float)) and was_ratio >= OUTGREW_TARGET):
            out.append({"kind": "outgrew_target",
                        "detail": f"worth {now_ratio:.2f}x the target: "
                                  f"${current.get('account_value'):,.0f} against "
                                  f"${current.get('target_value'):,.0f}"})

    # Everything below compares against a stored reading, so on a first one
    # there is nothing to report: a wallet's existing agents, sub-accounts,
    # dexes and vaults are its baseline, not news it just made. Reporting them
    # is the `extraAgents` seeding mistake — a three-week-old approval announced
    # as a transition.
    if first_reading:
        return out

    for field, kind, label in (("agents", "new_agent", "authorised an agent"),
                               ("subaccounts", "new_subaccount", "created a sub-account"),
                               ("withdrawal_destinations", "new_withdrawal_destination",
                                "withdrew to a new destination")):
        fresh = [x for x in current.get(field) or [] if x not in (previous.get(field) or [])]
        out.extend({"kind": kind, "detail": f"{label}: {x}", "address": x} for x in fresh)

    # The strongest thing that can happen to a watched wallet is Hyperliquid
    # naming its owner. `userRole` answers agent -> owner and sub-account ->
    # master; `userFees.stakingLink` pairs a staking wallet with a trading one.
    # Each CONFIRMs alone, so each is reported the moment it appears or moves.
    for field, kind in (("master", "explicit_link_master"),
                        ("owner", "explicit_link_owner"),
                        ("staking_link", "explicit_link_staking")):
        before_link, after_link = previous.get(field), current.get(field)
        if after_link and after_link != before_link:
            out.append({"kind": kind, "address": after_link,
                        "detail": f"Hyperliquid now reports {field} = {after_link}"
                                  + (f" (was {before_link})" if before_link else "")})

    # A role change is the same news arriving by another route: a wallet that
    # was `user` and is now `agent` is being signed for by somebody else.
    before_role, after_role = previous.get("role"), current.get("role")
    if after_role and before_role and after_role != before_role:
        out.append({"kind": "role_change",
                    "detail": f"userRole changed: {before_role} -> {after_role}"})

    for field, kind, label in (("vaults_led", "new_vault_led", "now leads a vault"),
                               ("dexes", "new_dex", "opened a book on a new dex")):
        fresh = [x for x in current.get(field) or [] if x not in (previous.get(field) or [])]
        # A first reading of the field on an existing wallet is not an event.
        if fresh and previous.get(field) is not None:
            out.extend({"kind": kind, "detail": f"{label}: {x}", "address": x}
                       for x in fresh)

    was, now = previous.get("hyperevm_nonce"), current.get("hyperevm_nonce")
    if was == 0 and isinstance(now, int) and now > 0:
        out.append({"kind": "hyperevm_activated",
                    "detail": f"first HyperEVM transaction(s): nonce {was} -> {now}"})

    last = current.get("last_fill_ms")
    if isinstance(last, int) and last > 0:
        reference = now_ms if now_ms is not None else int(
            datetime.now(UTC).timestamp() * 1000)
        quiet_days = (reference - last) / 86_400_000
        was_quiet = False
        prev_last = previous.get("last_fill_ms")
        if isinstance(prev_last, int) and prev_last > 0:
            was_quiet = (reference - prev_last) / 86_400_000 >= QUIET_DAYS
        # Only on the transition into silence, so a dormant wallet does not
        # report the same silence every half hour.
        if quiet_days >= QUIET_DAYS and not was_quiet:
            out.append({"kind": "went_quiet",
                        "detail": f"no fills for {quiet_days:.1f} days"})
    return out


def contacts(counterparties, world: dict, wallet: str | None = None) -> list[dict]:
    """Counterparties of a watched wallet that belong to the target's world.

    `wallet` is the wallet being watched, and it is excluded: a watched wallet
    is itself in `world` (that is usually WHY it is watched), so without this
    every read reported the wallet in contact with itself. Two of the 39 alerts
    fired on 2026-09-12 were exactly that.

    `world` maps an address to what it is ("the target", "a known wallet of
    his", "a private deposit address of his", "roster: PROBABLE"). An observed
    transfer or action between the two is a vector the correlation and
    dormancy readings cannot supply, because both of those are inferences
    about coincidence and this is a thing that happened.
    """
    subject = (wallet or "").strip().lower()
    out = []
    for raw in counterparties or []:
        a = (raw or "").lower()
        if a and a != subject and a in world:
            out.append({"address": a, "is": world[a]})
    return sorted(out, key=lambda c: c["address"])


def contacts_are_news(entry: dict) -> bool:
    """Whether a contact between this watched wallet and his world is news.

    The contact vector exists to SETTLE a question. `alert_watchlist_contact`
    says so in as many words: the wallet is watched because two inferences
    agreed about it, and an observed transfer is the third vector that decides
    it. A wallet we already believe is his has no such question left — its
    counterparties ARE his world, by construction, and reporting that is a
    tautology with a siren attached.

    What a settled wallet touches is still recorded, and still reaches the
    dashboard and the stored reading. Only the buzz stops — the same policy
    INFO alerts already follow.

    Absent means unsettled. The operator's own `watch_wallets` entries carry no
    tier, and a question is the conservative reading for a wake-someone signal.
    """
    return not bool((entry or {}).get("settled"))


def shared_infrastructure(hits: list[dict], busy: dict) -> tuple[list, list]:
    """Split contacts into (people, infrastructure) on whole-chain activity.

    Two wallets both paying Binance are not connected, and the roster can be
    wrong about that on its own: `0xd7a827fb…` funded the watched wallet with
    $43.1M and sat at POSSIBLE while carrying 590,833 transactions on
    Arbitrum, so the first CONTACT this vector ever fired was an exchange.
    `busy` maps an address to True (busy anywhere it was measured), False, or
    None. **None still alerts** — unmeasured is "we could not tell", and the
    conservative direction for a wake-someone signal is to wake them.
    """
    people, infra = [], []
    for hit in hits or []:
        (infra if busy.get(hit.get("address")) is True else people).append(hit)
    return people, infra


CONFIRMING_KINDS = ("explicit_link_master", "explicit_link_owner",
                    "explicit_link_staking")


def explicit_links(deltas: list[dict]) -> list[dict]:
    """The changes Hyperliquid itself declares — each CONFIRMs on its own."""
    return [d for d in deltas or [] if d.get("kind") in CONFIRMING_KINDS]


def contact_severity(what: str) -> str:
    """CRITICAL only for his own addresses; a roster tier is an inference."""
    return "HIGH" if str(what or "").startswith("roster:") else "CRITICAL"


# --- A wallet of his paying an address nobody has seen ------------------------------
#
# The target's own L1 outbound has alerted CRITICAL at any amount since the
# tracer was built, and every cluster wallet's HL-native send alerts through the
# explorer. His OTHER L1 wallets had nothing: the treasury and `0xf078969e…` hold
# his money on-chain, and a fresh wallet funded from either — gas first, then
# size — reached the roster only as an INFO graph node that never buzzes.
# Measured over their whole stored history (2026-09-16): the treasury has paid
# 6 never-before-seen destinations ever (5 contracts), `0xf078969e…` 181 (81
# contracts, 10 EOAs, 90 unclassified). A new EOA is rare, and it is news.

NOVEL_MIN_USD = 100.0
# Native value moves by `native` and `internal` records. Gas to a fresh wallet is
# the first step of funding one, and poisoners do not pay in real ETH, so a
# native payment counts at any amount — its dollar value is often unknown.
NATIVE_KINDS = frozenset({"native", "internal"})


def counterparties_of(records, address: str) -> set:
    """Everyone this wallet has transacted with, either direction. Pure."""
    a = (address or "").lower()
    out = set()
    for rec in records or []:
        for side in ("src", "dst"):
            other = (rec.get(side) or "").lower()
            if other and other != a:
                out.add(other)
    return out


def outbound_payments(records, address: str) -> dict[str, dict]:
    """Payments this wallet made that could fund a wallet. Pure.

    Spam never counts. A token payment needs a measured `NOVEL_MIN_USD`; a
    native one counts at any amount (see NATIVE_KINDS).
    """
    a = (address or "").lower()
    out: dict[str, dict] = {}
    for rec in records or []:
        if (rec.get("src") or "").lower() != a or rec.get("spam"):
            continue
        dst = (rec.get("dst") or "").lower()
        if not dst or dst == a:
            continue
        usd = rec.get("amount_usd")
        try:
            usd = None if usd is None else float(usd)
        except (TypeError, ValueError):
            usd = None
        if rec.get("kind") in NATIVE_KINDS:
            try:
                raw = float(rec.get("amount") or 0)
            except (TypeError, ValueError):
                raw = 0.0
            if raw <= 0 and not (usd and usd > 0):
                continue
        elif usd is None or usd < NOVEL_MIN_USD:
            continue
        entry = out.setdefault(dst, {"usd": 0.0, "unvalued": 0, "count": 0, "chains": set(),
                                     "assets": set(), "last_ts": 0, "tx_hash": None})
        if usd is None:
            entry["unvalued"] += 1
        else:
            entry["usd"] += usd
        entry["count"] += 1
        if rec.get("chain"):
            entry["chains"].add(rec["chain"])
        if rec.get("asset"):
            entry["assets"].add(rec["asset"])
        try:
            ts = int(rec.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts >= entry["last_ts"]:
            entry["last_ts"], entry["tx_hash"] = ts, rec.get("tx_hash")
    return out


def novel_payments(payments: dict, seen: set, cluster: set) -> dict[str, dict]:
    """Payments to an address no cluster wallet has ever been seen with. Pure."""
    skip = {(a or "").lower() for a in seen} | {(a or "").lower() for a in cluster}
    return {dst: p for dst, p in payments.items() if dst not in skip}


def novelty_severity(hl_state: dict | None) -> str:
    """CRITICAL when the new address already has a Hyperliquid account in use —
    that is the deliverable itself. HIGH otherwise: money moved to a stranger,
    which is the first step of a migration and also of paying a bill."""
    s = hl_state or {}
    if not s.get("read_ok"):
        return "HIGH"
    try:
        value = float(s.get("account_value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    return "CRITICAL" if value > 0 or int(s.get("fills") or 0) > 0 else "HIGH"


def build_report(snapshots: list[dict], findings: dict) -> dict:
    return {
        "computed_at": datetime.now(UTC).isoformat(),
        "watched": len(snapshots),
        "unreadable": sorted(s["address"] for s in snapshots if not s["read_ok"]),
        "wallets": snapshots,
        "changes": findings.get("changes") or {},
        "contacts": findings.get("contacts") or {},
    }


def save(report: dict) -> None:
    save_latest(str(WATCHLIST_DIR), report)
