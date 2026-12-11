#!/usr/bin/env python3
"""Build data/connected/latest.json: every wallet tied to him, on any chain.

The Connected page and the phone's Linked tab read this file. It merges the
curated, sourced findings (research/connected_findings.json) with what the
detectors measured: config, the perimeter, the deposit sentinels, the trace
engine, the casebook, the roster, the close watch, the Solana watch and the
relay tripwire (src/connected.py). It decides nothing and alerts nobody.

It also reads, live, the spot his own wallets hold against his perp shorts:
ERC-20 and native balances over public RPC, and spot plus staked HYPE on
Hyperliquid through strict reads. A read that fails is recorded as unread,
never as zero (rule 6), and the hedge row says it is incomplete.

Runs in trace.yml after the casebook, the only writer of data/connected/.
    python scripts/build_connected.py [--no-balances]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import connected, utils  # noqa: E402

FINDINGS = ROOT / "research" / "connected_findings.json"
RPC_HOSTS = {
    "ethereum": ["https://ethereum-rpc.publicnode.com", "https://eth.drpc.org",
                 "https://1rpc.io/eth"],
    "arbitrum": ["https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com",
                 "https://arbitrum.drpc.org"],
}
TIMEOUT = (8, 20)
READ_SECONDS = 150.0        # step cap 4 min > this > one request's (8, 20)
INPUTS = {
    "perimeter": ("perimeter/latest.json", "computed_at"),
    "sentinels": ("deposit_sentinels/latest.json", "computed_at"),
    "casebook": ("casebook/latest.json", "computed_at"),
    "roster": ("roster/latest.json", "computed_at"),
    "watchlist": ("watchlist/latest.json", "computed_at"),
    "positions": ("watchlist/positions.json", "computed_at"),
    "solana": ("solana/latest.json", "computed_at"),
    "relays": ("relays/latest.json", "computed_at"),
    "base": ("base/latest.json", "computed_at"),
    "base_history": ("base_history/latest.json", "computed_at"),
    "trace": ("trace/latest.json", "computed_at"),
    "solana_labels": ("labels/solana_addresses.json", "updated"),
}


class OutOfTime(Exception):
    pass


def load_inputs(data_dir: Path) -> tuple[dict, dict]:
    """(documents, status). A file that cannot be read is None and says so:
    the page must tell 'unavailable' from 'nothing there' (rule 5)."""
    docs, status = {}, {}
    for name, (rel, key) in INPUTS.items():
        path = data_dir / rel
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            docs[name], status[name] = None, {"ok": False, "at": None, "error": "missing"}
            continue
        except (OSError, ValueError) as exc:
            docs[name], status[name] = None, {"ok": False, "at": None, "error": str(exc)[:200]}
            continue
        docs[name] = doc
        status[name] = {"ok": True, "at": doc.get(key) if isinstance(doc, dict) else None,
                        "error": None}
    return docs, status


def his_wallets(config: dict) -> list[str]:
    """The target and his configured wallets: ground truth, never a tier."""
    out = [config.get("target_wallet") or ""] + list(config.get("known_self_wallets") or [])
    seen, keep = set(), []
    for a in out:
        a = (a or "").lower()
        if connected.kind_of(a) == "evm" and a not in seen:
            seen.add(a)
            keep.append(a)
    return keep


def rpc(chain: str, method: str, params: list, *, post=None, deadline=None):
    """One JSON-RPC call, trying each host in turn. Raises when none answers."""
    import requests

    post = post or requests.post
    last = None
    for host in RPC_HOSTS.get(chain) or []:
        if deadline is not None and time.monotonic() > deadline:
            raise OutOfTime(f"{chain} read budget spent")
        try:
            body = post(host, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                    "params": params}, timeout=TIMEOUT).json()
        except Exception as exc:  # noqa: BLE001 - any transport fault: next host
            last = exc
            continue
        if isinstance(body, dict) and "result" in body and body["result"] is not None:
            return body["result"]
        last = RuntimeError(str((body or {}).get("error") if isinstance(body, dict) else body)[:200])
    raise RuntimeError(f"no {chain} host answered {method}: {last}")


def _word(address: str) -> str:
    return "0" * 24 + address.lower()[2:]


def read_evm(tokens: list[dict], wallets: list[str], *, call=None, deadline=None) -> list[dict]:
    """Balance of every token in every wallet, in the perp coin's units."""
    call = call or rpc
    out = []
    for t in tokens:
        rate, rate_error = 1.0, None
        if t.get("rate"):
            spec = t["rate"]
            data = spec["call"] + (format(int(spec["arg"]), "064x") if spec.get("arg") else "")
            try:
                rate = int(call(t["chain"], "eth_call", [{"to": t["contract"], "data": data},
                                                          "latest"], deadline=deadline), 16) / 1e18
            except Exception as exc:  # noqa: BLE001
                rate, rate_error = None, f"rate unread: {exc}"[:200]
        for w in wallets:
            row = {"wallet": w, "chain": t["chain"], "token": t["token"], "coin": t["coin"],
                   "amount": None, "rate": rate, "underlying": None, "error": rate_error}
            try:
                if t.get("native"):
                    raw = call(t["chain"], "eth_getBalance", [w, "latest"], deadline=deadline)
                else:
                    raw = call(t["chain"], "eth_call",
                               [{"to": t["contract"], "data": "0x70a08231" + _word(w)}, "latest"],
                               deadline=deadline)
                row["amount"] = int(raw, 16) / 10 ** int(t.get("decimals") or 18)
            except Exception as exc:  # noqa: BLE001
                row["error"] = "; ".join(filter(None, [rate_error, str(exc)[:200]]))
            if row["amount"] is not None and rate is not None:
                row["underlying"] = row["amount"] * rate
            out.append(row)
    return out


