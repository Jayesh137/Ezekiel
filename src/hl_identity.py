# src/hl_identity.py
"""Public account relationships and activity snapshots on Hyperliquid.

  userRole       user / vault / subAccount (-> its master) / agent (-> its
                 owner) / missing. An agent address is a wallet someone
                 authorised. A service can act for different principals.
  webData2       the account's CURRENT frontend agent (`agentAddress`), which
                 `extraAgents` never lists — measured 2026-09-10 the target's
                 baseline said "no agents" while webData2 showed one approved
                 four days earlier. Its `accountValue` is PERP MARGIN ONLY: an
                 account whose money sits in spot reads 0 there.
  userFees       `stakingLink`, an explicit link between a staking wallet and
                 a trading wallet: an act of control, like an agent.
  delegations    which validators an account stakes with, and how much.
  portfolio      the first non-zero *sample* in the all-time value series.
                 Use read_birth for dated activity. This series also gives
                 the newest TOTAL value (spot + perp)
                 and the 30-day volume, which `webData2` cannot (measured
                 2026-10-07: a lead with $0 perp margin held $9.37M in spot
                 and traded $80.0M in 30 days).

`probe` is I/O with an injectable fetch; everything else is pure so the
readings can be tested and re-interpreted offline. A failed read is recorded
as a failed read — `read_ok: False` — never as "nothing here".
"""

import math
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils import DATA_DIR, atomic_write_json, save_latest

IDENTITY_DIR = DATA_DIR / "identity"
ROLE = ("userRole",)
PROFILE = ("webData2", "userFees", "delegations", "portfolio")


def parse_role(payload) -> dict:
    """{"role": ..., "master": ..., "owner": ...} from a userRole answer."""
    out = {"role": None, "master": None, "owner": None}
    if not isinstance(payload, dict):
        return out
    role = payload.get("role")
    out["role"] = role if isinstance(role, str) else None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if role == "subAccount" and isinstance(data.get("master"), str):
        out["master"] = data["master"].strip().lower() or None
    elif role == "agent" and isinstance(data.get("user"), str):
        out["owner"] = data["user"].strip().lower() or None
    return out


def parse_web_data(payload) -> dict:
    """The frontend agent, vault leadership and account value from webData2."""
    out = {"agent_address": None, "agent_valid_until": None, "leading_vaults": [],
           "is_vault": None, "account_value": None}
    if not isinstance(payload, dict):
        return out
    agent = payload.get("agentAddress")
    # Lowercase first: a checksummed address starts "0X" under .upper().
    agent = agent.strip().lower() if isinstance(agent, str) else None
    if agent and agent.startswith("0x") and len(agent) == 42:
        out["agent_address"] = agent
    out["agent_valid_until"] = payload.get("agentValidUntil")
    lv = payload.get("leadingVaults")
    out["leading_vaults"] = sorted(
        (v.get("address") if isinstance(v, dict) else v).lower()
        for v in (lv if isinstance(lv, list) else [])
        if isinstance(v.get("address") if isinstance(v, dict) else v, str))
    out["is_vault"] = payload.get("isVault")
    state = payload.get("clearinghouseState")
    summary = state.get("marginSummary") if isinstance(state, dict) else None
    if isinstance(summary, dict):
        out["account_value"] = _finite(summary.get("accountValue"))
    return out


def parse_staking_link(payload, queried: str | None = None) -> dict | None:
    """Resolve the counterparty against the queried account, never a pending request."""
    if not isinstance(payload, dict):
        return None
    link = payload.get("stakingLink")
    if not isinstance(link, dict):
        return None
    s, t = link.get("stakingUser"), link.get("tradingUser")
    account = queried.lower() if queried else None
    kind = link.get("type")
    if kind == "tradingUser":
        if not account or ("tradingUser" in link and str(t).lower() != account):
            return None
        t = account
    elif kind == "stakingUser":
        if not account or ("stakingUser" in link and str(s).lower() != account):
            return None
        s = account
    elif kind is not None:
        return None
    if not isinstance(s, str) or not isinstance(t, str):
        return None
    s, t = s.lower(), t.lower()
    if not (s and t) or s == t or (account and account not in (s, t)):
        return None
    return {"staking_user": s, "trading_user": t}


def parse_delegations(payload) -> dict:
    """validator -> HYPE delegated."""
    out: dict[str, float] = {}
    for d in payload if isinstance(payload, list) else []:
        if not isinstance(d, dict):
            continue
        v, amt = d.get("validator"), _finite(d.get("amount"))
        if isinstance(v, str) and v and amt and amt > 0:
            v = v.lower()
            out[v] = out.get(v, 0.0) + amt
    return out


