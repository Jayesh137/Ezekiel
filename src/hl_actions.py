# src/hl_actions.py
"""The account's own actions, from the Hyperliquid explorer.

The info API's ledger says that money moved; it does not say WHERE a
withdrawal went, WHICH agent was approved, or that a sub-account was created.
The explorer does. `POST https://rpc.hyperliquid.xyz/explorer` with
`{"type": "userDetails", "user": ...}` returns the last 300 L1 actions with
their full payloads — verified 2026-09-10 on the treasury: 18 `approveAgent`
(each with the wallet's signing chain id), 4 `withdraw3` carrying a
`destination`, `sendAsset`/`spotSend`/`usdSend` with destinations,
`vaultTransfer`, `tokenDelegate`, `cDeposit`, and the error text of actions
that failed.

Three things this module is careful about:

  * The window is 300 actions and cannot be paged. On a heavy trading day
    that is a few hours, so the collector polls every run and everything
    non-order is kept forever, keyed by hash.
  * The explorer also returns actions by OTHER users that merely mention the
    account (validators attesting its deposits, strangers airdropping to it).
    Only actions whose `user` IS the account are the account's own.
  * A withdrawal, send or sub-account transfer to an address outside the
    cluster is the event this project exists to catch, and it is alerted the
    moment it is seen. Everything else is evidence.
  * `sendToEvmWithData` is Hyperliquid's native Circle/CCTP withdrawal, and
    it is the one that can name ANY recipient on ANY CCTP chain. The info
    API's ledger shows it only as a spot `send` to `0x2000...0000`; this
    payload is the only place the recipient and chain appear, and
    `destinationChainId` is a Circle domain (3 = Arbitrum, 6 = Base, 5 =
    Solana, 19 = HyperEVM), not an EVM chain id. Found 2026-09-12: six of
    them, $30M, all to his own Arbitrum address — recorded here for months
    with `destination: None` and never alerted.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.chain.bridges import CCTP_DOMAINS
from src.utils import DATA_DIR, append_records, save_latest

EXPLORER_URL = "https://rpc.hyperliquid.xyz/explorer"
ACTIONS_DIR = DATA_DIR / "actions"

# Actions that are routine trading and are not stored: the fills and orders
# already capture them, and at ~1,800 a day they would swamp the record.
TRADING_ACTIONS = {"order", "cancel", "cancelByCloid", "modify", "batchModify",
                   "updateLeverage", "updateIsolatedMargin", "twapOrder",
                   "twapCancel", "scheduleCancel", "noop"}

# Actions that move value to, or hand control to, another address.
DESTINATION_FIELDS = {
    "withdraw3": "destination",
    "sendToEvmWithData": "destinationRecipient",
    "usdSend": "destination",
    "spotSend": "destination",
    "sendAsset": "destination",
    "subAccountTransfer": "subAccountUser",
    "subAccountSpotTransfer": "subAccountUser",
    "vaultTransfer": "vaultAddress",
    "approveAgent": "agentAddress",
    "approveBuilderFee": "builder",
    "createSubAccount": None,
    "setReferrer": "code",
    "tokenDelegate": "validator",
    "linkStakingUser": "stakingUser",
    "cDeposit": None,
    "cWithdraw": None,
    "evmUserModify": None,
    "agentSetAbstraction": None,
    "usdClassTransfer": None,
    "vaultCreate": None,
    # Multi-sig. `convertToMultiSigUser` names its signers inside a JSON
    # string and `multiSig` names the account inside `payload`, so both are
    # read by `multisig_parties`, not by a field name.
    "convertToMultiSigUser": None,
    "multiSig": None,
}

# Kinds that hand value or control to another address, and so alert when
# that address is outside the cluster.
FOREIGN_KINDS = {"withdraw3", "sendToEvmWithData", "usdSend", "spotSend", "sendAsset",
                 "subAccountTransfer", "subAccountSpotTransfer", "vaultTransfer",
                 "approveAgent", "linkStakingUser", "convertToMultiSigUser", "multiSig"}


def fetch_actions(address: str, *, post=None, timeout: float = 30.0) -> tuple[list, str | None]:
    """The explorer's last 300 actions mentioning `address`. (rows, error)."""
    import requests
    post = post or requests.post
    try:
        r = post(EXPLORER_URL, json={"type": "userDetails", "user": address}, timeout=timeout)
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        doc = r.json()
    except Exception as exc:                          # noqa: BLE001 - transport
        return [], f"{type(exc).__name__}: {exc}"
    txs = doc.get("txs") if isinstance(doc, dict) else None
    if not isinstance(txs, list):
        return [], "unexpected payload"
    return txs, None


