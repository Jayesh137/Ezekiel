#!/usr/bin/env python3
"""His Solana wallet, decoded transaction by transaction (src/solana_watch.py).

    python scripts/check_solana.py                 # a watch run
    python scripts/check_solana.py --backfill      # read his whole history once:
                                                   # seeds the seen sets and the
                                                   # history record, alerts nothing
    python scripts/check_solana.py --backfill --cache txs.json   # reuse fetched txs
"""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import solana_flows as sf  # noqa: E402
from src import solana_watch as sw  # noqa: E402
from src.utils import atomic_write_json  # noqa: E402

PACE_SECONDS = 0.25
BACKFILL_MAX_SIGNATURES = 5_000
SOLSCAN_TX = "https://solscan.io/tx/"


# The decoded history, the payee and payer baselines and the cursors of one
# `--backfill` run, committed beside the reading. Only a backfill writes it.
SEED_NAME = "backfill.json"


def _load(path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _previous() -> dict:
    """The stored reading, or the backfill seed when the stored reading predates it.

    The watch before 2026-12-09 wrote latest.json without any of the decoded
    state, and a run of that code still in flight when this landed writes last.
    Starting from such a reading would lose the history the Connected view shows
    and announce every old counterparty as new, so the seed stands in for it.
    """
    doc = _load(sw.WATCH_DIR / "latest.json")
    if doc.get("backfilled_at"):
        return doc
    seed = _load(sw.WATCH_DIR / SEED_NAME)
    if seed.get("backfilled_at"):
        print("[solana] the stored reading predates the decoded history - starting from the backfill seed")
        return seed
    return doc


def all_signatures(address: str, *, until: str | None = None,
                   cap: int = BACKFILL_MAX_SIGNATURES) -> tuple[list, str | None]:
    """Every signature newer than `until` (all history without it), newest first."""
    out, before = [], None
    while len(out) < cap:
        options = {"limit": 1000}
        if until:
            options["until"] = until
        if before:
            options["before"] = before
        rows, err = sw.rpc("getSignaturesForAddress", [address, options], sw.SIGNATURE_HOSTS)
        if err is not None:
            return out, err
        rows = rows if isinstance(rows, list) else []
        out += rows
        if len(rows) < 1000:
            break
        before = rows[-1]["signature"]
        time.sleep(PACE_SECONDS)
    return out, None


def his_world() -> tuple[set, set, set]:
    try:
        from scripts.check_circle_flows import his_identities
        from src.utils import load_config
        return his_identities(load_config())
    except Exception as exc:                          # noqa: BLE001 - never blind the watch
        print(f"[solana] his EVM identities unreadable ({exc}); judging on Solana keys only")
        return set(), set(), set()


def decode_for(tx: dict, role: str, address: str, keys: set, accounts: set) -> dict:
    if role == "cluster":
        return sf.decode(tx, keys, accounts)
    return sf.decode(tx, {address}, set())


def notice(rows: list, keys: set) -> None:
    """Owner awareness: what his Solana wallet just did, one quiet notice a run."""
    mine = [r for r in rows if r.get("signed_by_him") and not r.get("failed")]
    if not mine or os.environ.get("SOLANA_NOTICES", "1") == "0":
        return
    from src.alerts import send_notice
    lines = []
    for r in mine[:8]:
        when = datetime.fromtimestamp(r["block_time"], tz=UTC).strftime("%m-%d %H:%M") \
            if r.get("block_time") else "?"
        flows = ", ".join(f"{k if len(k) < 12 else k[:6] + '…'} {v:+,.2f}"
                          for k, v in list((r.get("net") or {}).items())[:4])
        lines.append(f"{when} {', '.join(r.get('programs') or []) or 'transfer'}"
                     + (f" ({flows})" if flows else ""))
    body = (f"His Solana wallet signed {len(mine)} transaction(s):\n" + "\n".join(lines)
            + ("\n…" if len(mine) > 8 else ""))
    send_notice("Ezekiel: his Solana wallet moved", body, priority="default",
                click=SOLSCAN_TX + mine[0]["signature"])


def run(*, backfill: bool = False, cache: dict | None = None) -> int:
    from scripts.check_deposit_sentinels import hl_state
    from src.alerts import alert_solana_activity, alert_solana_flow

    addresses = sw.load_addresses()
    if not addresses:
        print("[solana] no addresses on record — nothing to watch")
        return 0
    keys, accounts = sw.his_keys(addresses)
    his = keys | accounts
    previous = _previous()
    last = {w["address"]: w.get("last_signature")
            for w in previous.get("wallets") or [] if isinstance(w, dict) and w.get("address")}
    his_evm, his_raw, cluster = his_world()

    readings = {}
    for addr in addresses:
        if backfill:
            readings[addr] = all_signatures(addr)
        elif last.get(addr):
            readings[addr] = all_signatures(addr, until=last[addr], cap=sw.MAX_NEW_PER_ADDRESS)
        else:
            readings[addr] = sw.fetch_signatures(addr, limit=1)
        time.sleep(PACE_SECONDS)
    report = sw.build_report(addresses, readings, {} if backfill else last)
    seen_at = {w["address"]: w.get("last_activity")
               for w in previous.get("wallets") or [] if isinstance(w, dict) and w.get("address")}
    for w in report["wallets"]:
        # A quiet run reads no rows, which says nothing about when it last moved.
        w["last_activity"] = w["last_activity"] or seen_at.get(w["address"])
        if not w["read_ok"]:
            # Keep the stored cursor: an unread address is never "nothing new".
            w["last_signature"] = last.get(w["address"])
            print(f"[solana] {w['address']} UNREADABLE: {w['error']} — not an all-clear")

    # Which addresses each new signature belongs to, oldest first.
    owners: dict[str, list] = {}
    for w in report["wallets"]:
        if not w["read_ok"] or (w["first_run"] and not backfill):
            continue
        for sig in reversed(w["new_signatures"]):
            owners.setdefault(sig, []).append(w["address"])
    pending = [] if backfill else [p for p in previous.get("pending") or [] if isinstance(p, dict)]
    for p in pending:
        owners.setdefault(p["signature"], list(p.get("addresses") or []))
    tries = {p["signature"]: int(p.get("tries") or 0) for p in pending}

    seen_payees = set(previous.get("seen_payees") or [])
    seen_payers = set(previous.get("seen_payers") or [])
    history = [] if backfill else list(previous.get("history") or [])
    recent = [] if backfill else list(previous.get("recent") or [])
    alerted = list(previous.get("alerted") or [])
    alerted_set = set(alerted)
    findings, still_pending, decoded = [], [], []
    for sig, where in owners.items():
        tx = (cache or {}).get(sig)
        err = None
        if not isinstance(tx, dict) or "_error" in tx:
            tx, err = sw.fetch_transaction(sig)
            time.sleep(PACE_SECONDS)
            if cache is not None and tx:
                cache[sig] = tx
        if err or not tx:
            n = tries.get(sig, 0) + 1
            if n < sw.HOLD_RUNS and not backfill:
                still_pending.append({"signature": sig, "addresses": where, "tries": n})
                print(f"[solana] {sig[:16]}… unreadable ({err}); held, try {n} of {sw.HOLD_RUNS}")
            elif not backfill:
                findings.append({"kind": sw.KIND_UNREADABLE, "severity": "HIGH",
                                 "signature": sig, "addresses": where, "error": err})
                if alert_solana_activity(where[0], [sig], None):
                    alerted.append(f"{sw.KIND_UNREADABLE}:{sig}")
            continue
        role = "cluster" if any((addresses.get(a) or {}).get("role") == "cluster" for a in where) \
            else "lead"
        row = decode_for(tx, role, where[0], keys, accounts)
        row["net"] = sf.net_flows(tx, keys) if role == "cluster" else {}
        row["role"] = role
        row["addresses"] = where
        decoded.append(row)
        if not backfill:
            for f in sw.judge(row, role=role, seen_payees=seen_payees, seen_payers=seen_payers,
                              his_evm=his_evm, his_raw=his_raw, cluster=cluster, his=his):
                findings.append(f)
                key = sw.finding_key(f)
                if key in alerted_set:
                    continue
                party = (f.get("hl_account") or (f.get("recipient") if f.get("recipient_kind") == "evm" else None)
                         or (f.get("payer") if f.get("payer_kind") == "evm" else None))
                state = hl_state(party) if party else None
                level = f["severity"]
                if f["kind"] == sw.KIND_CIRCLE_IN_OUTSIDE and (state or {}).get("read_ok") and (
                        float((state or {}).get("account_value") or 0) > 0 or (state or {}).get("fills")):
                    level = "CRITICAL"
                print(f"[solana] {level} {f['kind']} tx {sig}")
                if alert_solana_flow(f, level, state):
                    alerted.append(key)
                    alerted_set.add(key)
        if role == "cluster":
            payees, payers = sw.parties(row)
            seen_payees |= payees
            seen_payers |= payers
            c = sw.compact(row, his)
            if c["circle_in"] or c["circle_out"] or c["he_paid"] or c["paid_him"]:
                history.append(c)
        recent.append({**sw.compact(row, his), "role": role, "addresses": where})

    if not backfill:
        notice([r for r in decoded if r.get("role") == "cluster"], keys)
    unique = {}
    for r in history:
        unique[r.get("signature")] = r
    history = sorted(unique.values(), key=lambda r: r.get("block_time") or 0)
    report.update({
        "pending": still_pending,
        "findings": ((previous.get("findings") or []) + findings)[-sw.KEEP_FINDINGS:],
        "alerted": alerted[-sw.KEEP_ALERTED:],
        "seen_payees": sorted(seen_payees), "seen_payers": sorted(seen_payers),
        "recent": recent[-sw.KEEP_RECENT:],
        "history": history,
        "summary": sw.summarise(history),
        "his_keys": sorted(keys), "his_token_accounts": sorted(accounts),
        "decoded_this_run": len(decoded),
    })
    if backfill:
        report["backfilled_at"] = report["computed_at"]
        atomic_write_json(sw.WATCH_DIR / SEED_NAME, report)
    elif previous.get("backfilled_at"):
        report["backfilled_at"] = previous["backfilled_at"]
    sw.save(report)
    for w in report["wallets"]:
        if w["read_ok"]:
            print(f"[solana] {w['address']} ({w.get('role')}) last activity {w['last_activity']}, "
                  f"{len(w['new_signatures'])} new signature(s)"
                  + (" (first run: baseline recorded, no alert)" if w["first_run"] and not backfill else ""))
    print(f"[solana] decoded {len(decoded)} transaction(s), {len(findings)} finding(s), "
          f"{len(still_pending)} held; history {len(history)} money row(s); "
          f"seen {len(seen_payees)} payee(s), {len(seen_payers)} payer(s)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--cache", help="JSON of signature -> transaction to reuse and extend")
    args = ap.parse_args(argv)
    cache = None
    if args.cache:
        try:
            with open(args.cache, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, ValueError):
            cache = {}
    code = run(backfill=args.backfill, cache=cache)
    if args.cache and cache is not None:
        with open(args.cache, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