def parse_birth(payload) -> int | None:
    """Birth in ms: the first non-zero point of the all-time value series.

    None when there is no such point — the account has never held value —
    and never 0, which would read as 1970.
    """
    if not isinstance(payload, list):
        return None
    for item in payload:
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            continue
        name, series = item
        if name != "allTime" or not isinstance(series, dict):
            continue
        for point in series.get("accountValueHistory") or []:
            try:
                ts, value = int(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError, KeyError, OverflowError):
                continue
            if value > 0:
                return ts
    return None


# Ledger rows that are the account acting or being funded, whoever signed them.
# `spotGenesis` is a token's genesis balance, given to holders without their act.
_OWN_LEDGER_TYPES = frozenset({"deposit", "withdraw", "accountClassTransfer", "cStakingTransfer",
                               "vaultCreate", "vaultDeposit", "vaultWithdraw", "borrowLend"})
# An inbound transfer below this is dust: anyone may send it to any address.
DUST_USD = 1.0


def ledger_birth(rows, wallet: str) -> int | None:
    """First activity in ms from the account's own ledger, oldest first: the first
    row the account signed, a deposit or own-account movement, or an inbound
    transfer of at least $1. None when no row qualifies.

    Why not `parse_birth`: `portfolio`'s all-time series is sampled about once a
    week, on dates shared by every account, so its first non-zero point lands up
    to a week (measured: 0.0-9.2 days, median ~3) after the real birth. Judged
    against his silences with a 3-day window, that put whole cohorts of accounts
    born the week before a sampling date "inside" a silence, and moved real ones
    out (2026-12-16, `docs/incident-log.md`).
    """
    me = str(wallet or "").lower()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        delta = row.get("delta") if isinstance(row.get("delta"), dict) else {}
        kind = delta.get("type")
        if kind == "spotGenesis":
            continue
        try:
            when = int(row.get("time"))
        except (TypeError, ValueError):
            continue
        if kind in _OWN_LEDGER_TYPES or str(delta.get("user") or "").lower() == me:
            return when
        value = _finite(delta.get("usdcValue", delta.get("usdc")))
        if value is not None and abs(value) >= DUST_USD:
            return when
    return None


LEDGER_PAGE = 500


def read_birth(wallet: str, fetch, portfolio_birth: int | None = None) -> int:
    """The account's birth in ms, read from its ledger (`ledger_birth`), never
    later than `portfolio_birth`. `fetch` answers in `utils.hl_read`'s shape.

    Strict (rule 5): an unreadable ledger, or one whose first page holds nothing
    that counts, raises ValueError, so the caller defers the wallet rather than
    judging it on the weekly-sampled point."""
    answer = fetch({"type": "userNonFundingLedgerUpdates", "user": wallet, "startTime": 0})
    rows = answer.get("data") if isinstance(answer, dict) and answer.get("ok") else None
    if not isinstance(rows, list):
        raise ValueError((answer or {}).get("error") or "ledger unreadable")
    born = ledger_birth(rows, wallet)
    if born is None:
        if portfolio_birth and not rows:
            raise ValueError("portfolio shows value but the ledger is empty")
        raise ValueError("no ledger row marks a birth" + (" in the first page" if len(rows) >= LEDGER_PAGE else ""))
    return min(born, int(portfolio_birth)) if portfolio_birth else born


# The `portfolio` windows that hold spot AND perp. `perpDay`, `perpWeek`,
# `perpMonth` and `perpAllTime` hold perp only and are never read for a total.
TOTAL_WINDOWS = ("day", "week", "month", "allTime")


def _finite(raw) -> float | None:
    """`raw` as a finite float, else None. "nan" and "inf" parse, but they are no
    reading, and json.dump would write a bare NaN that a browser's JSON.parse rejects."""
    if isinstance(raw, bool):
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError, OverflowError):    # OverflowError: an int past float's range
        return None
    return number if math.isfinite(number) else None


def parse_activity(payload) -> dict:
    """The account's newest total value (spot + perp) and its 30-day volume
    from `portfolio`. Either is None when the payload does not say; never 0
    for a missing reading (rule 6). A `vlm` of "0.0" is a real zero.

    `webData2`'s `accountValue` is perp margin only, so an account whose money
    sits in spot reads 0 there while holding millions. The total is the value of
    the point with the largest timestamp across `TOTAL_WINDOWS`; the volume is
    the `month` window's, which is the last 30 days. A malformed entry is
    skipped, as `parse_birth` skips one.
    """
    out = {"total_value": None, "month_volume": None}
    if not isinstance(payload, list):
        return out
    newest = None                                  # (timestamp ms, value)
    for item in payload:
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            continue
        name, series = item
        if not isinstance(series, dict):
            continue
        if name == "month" and out["month_volume"] is None:
            out["month_volume"] = _finite(series.get("vlm"))
        if name not in TOTAL_WINDOWS:
            continue
        history = series.get("accountValueHistory")
        for point in history if isinstance(history, list) else []:
            try:
                ts, raw = int(point[0]), point[1]
            except (TypeError, ValueError, IndexError, KeyError, OverflowError):
                continue
            value = _finite(raw)
            if value is not None and (newest is None or ts > newest[0]):
                newest = (ts, value)
    if newest is not None:
        out["total_value"] = newest[1]
    return out


