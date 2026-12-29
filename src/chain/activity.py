# src/chain/activity.py
"""How busy an address is on the whole chain, not just in our substrate.

The address-reuse vector rests on a destination belonging to ONE account. The
substrate can only count senders among wallets it has swept, so a router used
by two million people looked like a five-sender private address: measured
2026-09-10, SocketGateway (2.19M transactions), the Aave aToken, the CCTP
TokenMinter and Paraswap were all counted as "shared deposit addresses", and a
personal DeFi wallet with 84 substrate counterparties was graded a service.

Blockscout answers the global question without an API key: one call returns
whether the address has code and how many transactions and token transfers it
has ever had. That number is what separates an exchange hot wallet (millions)
from a person (hundreds or thousands) and from a deposit address (tens).

Every lookup is cached. Activity only grows, so a reading is re-taken only
after it ages; a failed read is never cached, and a caller must treat None as
"could not tell", never as "quiet".
"""

import json
import re
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import requests

# Above this many transactions plus token transfers an address is shared
# infrastructure whatever its bytecode says. Exchange hot wallets and routers
# sit in the hundreds of thousands to millions; the busiest personal wallet in
# the cluster (0x236f233d..., a heavy DeFi user) is under 4,000.
BUSY_ACTIVITY = 20_000

# Re-read an address this long after its last reading. A quiet address can
# become a router; a router never becomes quiet.
REFRESH_DAYS = 30

HOSTS = {
    "arbitrum": "https://arbitrum.blockscout.com",
    "ethereum": "https://eth.blockscout.com",
    "base": "https://base.blockscout.com",
    "optimism": "https://optimism.blockscout.com",
    "polygon": "https://polygon.blockscout.com",
}

# Chains with no Blockscout instance but a public JSON-RPC. The reading is
# thinner — bytecode, and the NONCE (transactions the address sent) standing in
# for activity — but it is the difference between "a contract" and "could not
# tell". Without it, every Monad address stayed unmeasured for ever: measured
# 2026-09-16, the new-payee tripwire held the aMonUSDC token as "not yet
# measured" run after run, and a genuinely new wallet there could never alert.
# A receive-only deposit address has a low nonce and reads quiet, which for the
# vectors that ask (a new payee, a sentinel sender) is the interesting answer.
RPC_HOSTS = {
    "monad": "https://rpc.monad.xyz",
    # Both are chains of his world (bsc is an enabled chain; HyperEVM is where
    # his Circle flows settle) and had no reader at all: every address on them
    # stayed unmeasured for ever (2026-12-11).
    "bsc": "https://bsc-rpc.publicnode.com",
    "hyperevm": "https://rpc.hyperliquid.xyz/evm",
}

# Chains whose Blockscout host is GATED: arbitrum/base/polygon.blockscout.com
# answer 403 behind Cloudflare to every client (measured 2026-12-08 with three
# user agents; api.blockscout.com wants a key, 402), and every reading on them
# had failed since 2026-10-06. When the host refuses access - never on a
# transient error - the reading comes from the chain's public RPC instead, with
# the same limits as Monad's: bytecode, and the nonce standing in for activity.
RPC_FALLBACK = {
    "arbitrum": "https://arb1.arbitrum.io/rpc",
    "base": "https://mainnet.base.org",
    "polygon": "https://polygon-bor-rpc.publicnode.com",
}
GATED_STATUSES = (401, 402, 403)

# Where a host that DOES answer still cannot describe one address. Measured
# 2026-12-11: eth.blockscout.com answers 500 to /api/v2/addresses/<a> for some
# addresses on every request (0x493f461a..., 0xe24ba275..., 0x5f46d540...)
# while /counters answers 200 with the full counts. The counts are kept and the
# one thing the address page added that matters - whether there is bytecode -
# is read over the chain's public RPC. The reading is NOT thinner: Blockscout's
# counts stand; only the contract flag comes from elsewhere.
CODE_RPC = {
    "ethereum": "https://ethereum-rpc.publicnode.com",
    "optimism": "https://optimism-rpc.publicnode.com",
}

# Both Ethereum address endpoints returned 403 for the graph's failed
# sample on Dec 29. A low nonce alone cannot clear a service on these
# chains. Only a positive contract or activity veto is usable.
VETO_CHAINS = {"ethereum": 1, "optimism": 10}

# Every chain a reading can be taken on, for callers that iterate them.
MEASURABLE_CHAINS = tuple(HOSTS) + tuple(RPC_HOSTS)

CACHE_NAME = "address_activity.json"

# How many failed readings a cache names (ActivityCache.failed_keys).
FAILED_KEYS_KEPT = 20


