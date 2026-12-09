# src/chain/bridges.py
"""Where a bridge transfer actually went, read from the transaction itself.

A trail that "ends at a bridge" is not a dead end: the destination chain and
the recipient are in the calldata. Blockscout returns it decoded for verified
contracts, with no key. Decoded live on 2026-09-10 for every CCTP transfer the
target ever made (51 of 52):

    CctpExtension -> HyperEVM (domain 19): 18 tx, $66,461,024, hookData
        "cctp-forward" + <the target's own address>  -- his own HL account
    CCTP v1/v2 -> Solana (domain 5):   23 tx, $22,751,990, one recipient
    CCTP v2 -> Ethereum (domain 0):    10 tx, $9,999,999, himself
    SocketGateway (175 tx, $320M):      receiver = himself

So the $66M "to infrastructure" was him depositing into his own Hyperliquid
account through Circle, the Solana address is a cluster wallet nobody knew,
and a future CCTP deposit whose hook names a DIFFERENT Hyperliquid account is
the exact tripwire for a fresh account funded this way.

Pure decoders take the Blockscout transaction document; `decode_transfers`
does the I/O with an injectable fetch and a permanent per-hash cache — a
transaction's calldata never changes.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

# Circle CCTP domain ids -> chain names, from Circle's own table
# (developers.circle.com/cctp/cctp-supported-blockchains, read 2026-09-16).
# The earlier hand-kept map stopped at 19 with gaps, so `0xf078969e…`'s five
# CCTP burns to domain 15 — $32.8M between 2026-08-15 and 09-15 — decoded as
# "domain-15": a chain nobody could name was a chain nobody went to look at.
# It is Monad.
CCTP_DOMAINS = {0: "ethereum", 1: "avalanche", 2: "optimism", 3: "arbitrum",
                5: "solana", 6: "base", 7: "polygon", 9: "aptos", 10: "unichain",
                11: "linea", 12: "codex", 13: "sonic", 14: "worldchain", 15: "monad",
                16: "sei", 17: "bsc", 18: "xdc", 19: "hyperevm", 21: "ink", 22: "plume",
                25: "starknet", 26: "arc", 27: "stellar", 28: "edge", 29: "injective",
                30: "morph", 31: "pharos", 32: "cronos", 33: "plasma", 37: "xlayer"}

# Blockscout hosts per chain, as in src/chain/activity.py.
HOSTS = {
    "arbitrum": "https://arbitrum.blockscout.com",
    "ethereum": "https://eth.blockscout.com",
    "base": "https://base.blockscout.com",
    "optimism": "https://optimism.blockscout.com",
    "polygon": "https://polygon.blockscout.com",
}

CACHE_NAME = "bridge_decodes.json"

# When Blockscout cannot serve a transaction - arbitrum/base/polygon answer 403
# to every client (measured 2026-12-08), Monad has no host, and an index hole
# answers 404 - its receipt and calldata are read over public JSON-RPC instead.
# Hosts are tried in order. Measured 2026-12-09 on his 15 unread burns:
# arb1.arbitrum.io failed to decode 2 receipts that drpc and blastapi served;
# rpc.monad.xyz answers 429 to a burst, so it is paced and retried.
RPC_HOSTS = {
    "arbitrum": ("https://arbitrum.drpc.org", "https://arbitrum-one.public.blastapi.io",
                 "https://arb1.arbitrum.io/rpc"),
    "ethereum": ("https://ethereum-rpc.publicnode.com", "https://eth.drpc.org"),
    "base": ("https://mainnet.base.org", "https://base.drpc.org"),
    "optimism": ("https://mainnet.optimism.io", "https://optimism.drpc.org"),
    "polygon": ("https://polygon-bor-rpc.publicnode.com", "https://polygon.drpc.org"),
    "monad": ("https://rpc.monad.xyz", "https://rpc1.monad.xyz"),
}
RPC_ATTEMPTS = 3          # per host, on a rate limit only
RPC_TIMEOUT = (10, 20)    # connect, read: a hung host costs 30 s, not minutes

# TokenMessenger's DepositForBurn, v1 and v2. Read off his own receipts
# (2026-12-09): v1 from 0xbd3fa81b... (Ethereum) and 0x19330d10... (Arbitrum),
# 160 bytes of data; v2 from 0x28b5a0e9... on every chain, 256 bytes plain and
# 320 with hook data. Over 79 burns Blockscout had decoded, the event gave
# the same domain, recipient and account every time.
DEPOSIT_FOR_BURN_V1 = "0x2fa9ca894982930190727e75500a97d8dc500233a5065e0f3126c48fbe0343c0"
DEPOSIT_FOR_BURN_V2 = "0x0c8c1cbdc5190613ebd485511d4e2812cfa45eecb79d845893331fedad5130a5"

# SocketGateway, at the same address on every chain it is deployed on.
SOCKET_GATEWAYS = {"0x3a23f943181408eac424116af7b7790c94cb97a5"}

_ADDR = re.compile(r"^[0-9a-f]{40}$")


def _bytes32_to_address(value: str) -> str | None:
    """A bytes32 holding a left-padded EVM address -> 0x address, else None."""
    v = (value or "").lower()
    if v.startswith("0x"):
        v = v[2:]
    if len(v) != 64 or not v.startswith("0" * 24) or not _ADDR.match(v[24:]):
        return None
    addr = v[24:]
    # A word with more than eight zero nibbles at the top of its address part
    # is a number (an amount, a flag), not an address: 0x000000e8d4a51000 is
    # one million USDC, not a wallet.
    if addr.startswith("0" * 8):
        return None
    return "0x" + addr


def _hook_account(hook: str) -> str | None:
    """The account named by the CCTP extension's hook data.

    Circle's CctpForwarderHookData uses version 0 at bytes 24-27 and the
    recipient at bytes 32-51. Bytes after the recipient are destinationId
    and optional extension data, not address padding. Magic/length fields
    are not checked by the on-chain parser; we follow its version boundary.
    """
    h = (hook or "").lower()
    if h.startswith("0x"):
        h = h[2:]
    if len(h) < 104 or len(h) % 2 or not re.fullmatch(r"[0-9a-f]+", h):
        return None
    if h[48:56] != "00000000":
        return None
    address = h[64:104]
    return "0x" + address if address != "0" * 40 else None


def decode_cctp(params: dict) -> dict | None:
    """CCTP depositForBurn (v1 and v2): destination domain and mint recipient."""
    if "destinationDomain" not in params:
        return None
    try:
        domain = int(params["destinationDomain"])
    except (TypeError, ValueError):
        return None
    recip = str(params.get("mintRecipient") or "")
    return {"protocol": "cctp", "domain": domain,
            "chain": CCTP_DOMAINS.get(domain, f"domain-{domain}"),
            "recipient": _bytes32_to_address(recip) or recip.lower(),
            "hl_account": None}


def decode_cctp_extension(params: dict) -> dict | None:
    """Hyperliquid's CctpExtension: batchDepositForBurnWithAuth.

    `_depositForBurnData` is (amount, destinationDomain, mintRecipient,
    destinationCaller, maxFee, minFinalityThreshold, hookData). The mint
    recipient is a forwarder contract on HyperEVM; the account credited on
    HyperCore is in the hook data after the "cctp-forward" tag.
    """
    data = params.get("_depositForBurnData")
    if not isinstance(data, (list, tuple)) or len(data) < 7:
        return None
    try:
        domain = int(data[1])
    except (TypeError, ValueError):
        return None
    hook = str(data[6] or "")
    return {"protocol": "cctp_extension", "domain": domain,
            "chain": CCTP_DOMAINS.get(domain, f"domain-{domain}"),
            "recipient": _bytes32_to_address(str(data[2])) or str(data[2]).lower(),
            "hl_account": _hook_account(hook)}


def decode_socket(raw_input: str, sender: str, token: str | None = None) -> dict | None:
    """SocketGateway routes are not verified for decoding; the receiver is
    the first address-like word after the 4-byte route id and 4-byte selector.
    Observed 2026-09-10 (routes 0x18c and 0x1aa): amount, a small constant,
    receiver, token. Reported as a heuristic."""
    h = (raw_input or "").lower()
    if h.startswith("0x"):
        h = h[2:]
    if len(h) < 16:
        return None
    words = [h[i:i + 64] for i in range(16, len(h) - 63, 64)]
    skip = {(token or "").lower()}
    for w in words:
        a = _bytes32_to_address(w)
        if a and a not in skip:
            return {"protocol": "socket", "domain": None, "chain": None,
                    "recipient": a, "hl_account": None, "heuristic": True}
    return None


def decode_burn_logs(logs) -> dict | None:
    """The first CCTP DepositForBurn in a receipt's logs -> a destination.

    The event carries what the calldata does: data words are amount,
    mintRecipient, destinationDomain, ... and, in v2, hookData as a dynamic
    `bytes` at the offset in word 6. A burn WITH hook data is read as
    Hyperliquid's extension: its mint recipient is a forwarder contract and
    the account is in the hook, so a hook naming no account is never judged
    on the forwarder (decode_transfers) - exactly as the calldata path treats
    an extension burn whose hook it cannot read.
    """
    for log in logs or []:
        if not isinstance(log, dict):
            continue
        topics = [str(t).lower() for t in log.get("topics") or []]
        if not topics or topics[0] not in (DEPOSIT_FOR_BURN_V1, DEPOSIT_FOR_BURN_V2):
            continue
        data = str(log.get("data") or "").lower()
        data = data[2:] if data.startswith("0x") else data
        words = [data[i:i + 64] for i in range(0, len(data) - 63, 64)]
        hook = ""
        try:
            domain = int(words[2], 16)
            if topics[0] == DEPOSIT_FOR_BURN_V2:
                start = int(words[6], 16) * 2
                length = int(data[start:start + 64], 16) * 2
                hook = data[start + 64:start + 64 + length]
        except (IndexError, ValueError):
            continue
        recipient = _bytes32_to_address(words[1]) or "0x" + words[1]
        return {"protocol": "cctp_extension" if hook else "cctp", "domain": domain,
                "chain": CCTP_DOMAINS.get(domain, f"domain-{domain}"),
                "recipient": recipient,
                "hl_account": _hook_account(hook) if hook else None}
    return None


def decode_transaction(tx: dict, sender: str, token: str | None = None) -> dict | None:
    """One transaction document -> a bridge destination, or None.

    Blockscout's documents carry decoded calldata; one built from a receipt
    (fetch_rpc_transaction) carries the receipt's logs instead."""
    di = tx.get("decoded_input") if isinstance(tx, dict) else None
    params = {}
    if isinstance(di, dict):
        for p in di.get("parameters") or []:
            if isinstance(p, dict) and p.get("name"):
                params[p["name"]] = p.get("value")
    if "_depositForBurnData" in params:
        return decode_cctp_extension(params)
    if "destinationDomain" in params:
        return decode_cctp(params)
    burn = decode_burn_logs((tx or {}).get("logs"))
    if burn:
        return burn
    to = (tx or {}).get("to") or {}
    if "socket" in (to.get("name") or "").lower() or (to.get("hash") or "").lower() in SOCKET_GATEWAYS:
        return decode_socket(tx.get("raw_input") or "", sender, token)
    return None