def read_hyperliquid(tokens: list[dict], wallets: list[str], *, post=None,
                     deadline=None) -> list[dict]:
    """Spot plus staked balance of each token on each account (strict reads:
    utils.hl_post answers [] on failure, which would read as a zero balance)."""
    if post is None:
        from src.cctp_feed import strict_post

        def post(body):
            return strict_post(body, timeout=30, retries=2)
    out = []
    for t in tokens:
        for w in wallets:
            row = {"wallet": w, "chain": "hyperliquid", "token": t["token"], "coin": t["coin"],
                   "amount": None, "rate": 1.0, "underlying": None, "error": None}
            try:
                if deadline is not None and time.monotonic() > deadline:
                    raise OutOfTime("hyperliquid read budget spent")
                spot = post({"type": "spotClearinghouseState", "user": w})
                if not isinstance(spot, dict) or not isinstance(spot.get("balances"), list):
                    raise RuntimeError("spotClearinghouseState answered no balances list")
                amount = sum(float(b.get("total") or 0) for b in spot["balances"]
                             if b.get("coin") == t.get("spot"))
                if t.get("staked"):
                    st = post({"type": "delegatorSummary", "user": w})
                    if not isinstance(st, dict) or "delegated" not in st:
                        raise RuntimeError("delegatorSummary answered no delegated field")
                    amount += sum(float(st.get(k) or 0) for k in
                                  ("delegated", "undelegated", "totalPendingWithdrawal"))
                row["amount"] = row["underlying"] = amount
            except Exception as exc:  # noqa: BLE001
                row["error"] = str(exc)[:200]
            out.append(row)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-balances", action="store_true",
                        help="skip the live balance reads (hedges stay empty)")
    args = parser.parse_args(argv)

    config = utils.load_config()
    findings = json.loads(FINDINGS.read_text(encoding="utf-8"))
    docs, status = load_inputs(utils.DATA_DIR)

    holdings = None
    if not args.no_balances:
        deadline = time.monotonic() + READ_SECONDS
        tokens = findings.get("hedge_tokens") or {}
        wallets = his_wallets(config)
        holdings = read_evm(tokens.get("evm") or [], wallets, deadline=deadline)
        holdings += read_hyperliquid(tokens.get("hyperliquid") or [], wallets, deadline=deadline)
        failed = [h for h in holdings if h.get("error")]
        status["balances"] = {"ok": not failed, "at": datetime.now(UTC).isoformat(),
                              "error": f"{len(failed)} of {len(holdings)} reads failed"
                              if failed else None}

    doc = connected.build(findings, config, holdings=holdings, inputs=status,
                          computed_at=datetime.now(UTC).isoformat(), **docs)
    doc["hedge_note"] = ("Spot is plain token balances on Ethereum and spot plus staked HYPE "
                         "on Hyperliquid, in his configured wallets. DeFi positions and loans "
                         "are not read, so a figure can be off in either direction.")
    utils.save_latest(str(utils.DATA_DIR / "connected"), doc)

    c = doc["counts"]
    print(f"[connected] {c['wallets']} wallet(s): "
          + ", ".join(f"{k} {v}" for k, v in c["by_status"].items() if v)
          + f"; {c['on_hl']} on Hyperliquid, {c['solana']} on Solana")
    for h in doc["hedges"]:
        cov = "unread" if h["coverage"] is None else f"{h['coverage']:.0%}"
        print(f"[connected] hedge {h['coin']}: short {h['short']:,.2f} vs spot {h['spot']:,.2f} "
              f"({cov}, {h['reading']}{'' if h['complete'] else ', incomplete'})")
    bad = [k for k, v in status.items() if not v.get("ok")]
    if bad:
        print(f"[connected] unavailable or incomplete inputs: {', '.join(bad)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