def fetch_bytecode(address: str, chain: str, *, post=None,
                   timeout: float = 30.0) -> bool | None:
    """True when the address carries bytecode, False when it does not, None
    when no RPC answered - never a guessed flag: a contract read as an EOA
    becomes a quiet "person" (rule 9)."""
    c = (chain or "").lower()
    url = CODE_RPC.get(c) or RPC_HOSTS.get(c) or RPC_FALLBACK.get(c)
    if not url:
        return None
    post = post or requests.post
    try:
        r = post(url, json=[{"jsonrpc": "2.0", "id": 1, "method": "eth_getCode",
                             "params": [(address or "").lower(), "latest"]}], timeout=timeout)
        if r.status_code != 200:
            return None
        code = {x.get("id"): x.get("result") for x in r.json() if isinstance(x, dict)}.get(1)
        return None if not isinstance(code, str) else code not in ("0x", "0x0", "")
    except Exception:                                 # noqa: BLE001 - transport
        return None


def fetch_rpc_activity(address: str, chain: str, *, post=None,
                       timeout: float = 30.0, url: str | None = None,
                       expected_chain_id: int | None = None) -> dict | None:
    """Bytecode and nonce over JSON-RPC, for a chain with no Blockscout host.

    None when the chain has no RPC here or the call failed — never a guessed
    reading. `token_transfers` is 0 because JSON-RPC cannot count them, and
    the reading says where it came from so nobody mistakes it for a full count.
    `url` names the RPC for a chain whose Blockscout host does answer but
    could not count one address (scripts/check_gcr_wallets.py: senders it
    reads as zero).
    """
    url = url or RPC_HOSTS.get((chain or "").lower()) or RPC_FALLBACK.get((chain or "").lower())
    if not url:
        return None
    post = post or requests.post
    a = (address or "").lower()
    body = [{"jsonrpc": "2.0", "id": 1, "method": "eth_getCode", "params": [a, "latest"]},
            {"jsonrpc": "2.0", "id": 2, "method": "eth_getTransactionCount",
             "params": [a, "latest"]}]
    if expected_chain_id is not None:
        body.append({"jsonrpc": "2.0", "id": 3, "method": "eth_chainId", "params": []})
    try:
        r = post(url, json=body, timeout=timeout)
        if r.status_code != 200:
            return None
        replies = r.json()
        got = {x.get("id"): x.get("result") for x in replies if isinstance(x, dict)}
        code, nonce = got.get(1), got.get(2)
        if not isinstance(code, str) or not isinstance(nonce, str):
            return None
        if expected_chain_id is not None and (
                len(replies) != 3 or got.get(3) != hex(expected_chain_id)
                or any(type(x.get("id")) is not int or x.get("error") for x in replies)
                or not re.fullmatch(r"0x(?:[a-fA-F0-9]{2})*", code)
                or not re.fullmatch(r"0x(?:0|[a-fA-F1-9][a-fA-F0-9]{0,15})", nonce)):
            return None
        return {"is_contract": code not in ("0x", "0x0", ""),
                "txs": int(nonce, 16), "token_transfers": 0, "name": None,
                "source": "rpc"}
    except Exception:                                 # noqa: BLE001 - transport
        return None


def _transfer_floor(address, get, timeout):
    """One address-specific ERC20 count. Never infer inactivity from it.

    Routescan also returns approximations and may silently ignore filters on
    global endpoints. Bind the sample to the address and chain before using a
    lower bound. An unavailable count supplies no additional evidence.
    """
    url = f"https://api.routescan.io/v2/network/mainnet/evm/1/address/{address}/erc20-transfers?limit=1&count=true"
    try:
        response = get(url, timeout=timeout, headers={"accept": "application/json"})
        if response.status_code != 200:
            return None
        doc = response.json()
        count = doc["count"]
        item, = doc["items"]
        if (doc.get("countType") in ("exact", "lowerBound") and type(count) is int and count > 0
                and str(item["chainId"]) == "1" and address in (item["from"].lower(), item["to"].lower())
                and re.fullmatch(r"0x[0-9a-fA-F]{64}", item["txHash"])
                and re.fullmatch(r"0x[0-9a-fA-F]{40}", item["tokenAddress"])):
            return count
    except Exception:  # noqa: BLE001 - transport or malformed page
        return None
    return None


def _gated_veto(address, chain, get, post, timeout, on_partial):
    """Only decisions supported by minimum activity or observed bytecode."""
    reply = fetch_rpc_activity(address, chain, post=post, timeout=min(timeout, 5),
                               url=CODE_RPC[chain], expected_chain_id=VETO_CHAINS[chain])
    if not reply:
        return None
    if reply["is_contract"] or reply["txs"] >= BUSY_ACTIVITY:
        return reply
    if chain == "ethereum" and re.fullmatch(r"0x[a-f0-9]{40}", address):
        floor = _transfer_floor(address, get, min(timeout, 5))
        if floor and floor + reply["txs"] >= BUSY_ACTIVITY:
            return {**reply, "token_transfers": floor, "token_transfer_source": "routescan_lower_bound"}
    if on_partial:
        on_partial(address, chain)
    return None