def normalise_address(value: str) -> str:
    """Lowercase a hex address; keep anything else (a base58 Solana address,
    say) verbatim, because base58 is case-sensitive and a lowercased one
    would match nothing — including the cluster entry it should match."""
    v = (value or "").strip()
    if v.startswith(("0x", "0X")) and all(c in "0123456789abcdefABCDEF" for c in v[2:]):
        return v.lower()
    return v


def cctp_destination(action: dict) -> tuple[int | None, str | None]:
    """(domain, chain) named by a `sendToEvmWithData` payload.

    An unknown domain is named `domain-N` rather than dropped: a chain Circle
    added after this table was written is exactly where a migration would go
    unnoticed, and "unknown chain" is still a place his money went.
    """
    raw = action.get("destinationChainId")
    try:
        domain = int(raw)
    except (TypeError, ValueError):
        return None, None
    return domain, CCTP_DOMAINS.get(domain, f"domain-{domain}")


def multisig_parties(action: dict, address: str) -> list[str]:
    """The OTHER addresses a multi-sig action ties this account to. Pure.

    `convertToMultiSigUser` carries `signers` as a JSON string,
    `{"authorizedUsers": [...], "threshold": n}` (the string "null" converts
    back), and every signer can act for the account. `multiSig` is an action
    executed FOR `payload.multiSigUser` and signed by `payload.outerSigner`;
    whichever of the two is not this account is an account he acts with.
    Either way the answer is an address holding control, which is what an
    agent is and what the shared-agent vector already treats as identity.
    """
    a = (address or "").lower()
    kind = action.get("type")
    found = []
    if kind == "convertToMultiSigUser":
        signers = action.get("signers")
        if isinstance(signers, str):
            try:
                signers = json.loads(signers)
            except ValueError:
                signers = None
        users = signers.get("authorizedUsers") if isinstance(signers, dict) else None
        found = [u for u in users or [] if isinstance(u, str)]
    elif kind == "multiSig":
        inner = action.get("payload") if isinstance(action.get("payload"), dict) else {}
        found = [inner.get("multiSigUser") or action.get("multiSigUser"),
                 inner.get("outerSigner") or action.get("outerSigner")]
    out = []
    for value in found:
        addr = normalise_address(value) if isinstance(value, str) else ""
        if addr.startswith("0x") and len(addr) == 42 and addr != a and addr not in out:
            out.append(addr)
    return out


def own_actions(rows: list, address: str) -> list[dict]:
    """Normalised non-trading actions the account itself performed. Pure."""
    a = (address or "").lower()
    out = []
    for tx in rows or []:
        if not isinstance(tx, dict):
            continue
        if (tx.get("user") or "").lower() != a:
            continue
        action = tx.get("action") if isinstance(tx.get("action"), dict) else {}
        kind = action.get("type")
        if not kind or kind in TRADING_ACTIONS:
            continue
        field = DESTINATION_FIELDS.get(kind)
        dest = action.get(field) if field else None
        if isinstance(dest, str):
            dest = normalise_address(dest)
        parties = multisig_parties(action, a) if kind in ("convertToMultiSigUser",
                                                          "multiSig") else []
        if parties and not dest:
            dest = parties[0]
        domain, chain = cctp_destination(action) if kind == "sendToEvmWithData" else (None, None)
        out.append({
            "hash": tx.get("hash"),
            "time": tx.get("time"),
            "block": tx.get("block"),
            "user": a,
            "type": kind,
            "destination": dest if isinstance(dest, str) else None,
            # Only a CCTP send carries these: the Circle domain it named and
            # the chain that domain is. Every other action lands on Hyperliquid
            # or Arbitrum and needs neither.
            "destination_chain": chain,
            "destination_domain": domain,
            # Every address a multi-sig action ties the account to; the first
            # is also `destination`, so the rest are not lost.
            "parties": parties,
            "signature_chain_id": action.get("signatureChainId"),
            # The replica stream carries the signing nonce on the row; the explorer
            # does not. `replica_sweep.dedupe` folds the two views on it.
            "nonce": tx.get("nonce"),
            "amount": action.get("amount") if action.get("amount") is not None
            else action.get("usd") if action.get("usd") is not None
            else action.get("wei"),
            "token": action.get("token"),
            "error": tx.get("error"),
            "action": action,
        })
    return out


