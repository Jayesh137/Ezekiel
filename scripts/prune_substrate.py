#!/usr/bin/env python
"""Prune substrate records held only because a definitive service was swept.

The rule and its measurements are in src/chain/prune.py. Run by
.github/workflows/prune.yml (data-commit group). Writes a manifest to
data/state/substrate_prune.json naming the commit the pruned records can be
recovered from (`git show <source_commit>:data/transfers/<chain>/<day>.jsonl.gz`).

    python scripts/prune_substrate.py            # prune if due
    python scripts/prune_substrate.py --dry-run  # count only, write nothing
    python scripts/prune_substrate.py --force    # prune even if not due
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import utils  # noqa: E402
from src.chain import prune  # noqa: E402

KEEP_RUNS = 20


def protected_addresses(config: dict) -> tuple[set, list[str]]:
    """Everything of his world a prune must never touch, from config and the
    detectors' own files, and the files that could not be read. A prune that
    could not read one must not run: the wallets that file names would lose
    their protection (rule 5)."""
    out = {(config.get("target_wallet") or "").lower()}
    unreadable: list[str] = []
    for key in ("known_self_wallets", "watch_wallets"):
        # watch_wallets entries are {"address", "why"} dicts; a string-only
        # filter once protected none of them.
        for w in config.get(key) or []:
            addr = w.get("address") if isinstance(w, dict) else w
            if isinstance(addr, str):
                out.add(addr.lower())
    sources = (("deposit_sentinels/latest.json", lambda d: d.get("sentinels") or {}),
               ("perimeter/latest.json", lambda d: d.get("members") or {}),
               ("roster/latest.json", lambda d: [w.get("wallet") for w in d.get("wallets") or []
                                                 if w.get("tier") in ("CONFIRMED", "PROBABLE",
                                                                      "POSSIBLE")]),
               # Every wallet ever suspected, kept forever: a suspect funded
               # from an exchange may sit in the substrate only on the hot
               # wallet's side. Not a case the casebook itself EXCLUDES as a
               # service or a forgery (it ranks them neither known nor
               # suspect): protecting those kept 0xf70da978..., a bot with
               # 6.28M records, in the first dry run (2026-12-09).
               ("casebook/latest.json", lambda d: [c.get("address") for c in d.get("cases") or []
                                                   if not c.get("excluded")]))
    for rel, pick in sources:
        try:
            doc = json.loads((utils.DATA_DIR / rel).read_text())
            out |= {a.lower() for a in pick(doc) if isinstance(a, str)}
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            print(f"[prune] {rel} unreadable ({type(exc).__name__})")
            unreadable.append(rel)
    out.discard("")
    return out, unreadable


def source_commit() -> str | None:
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    from src.linkage import swept_wallets
    from src.transfer_graph import busy_on_record, cached_contracts

    config = utils.load_config()
    protected, unreadable = protected_addresses(config)
    if unreadable and not args.dry_run:
        print(f"[prune] STOPPED, nothing rewritten - protection unreadable: {unreadable}")
        return 1
    swept = swept_wallets(config)
    services = (set(busy_on_record()) | cached_contracts()) - protected
    swept_services = swept & services
    path = utils.DATA_DIR / "state" / "substrate_prune.json"
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError):
        manifest = {}
    print(f"[prune] {len(swept):,} swept wallets, {len(swept_services):,} of them definitive "
          f"services; {len(protected):,} addresses protected")
    if not (args.force or args.dry_run) and not prune.due(swept_services, manifest):
        print("[prune] nothing due: no newly swept service, last prune "
              f"{manifest.get('last_run')}")
        return 0

    started = time.monotonic()
    try:
        report = prune.run(prune.Plan(root=utils.DATA_DIR / "transfers", swept=swept,
                                      services=services, protected=protected),
                           dry_run=args.dry_run)
    except prune.PruneError as exc:
        print(f"[prune] STOPPED, nothing rewritten - the substrate could not be read in full: {exc}")
        return 1
    report["seconds"] = round(time.monotonic() - started, 1)
    print(f"[prune] {report['records_pruned']:,} of {report['records_before']:,} records pruned "
          f"from {report['files_rewritten']} sealed file(s) in {report['seconds']}s; "
          f"{report['kept_for_an_anchored_side']:,} service records kept for an anchored side")
    for wallet, n in list(report["by_service"].items())[:8]:
        print(f"[prune]   {wallet} {n:,}")
    if args.dry_run:
        return 0

    now = datetime.now(UTC).isoformat()
    run = {"at": now, "source_commit": source_commit(), **report,
           "by_service": dict(list(report["by_service"].items())[:50])}
    manifest = {
        "rule": "src/chain/prune.py",
        "recover": "git show <source_commit>:data/transfers/<chain>/<day>.jsonl.gz",
        "last_run": now,
        "services_pruned": sorted({*(manifest.get("services_pruned") or []), *swept_services}),
        "runs": ((manifest.get("runs") or []) + [run])[-KEEP_RUNS:],
    }
    utils.atomic_write_json(path, manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