def fetch_activity(address: str, chain: str, *, get=None, post=None,
                   timeout: float = 30.0, on_partial=None) -> dict | None:
    """One address on one chain: {"is_contract", "txs", "token_transfers", "name"}.

    None when the chain has no Blockscout host or either call failed. A 404 is
    a real answer — the address has never been seen there — and is returned as
    zero activity rather than None.
    """
    chain = (chain or "").lower()
    host = HOSTS.get(chain)
    if not host:
        return (fetch_rpc_activity(address, chain, post=post, timeout=timeout)
                if (chain or "").lower() in RPC_HOSTS else None)
    get = get or requests.get
    a = (address or "").lower()
    headers = {"accept": "application/json"}
    try:
        r = get(f"{host}/api/v2/addresses/{a}", timeout=timeout, headers=headers)
        if r.status_code in GATED_STATUSES and (chain or "").lower() in RPC_FALLBACK:
            return fetch_rpc_activity(address, chain, post=post, timeout=timeout)
        if r.status_code in GATED_STATUSES and chain in VETO_CHAINS:
            return _gated_veto(a, chain, get, post, timeout, on_partial)
        if r.status_code == 404:
            return {"is_contract": False, "txs": 0, "token_transfers": 0, "name": None}
        info = r.json() if r.status_code == 200 else None
        c = get(f"{host}/api/v2/addresses/{a}/counters", timeout=timeout, headers=headers)
        if c.status_code in GATED_STATUSES and chain in VETO_CHAINS:
            return _gated_veto(a, chain, get, post, timeout, on_partial)
        if c.status_code != 200:
            return None
        counters = c.json()
        if info is None:
            # The address page refused, the counters did not: Blockscout's counts
            # with the bytecode read over RPC, or nothing (see CODE_RPC).
            code = fetch_bytecode(address, chain, post=post, timeout=timeout)
            if code is None:
                return None
            info = {"is_contract": code, "name": None}
        return {
            "is_contract": bool(info.get("is_contract")),
            "txs": int(counters.get("transactions_count") or 0),
            "token_transfers": int(counters.get("token_transfers_count") or 0),
            "name": info.get("name"),
        }
    except Exception:                                 # noqa: BLE001 - transport
        return None


def is_busy(activity: dict | None) -> bool | None:
    """True for shared infrastructure, False for a quiet address, None if unknown.

    An RPC reading of a CONTRACT is unknown unless its nonce alone is busy: a
    contract's nonce counts only the contracts it created, so SocketGateway
    would read as one transaction and "quiet" - a private deposit address
    shared by everyone who ever bridged (rule 9).
    """
    if not activity:
        return None
    if (activity.get("source") == "rpc" and activity.get("is_contract")
            and int(activity.get("txs") or 0) < BUSY_ACTIVITY):
        return None
    return (int(activity.get("txs") or 0) + int(activity.get("token_transfers") or 0)) >= BUSY_ACTIVITY


def merge_readings(old: dict | None, new: dict) -> dict:
    """A fresh reading folded over the stored one. Activity only grows, so no
    count goes down and bytecode, once seen, stays: a nonce-only RPC re-read of
    an exchange wallet Blockscout counted at 600,000 token transfers must not
    turn it quiet, and a counter Blockscout failed to compute (it reads 0 for
    some busy addresses) must not erase one it did. The stored source is kept
    when it counted more than the new one could."""
    if not isinstance(old, dict):
        return new
    merged = dict(new)
    for field in ("txs", "token_transfers"):
        merged[field] = max(int(old.get(field) or 0), int(new.get(field) or 0))
    merged["is_contract"] = bool(old.get("is_contract")) or bool(new.get("is_contract"))
    merged["name"] = new.get("name") or old.get("name")
    if new.get("source") == "rpc" and old.get("source") != "rpc":
        merged.pop("source", None)
    return merged


