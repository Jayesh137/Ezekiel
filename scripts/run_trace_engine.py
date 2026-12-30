# scripts/run_trace_engine.py
"""Run the trace engine: follow his money until it reaches Hyperliquid.

    python scripts/run_trace_engine.py               # the trace.yml step
    python scripts/run_trace_engine.py --dry-run DIR # read-only: state and report
                                                     # go to DIR, no sweeps, no alerts

Spec: docs/superpowers/specs/2026-10-04-trace-engine-design.md. The engine's own
budgets bound it (180 seconds after the initial read, 8 minutes for the step).
"""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils import DATA_DIR, load_config, save_latest  # noqa: E402

TRACE_DIR = DATA_DIR / "trace"


def _read(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def paced_post(read_budget):
    """cctp_feed.strict_post, paced by response weight (hl_budget.ReadBudget).

    Strict: a failure RAISES, so the ledger reader can never mistake an outage
    for an empty ledger (CLAUDE.md: never read a cursor feed through hl_post).
    """
    from src.cctp_feed import strict_post

    def post(body):
        if not read_budget.before(body):
            raise RuntimeError(f"hl read budget stopped: {read_budget.stopped_reason}")
        data = strict_post(body, timeout=30, retries=3)
        read_budget.after(body, data)
        return data
    return post


def services_and_hot(config: dict, data=None) -> tuple[set, set]:
    from src.chain.labels import SERVICE_CATEGORIES, load_registry

    data = data or DATA_DIR
    registry = load_registry(data / "labels" / "entities.json")
    services = {a for a, e in registry.items()
                if e.get("category") in SERVICE_CATEGORIES - {"cex_deposit", "cex_deposit_sweep"}}
    services |= {(a or "").lower() for a in config.get("known_service_addresses") or []}
    services |= {(a or "").lower() for a in config.get("excluded_addresses") or []}
    services.add((config.get("hl_bridge_contract") or "").lower())
    pool = _read(data / "correlations" / "cctp_pool.json")
    services.add((pool.get("forwarder") or "").lower())
    hot = {a for a, e in registry.items() if e.get("category") == "cex_hot"}
    return services - {""}, hot


def evidence_context(config: dict, cluster: set, data: Path) -> dict:
    """Share the actual custody and token gates with the offline revision replay."""
    from src.chain.assets import load_canonical_contracts

    services, hot = services_and_hot(config, data)
    inferred = set(_read(data / "labels" / "inferred_deposits.json").get("addresses") or {})
    # What the project already measured: his deposit sentinels and the graph's
    # conduits are deposit addresses; roster INFRASTRUCTURE is measured busy or
    # contract. Re-deriving them would spend budget to learn known facts.
    from src.deposit_sentinels import forwarding_candidates
    inferred |= set(_read(data / "deposit_sentinels" / "latest.json").get("sentinels") or {})
    inferred |= set(forwarding_candidates(
        _read(data / "transfer_graph" / "latest.json").get("nodes") or [], None))
    services |= {(w.get("wallet") or "").lower()
                 for w in _read(data / "roster" / "latest.json").get("wallets") or []
                 if w.get("tier") == "INFRASTRUCTURE"}
    inferred -= cluster
    services -= cluster
    code = _read(data / "labels" / "code_cache.json")
    tokens = load_canonical_contracts(config, data / "labels" / "token_contracts.json")
    refused = {w.lower() for w, r in (config.get("casebook_rulings") or {}).items()
               if r.get("verdict") == "not_him"}
    return dict(services=services, inferred=inferred, cex_hot=hot, code=code,
                review_tokens=tokens, review_excluded=refused)


def make_sweep(config: dict):
    from src.chain.budget import CallBudget
    from src.chain.chains import enabled_chains
    from src.chain.collect import sweep_wallet
    from src.chain.spam import ground_truth_addresses
    from src.transfer_graph import _canonical, _par_contracts, lookup_call_budget

    chains = enabled_chains(config)
    plan_refused: dict = {}

    def sweep(address):
        return sweep_wallet(address, chains,
                            CallBudget(max_calls=lookup_call_budget(chains), seconds=45),
                            canonical=_canonical(config), cluster=False,
                            plan_refused=plan_refused,
                            protected=ground_truth_addresses(config),
                            par_contracts=_par_contracts())
    return sweep


class Rows(list):
    """Records kept for a wallet, carrying how many it really has (`total`)."""
    total: int = 0


class SubstrateIndex:
    """The substrate read ONCE per run, then served from memory.

    `records_by_wallet` costs a pass over every stored record (1.7M on
    2026-10-05, ~60s) however few wallets are asked for, and the engine asks
    several times a run — which, with 309 wallets to load, left no time for a
    single unit. Wallets swept during the run are re-read on next ask
    (`forget`). A wallet past `cap` records keeps only the rows touching the
    cluster: the engine treats it as busy and never walks the rest.
    """

    def __init__(self, cluster, cap: int, read=None):
        from functools import partial

        from src.chain.collect import records_by_wallet_capped
        from src.trace.substrate import AddressFiles
        # Capped INSIDE the walk: trimming a busy wallet after its full list
        # was built is what starved the runner (collect.records_by_wallet_capped).
        self.files = AddressFiles()
        self._read = read or partial(records_by_wallet_capped, read_file=self.files)
        self.cluster = set(cluster)
        self.cap = cap
        self.rows: dict = {}
        self.scans = 0

    def _keep(self, addr, rows, total):
        if addr in self.cluster or total <= self.cap:
            return rows
        kept = Rows(r for r in rows if (r.get("src") or "").lower() in self.cluster
                    or (r.get("dst") or "").lower() in self.cluster)
        kept.total = total       # the engine judges busyness on the true size
        return kept

    def load(self, addresses) -> None:
        missing = sorted({a for a in addresses if a not in self.rows})
        if not missing:
            return
        self.scans += 1
        got = self._read(missing, self.cap, keep_all=self.cluster, touching=self.cluster)
        for a in missing:
            rows, total = got.get(a) or ([], 0)
            self.rows[a] = self._keep(a, rows, total)

    def __call__(self, addresses):
        self.load(addresses)
        return {a: self.rows.get(a, []) for a in addresses}

    def forget(self, address) -> None:
        self.rows.pop(address, None)


def alert_new(report: dict) -> int:
    """HIGH for an HL account newly reached by his money; the sentinel alert
    (CRITICAL when measured quiet) for a new sender into a HyperCore deposit
    address of his. Everything else is recorded, never buzzed."""
    from src.alerts import alert_deposit_address_shared, alert_trace_reached

    sent = 0
    for row in report.get("new_reached") or []:
        sent += bool(alert_trace_reached(row))
    for link in report.get("new_links") or []:
        if link.get("kind") != "shared_hl_deposit":
            continue
        sent += bool(alert_deposit_address_shared({
            "address": link["wallet"], "sentinel": link["via"],
            "usd": link.get("outsider_usd") or 0, "count": 1, "assets": [],
            "chains": ["hyperliquid"], "last_ts": link.get("ts"),
            # A HyperCore sender is an HL account whose own ledger the engine
            # read only if it was reached; without a whole-venue reading it is
            # never claimed quiet, so this alerts HIGH, not CRITICAL.
            "class": "unmeasured"}))
    return sent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", metavar="DIR", help="read-only run writing only into DIR")
    parser.add_argument("--seconds", type=float, default=None)
    parser.add_argument("--verify-payments", action="store_true",
                        help="check up to four Ethereum payments in a single public RPC batch")
    args = parser.parse_args(argv)

    from src.chain.activity import ActivityCache
    from src.hl_budget import ReadBudget
    from src.trace import direct_payments, engine, store

    config = load_config()
    cluster = {(config.get("target_wallet") or "").lower()}
    cluster |= {(w or "").lower() for w in config.get("known_self_wallets") or []}
    context = evidence_context(config, cluster, DATA_DIR)
    from src.linkage import swept_wallets
    already_swept = swept_wallets(config)

    out_dir = Path(args.dry_run) if args.dry_run else TRACE_DIR
    activity_path = DATA_DIR / "labels" / "address_activity.json"
    if args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        if TRACE_DIR.exists() and not (out_dir / "registry").exists():
            shutil.copytree(TRACE_DIR, out_dir, dirs_exist_ok=True)
        shutil.copy(activity_path, out_dir / "address_activity.json")
        activity_path = out_dir / "address_activity.json"

    registry = store.load(out_dir / "registry")
    hl_store = store.load(out_dir / "hl_edges")
    previous = _read(out_dir / "latest.json")
    budgets = dict(engine.DEFAULTS)
    if args.seconds:
        budgets["seconds"] = args.seconds
    if args.dry_run:
        budgets["l1_sweeps"] = 0

    # Pay for one full read before the engine's clock starts. Later sweeps
    # use in-memory address hints to skip unrelated and unchanged files.
    t0 = time.monotonic()
    index = SubstrateIndex(cluster, engine.DEFAULTS["max_wallet_records"])
    index.load(cluster | {a for a, r in registry.items()
                          if (r.get("l1") or {}).get("swept_at")} | set(already_swept))
    substrate_seconds = time.monotonic() - t0
    print(f"[trace] substrate indexed in {substrate_seconds:.0f}s "
          f"({len(index.rows)} wallets)")
    activity = ActivityCache(activity_path, max_lookups=budgets["classify_reads"],
                             seconds=min(90.0, budgets["seconds"] / 2), start_on_lookup=True)
    sweeper = (lambda a: {}) if args.dry_run else make_sweep(config)

    def sweep_and_forget(address):
        result = sweeper(address)
        index.forget(address)
        return result
    started = time.monotonic()
    with ReadBudget(seconds=budgets["seconds"], weight_per_minute=600) as hl_budget:
        report = engine.run(
            cluster=cluster, registry=registry, hl_store=hl_store, previous=previous,
            l1_records_for=index,
            hl_post=paced_post(hl_budget), activity=activity,
            sweep=sweep_and_forget,
            **context,
            research_ledgers=_read(DATA_DIR / "rotations" / "latest.json").get("ledger_queue") or [],
            already_swept=already_swept, budgets=budgets)
        report["hl_budget"] = hl_budget.report()
    report["substrate_seconds"] = round(substrate_seconds, 2)
    report["activity_budget"] = {"lookups": activity.lookups, "failed": activity.failed,
                                 "out_of_time": activity.out_of_time}
    if review := report.get("counterparty_review"):
        report["payment_checks"] = direct_payments.attach(
            review, (previous or {}).get("counterparty_review") or {}, int(time.time()),
            fetch=direct_payments.read if args.verify_payments else None)
    report["substrate_scans"] = index.scans
    report["substrate_files"] = files = index.files.report()
    if files["unreadable"]:
        report["errors"].append({"unit": "substrate", "error": "incomplete transfer history",
                                 "files": files["unreadable"]})

    written = store.save(out_dir / "registry", registry)
    written += store.save(out_dir / "hl_edges", hl_store)
    report["shards_written"] = len(written)
    if args.dry_run:
        (out_dir / "latest.json").write_text(json.dumps(report, indent=2))
    else:
        # Alerts first, so the file records what was actually sent.
        report["alerts_sent"] = alert_new(report)
        save_latest(str(TRACE_DIR), report)

    u = report["units"]
    print(f"[trace] {time.monotonic() - started:.0f}s: hl {u['hl']}, classify {u['classify']}, "
          f"l1 {u['l1']} units; {report['addresses_known']} addresses, {report['edges']} edges")
    print(f"[trace] HL accounts reached: {len(report['reached_hl_accounts'])} "
          f"({len(report['new_reached'])} new); links {len(report['links'])} "
          f"({len(report['new_links'])} new); deposit addresses {len(report['deposit_addresses'])}; "
          f"funders {len(report['funders'])}; errors {len(report['errors'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