def fetch_rpc_transaction(tx_hash: str, chain: str, *, post=None, sleep=None) -> dict | None:
    """A transaction document built from its receipt and its calldata, over
    public JSON-RPC. None unless BOTH were read: a receipt alone cannot say
    which contract was called, calldata alone not where a burn went."""
    import time

    import requests
    post = post or requests.post
    sleep = time.sleep if sleep is None else sleep
    body = [{"jsonrpc": "2.0", "id": 1, "method": "eth_getTransactionReceipt", "params": [tx_hash]},
            {"jsonrpc": "2.0", "id": 2, "method": "eth_getTransactionByHash", "params": [tx_hash]}]
    for url in RPC_HOSTS.get((chain or "").lower(), ()):
        for attempt in range(RPC_ATTEMPTS):
            try:
                r = post(url, json=body, timeout=RPC_TIMEOUT)
                answer = r.json() if r.status_code == 200 else None
            except Exception:                         # noqa: BLE001 - transport
                answer = None
                r = None
            if answer is None and r is not None and r.status_code == 429:
                sleep(2.0 * (attempt + 1))
                continue
            got = ({x.get("id"): x.get("result") for x in answer if isinstance(x, dict)}
                   if isinstance(answer, list) else {})
            receipt, tx = got.get(1), got.get(2)
            if isinstance(receipt, dict) and isinstance(tx, dict):
                return {"hash": tx_hash, "decoded_input": None,
                        "to": {"hash": (tx.get("to") or "").lower(), "name": None},
                        "raw_input": tx.get("input") or "",
                        "logs": receipt.get("logs") or [],
                        "status": receipt.get("status"), "source": "rpc"}
            break                                     # not a rate limit: next host
    return None


