# src/chain/client.py
"""Reading transfers from Etherscan V2, on any chain, under a budget.

Three record kinds are collected per address, not one. `txlistinternal` matters
most: a contract-mediated transfer — which is what every bridge and router
emits — appears in neither `tokentx` nor `txlist`, so collecting only those two
leaves a hole exactly the shape of a bridged migration.

Every function distinguishes "this address has no such records" from "we could
not read". Those must never serialise the same way: one is knowledge, the other
is blindness.
"""

import os

from src.chain.budget import BudgetExhausted, CallBudget
from src.chain.pagination import WalkResult, walk_blocks
from src.utils import etherscan_get

ACTIONS = {
    "erc20": "tokentx",
    "native": "txlist",
    "internal": "txlistinternal",
}

# "latest", not a big number. A hardcoded ceiling is a silent walk-stopper on
# any chain taller than it: Arbitrum is past block 501,000,000, and with
# endblock=99999999 every request whose startblock had climbed above 99,999,999
# came back "No transactions found" — indistinguishable from reaching the end.
#
# Measured directly (scripts/diagnose_pagination.py, 2026-09-09):
#   startblock=281,189,292 endblock=99999999 -> status 0, "No transactions found"
#   startblock=281,189,292 endblock=latest   -> status 1, 1000 rows, 281M..289M
#
# That one parameter is why an Arbitrum sweep stopped 220 million blocks early
# and why the $13,000,000 trail this project exists to follow was never fetched.
ENDBLOCK = "latest"

EMPTY_MESSAGES = ("no transactions found", "no records found")

# Etherscan's free tier does not serve account endpoints for every chain it
# lists. It says so in the response, naming the PLAN rather than any fault:
# base, optimism and bsc answer with this on every call, while arbitrum,
# ethereum and polygon read normally.
#
# That is a permanent, KNOWN coverage gap, and it must not be handled as a
# failed read. A failed read is retried, and a caller that waits for a retry to
# succeed waits forever — which is exactly what stalled the transfer graph's
# frontier for two days: every frontier wallet was deferred over three chains
# no amount of retrying can reach, discarding the three that had just been read
# successfully.
#
# Reporting it is still mandatory. "Not covered by our plan" is not "nothing
# there" — it stays named in `unsupported_sources` so a gap in coverage can
# never read as an absence of money.
PLAN_REFUSAL_MARKER = "free api access is not supported for this chain"

# The keyless reader's equivalent: a public Blockscout host that refuses access
# outright (401/402/403). base.blockscout.com has answered 403 behind
# Cloudflare to every client since about 2026-10-06 (measured 2026-12-08 with
# three user agents). Like a plan refusal it is settled once per run and
# reported in `unsupported_sources`, never retried wallet by wallet - and like
# one it is re-asked on the next run, so access that returns is noticed.
READER_GATE_MARKER = "public reader refused access"


def unsupported_for_plan(error: str | None) -> bool:
    """Whether this error means the chain is off our API plan entirely.

    Distinguishes a permanent coverage gap from a transient failure. A rate
    limit, a bad key or an exhausted budget are all retryable and must return
    False — only the plan refusal is forever.
    """
    text = str(error or "").lower()
    return PLAN_REFUSAL_MARKER in text or READER_GATE_MARKER in text


def _rows_or_error(payload: dict) -> tuple[list[dict], str | None]:
    """Split an Etherscan payload into rows and an error string."""
    result = payload.get("result")
    if payload.get("status") == "1":
        if isinstance(result, list):
            return result, None
        return [], f"unexpected result: {result!r}"
    message = str(payload.get("message", "") or "")
    if message.lower() in EMPTY_MESSAGES:
        return [], None
    if isinstance(result, str) and result:
        return [], result
    return [], message or "unknown etherscan error"


def fetch_kind(address: str, chain: dict, kind: str, start_block: int,
               budget: CallBudget, *, page_size: int = 1000,
               max_pages: int = 50, continuation: dict | None = None) -> tuple[WalkResult, str | None]:
    """Every record of one kind for one address on one chain, from start_block.

    Returns whatever was collected plus an error string when the sweep did not
    finish. A partial result is still returned — discarding it would throw away
    real history to report a failure that is already reported.
    """
    if chain.get("reader") == "blockscout":
        from src.chain import blockscout
        return blockscout.fetch_kind(address, chain, kind, start_block, budget,
                                     max_pages=max_pages, continuation=continuation)
    action = ACTIONS[kind]
    error: str | None = None

    def fetch(start: int, size: int) -> list[dict]:
        nonlocal error
        if error is not None:
            return []
        try:
            budget.spend()
        except BudgetExhausted as exc:
            error = f"budget_exhausted:{exc}"
            return []
        payload = etherscan_get({
            "module": "account",
            "action": action,
            "address": address,
            "startblock": start,
            "endblock": ENDBLOCK,
            "page": 1,
            "offset": size,
            "sort": "asc",
        }, chain_id=chain["chain_id"])
        rows, err = _rows_or_error(payload)
        if err:
            error = err
        return rows

    result = walk_blocks(fetch, start_block, page_size=page_size, max_pages=max_pages)
    return result, error


def probe_activity(address: str, chain: dict, budget: CallBudget) -> tuple[bool, str | None]:
    """Has this address ever transacted on this chain? One call.

    Returns (active, error). A caller must treat a non-None error as "we could
    not tell", never as "inactive" — a failed probe that reads as an empty chain
    is the silent all-clear this whole phase exists to prevent.
    """
    if chain.get("reader") == "blockscout":
        # Native transaction count cannot rule out incoming token/internal
        # transfers. Read all three kinds instead of declaring it inactive.
        return True, None
    try:
        budget.spend()
    except BudgetExhausted as exc:
        return False, f"budget_exhausted:{exc}"
    payload = etherscan_get({
        "module": "account",
        "action": "txlist",
        "address": address,
        "startblock": 0,
        "endblock": ENDBLOCK,
        "page": 1,
        "offset": 1,
        "sort": "asc",
    }, chain_id=chain["chain_id"])
    rows, err = _rows_or_error(payload)
    return bool(rows), err