def probe(address: str, fetch, *, sleep=None, endpoints=ROLE + PROFILE) -> dict:
    """Ask the selected endpoints about one address.

    `fetch(body)` is hl_post or a fake. Each endpoint is tried on its own so
    one failure does not blank the others, and every failure is named.
    """
    a = (address or "").lower()
    out = {"address": a, "read_ok": True, "errors": [], "role": None,
           "master": None, "owner": None, "agent_address": None,
           "agent_valid_until": None, "leading_vaults": [], "is_vault": None,
           "account_value": None, "staking_link": None, "delegations": {},
           "birth_ms": None, "total_value": None, "month_volume": None,
           "checked_at": datetime.now(UTC).isoformat()}

    def ask(kind, body):
        if kind not in endpoints:
            return None
        try:
            got = fetch(body)
        except Exception as exc:                      # noqa: BLE001 - transport
            out["errors"].append(f"{kind}: {type(exc).__name__}: {exc}")
            out["read_ok"] = False
            return None
        if sleep:
            sleep(0.15)
        return got

    role = ask("userRole", {"type": "userRole", "user": a})
    if role is not None:
        out.update(parse_role(role))
    web = ask("webData2", {"type": "webData2", "user": a})
    if web is not None:
        out.update(parse_web_data(web))
    fees = ask("userFees", {"type": "userFees", "user": a})
    if fees is not None:
        out["staking_link"] = parse_staking_link(fees, a)
    dele = ask("delegations", {"type": "delegations", "user": a})
    if dele is not None:
        out["delegations"] = parse_delegations(dele)
    pf = ask("portfolio", {"type": "portfolio", "user": a})
    if pf is not None:
        out["birth_ms"] = parse_birth(pf)
        out.update(parse_activity(pf))
    return out


def present(identity: dict) -> bool | None:
    """Does Hyperliquid know this address at all? None if the read failed."""
    if not identity or not identity.get("read_ok", False):
        return None
    if identity.get("role") not in (None, "missing"):
        return True
    if identity.get("role") == "missing":
        return False
    return None


def explicit_links(identities: dict, cluster: set) -> list[dict]:
    """Deliberate acts of control tying an address to the cluster. Pure.

    Three protocol relationships, each subject to separate ownership review:
      * an address whose AGENT OWNER is a cluster wallet (`userRole` agent)
      * a SUB-ACCOUNT whose master is a cluster wallet
      * a STAKING LINK whose other side is a cluster wallet
    And the reverse for each: a cluster wallet that is somebody's agent or
    sub-account names that somebody.
    """
    cluster = {(c or "").lower() for c in cluster}
    links = []
    for addr, ident in (identities or {}).items():
        a = (addr or "").lower()
        if not a:
            continue
        owner = ident.get("owner") if not ident.get("role_error") else None
        master = ident.get("master") if not ident.get("role_error") else None
        link = ident.get("staking_link") or {}
        if any(e.startswith("userFees:") for e in ident.get("profile_errors", [])):
            link = {}
        if owner and (owner in cluster or a in cluster) and owner != a:
            links.append({"kind": "agent", "address": a, "linked_to": owner,
                          "why": "authorised as an agent by this account"})
        if master and (master in cluster or a in cluster) and master != a:
            links.append({"kind": "subaccount", "address": a, "linked_to": master,
                          "why": "is a sub-account of this master account"})
        if link and a in (link.get("trading_user"), link.get("staking_user")):
            other = link["trading_user"] if link["staking_user"] == a else link["staking_user"]
            if other and other != a and (other in cluster or a in cluster):
                links.append({"kind": "staking_link", "address": a, "linked_to": other,
                              "why": "staking link declared between the two accounts"})
    return links


def review_summary(report: dict) -> dict:
    """Small read-only queue for the phone, without the full identity archive."""
    queue = report["investigation_queue"]
    rows = []
    for item in queue["rows"][:10]:
        wallet = item["wallet"]
        ident = report["identities"].get(wallet) or {}
        labels = [name for key, name in (("payment_refs", "payment"), ("circle_refs", "credit"),
                                         ("order", "orders")) if item.get(key)]
        rows.append({"wallet": wallet, "signals": labels, "reopened": item["reopened"],
                     "role_checked_at": ident.get("role_checked_at"),
                     "role": None if ident.get("role_error") else ident.get("role"),
                     "role_failed": bool(ident.get("role_error"))})
    return {"computed_at": report["computed_at"], "ranked_at": queue["ranked_at"],
            "research_only": True, "total": len(queue["rows"]), "rows": rows}


def save(report: dict) -> None:
    save_latest(str(IDENTITY_DIR), report)
    if "investigation_queue" in report:
        atomic_write_json(IDENTITY_DIR / "review.json", review_summary(report))
