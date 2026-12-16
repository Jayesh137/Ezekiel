#!/usr/bin/env python3
"""Follow the wallets under close watch, and say when they touch his world.

`config.watch_wallets` holds wallets that are probably his and are not
confirmed — today `0xdd53c529…`, which opened at zero two days into a six-day
silence of the target's and ran to $51.3M in three weeks while matching his
exits on amount and timing.

Per wallet, per run: who Hyperliquid says it is, what it is worth across every
dex, when it last traded, the agents and sub-accounts it has, where it has
withdrawn to, its HyperEVM nonce, and a bounded L1 sweep so its on-chain
destinations enter the substrate and can be compared with the target's own.

Two outcomes, and they are not the same. A CONTACT — it touched the target, a
wallet believed to be his, or one of his private deposit addresses — is an
observed connection and the thing worth waking someone for. A CHANGE is
evidence about what it is doing, reported once, on the transition.
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import positions_watch, utils
from src.agent_links import multisig_signers, normalise_agents
from src.alerts import (
    alert_explicit_link,
    alert_settled_wallet_new_payee,
    alert_watchlist_change,
    alert_watchlist_contact,
)
from src.chain.budget import CallBudget
from src.chain.chains import enabled_chains
from src.chain.collect import records_by_wallet, records_for, sweep_wallet
from src.chain.hyperevm import account_activity
from src.hl_actions import ACTIONS_DIR, fetch_actions, own_actions, record
from src.hl_identity import probe
from src.scanner import live_hip3_dexes
from src.utils import DATA_DIR, atomic_write_json, hl_post, load_all_records, load_config
from src.watchlist import (
    WATCHLIST_DIR,
    build_report,
    changes,
    contact_severity,
    contacts,
    contacts_are_news,
    counterparties_of,
    explicit_links,
    fold_destinations,
    novel_payments,
    novelty_severity,
    outbound_payments,
    save,
    shared_infrastructure,
    snapshot,
    stored_withdrawal_destinations,
    watched,
)

# The trace job has a 15-minute ceiling and six other steps. A watched wallet
# is swept incrementally from a stored cursor, so only the first run is deep.
SWEEP_SECONDS = 45
SWEEP_CALLS = 60

# Whole-chain readings spent on the counterparties of a watched wallet. A
# contact is the one finding here worth waking someone for, so it is worth a
# call each to know whether the address is a person or an exchange.
CONTACT_READINGS = 8
# ...and a wall-clock bound on them. Eight readings is sixteen HTTP requests at
# a 30s timeout, which is eight minutes in a job whose whole value is running
# every ten. An unmeasured counterparty still alerts, so stopping early errs
# towards telling the operator rather than away from it.
CONTACT_SECONDS = 60.0


# Roster tiers strong enough to stand for "his world". POSSIBLE is out, and
# deliberately the same judgement `watchlist.WATCHED_TIERS` already makes: there
# are 140 of them and each rests on a single weak vector. Counted as his world
# they supplied 29 of the 39 contact alerts fired on 2026-09-12 — an inference
# this system made, echoed back to the operator as though it were a finding.
WORLD_TIERS = ("CONFIRMED", "PROBABLE")
# Independent Hyperliquid reads of one wallet are made side by side. Measured
# 2026-10-27 on the runner: ~6.8s per `info` call (1.1s from a home line), so
# the twelve reads behind one account value took 88s and a wallet 90-110s;
# with three wallets the step overran its 8-minute cap on most runs. The venue
# limits by weight per minute (1,200; these calls weigh 2-20), not by
# concurrency, and a watch run makes a few dozen.
HL_PARALLEL = 4


def _side_by_side(tasks: dict) -> dict:
    """Run no-argument callables together; each answer is the value or the
    exception it raised, keyed as the caller keyed them."""
    out = {}
    with ThreadPoolExecutor(max_workers=HL_PARALLEL) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, fut in futures.items():
            try:
                out[name] = fut.result()
            except Exception as exc:                  # noqa: BLE001 - handed back
                out[name] = exc
    return out


def _deposit_addresses(config: dict) -> set:
    """His private deposit addresses: destinations the whole chain calls quiet.

    Two wallets funding one are the same exchange customer, which is the
    strongest single signal this project has. Isolated behind its own function
    because it is the one part of `target_world` that touches the network.
    """
    target = (config.get("target_wallet") or "").lower()
    try:
        from src.linkage import (
            ACTIVITY_LOOKUPS_PER_RUN,
            ACTIVITY_SECONDS_PER_RUN,
            activity_cache,
            activity_exclusions,
            get_outbound_addresses,
            outbound_chains,
        )
        destinations = get_outbound_addresses(target, config)
        excluded, _pending = activity_exclusions(
            destinations, outbound_chains(target),
            activity_cache(max_lookups=ACTIVITY_LOOKUPS_PER_RUN,
                           seconds=ACTIVITY_SECONDS_PER_RUN))
        return set(destinations) - set(excluded)
    except Exception as exc:                          # noqa: BLE001
        print(f"[watchlist] deposit addresses unavailable ({type(exc).__name__}) — "
              f"a contact with one would not be recognised this run")
        return set()


def target_world(config: dict) -> dict:
    """Every address whose appearance beside a watched wallet would matter."""
    target = (config.get("target_wallet") or "").lower()
    world = {target: "the target"}
    for w in config.get("known_self_wallets", []) or []:
        a = (w or "").lower()
        if a:
            world[a] = "a known wallet of his"

    for a in _deposit_addresses(config):
        world.setdefault(a, "a private deposit address of his")

    try:
        with open(DATA_DIR / "roster" / "latest.json") as f:
            rows = json.load(f).get("wallets") or []
    except (OSError, ValueError, AttributeError):
        rows = []
    for row in rows:
        a = (row.get("wallet") or "").lower()
        tier = row.get("tier")
        if a and tier in WORLD_TIERS:
            world.setdefault(a, f"roster: {tier}")
    return world


def stored_actions(address: str) -> list:
    """The account's stored non-trading actions: the explorer's rows (written
    here and by the collector) and the replica sweep's (trace.yml, the backfill
    merge), every one it ever made since 2026-01-21. Read, never written, here
    beyond `record` below."""
    return load_all_records(str(Path(DATA_DIR) / ACTIONS_DIR.name / (address or "").lower()))


def _previous() -> dict:
    try:
        with open(WATCHLIST_DIR / "latest.json") as f:
            return {w["address"]: w for w in json.load(f).get("wallets", [])
                    if w.get("address")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _previous_doc() -> dict:
    try:
        with open(WATCHLIST_DIR / "latest.json") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def payees_seeded(doc: dict, target: str) -> set:
    """Wallets whose payees are already folded into `l1_seen`.

    A wallet new to his set (a ruling, a roster promotion) has a history no run
    has folded in: checked against `l1_seen` on its first run, every address it
    ever paid reads as a payee never seen before. Measured 2026-12-09, P160F
    alone has paid hundreds of addresses. So its first run is a baseline, as the
    watch's own first run is. Before `l1_seeded` was recorded, every wallet the
    previous run read had been folded in every run, so those and the target
    are seeded.
    """
    if isinstance(doc.get("l1_seeded"), list):
        return {str(a).lower() for a in doc["l1_seeded"] if a}
    seeded = {target} if target else set()
    for row in doc.get("wallets") or []:
        if isinstance(row, dict) and row.get("address"):
            seeded.add(str(row["address"]).lower())
    return seeded


def load_base(data_dir) -> tuple[list, list, set]:
    """His Base records from scripts/check_base.py: the tip's, the history's, and
    the wallets whose Base history is read in full. Missing files read as none."""
    def read(name) -> dict:
        try:
            doc = json.loads((Path(data_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    return (read("base/records.json").get("records") or [],
            read("base_history/records.json").get("records") or [],
            {str(a).lower() for a in read("base_history/latest.json").get("complete_wallets") or []})


def merge_base(rows_by_wallet: dict, wanted: set, tip: list, history: list, *,
               covered: set) -> tuple[dict, dict]:
    """Base records beside the substrate's, for each wanted wallet they touch.

    Returns (rows to read, rows for the new-payee check). Every Base row is read
    (contacts, the seen set); the new-payee check takes only the TIP's rows, and
    only for a wallet whose Base history was complete before this run (`covered`,
    the previous run's `l1_base_covered`): until then a payee he paid in
    November reads as never seen. A row the substrate already holds (same id)
    is the substrate's.
    """
    reading = {w: list(rows_by_wallet.get(w) or []) for w in wanted}
    novelty = {w: list(rows_by_wallet.get(w) or []) for w in wanted}
    ids = {w: {r.get("id") for r in rows} for w, rows in reading.items()}
    for source, rows in (("tip", tip), ("history", history)):
        for r in rows:
            for w in {str(r.get("src") or "").lower(), str(r.get("dst") or "").lower()} & wanted:
                if r.get("id") in ids[w]:
                    continue
                ids[w].add(r.get("id"))
                reading[w].append(r)
                if source == "tip" and w in covered:
                    novelty[w].append(r)
    return reading, novelty


def check_new_payees(address: str, seen: set, cluster: set, readings, *,
                     records=None, hl_reader=None, alert=None) -> set:
    """A settled wallet's payments to addresses no cluster wallet has touched.

    Returns the destinations still HELD — unmeasured, or alerted without
    delivery — which must not be marked seen, so the next run asks again.
    A contract or a busy address is infrastructure and is simply seen. See
    watchlist.outbound_payments for what counts as a payment.
    """
    from scripts.check_deposit_sentinels import hl_state
    from src.deposit_sentinels import CLASS_QUIET, CLASS_UNMEASURED, classify

    hl_reader = hl_reader or hl_state
    alert = alert or alert_settled_wallet_new_payee
    rows = records if records is not None else records_for(address)
    held = set()
    for dst, payment in sorted(novel_payments(outbound_payments(rows, address),
                                              seen, cluster).items()):
        cls = classify(readings.for_address(dst, payment["chains"]))
        if cls == CLASS_UNMEASURED:
            print(f"[watchlist]   new payee {dst} not yet measured — asked again next run")
            held.add(dst)
            continue
        if cls != CLASS_QUIET:
            continue
        state = hl_reader(dst)
        severity = novelty_severity(state)
        print(f"[watchlist]   NEW PAYEE ({severity}) {dst} — {payment['count']} payment(s), "
              f"${payment['usd']:,.0f}; HL {state}")
        if not alert(address, dst, payment, state, severity):
            held.add(dst)
    return held


def account_value(address: str, dexes: list) -> tuple[float, dict]:
    """What an account is worth across every dex it can trade, plus spot USDC.

    One function for BOTH sides of the comparison. A watched wallet read across
    the live dexes against a target read some other way would divide two
    different quantities and call the answer a ratio, which is how this project
    has been bitten before — so the only way to read a value here is this one.

    Raises rather than returning a number it could not compute: the callers
    disagree about what to do with a failure and neither may see a 0.0.

    The total is `utils.account_value_components`' — perp + EVERY HIP-3 dex +
    spot USDC, the collector's own definition. Until 2026-09-17 this summed
    the main dex's margin and spot only: a HIP-3 dex keeps its own margin, so
    the target's $6.67M on `xyz` was left out ($59.6M read against $66.3M
    held), which inflated every watched wallet's size ratio by ~11% towards
    the band. And a failed read counted as $0.00, because `hl_post` answers
    `{}` rather than raising and the old code read that as an empty account.
    """
    def answer(body: dict, understood) -> dict:
        resp = hl_post(body)
        if not understood(resp):
            where = f"[{body['dex']}]" if body.get("dex") else ""
            raise RuntimeError(f"{body['type']}{where}: no answer")
        return resp

    def is_state(resp) -> bool:
        return isinstance(resp, dict) and isinstance(resp.get("marginSummary"), dict)

    def is_spot(resp) -> bool:
        return isinstance(resp, dict) and isinstance(resp.get("balances"), list)

    reads = {"perp": lambda: answer({"type": "clearinghouseState", "user": address}, is_state),
             "spot": lambda: answer({"type": "spotClearinghouseState", "user": address}, is_spot)}
    for dex in dexes or []:
        reads[f"dex:{dex}"] = (lambda d=dex: answer(
            {"type": "clearinghouseState", "user": address, "dex": d}, is_state))
    got = _side_by_side(reads)
    for key in ("perp", *(f"dex:{d}" for d in dexes or []), "spot"):
        if isinstance(got[key], Exception):
            raise got[key]
    perp, spot = got["perp"], got["spot"]
    hip3 = {dex: got[f"dex:{dex}"] for dex in dexes or []}
    value = utils.account_value_components({"perp": perp, "hip3": hip3, "spot": spot})["total"]
    if value is None:
        raise RuntimeError("clearinghouseState: account value unparseable")
    positions = list(perp.get("assetPositions") or [])
    for state in hip3.values():
        positions.extend(state.get("assetPositions") or [])
    return value, {"marginSummary": perp["marginSummary"], "assetPositions": positions}


def target_account_value(config: dict) -> float | None:
    """The target's own size, so a watched wallet can be measured against it.

    None when he could not be read. Rule 6: a target priced at 0.0 would make
    every watched wallet infinitely larger than him and fire the crossing on an
    outage — the one reading that must never be manufactured.
    """
    target = (config.get("target_wallet") or "").strip().lower()
    if not target:
        return None
    try:
        value, state = account_value(target, live_hip3_dexes())
        # His book, kept beside the value for the position notices below: the
        # same reading, no second call, and a reader that fakes this function
        # simply finds no book (the notice step then has nothing to say).
        TARGET_BOOK[target] = positions_watch.book(state)
        return value
    except Exception as exc:                          # noqa: BLE001 - transport
        print(f"[watchlist] the target's own value is unreadable "
              f"({type(exc).__name__}: {exc}) — no wallet can be sized against "
              f"him this run")
        return None


def read_wallet(address: str, config: dict, target_value: float | None = None,
                *, records: list | None = None) -> tuple[dict, list]:
    """One reading, plus every counterparty it has been seen with.

    `records` is this wallet's substrate rows when the caller already walked
    the substrate once for every wallet (main does, after the sweeps); absent,
    they are read here.
    """
    errors, counterparties = [], set()

    # The reads that do not depend on one another go out together (HL_PARALLEL).
    dexes_now = live_hip3_dexes()
    got = _side_by_side({
        "ident": lambda: probe(address, hl_post, sleep=time.sleep),
        "value": lambda: account_value(address, dexes_now),
        "fills": lambda: hl_post({"type": "userFills", "user": address}),
        "subs": lambda: hl_post({"type": "subAccounts", "user": address}),
        "actions": lambda: fetch_actions(address),
        "named": lambda: hl_post({"type": "extraAgents", "user": address}),
        "signers": lambda: hl_post({"type": "userToMultiSigSigners", "user": address}),
        "activity": lambda: account_activity(address),
    })

    def _got(key):
        if isinstance(got[key], Exception):
            raise got[key]
        return got[key]

    try:
        ident = _got("ident")
    except Exception as exc:                          # noqa: BLE001 - transport
        ident = {"read_ok": False, "errors": [f"identity: {type(exc).__name__}: {exc}"]}
    if not ident.get("read_ok"):
        errors.extend(ident.get("errors") or [])

    value, dexes, book = None, [], None
    try:
        value, state = _got("value")
        book = positions_watch.book(state)
        # Which venues it actually has a book on. A position opening on a dex
        # it has never used is what a migration INSIDE Hyperliquid looks like,
        # and the total account value alone cannot show it.
        for pos in state.get("assetPositions") or []:
            coin = str(((pos or {}).get("position") or {}).get("coin") or "")
            dexes.append(coin.split(":", 1)[0].lower() if ":" in coin else "perp")
    except Exception as exc:                          # noqa: BLE001 - transport
        errors.append(f"account value: {type(exc).__name__}: {exc}")

    last_fill = None
    try:
        fills = _got("fills")
        if isinstance(fills, list) and fills:
            last_fill = max(int(f.get("time") or 0) for f in fills)
    except Exception as exc:                          # noqa: BLE001 - transport
        errors.append(f"fills: {type(exc).__name__}: {exc}")

    subaccounts = []
    try:
        subs = _got("subs")
        # A real answer is a list or null; `hl_post` answers {} when every
        # retry fails, which read as "no sub-accounts" until 2026-09-17.
        if subs is not None and not isinstance(subs, list):
            raise RuntimeError(f"no answer ({str(subs)[:40]})")
        subaccounts = [(s.get("user") or s.get("address") or "") for s in subs or []
                       if isinstance(s, dict)]
    except Exception as exc:                          # noqa: BLE001 - transport
        errors.append(f"subAccounts: {type(exc).__name__}: {exc}")

    # Its own L1 actions: withdrawal destinations, agent approvals, sends.
    withdrawals, agents = [], []
    try:
        rows, err = _got("actions")
    except Exception as exc:                          # noqa: BLE001 - transport
        rows, err = [], f"{type(exc).__name__}: {exc}"
    if err:
        errors.append(f"explorer: {err}")
    else:
        acts = own_actions(rows, address)
        record(address, acts)
        for a in acts:
            dest = a.get("destination")
            if dest:
                counterparties.add(dest)
                # sendToEvmWithData is the native Circle withdrawal: it names
                # a recipient on any CCTP chain, and the ledger cannot show it.
                if a["type"] in ("withdraw3", "sendToEvmWithData", "usdSend",
                                 "spotSend", "sendAsset"):
                    withdrawals.append(dest)
                elif a["type"] == "approveAgent":
                    agents.append(dest)

    # The NAMED agents, which is where an API wallet appears. Neither source
    # above can see one: `webData2.agentAddress` reports only the unnamed
    # frontend agent, and the explorer's window is the last 300 actions, so on
    # a wallet trading this hard an `approveAgent` from weeks ago has already
    # rolled out of it. `extraAgents` is the only endpoint that still answers.
    # Measured on the watched wallet: agentAddress None, extraAgents one entry.
    try:
        named = _got("named")
        # Always a list when it answers; `hl_post` answers {} on failure, and
        # normalise_agents({}) is [] — an outage wearing "no agents" (rule 5).
        if not isinstance(named, list):
            raise RuntimeError(f"no answer ({str(named)[:40]})")
        agents.extend(a["address"] for a in normalise_agents(named))
    except Exception as exc:                          # noqa: BLE001 - transport
        errors.append(f"extraAgents: {type(exc).__name__}: {exc}")

    # Multi-sig signers. Converting an account to multi-sig names every
    # address allowed to sign for it, so a signer is control handed out
    # exactly as an agent is, and it is reported as one.
    try:
        signers = multisig_signers(_got("signers"))
        if signers is None:
            raise RuntimeError("no answer")
        agents.extend(signers)
    except Exception as exc:                          # noqa: BLE001 - transport
        errors.append(f"userToMultiSigSigners: {type(exc).__name__}: {exc}")

    try:
        activity = _got("activity")
    except Exception as exc:                          # noqa: BLE001 - transport
        activity = {"nonce": None, "errors": [f"hyperevm: {type(exc).__name__}: {exc}"]}
    if activity.get("errors"):
        errors.extend(activity["errors"])

    # Its on-chain counterparties, from whatever the substrate holds. The sweep
    # below is what puts them there.
    for rec in (records if records is not None else records_for(address)):
        for side in ("src", "dst"):
            other = (rec.get(side) or "").lower()
            if other and other != address:
                counterparties.add(other)

    snap = snapshot(
        address, account_value=value, last_fill_ms=last_fill,
        agents=(agents + [ident.get("agent_address")] if ident.get("agent_address")
                else agents),
        subaccounts=subaccounts, withdrawal_destinations=withdrawals,
        hyperevm_nonce=activity.get("nonce"), role=ident.get("role"),
        master=ident.get("master"), owner=ident.get("owner"),
        staking_link=ident.get("staking_link"),
        vaults_led=[(v or {}).get("vaultAddress") if isinstance(v, dict) else v
                    for v in (ident.get("leading_vaults") or [])],
        dexes=dexes if value is not None else None,
        target_value=target_value,
        read_ok=not errors, errors=errors)
    if book is not None:
        snap["book"] = book
    return snap, sorted(counterparties)


def busy_flags(hits: list[dict]) -> dict:
    """True/False/None per contact: is this address busy anywhere we can read?

    Measured on every readable chain until one says busy, because busy on one
    chain is busy: `0xd7a827fb…` shows 2 transactions on Ethereum and 590,833
    on Arbitrum. A chain that cannot be read leaves None, and None still
    alerts.
    """
    from src.chain.activity import HOSTS, ActivityCache, is_busy

    out: dict = {}
    if not hits:
        return out
    try:
        cache = ActivityCache(DATA_DIR / "labels" / "address_activity.json",
                              max_lookups=CONTACT_READINGS,
                              seconds=CONTACT_SECONDS)
    except Exception as exc:                          # noqa: BLE001
        print(f"[watchlist] activity cache unavailable ({type(exc).__name__}) — "
              f"contacts cannot be checked against the whole chain")
        return out
    for hit in hits:
        address = hit.get("address")
        verdict = None
        for chain in HOSTS:
            reading = cache.get(address, chain)
            busy = is_busy(reading)
            if busy:
                verdict = True
                break
            if busy is False:
                verdict = False
        out[address] = verdict
    return out


def sweep(address: str, config: dict, plan_refused: dict | None = None,
          seconds: float | None = None) -> None:
    """Bounded multi-chain sweep so its destinations reach the substrate.

    `plan_refused` is shared across the wallets of one run so a chain the free
    tier refuses is asked once, not once per watched wallet — this is the
    fastest job in the project and its whole value is the cadence.
    """
    import os
    if not os.environ.get("ETHERSCAN_API_KEY"):
        print(f"[watchlist] no Etherscan key — {address[:12]}... not swept, so a "
              f"shared deposit address cannot be seen")
        return
    from src.chain.assets import load_canonical_contracts, load_par_contracts
    from src.chain.spam import ground_truth_addresses
    budget = CallBudget(max_calls=SWEEP_CALLS,
                        seconds=SWEEP_SECONDS if seconds is None else seconds)
    try:
        result = sweep_wallet(address, enabled_chains(config), budget, cluster=True,
                              canonical=load_canonical_contracts(
                                  config, DATA_DIR / "labels" / "token_contracts.json"),
                              plan_refused=plan_refused,
                              protected=ground_truth_addresses(config),
                              par_contracts=load_par_contracts(
                                  DATA_DIR / "labels" / "token_contracts.json"))
    except Exception as exc:                          # noqa: BLE001
        print(f"[watchlist] sweep failed for {address[:12]}...: {type(exc).__name__}: {exc}")
        return
    degraded = (result or {}).get("degraded_sources") or []
    records = sum(c.get("records", 0) for c in (result or {}).get("chains", {}).values())
    print(f"[watchlist] swept {address[:12]}...: {records} record(s)"
          + (f", could not read {degraded}" if degraded else ""))


def _roster() -> dict:
    """The roster, or {} when it cannot be read.

    A missing roster must never SHRINK the watch silently, so the operator's
    own list is unaffected by a failure here and the fact is printed.
    """
    try:
        # Resolved through the module at call time, not the name captured at
        # import: the test suite repoints utils.DATA_DIR, and a captured path
        # would read production state from a unit test.
        with open(utils.DATA_DIR / "roster" / "latest.json") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError) as exc:
        print(f"[watchlist] roster unreadable ({type(exc).__name__}) — watching only "
              f"the operator's own list this run")
        return {}


def main() -> int:
    config = load_config()
    wallets = watched(config, roster=_roster())
    if not wallets:
        print("[watchlist] nothing under close watch: config.watch_wallets is "
              "empty and the roster grades nothing CONFIRMED or PROBABLE")
        return 0
    auto = [w["address"] for w in wallets if w.get("source") == "roster"]
    print(f"[watchlist] watching {len(wallets)} wallet(s): "
          f"{len(wallets) - len(auto)} from config, {len(auto)} from the roster")

    world = target_world(config)
    previous = _previous()
    # Addresses any wallet of his has ever transacted with. Seeded from the whole
    # substrate on the first run so history is never announced as news.
    doc = _previous_doc()
    seen_payees = {a.lower() for a in doc.get("l1_seen") or []}
    seeding = "l1_seen" not in doc
    from scripts.check_deposit_sentinels import Readings
    payee_readings = Readings(doc.get("l1_readings") or {})
    held_payees: set = set()
    target = (config.get("target_wallet") or "").lower()
    seeded = payees_seeded(doc, target)
    his = {target} | {(w or "").lower() for w in config.get("known_self_wallets") or []}
    his |= {w["address"] for w in wallets if w.get("settled")}
    his.discard("")
    snapshots, found_changes, found_contacts = [], {}, {}

    # Once per run, so every watched wallet is sized against the same moment of
    # his book rather than against whatever it happened to be worth when its
    # own turn came round.
    plan_refused: dict = {}
    his_value = target_account_value(config)
    if his_value is not None:
        print(f"[watchlist] the target is worth ${his_value:,.0f} across every "
              f"live dex and spot")
    books: dict = {}
    if target in TARGET_BOOK:
        books[target] = TARGET_BOOK.pop(target)

    # Every sweep first, then ONE walk of the substrate for every wallet this
    # run reads. `records_for` per wallet re-parses a substrate that has
    # outgrown its file cache (src/chain/collect.records_by_wallet): measured
    # 2026-10-27, the eight per-wallet reads here cost the run more than the
    # Hyperliquid calls did, and the step overran its cap after the last
    # wallet had printed.
    for entry in wallets:
        sweep(entry["address"], config, plan_refused=plan_refused)
    wanted = {w["address"] for w in wallets} | his
    rows_by_wallet = records_by_wallet(wanted)
    # His Base activity, which the substrate stopped reading in October
    # (scripts/check_base.py): read beside it; new payees from it only once a
    # wallet's Base history is complete (merge_base).
    base_tip, base_history, base_complete = load_base(utils.DATA_DIR)
    base_covered = {str(a).lower() for a in doc.get("l1_base_covered") or []}
    rows_by_wallet, payee_rows = merge_base(rows_by_wallet, wanted, base_tip, base_history,
                                            covered=base_covered)
    if base_tip or base_history:
        print(f"[watchlist] Base: {len(base_tip)} tip + {len(base_history)} history record(s) "
              f"of his; new payees read from Base for {len(base_covered & wanted)} wallet(s) "
              f"whose history is complete")

    for entry in wallets:
        address = entry["address"]
        snap, counterparties = read_wallet(address, config, target_value=his_value,
                                           records=rows_by_wallet.get(address, []))
        # Where it sent money, from every action it ever made: the explorer
        # window holds 300, and a wallet trading hard rolls a withdrawal out
        # of it in hours (0xdd53c529's $81M through Circle, read as none).
        stored = stored_withdrawal_destinations(stored_actions(address))
        prior, snap = fold_destinations(previous.get(address), snap, stored)
        counterparties = sorted(set(counterparties) | set(stored))
        snap["why"] = entry.get("why")
        snap["source"] = entry.get("source") or "config"
        snapshots.append(snap)
        if address in his and isinstance(snap.get("book"), dict):
            books[address] = snap["book"]

        if entry.get("settled") and not seeding:
            if address in seeded:
                held_payees |= check_new_payees(address, seen_payees, his, payee_readings,
                                                records=payee_rows.get(address, []))
            else:
                print("[watchlist]   first reading of its payees — its history is "
                      "recorded as seen, nothing alerted")

        seen = contacts(counterparties, world, wallet=address)
        hits, infra = shared_infrastructure(seen, busy_flags(seen))
        if hits:
            found_contacts[address] = hits
        # A contact SETTLES a question. A wallet already believed to be his has
        # none left, and its counterparties are his world by construction — so
        # it is read, printed and recorded, but it does not wake anyone.
        news = contacts_are_news(entry)
        deltas = changes(prior, snap)
        if deltas:
            found_changes[address] = deltas

        value = snap["account_value"]
        ratio = snap["size_ratio"]
        print(f"[watchlist] {address} role={snap['role']} "
              f"value={'unreadable' if value is None else f'${value:,.0f}'} "
              f"vs-target={'unknown' if ratio is None else f'{ratio:.2f}x'} "
              f"agents={len(snap['agents'])} subaccounts={len(snap['subaccounts'])} "
              f"withdrawals={len(snap['withdrawal_destinations'])} "
              f"nonce={snap['hyperevm_nonce']} counterparties={len(counterparties)}")
        if snap["errors"]:
            print(f"[watchlist]   unreadable in part: {snap['errors'][:3]}")

        for hit in infra:
            print(f"[watchlist]   shared infrastructure, not a contact: "
                  f"{hit['address']} ({hit['is']} — busy on the whole chain)")
        for hit in hits:
            severity = contact_severity(hit["is"])
            note = "" if news else " — recorded only, this wallet is already his"
            print(f"[watchlist]   CONTACT ({severity}) {hit['address']} — "
                  f"{hit['is']}{note}")
            if news:
                alert_watchlist_contact(address, hit["address"], hit["is"],
                                        entry.get("why"), severity=severity)
        for d in deltas:
            print(f"[watchlist]   CHANGE {d['kind']}: {d['detail']}")
        # Hyperliquid naming this wallet's owner is not a "change" among
        # others — it is the deliverable, and it goes out on its own channel
        # at CRITICAL as well as in the summary.
        for d in explicit_links(deltas):
            print(f"[watchlist]   EXPLICIT LINK {d['kind']}: {d['detail']}")
            alert_explicit_link(d["kind"], address, d.get("address") or "?",
                                f"watched wallet: {entry.get('why') or '(not recorded)'}")
        if deltas:
            alert_watchlist_change(address, deltas, entry.get("why"))
        if not previous.get(address):
            print("[watchlist]   first reading — baseline recorded, nothing alerted")

    for wallet in sorted(his):
        seen_payees |= counterparties_of(rows_by_wallet.get(wallet, []), wallet) - held_payees
    report = build_report(snapshots, {"changes": found_changes, "contacts": found_contacts})
    report["l1_seen"] = sorted(seen_payees)
    report["l1_seeded"] = sorted(his)
    # Every Base row was folded into l1_seen above, so from the next run these
    # wallets' new Base payees are news.
    report["l1_base_covered"] = sorted(base_complete)
    report["l1_pending"] = sorted(held_payees)
    report["l1_readings"] = payee_readings.own
    if seeding:
        print(f"[watchlist] first reading of his payees — {len(seen_payees)} address(es) "
              f"recorded as seen, nothing alerted")
    save(report)
    notify_positions(books, config)
    return 0


# The target's book from `target_account_value`'s one read (see there).
TARGET_BOOK: dict = {}
POSITIONS_FILE = "positions.json"


def _previous_books() -> dict | None:
    """The stored books, or None when there are none yet (a baseline run)."""
    try:
        with open(utils.DATA_DIR / "watchlist" / POSITIONS_FILE, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        print(f"[watchlist] stored positions unreadable ({type(exc).__name__}); "
              f"this reading is a new baseline")
        return None
    return doc.get("books") if isinstance(doc, dict) and isinstance(doc.get("books"), dict) else None


def notify_positions(books: dict, config: dict) -> dict | None:
    """What his book did since the last run, as ONE notice (src/positions_watch.py).

    Covers every wallet of his the watch read this run (the target, his known
    wallets, roster CONFIRMED). A wallet read for the first time is a baseline;
    a wallet unreadable this run keeps its stored book rather than reading as
    "closed everything". Sent through `send_notice`, never `send_alert`: the
    owner's working signal, not a detection. `POSITION_NOTICES=0` disables.
    """
    import os
    if not books:
        return None
    previous = _previous_books()
    stored = dict(previous or {})
    changes = {}
    for wallet, book in books.items():
        changes[wallet] = positions_watch.diff(None if previous is None else previous.get(wallet), book)
        stored[wallet] = book
    target = (config.get("target_wallet") or "").lower()
    labels = {target: "target"}
    for w in config.get("known_self_wallets") or []:
        labels[str(w).lower()] = f"his {str(w)[:6]}…{str(w)[-4:]}"
    rendered = positions_watch.render(changes, labels)
    doc = {"computed_at": datetime.now(UTC).isoformat(), "books": stored,
           "aggregate": positions_watch.summarise(stored),
           "changes": {w: c for w, c in changes.items() if c}}
    atomic_write_json(utils.DATA_DIR / "watchlist" / POSITIONS_FILE, doc)
    for wallet, deltas in changes.items():
        for change in deltas:
            print(f"[watchlist]   POSITION {wallet[:12]}... {positions_watch.describe(change)}")
    if previous is None:
        print(f"[watchlist] first reading of his book — {len(books)} wallet(s) recorded as a "
              f"baseline, nothing sent")
        return doc
    if rendered is None:
        return doc
    if os.environ.get("POSITION_NOTICES", "1") == "0":
        print("[watchlist] position notice withheld (POSITION_NOTICES=0)")
        return doc
    from src.alerts import send_notice
    via = send_notice(rendered[0], rendered[1], priority="default")
    print(f"[watchlist] position notice {'sent via ' + ', '.join(via) if via else 'not delivered'}")
    return doc


if __name__ == "__main__":
    raise SystemExit(main())