def fetch_transaction(tx_hash: str, chain: str, *, get=None, post=None, sleep=None,
                      timeout: float = 45.0) -> dict | None:
    """Blockscout's document for a transaction, or one built from its receipt
    when Blockscout cannot serve it (refused, no host, an index hole)."""
    import requests
    host = HOSTS.get((chain or "").lower())
    if host:
        get = get or requests.get
        try:
            r = get(f"{host}/api/v2/transactions/{tx_hash}", timeout=timeout,
                    headers={"accept": "application/json"})
            doc = r.json() if r.status_code == 200 else None
            if isinstance(doc, dict):
                return doc
        except Exception:                             # noqa: BLE001 - transport
            pass
    return fetch_rpc_transaction(tx_hash, chain, post=post, sleep=sleep)


class DecodeCache:
    """tx hash -> decoded destination, permanent. A failed fetch is not cached."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self._table = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self._table = {}
        if not isinstance(self._table, dict):
            self._table = {}

    def get(self, tx_hash: str):
        return self._table.get((tx_hash or "").lower())

    def put(self, tx_hash: str, value) -> None:
        self._table[(tx_hash or "").lower()] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._table, indent=2, sort_keys=True))


def decode_transfers(records: list[dict], bridge_contracts: set, cluster: set,
                     cache: DecodeCache, *, fetch=None, max_lookups: int = 25,
                     sleep=None) -> tuple[list[dict], int]:
    """Decode every cluster -> bridge record. Returns (rows, lookups spent).

    `records` are substrate rows; one transaction may carry several rows, so
    decoding is per hash. A row whose recipient or Hyperliquid account is not
    a cluster address is marked `foreign`.
    """
    fetch = fetch or fetch_transaction
    cluster = {(c or "").lower() for c in cluster}
    bridges = {(b or "").lower() for b in bridge_contracts}
    spent = 0
    out: list[dict] = []
    seen_hashes: set = set()
    for rec in sorted(records, key=lambda r: -(r.get("ts") or 0)):
        src = (rec.get("src") or "").lower()
        dst = (rec.get("dst") or "").lower()
        h = (rec.get("tx_hash") or "").lower()
        if src not in cluster or dst not in bridges or not h or h in seen_hashes:
            continue
        seen_hashes.add(h)
        decoded = cache.get(h)
        if decoded is None:
            if spent >= max_lookups:
                out.append({"tx_hash": h, "chain": rec.get("chain"), "src": src,
                            "bridge": dst, "amount_usd": rec.get("amount_usd"),
                            "ts": rec.get("ts"), "status": "pending"})
                continue
            spent += 1
            tx = fetch(h, rec.get("chain") or "arbitrum")
            if sleep:
                sleep(0.5)
            if tx is None:
                out.append({"tx_hash": h, "chain": rec.get("chain"), "src": src,
                            "bridge": dst, "amount_usd": rec.get("amount_usd"),
                            "ts": rec.get("ts"), "status": "unreadable"})
                continue
            decoded = decode_transaction(tx, src, rec.get("token_address")) or {"protocol": None}
            cache.put(h, decoded)
        recipient = (decoded.get("recipient") or "") if decoded else ""
        hl_account = (decoded.get("hl_account") or "") if decoded else ""
        landing = hl_account or recipient
        foreign = bool(landing) and landing not in cluster and not (
            decoded.get("protocol") == "cctp_extension" and not hl_account)
        out.append({"tx_hash": h, "chain": rec.get("chain"), "src": src, "bridge": dst,
                    "amount_usd": rec.get("amount_usd"), "ts": rec.get("ts"),
                    "status": "decoded" if decoded.get("protocol") else "undecoded",
                    "protocol": decoded.get("protocol"),
                    "destination_chain": decoded.get("chain"),
                    "recipient": recipient or None,
                    "hl_account": hl_account or None,
                    "heuristic": bool(decoded.get("heuristic")),
                    "foreign": foreign})
    return out, spent


def summarise(rows: list[dict]) -> dict:
    by_dest: dict[str, dict] = {}
    for r in rows:
        if r.get("status") != "decoded":
            continue
        key = f"{r.get('destination_chain')}:{r.get('hl_account') or r.get('recipient')}"
        d = by_dest.setdefault(key, {"chain": r.get("destination_chain"),
                                     "address": r.get("hl_account") or r.get("recipient"),
                                     "protocols": set(), "transfers": 0, "usd": 0.0,
                                     "foreign": r.get("foreign")})
        d["protocols"].add(r.get("protocol"))
        d["transfers"] += 1
        d["usd"] += float(r.get("amount_usd") or 0)
    dests = [{**d, "protocols": sorted(p for p in d["protocols"] if p), "usd": round(d["usd"], 2)}
             for d in by_dest.values()]
    return {
        "computed_at": datetime.now(UTC).isoformat(),
        "transfers": len(rows),
        "decoded": sum(1 for r in rows if r.get("status") == "decoded"),
        "pending": sum(1 for r in rows if r.get("status") == "pending"),
        "unreadable": sum(1 for r in rows if r.get("status") == "unreadable"),
        "undecoded": sum(1 for r in rows if r.get("status") == "undecoded"),
        "foreign": [r for r in rows if r.get("foreign")],
        "destinations": sorted(dests, key=lambda d: -d["usd"]),
    }