def newest_block(address: str, chain: dict, kind: str,
                 budget: CallBudget) -> tuple[int | None, str | None]:
    """The block of this address's most recent record of `kind`. One call.

    Exists to check a sweep's completeness rather than infer it. `walk_blocks`
    concludes it has reached the end when a page comes back shorter than the
    page size — which is a statement about what the API returned, not about
    what exists. Measured on live data: an Arbitrum sweep stopped after 1,659
    records at block 281,061,617 and reported `truncated=False, gaps=0`, while
    the wallet had transfers out to block 501,442,874 — including the
    $13,000,000 movement the whole project is trying to follow. Nothing in the
    walk could tell.

    Asking the other end of the range costs one request and turns that silence
    into a reportable fact. Returns (block, error); a non-None error means we
    could not tell, which must never be read as "the sweep was complete".
    """
    if chain.get("reader") == "blockscout":
        from src.chain import blockscout
        return blockscout.newest_block(address, chain, kind, budget)
    try:
        budget.spend()
    except BudgetExhausted as exc:
        return None, f"budget_exhausted:{exc}"
    payload = etherscan_get({
        "module": "account",
        "action": ACTIONS[kind],
        "address": address,
        "startblock": 0,
        "endblock": ENDBLOCK,
        "page": 1,
        "offset": 1,
        "sort": "desc",
    }, chain_id=chain["chain_id"])
    rows, err = _rows_or_error(payload)
    if err:
        return None, err
    if not rows:
        # No records at all is a complete answer, not a failure: a sweep that
        # collected nothing really did reach the end.
        return 0, None
    try:
        return int(rows[0].get("blockNumber")), None
    except (TypeError, ValueError):
        return None, f"unparseable blockNumber: {rows[0].get('blockNumber')!r}"


def block_at_time(chain: dict, timestamp: int,
                  budget: CallBudget) -> tuple[int | None, str | None]:
    """The block closest to a unix timestamp. One call.

    Lets a caller bound a walk by TIME rather than by history. Reading a busy
    contract's recent activity by asking for "the newest N rows" silently
    truncates to whatever N covers — on the Hyperliquid bridge that is hours,
    not the fourteen days the correlator's window assumes. Converting the
    window's start into a block and walking forward from there reads the whole
    window and nothing older.

    Returns (block, error). A non-None error means we could not tell, which a
    caller must not read as block 0 — that would walk the chain from genesis.
    """
    try:
        budget.spend()
    except BudgetExhausted as exc:
        return None, f"budget_exhausted:{exc}"
    payload = etherscan_get({
        "module": "block",
        "action": "getblocknobytime",
        "timestamp": int(timestamp),
        "closest": "before",
    }, chain_id=chain["chain_id"])
    result = payload.get("result")
    if payload.get("status") != "1":
        return None, str(payload.get("message") or result or "unknown error")
    try:
        return int(result), None
    except (TypeError, ValueError):
        return None, f"unparseable block: {result!r}"


def fetch_transfers_to(address: str, chain: dict, token: str, start_block: int,
                       budget: CallBudget, *, page_size: int = 1000,
                       max_pages: int = 50) -> tuple[WalkResult, str | None]:
    """Every token transfer involving `address` from `start_block` forward.

    Same paginated walk `fetch_kind` uses, pointed at a contract rather than a
    wallet, and filtered to one token. The correlator needs this to see every
    deposit into the Hyperliquid bridge across its window instead of the most
    recent page of them.
    """
    error: str | None = None

    def fetch(start: int, size: int) -> list[dict]:
        nonlocal error
        if error is not None:
            return []
        try:
            budget.spend()
        except BudgetExhausted as exc:
            error = f"budget_exhausted:{exc}"
            return []
        payload = etherscan_get({
            "module": "account",
            "action": "tokentx",
            "address": address,
            "contractaddress": token,
            "startblock": start,
            "endblock": ENDBLOCK,
            "page": 1,
            "offset": size,
            "sort": "asc",
        }, chain_id=chain["chain_id"])
        rows, err = _rows_or_error(payload)
        if err:
            error = err
        return rows

    result = walk_blocks(fetch, start_block, page_size=page_size, max_pages=max_pages)
    return result, error


def fetch_code(address: str, chain: dict, budget: CallBudget) -> str | None:
    """The address's deployed bytecode, or None if it could not be read.

    "0x" means an externally owned account. Anything longer is a contract, and a
    contract is never a person.
    """
    # Every other live-lookup path in the codebase checks this before firing a
    # request (src/linkage.py, src/chain/collect.py, src/transfer_graph.py) —
    # without a key every call returns "Invalid API Key", which would spend up
    # to CODE_LOOKUP_SECONDS doing nothing rather than skipping cleanly. A
    # failed lookup already resolves safely (has_code's `is True` guard), but
    # firing doomed requests still breaks convention.
    if not os.environ.get("ETHERSCAN_API_KEY"):
        return None
    try:
        budget.spend()
    except BudgetExhausted:
        return None
    payload = etherscan_get({
        "module": "proxy",
        "action": "eth_getCode",
        "address": address,
        "tag": "latest",
    }, chain_id=chain["chain_id"])
    code = payload.get("result")
    return code if isinstance(code, str) and code.startswith("0x") else None