class ActivityCache:
    """Per-(chain, address) readings on disk, refreshed only when stale."""

    def __init__(self, path: Path, fetcher=None, *, max_lookups: int = 30,
                 seconds: float | None = None, sleep=time.sleep, now=None,
                 clock=time.monotonic, start_on_lookup=False):
        """`max_lookups` bounds CALLS; `seconds` bounds WALL CLOCK.

        Both are needed, and only the first existed until 2026-09-12. One
        reading is two HTTP requests at a 30s timeout, so the default 30
        lookups is up to half an hour — in a `transfer_graph` step that runs
        in 64-202s when the hosts are healthy. It blew a 15-minute JOB ceiling
        and then a 6-minute STEP cap on consecutive runs, taking the graph,
        roster, accounting, dormancy, identity and agents down with it.

        `seconds=None` keeps the old unbounded behaviour for callers that
        genuinely want it (and for `max_lookups=0`, which spends nothing).
        The trace job has an independent outer deadline and can start its
        shorter timer on the first uncached, supported lookup.
        """
        self.path = Path(path)
        self._fetch = fetcher or partial(fetch_activity, on_partial=self._partial)
        self.max_lookups = int(max_lookups)
        self.seconds = None if seconds is None else float(seconds)
        self.lookups = 0
        # Lookups that came back with no reading (a refused or failed read).
        # The graph records it, and feed health calls a run blind when half
        # its readings fail (2026-12-08: three hosts gated, every read 403).
        self.failed = 0
        # Which ones, so a blind reading names its addresses (bounded).
        self.failed_keys: list[str] = []
        self.partial = 0
        self.partial_keys: list[str] = []
        self._review_keys: set[str] = set()
        self.out_of_time = False
        self._sleep = sleep
        self._clock = clock
        self._started = None if start_on_lookup else clock()
        self._now = now or (lambda: datetime.now(UTC))
        try:
            self._table = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self._table = {}
        if not isinstance(self._table, dict):
            self._table = {}

    @staticmethod
    def key(address: str, chain: str) -> str:
        return f"{(chain or '').lower()}:{(address or '').lower()}"

    def reconsider_empty(self, address: str, chain: str) -> None:
        """Recheck zero counters for observed payments at most daily.

        Scope this to the current run without spending a separate lookup budget.
        """
        self._review_keys.add(self.key(address, chain))

    def _partial(self, address, chain):
        self.partial += 1
        if len(self.partial_keys) < FAILED_KEYS_KEPT:
            self.partial_keys.append(self.key(address, chain))

    def _fresh(self, entry: dict, key: str = "") -> bool:
        try:
            checked = datetime.fromisoformat(entry["checked_at"])
        except (KeyError, TypeError, ValueError):
            return False
        if checked.tzinfo is None:
            return False
        retry = key in self._review_keys and not entry.get("txs") and not entry.get("is_contract")
        return 0 <= (self._now() - checked).days < (1 if retry else REFRESH_DAYS)

    def needs_lookup(self, address: str, chain: str) -> bool:
        """A fresh cache hit or an unsupported chain spends no provider slot."""
        if (chain or "").lower() not in MEASURABLE_CHAINS:
            return False
        entry = self.cached(address, chain)
        return not entry or not self._fresh(entry, self.key(address, chain))

    def cached(self, address: str, chain: str) -> dict | None:
        """The stored reading, fresh or stale, without spending a lookup."""
        return self._table.get(self.key(address, chain))

    def get(self, address: str, chain: str) -> dict | None:
        """A fresh reading, spending one lookup if needed. None if unavailable."""
        k = self.key(address, chain)
        entry = self._table.get(k)
        if entry and self._fresh(entry, k):
            return entry
        if (chain or "").lower() not in MEASURABLE_CHAINS:
            # Nothing can read this chain: a coverage gap, never a failed read
            # (CLAUDE.md: a plan refusal is not a rate limit). Spending a lookup
            # on it and counting it failed made a permanent gap look like an
            # outage, run after run.
            return entry
        if self.lookups >= self.max_lookups:
            return entry  # stale is better than nothing, and is reported as such
        if self._started is None:
            self._started = self._clock()
        if self.seconds is not None and (self._clock() - self._started) >= self.seconds:
            # Out of time. A reading we did not take is None (or a stale entry),
            # never a fabricated one — `unmeasured` is a first-class state here
            # and still alerts, so stopping early is safe in the right direction.
            self.out_of_time = True
            return entry
        self.lookups += 1
        prior_partial = self.partial
        got = self._fetch(address, chain)
        self._sleep(0.35)
        if got is None:
            if self.partial > prior_partial:
                # Preserve a prior veto, never refresh an old quiet verdict.
                return entry if entry and (entry.get("is_contract") or is_busy(entry)) else None
            self.failed += 1
            if len(self.failed_keys) < FAILED_KEYS_KEPT:
                self.failed_keys.append(k)
            return entry
        got = merge_readings(entry, dict(got))
        got["checked_at"] = self._now().isoformat()
        self._table[k] = got
        self._save()
        return got

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._table, indent=2, sort_keys=True))
