#!/usr/bin/env python3
"""Strip counterfeit value from stored records.

A transfer was priced from its `tokenSymbol`, which the sender chooses. Anyone
can deploy a token called "USDC" for a few cents, and address-poisoning kits do
exactly that — one observed transaction carried 599 transfers of a token
symboled USDC from an unverified contract Arbiscan flags as "poor reputation".

Every record already stored `token_address`. Nothing ever compared it.

Measured 2026-09-10 across the whole substrate, for the ONE (chain, symbol) pair
with a canonical contract verifiable from config:

    counterfeit booked as real   $4,480,222,225.35   (1,854 records)
    genuine, verified contract   $3,172,693,745.73

So more than half the dollar figures in the system were fake. They inflate the
fund accounting, every node's received-from-target total, the frontier's
value-based chase priority, and the amounts the correlator matches on.

This pass is deliberately narrow: it only touches a record whose (chain, symbol)
has a KNOWN canonical contract and whose token_address is a different one. A
wrong entry in that map would quarantine real money, which is worse than the bug
it fixes, so anything uncatalogued is left exactly as it is.

Idempotent: a record already marked stays marked, and nothing is re-counted.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.chain.assets import (
    is_impostor,
    is_symbol_forgery,
    load_canonical_contracts,
    load_par_contracts,
    value_usd,
)
from src.chain.collect import (
    TRANSFERS_DIR,
    decode_records,
    rewritable,
    substrate_files,
    write_records,
)
from src.utils import DATA_DIR, load_config

IMPOSTOR_BASIS = "impostor_token"
IMPOSTOR_REASON = "impostor_token"


def scrub_records(records: list, canonical: dict) -> tuple[int, float]:
    """Mark impostor records in place. Returns (marked, usd_removed)."""
    marked, removed = 0, 0.0
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if rec.get("value_basis") == IMPOSTOR_BASIS:
            continue                                   # already done
        # Two ways a token can be a forgery, and only one was checked here.
        # `is_impostor` catches a wrong contract behind a RIGHT ticker;
        # `is_symbol_forgery` catches a ticker DISGUISED as one we price —
        # Cyrillic `UЅDС`, `EТH`. The second only started reaching the
        # substrate when unpriced records stopped being destroyed, and 314 were
        # stored before the check existed. Nothing re-reads a stored record's
        # classification except this pass, so without it they stay graph edges
        # for ever.
        if not (is_impostor(rec.get("asset"), rec.get("token_address"),
                            rec.get("chain"), canonical)
                or is_symbol_forgery(rec.get("asset"), rec.get("token_address"),
                                     rec.get("chain"), canonical)):
            continue
        removed += float(rec.get("amount_usd") or 0)
        # None, never 0.0: a forgery has no dollar value, and 0.0 is a number
        # that thresholds silently accept.
        rec["amount_usd"] = None
        rec["value_basis"] = IMPOSTOR_BASIS
        rec["spam"] = True
        rec["spam_reason"] = IMPOSTOR_REASON
        marked += 1
    return marked, removed


def devalue_unvouched(records: list, canonical: dict,
                      par_contracts: set) -> tuple[int, float]:
    """Take away a par value only a ticker gave. Returns (devalued, usd_removed).

    A record stored as `stable_par` whose contract `value_usd` would no longer
    price (a stablecoin ticker no registry row vouches for on its chain, from a
    contract that is not par) is made `unpriced`: its dollars go, the record
    stays as an edge, and it is NOT marked spam, because the registry cannot
    say it is a forgery. The rule is asked of `value_usd` itself, never copied.
    Measured 2026-12-16: 22,865 Arbitrum `USDT` records from 387 contracts held
    $4.39 quadrillion this way.
    """
    devalued, removed = 0, 0.0
    for rec in records:
        if not isinstance(rec, dict) or rec.get("spam"):
            continue
        if rec.get("value_basis") != "stable_par":
            continue
        _usd, basis = value_usd(rec.get("asset") or "", rec.get("amount") or 0.0,
                                (rec.get("timestamp") or "")[:10], lambda *a: None,
                                contract=rec.get("token_address"), chain=rec.get("chain"),
                                canonical=canonical, par_contracts=par_contracts)
        if basis != "unpriced":
            continue
        removed += float(rec.get("amount_usd") or 0)
        rec["amount_usd"] = None          # None, never 0.0 (rule 6)
        rec["value_basis"] = "unpriced"
        devalued += 1
    return devalued, removed


def main() -> int:
    apply = "--apply" in sys.argv
    canonical = load_canonical_contracts(
        load_config(), DATA_DIR / "labels" / "token_contracts.json")
    if not canonical:
        print("[impostor] no canonical contracts known — nothing can be judged")
        return 0
    print(f"[impostor] {len(canonical)} canonical (chain, symbol) pair(s) known")

    root = Path(TRANSFERS_DIR)
    if not root.exists():
        print("[impostor] no substrate")
        return 0

    par_contracts = load_par_contracts(DATA_DIR / "labels" / "token_contracts.json")
    total_marked, total_removed, files = 0, 0.0, 0
    total_devalued, total_devalued_usd = 0, 0.0
    for chain_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in substrate_files(chain_dir):
            if not rewritable(path):
                continue    # another group's open day (collect.rewritable)
            try:
                records = decode_records(path)
            except (OSError, ValueError, EOFError):
                print(f"[impostor] unreadable, skipped: {path}")
                continue
            if not isinstance(records, list):
                continue
            marked, removed = scrub_records(records, canonical)
            devalued, devalued_usd = devalue_unvouched(records, canonical, par_contracts)
            if not marked and not devalued:
                continue
            total_marked += marked
            total_removed += removed
            total_devalued += devalued
            total_devalued_usd += devalued_usd
            files += 1
            if apply:
                write_records(path, records)

    verb = "quarantined" if apply else "would quarantine"
    print(f"[impostor] {verb} {total_marked} record(s) in {files} file(s), "
          f"removing ${total_removed:,.2f} of counterfeit value")
    print(f"[impostor] {'unpriced' if apply else 'would unprice'} {total_devalued} "
          f"record(s) a stablecoin ticker alone had priced (${total_devalued_usd:,.2f})")
    if not apply:
        print("[impostor] dry run — pass --apply to write")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