def foreign_destinations(actions: list[dict], cluster: set,
                         ignore: set | None = None) -> list[dict]:
    """Value or control handed to an address outside the cluster. Pure.

    `ignore` holds known infrastructure (the HLP vault, validators, system
    addresses) that receives from everyone and identifies nobody.
    """
    cluster = {normalise_address(c) for c in cluster if c}
    ignore = {normalise_address(c) for c in (ignore or set()) if c}
    out = []
    for act in actions or []:
        if act.get("type") not in FOREIGN_KINDS or act.get("error"):
            continue
        if act.get("type") == "vaultTransfer" and not (act.get("action") or {}).get("isDeposit", True):
            continue  # a withdrawal FROM a vault comes back to the account
        # A multi-sig action can name several addresses; each outside the
        # cluster is its own finding, so one of his cannot hide a stranger.
        for dest in act.get("parties") or [act.get("destination") or ""]:
            dest = normalise_address(dest)
            if not dest or dest in cluster or dest in ignore:
                continue
            out.append({**act, "destination": dest})
    return out


def news(actions: list[dict], stored_keys: set, joined_s: int | None = None,
         first: bool = False) -> list[dict]:
    """The actions in an explorer window that are news. Pure.

    Only what the store has not seen. A wallet the collector has never read
    (`first`) has a window that is its past, a baseline. An empty store is not
    that: P160F is read every run and has never acted on Hyperliquid, so its
    first action is news. And an action dated before the wallet joined his set
    (`joined_s`, the `him` ruling's time) is its past too: GCR's accounts joined
    on a ruling with withdrawals to their exchange deposit addresses in their
    windows, each of which would otherwise have paged as a foreign destination,
    and the replica tip may store one of their new actions before the
    collector's first read, so nothing about the store can say which is past."""
    if first:
        return []
    fresh = [a for a in actions or [] if a.get("hash") and a["hash"] not in stored_keys]
    if joined_s:
        fresh = [a for a in fresh if int(a.get("time") or 0) >= int(joined_s) * 1000]
    return fresh


def record(address: str, actions: list[dict], stem: str | None = None) -> int:
    """Append the account's non-trading actions, keyed by hash. Returns added."""
    rows = [{**a, "_key": f"{a.get('hash')}"} for a in actions if a.get("hash")]
    return append_records(str(ACTIONS_DIR / (address or "").lower()), rows, key_field="_key",
                          stem=stem)


def summarise(address: str, actions: list[dict], foreign: list[dict],
              error: str | None) -> dict:
    kinds: dict[str, int] = {}
    for a in actions:
        kinds[a["type"]] = kinds.get(a["type"], 0) + 1
    chain_ids: dict[str, int] = {}
    for a in actions:
        c = a.get("signature_chain_id")
        if c:
            chain_ids[str(c)] = chain_ids.get(str(c), 0) + 1
    return {
        "address": (address or "").lower(),
        "computed_at": datetime.now(UTC).isoformat(),
        "read_ok": error is None,
        "error": error,
        "non_trading_actions_in_window": len(actions),
        "kinds": kinds,
        "signature_chain_ids": chain_ids,
        "agents_approved": sorted({a["destination"] for a in actions
                                   if a["type"] == "approveAgent" and a.get("destination")}),
        "foreign_destinations": [{"type": f["type"], "destination": f["destination"],
                                  "chain": f.get("destination_chain"),
                                  "amount": f.get("amount"), "token": f.get("token"),
                                  "time": f.get("time"), "hash": f.get("hash")}
                                 for f in foreign],
    }


def save(report: dict) -> None:
    save_latest(str(ACTIONS_DIR), report)
