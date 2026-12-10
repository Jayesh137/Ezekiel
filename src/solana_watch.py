# src/solana_watch.py
"""His Solana wallet, read transaction by transaction.

Decoding the target's CCTP transfers on 2026-09-10 found 23 burns, $22.75M,
minting to 2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv. That address is a
USDC TOKEN ACCOUNT (measured 2026-12-09); the wallet that owns it and signs
everything he does on Solana is 3ZhLGSCbnm1jsgfviS8fXmdzD1Z55MduG38Rgy6y9G9s
(748 transactions, 2024-01-01..2026-09-21; 762 with the token account's). Until 2026-12-09 the watch held
only the token account and paged HIGH on any new signature without reading
it, so it could neither say what happened nor see the wallet's own moves.

Now every new transaction of every address in data/labels/solana_addresses.json
is fetched and decoded (src/solana_flows.py), and judged:

- **A Circle deposit into his Solana wallet names its payer** on the source
  chain: P160F's three Ethereum burns of 2025-01-19 ($2.1M) were invisible to
  every detector, because Circle-flow monitoring reads only Hyperliquid's
  chain. An outside payer alerts HIGH (CRITICAL when Hyperliquid already shows
  the payer in use).
- **A Circle burn from his Solana wallet names where it goes**, including the
  Hyperliquid account a cctp-forward hook credits: an outside recipient is
  CRITICAL.
- **A person paid by him, or paying him, never seen before** (stablecoins of
  $1,000 or more, or 5 SOL; spam tokens carry no value and never count) alerts
  HIGH. The seen sets are seeded from his whole history.
- A transaction that cannot be fetched is held and retried; still unreadable
  after HOLD_RUNS runs, it alerts HIGH. Rule 5: unread is never "nothing".

`role` in the labels file decides the judging: "cluster" addresses are his;
"lead" addresses are watched for a bridge out (a linked wallet reaching
Hyperliquid), nothing else.
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils import DATA_DIR, save_latest

RPC_URL = "https://api.mainnet-beta.solana.com"
# getTransaction is rate-limited hard on the public endpoint (429s measured
# 2026-12-09); Tatum's keyless gateway serves it.
TATUM_URL = "https://solana-mainnet.gateway.tatum.io"
SIGNATURE_HOSTS = (RPC_URL, TATUM_URL)
TRANSACTION_HOSTS = (TATUM_URL, RPC_URL)
LABELS_PATH = DATA_DIR / "labels" / "solana_addresses.json"
WATCH_DIR = DATA_DIR / "solana"

HYPERCORE_DOMAIN = 19
MIN_DOLLARS = 1_000.0
MIN_SOL = 5.0
HOLD_RUNS = 3
KEEP_RECENT = 60
KEEP_FINDINGS = 200
KEEP_ALERTED = 2_000
MAX_NEW_PER_ADDRESS = 1_000

KIND_CIRCLE_OUT_OUTSIDE = "his_solana_wallet_sent_circle_outside"
KIND_CIRCLE_IN_OUTSIDE = "outside_payer_funded_his_solana_wallet"
KIND_NEW_PAYEE = "his_solana_wallet_paid_new_address"
KIND_NEW_PAYER = "new_address_paid_his_solana_wallet"
KIND_LEAD_BRIDGED = "linked_solana_wallet_bridged_out"
KIND_UNREADABLE = "unreadable_solana_transaction"


def load_addresses(path: Path | None = None) -> dict:
    try:
        with open(path or LABELS_PATH) as f:
            doc = json.load(f)
        return doc.get("addresses") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def his_keys(addresses: dict) -> tuple[set, set]:
    """(his wallet keys, his token accounts) from the labels. A cluster entry
    with no `kind` is read as a wallet, as the file held before 2026-12-09."""
    keys, accounts = set(), set()
    for address, meta in (addresses or {}).items():
        meta = meta or {}
        if meta.get("role") != "cluster":
            continue
        if meta.get("kind") == "token_account":
            accounts.add(address)
            if meta.get("owner"):
                keys.add(meta["owner"])
        else:
            keys.add(address)
    return keys, accounts


def _post_json(url, body, post, timeout):
    r = post(url, json=body, timeout=timeout)
    return r.json()


def rpc(method: str, params: list, hosts, *, post=None, timeout: float = 30.0,
        sleep=time.sleep) -> tuple:
    """(result, error): the first host that answers, retried once on a rate limit."""
    import requests
    post = post or requests.post
    errors = []
    for url in hosts:
        for attempt in range(2):
            try:
                doc = _post_json(url, {"jsonrpc": "2.0", "id": 1, "method": method,
                                       "params": params}, post, timeout)
            except Exception as exc:                  # noqa: BLE001 - transport
                errors.append(f"{type(exc).__name__}: {exc}")
                break
            if isinstance(doc, dict) and "result" in doc and not doc.get("error"):
                return doc["result"], None
            err = str((doc or {}).get("error") if isinstance(doc, dict) else doc)
            errors.append(err[:200])
            if "429" in err or "rate" in err.lower():
                sleep(1.5 * (attempt + 1))
                continue
            break
    return None, "; ".join(errors) or "no host answered"


def fetch_signatures(address: str, *, post=None, limit: int = 25, until: str | None = None,
                     timeout: float = 30.0, sleep=time.sleep) -> tuple[list, str | None]:
    """Signatures newest first, stopping at `until` (exclusive). (rows, error)."""
    options = {"limit": limit}
    if until:
        options["until"] = until
    rows, err = rpc("getSignaturesForAddress", [address, options], SIGNATURE_HOSTS,
                    post=post, timeout=timeout, sleep=sleep)
    if err is not None:
        return [], err
    return (rows if isinstance(rows, list) else []), None


def fetch_transaction(signature: str, *, post=None, timeout: float = 30.0) -> tuple:
    tx, err = rpc("getTransaction", [signature, {"encoding": "jsonParsed",
                                                 "maxSupportedTransactionVersion": 0}],
                  TRANSACTION_HOSTS, post=post, timeout=timeout)
    if err is None and not isinstance(tx, dict):
        return None, "transaction not found"
    return tx, err


def new_since(rows: list, last_signature: str | None) -> list:
    """Signatures newer than the one recorded last time. Pure."""
    out = []
    for row in rows or []:
        sig = row.get("signature") if isinstance(row, dict) else None
        if not sig or sig == last_signature:
            break
        out.append(row)
    return out


def build_report(addresses: dict, readings: dict, previous: dict) -> dict:
    """`readings`: address -> (rows, error). `previous`: address -> last signature."""
    wallets = []
    for addr, meta in addresses.items():
        rows, err = readings.get(addr, ([], "not read"))
        last = previous.get(addr)
        fresh = new_since(rows, last) if not err else []
        newest = rows[0].get("signature") if rows and isinstance(rows[0], dict) else last
        latest_time = None
        for r in rows:
            if isinstance(r, dict) and r.get("blockTime"):
                latest_time = datetime.fromtimestamp(int(r["blockTime"]), tz=UTC).isoformat()
                break
        wallets.append({"address": addr, "role": meta.get("role"), "kind": meta.get("kind"),
                        "provenance": meta.get("provenance"), "read_ok": err is None,
                        "error": err, "last_signature": newest,
                        "last_activity": latest_time,
                        "new_signatures": [r.get("signature") for r in fresh],
                        "first_run": last is None})
    return {"computed_at": datetime.now(UTC).isoformat(), "watched": len(addresses),
            "wallets": wallets}


def _big(asset, amount) -> bool:
    from src.solana_flows import SOL, is_dollars
    if amount is None:
        return False
    if is_dollars(asset):
        return amount >= MIN_DOLLARS
    return asset == SOL and amount >= MIN_SOL


def judge(row: dict, *, role: str, seen_payees: set, seen_payers: set,
          his_evm: set, his_raw: set, cluster: set, his: set) -> list[dict]:
    """Findings in one decoded transaction (src/solana_flows.decode). Pure.

    `his_evm`/`his_raw`/`cluster`: his EVM addresses, his bytes32 identities and
    his Hyperliquid accounts (scripts/check_circle_flows.his_identities). `his`:
    his Solana keys and token accounts.
    """
    out = []
    base = {"signature": row.get("signature"), "block_time": row.get("block_time")}

    def his_party(address, raw=None) -> bool:
        a = str(address or "")
        return (a.lower() in his_evm or a in his or (raw or "").lower() in his_raw)

    for c in row.get("circle_out") or []:
        account = (c.get("hl_account") or "").lower() or None
        to_him = his_party(c.get("recipient"), c.get("recipient_raw"))
        to_hl = c.get("destination_domain") == HYPERCORE_DOMAIN
        if role == "lead":
            if to_hl or c.get("recipient_kind") == "evm":
                out.append({**base, **c, "kind": KIND_LEAD_BRIDGED, "severity": "HIGH"})
            continue
        if account and account not in cluster or (not account and not to_him):
            out.append({**base, **c, "kind": KIND_CIRCLE_OUT_OUTSIDE, "severity": "CRITICAL"})
    if role != "cluster":
        return out
    out.extend({**base, **c, "kind": KIND_CIRCLE_IN_OUTSIDE, "severity": "HIGH"}
               for c in row.get("circle_in") or []
               if not his_party(c.get("payer"), c.get("payer_raw")))
    out.extend({**base, **p, "kind": KIND_NEW_PAYEE, "severity": "HIGH"}
               for p in row.get("he_paid") or []
               if p["to"] not in seen_payees and p["to"] not in his and _big(p["asset"], p["amount"]))
    for p in row.get("paid_him") or []:
        payer = p.get("authority") or p.get("from")
        if payer not in seen_payers and payer not in his and _big(p["asset"], p["amount"]):
            out.append({**base, **p, "kind": KIND_NEW_PAYER, "severity": "HIGH"})
    return out


def finding_key(row: dict) -> str:
    who = (row.get("payer") or row.get("to") or row.get("authority") or row.get("recipient")
           or row.get("hl_account") or "")
    return f"{row.get('kind')}:{row.get('signature')}:{who}"


def parties(row: dict) -> tuple[set, set]:
    """(people he paid, people who paid him) in one decoded transaction."""
    payees = {p["to"] for p in row.get("he_paid") or []}
    payers = {p.get("authority") or p.get("from") for p in row.get("paid_him") or []}
    payers |= {c.get("payer") for c in row.get("circle_in") or []}
    payers.discard(None)
    return payees, payers


def compact(row: dict, his: set) -> dict:
    """What the record and the Connected-wallets page keep of a decoded row."""
    return {"signature": row.get("signature"), "block_time": row.get("block_time"),
            "failed": row.get("failed"), "signed_by_him": row.get("signed_by_him"),
            "programs": (row.get("programs") or [])[:8],
            "circle_in": row.get("circle_in") or [], "circle_out": row.get("circle_out") or [],
            "he_paid": [p for p in row.get("he_paid") or [] if _big(p["asset"], p["amount"])],
            "paid_him": [p for p in row.get("paid_him") or [] if _big(p["asset"], p["amount"])]}


def summarise(rows: list[dict]) -> dict:
    """His Solana history in totals, for the record and the dashboard. Pure."""
    from collections import Counter
    circle_in, circle_out, payees, payers = {}, {}, {}, {}
    programs = Counter()

    def add(table, key, amount, ts, field="usd"):
        # Circle rows are dollars; a payment row is in units of its asset (SOL
        # is SOL, not dollars).
        t = table.setdefault(key, {"count": 0, field: 0.0, "first": ts, "last": ts})
        t["count"] += 1
        t[field] = round(t[field] + float(amount or 0), 6 if field == "amount" else 2)
        t["first"] = min(x for x in (t["first"], ts) if x) if ts else t["first"]
        t["last"] = max(x for x in (t["last"], ts) if x) if ts else t["last"]

    from src.solana_flows import is_dollars
    times = [r.get("block_time") for r in rows if r.get("block_time")]
    for r in rows:
        ts = r.get("block_time")
        programs.update(r.get("programs") or [])
        for c in r.get("circle_in") or []:
            add(circle_in, f"{c.get('payer')}|{c.get('source_domain')}", c.get("amount_usd"), ts)
        for c in r.get("circle_out") or []:
            add(circle_out, f"{c.get('recipient')}|{c.get('destination_domain')}|{c.get('hl_account') or ''}",
                c.get("amount_usd"), ts)
        for p in r.get("he_paid") or []:
            if is_dollars(p["asset"]) or p["asset"] == "SOL":
                add(payees, f"{p['to']}|{p['asset']}", p["amount"], ts, "amount")
        for p in r.get("paid_him") or []:
            if is_dollars(p["asset"]) or p["asset"] == "SOL":
                add(payers, f"{p.get('authority') or p.get('from')}|{p['asset']}", p["amount"], ts,
                    "amount")

    def rows_of(table, names):
        out = []
        for key, t in sorted(table.items(), key=lambda kv: -(kv[1].get("usd") or kv[1].get("amount") or 0)):
            out.append({**dict(zip(names, key.split("|"), strict=False)), **t})
        return out

    return {"transactions": len(rows),
            "first": min(times) if times else None, "last": max(times) if times else None,
            "circle_in": rows_of(circle_in, ("payer", "source_domain")),
            "circle_out": rows_of(circle_out, ("recipient", "destination_domain", "hl_account")),
            "payees": rows_of(payees, ("address", "asset"))[:40],
            "payers": rows_of(payers, ("address", "asset"))[:40],
            "programs": programs.most_common(25)}


def save(report: dict) -> None:
    save_latest(str(WATCH_DIR), report)
