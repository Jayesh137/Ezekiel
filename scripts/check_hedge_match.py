#!/usr/bin/env python3
"""Hedge match: who holds his size on the other side of his book.

He sizes his hedges to his shorts (src/hedge_match.py), so a wallet holding
his size against his position is a fingerprint. This reads three pools, all
keyless, and matches them to his sizes:

- HL spot: every holder of the HyperCore spot tokens for his coins, one
  request each (api.hypurrscan.io/holders/<token>);
- Ethereum: the largest holders of his hedge tokens (Blockscout, sorted by
  balance, walked down to half his smallest size);
- HL perps: the books of a rotating slice of the accounts holding at least
  $1M on the leaderboard, plus the casebook's Hyperliquid suspects.

It reports which of his own wallets it found (the positive control), pages
HIGH once for a rare match on a Hyperliquid account, registers Hyperliquid
matches as candidates, and records every match as evidence. Runs in trace.yml
after the Connected view, whose hedge rows it reads; the only writer of
data/hedge_match/. Spec: docs/superpowers/specs/2026-12-11-hedge-match-design.md.
    python scripts/check_hedge_match.py [--no-alerts] [--data-dir PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import hedge_match as hm  # noqa: E402
from src import not_wallets  # noqa: E402
from src.utils import atomic_write_json  # noqa: E402

HYPURRSCAN = "https://api.hypurrscan.io/holders/"
BLOCKSCOUT = "https://eth.blockscout.com/api/v2"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
# A generic client name: no detail of the user or project in a request.
HEADERS = {"User-Agent": "Mozilla/5.0 (research client)"}
TIMEOUT = (10, 30)
# Step cap 6 min > this > one request's (10, 30) s.
READ_SECONDS = 210.0
# Hypurrscan stamps each list; one older than this is unread, never current.
HOLDERS_MAX_AGE_HOURS = 48.0
EVM_TTL_HOURS = 6.0
EVM_MAX_PAGES = 30           # 50 holders a page; LINK reaches 98K at page 20
EVM_RETRIES = 5              # deep holder pages answer 500 ~60% of the time (2026-12-12)
PERP_MIN_VALUE = 1_000_000.0
PERP_PER_RUN = 120
PERP_WORKERS = 4
PERP_MAX_AGE_HOURS = 48.0
LEADERBOARD_TTL_HOURS = 12.0
PINNED_MAX = 8
PRESENCE_TTL_HOURS = 24.0
PRESENCE_PER_RUN = 6
# A Hyperliquid match this rare joins the candidate registry on first sight, so
# the per-wallet detectors (agents, sub-accounts, dormancy, identity) read it:
# that is where a second, independent vector would come from.
REGISTER_MAX_CHANCE = hm.EVIDENCE_MAX_CHANCE
KEEP_ALERTED = 500


class ReadError(Exception):
    pass


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def _age_hours(stamp, now_s: float) -> float | None:
    try:
        return (now_s - datetime.fromisoformat(stamp).timestamp()) / 3600
    except (TypeError, ValueError):
        return None


def _younger(stamp, now_s: float, hours: float) -> bool:
    """Whether `stamp` is less than `hours` old. An unreadable stamp is old."""
    age = _age_hours(stamp, now_s)
    return age is not None and age < hours


def _read(path: Path) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


# --- reads --------------------------------------------------------------------

def verify_spot_tokens(tokens: list[dict], spot_meta: dict) -> tuple[list, list]:
    """Keep a pinned token only while spotMeta still gives its name the same
    index (and token id): a ticker that moved is someone else's token."""
    by_name = {t.get("name"): t for t in (spot_meta or {}).get("tokens") or [] if isinstance(t, dict)}
    ok, refused = [], []
    for t in tokens:
        live = by_name.get(t.get("token"))
        if live and live.get("index") == t.get("index") and (
                not t.get("token_id") or live.get("tokenId") == t.get("token_id")):
            ok.append(t)
        else:
            refused.append({**t, "error": "not in spotMeta" if not live else
                            f"spotMeta index {live.get('index')} / id {live.get('tokenId')}"})
    return ok, refused


def read_spot_holders(token: str, *, get, now_s: float,
                      max_age_hours: float = HOLDERS_MAX_AGE_HOURS) -> dict[str, float]:
    """Every holder of a HyperCore spot token. RAISES on anything that is not
    a current, complete list: an empty answer must never read as no holders."""
    r = get(HYPURRSCAN + token)
    if getattr(r, "status_code", None) != 200:
        raise ReadError(f"{token}: holders answered {getattr(r, 'status_code', '?')}")
    try:
        doc = r.json()
    except ValueError as exc:
        raise ReadError(f"{token}: holders unreadable") from exc
    holders = doc.get("holders") if isinstance(doc, dict) else None
    if not isinstance(holders, dict) or doc.get("token") != token:
        raise ReadError(f"{token}: answer carries no holders list for this token")
    last = doc.get("lastUpdate")
    if not isinstance(last, (int, float)) or now_s - last > max_age_hours * 3600:
        raise ReadError(f"{token}: holders list stale (lastUpdate {last})")
    out = {}
    for address, amount in holders.items():
        try:
            out[str(address).lower()] = float(amount)
        except (TypeError, ValueError):
            continue
    return out


def walk_evm_holders(contract: str, decimals: int, floor: float, *, get, sleep=time.sleep,
                     max_pages: int = EVM_MAX_PAGES, deadline=None, clock=time.monotonic,
                     start: dict | None = None, rows: list | None = None, pages: int = 0) -> dict:
    """The largest holders of an ERC-20 on Ethereum, down to `floor`.

    Blockscout lists holders by balance, so stopping below the floor drops only
    holders too small to match. RAISES when the first page of this call fails;
    a later failure keeps what was read, marks the walk incomplete and names
    the page to resume from (`next`). `start`/`rows`/`pages` resume one.
    """
    url = f"{BLOCKSCOUT}/tokens/{contract}/holders"
    rows, params, error, complete = list(rows or []), start, None, False
    first = pages
    while True:
        if deadline is not None and clock() > deadline:
            error = "read budget spent"
            break
        doc = None
        for attempt in range(EVM_RETRIES):
            if attempt and deadline is not None and clock() > deadline:
                break                      # timeouts nest: never past the read budget
            r = get(url, params)
            if getattr(r, "status_code", None) == 200:
                try:
                    doc = r.json()
                    break
                except ValueError:
                    pass
            error = f"holders page answered {getattr(r, 'status_code', '?')}"
            sleep(2 + 2 * attempt)
        if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
            if pages == first:
                raise ReadError(f"{contract}: {error or 'no items'}")
            break
        error = None
        pages += 1
        for item in doc["items"]:
            try:
                rows.append({"address": item["address"]["hash"].lower(),
                             "amount": int(item["value"]) / 10 ** int(decimals),
                             "is_contract": bool(item["address"].get("is_contract"))})
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        params = doc.get("next_page_params")
        if not params or (rows and rows[-1]["amount"] < floor):
            complete = True
            break
        if pages >= max_pages:
            error = f"page cap {max_pages} reached above the floor"
            break
    return {"rows": rows, "pages": pages, "complete": complete, "error": error,
            "next": None if complete else params}


def parse_positions(state) -> dict[str, float]:
    """A clearinghouseState's positions as signed sizes. RAISES on a shape
    that is not a perp book (rule 5: a failed read is not a flat account)."""
    if not isinstance(state, dict) or not isinstance(state.get("assetPositions"), list):
        raise ReadError("clearinghouseState answered no assetPositions")
    out = {}
    for row in state["assetPositions"]:
        p = (row or {}).get("position") or {}
        try:
            size = float(p.get("szi"))
        except (TypeError, ValueError):
            continue
        if p.get("coin") and size:
            out[p["coin"]] = size
    return out


def perp_slice(state: dict, by_value: list[str], *, pinned: list[str], n: int) -> list[str]:
    """Which accounts to read this run: the pinned suspects, then accounts
    never read (largest first), then the stalest. A cap trims the stalest."""
    read = (state or {}).get("read") or {}
    chosen = list(dict.fromkeys(pinned))
    unread = [a for a in by_value if a not in read and a not in chosen]
    stale = sorted((a for a in by_value if a in read and a not in chosen),
                   key=lambda a: read[a].get("at") or "")
    for a in unread + stale:
        if len(chosen) >= n:
            break
        chosen.append(a)
    return chosen[:max(n, len(pinned))]


def leaderboard_accounts(*, get, url: str, min_value: float = PERP_MIN_VALUE) -> dict[str, float]:
    r = get(url)
    if getattr(r, "status_code", None) != 200:
        raise ReadError(f"leaderboard answered {getattr(r, 'status_code', '?')}")
    doc = r.json()
    rows = doc.get("leaderboardRows") or doc.get("rows") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ReadError("leaderboard carries no rows")
    out = {}
    for row in rows:
        try:
            value = float(row.get("accountValue"))
        except (TypeError, ValueError, AttributeError):
            continue
        if value >= min_value and isinstance(row.get("ethAddress"), str):
            out[row["ethAddress"].lower()] = value
    return out


# --- the run ------------------------------------------------------------------

def _his(config: dict) -> set:
    out = {(config.get("target_wallet") or "").lower()}
    out |= {(w or "").lower() for w in config.get("known_self_wallets") or []}
    return {a for a in out if a}


def _pinned(casebook: dict | None, his: set) -> list[str]:
    out = []
    for case in (casebook or {}).get("cases") or []:
        a = (case.get("address") or "").lower()
        hl = case.get("hl") or {}
        if a and a not in his and hl.get("on_hl") and not case.get("excluded"):
            out.append(a)
        if len(out) >= PINNED_MAX:
            break
    return out


def _needed(wants: list[dict], tokens: dict) -> tuple[list, list]:
    """The spot and Ethereum tokens some want can use: every token of a coin
    he is looked for long, and for a control only the token his wallet holds."""
    spot, evm = [], []
    for w in wants:
        if w["side"] != "long":
            continue
        if w["basis"] == "control":
            names = {(e.get("chain"), e.get("token")) for e in w.get("expect") or []}
            spot += [t for t in tokens.get("hl_spot") or [] if ("hyperliquid", t["token"]) in names]
            evm += [t for t in tokens.get("evm") or [] if ("ethereum", t["token"]) in names]
        else:
            spot += [t for t in tokens.get("hl_spot") or [] if t["coin"] == w["coin"]]
            evm += [t for t in tokens.get("evm") or [] if t["coin"] == w["coin"]]
    evm = [t for t in evm if t.get("chain") == "ethereum" and t.get("contract") and not t.get("native")]
    return (list({t["token"]: t for t in spot}.values()), list({t["token"]: t for t in evm}.values()))


def evm_floor(token: dict, wants: list[dict], *, rate: float) -> float:
    """How far down the holder list to walk, in the token's own units.

    A search reads its pool from half his size (the chance reading counts
    neighbours to 0.5x); a token that serves only a control needs nothing
    below 0.9x his size, since a control matches within NEAR (2%).
    """
    mine = [w for w in wants if w["side"] == "long" and w["coin"] == token["coin"]]
    search = [w["size"] for w in mine if w["basis"] != "control"]
    control = [w["size"] for w in mine if w["basis"] == "control"
               and any(e.get("token") == token["token"] for e in w.get("expect") or [])]
    if search:
        return 0.5 * min(search) / rate
    return 0.9 * min(control) / rate if control else float("inf")


def _rates(hedges: list[dict]) -> dict:
    out = {}
    for h in hedges or []:
        for x in h.get("holdings") or []:
            if x.get("chain") == "ethereum" and isinstance(x.get("rate"), (int, float)):
                out[x.get("token")] = float(x["rate"])
    return out


def run(data_dir: Path, *, config: dict, tokens: dict, get, post, send, observe,
        now_s: float | None = None, clock=time.monotonic, read_seconds: float = READ_SECONDS,
        sleep=time.sleep, perp: bool = True) -> dict:
    from scripts.check_deposit_sentinels import hl_state

    now_s = time.time() if now_s is None else now_s
    now = _iso(now_s)
    deadline = clock() + read_seconds
    out_dir = Path(data_dir) / "hedge_match"
    previous = _read(out_dir / "latest.json") or {}
    positions = _read(Path(data_dir) / "watchlist" / "positions.json")
    connected = _read(Path(data_dir) / "connected" / "latest.json") or {}
    casebook = _read(Path(data_dir) / "casebook" / "latest.json")
    his = _his(config)
    doc = {"schema": 1, "computed_at": now, "read_ok": False, "error": None,
           "book_at": (positions or {}).get("computed_at"), "hedges_at": connected.get("computed_at"),
           "matches": [], "controls": [], "pools": []}

    aggregate = (positions or {}).get("aggregate")
    if not isinstance(aggregate, dict) or not aggregate:
        doc.update(error="his book is unreadable (watchlist/positions.json)",
                   alerted=previous.get("alerted") or [], past=previous.get("past") or [])
        atomic_write_json(out_dir / "latest.json", doc)
        return doc
    hedges = connected.get("hedges") if isinstance(connected.get("hedges"), list) else []
    wants = hm.wants(aggregate, hedges)
    spot_tokens, evm_tokens = _needed(wants, tokens)
    pools: list[dict] = []

    # HL spot: every holder, one request a token.
    refused = []
    if spot_tokens:
        try:
            spot_tokens, refused = verify_spot_tokens(spot_tokens, post({"type": "spotMeta"}))
        except Exception as exc:                      # noqa: BLE001 - transport
            refused = [{**t, "error": f"spotMeta unread: {exc}"[:200]} for t in spot_tokens]
            spot_tokens = []
    pools.extend({"pool": "hl_spot", "token": t["token"], "coin": t["coin"], "side": "long",
                  "read_ok": False, "rows": [], "error": t["error"]} for t in refused)
    for t in spot_tokens:
        row = {"pool": "hl_spot", "token": t["token"], "coin": t["coin"], "side": "long",
               "read_ok": False, "rows": [], "error": None, "read_at": now}
        if clock() > deadline:
            row["error"] = "read budget spent"
        else:
            try:
                holders = read_spot_holders(t["token"], get=get, now_s=now_s)
                row["rows"] = [{"address": a, "size": v} for a, v in holders.items()
                               if v > 0 and not not_wallets.classify(a, config=config)]
                row["read_ok"] = True
            except Exception as exc:                  # noqa: BLE001 - one token, not the run
                row["error"] = str(exc)[:200]
        pools.append(row)

    # HL perps: a rotating slice of the accounts large enough to hold his size,
    # read before Ethereum (Hyperliquid first; the Ethereum walks are cached).
    state = _read(out_dir / "perp_pool.json") or {}
    perp_note = {"read_this_run": 0, "failed": 0}
    if perp:
        age = _age_hours(state.get("leaderboard_at"), now_s)
        if age is None or age > LEADERBOARD_TTL_HOURS:
            try:
                values = leaderboard_accounts(get=get, url=config.get("leaderboard_url") or LEADERBOARD_URL)
                state.update(leaderboard_at=now, values=values)
            except Exception as exc:                  # noqa: BLE001
                perp_note["leaderboard_error"] = str(exc)[:200]
        values = state.get("values") or {}
        by_value = sorted(values, key=lambda a: -values[a])
        chosen = perp_slice(state, by_value, pinned=_pinned(casebook, his), n=PERP_PER_RUN)
        coins = set(aggregate)
        reads = state.setdefault("read", {})

        def one(address):
            if clock() > deadline:
                return address, None
            try:
                return address, parse_positions(post({"type": "clearinghouseState", "user": address}))
            except Exception:                         # noqa: BLE001 - one account
                return address, False

        with ThreadPoolExecutor(max_workers=PERP_WORKERS) as pool:
            for address, got in pool.map(one, chosen):
                if got is None:
                    continue
                if got is False:
                    perp_note["failed"] += 1
                    continue
                perp_note["read_this_run"] += 1
                reads[address] = {"at": now, "positions": {c: s for c, s in got.items() if c in coins}}
        keep = set(values) | set(chosen)
        state["read"] = {a: r for a, r in reads.items()
                         if a in keep and _younger(r.get("at"), now_s, 7 * 24)}
        fresh = {a: r for a, r in state["read"].items()
                 if _younger(r.get("at"), now_s, PERP_MAX_AGE_HOURS)}
        perp_note.update(pool_accounts=len(values), fresh_accounts=len(fresh),
                         leaderboard_at=state.get("leaderboard_at"))
        for w in wants:
            # clearinghouseState without a dex is the main dex only: an xyz:
            # want is never "searched" over books that were not read.
            if w["basis"] == "control" or ":" in w["coin"]:
                continue
            sign = 1 if w["side"] == "long" else -1
            rows = [{"address": a, "size": sign * r["positions"][w["coin"]], "read_at": r["at"]}
                    for a, r in fresh.items()
                    if sign * (r.get("positions") or {}).get(w["coin"], 0) > 0]
            pools.append({"pool": "hl_perp", "token": "perp", "coin": w["coin"], "side": w["side"],
                          "read_ok": bool(fresh), "rows": rows,
                          "error": None if fresh else "no account read in the last 48 h"})
        atomic_write_json(out_dir / "perp_pool.json", state)

    # Ethereum: the largest holders. Per token the cache keeps the last walk
    # that reached its floor (`done`, served for 4x EVM_TTL_HOURS) and a walk
    # in progress (`pending`, resumed from its next page): a re-walk that fails
    # or stops early never replaces a complete one, and a long list such as
    # LINK (17+ pages, Blockscout answering 500 now and then) finishes across runs.
    cache = _read(out_dir / "evm_holders.json") or {}
    rates = _rates(hedges)
    for t in evm_tokens:
        rate = rates.get(t["token"], 1.0 if not t.get("rate") else None)
        if rate is None:
            pools.append({"pool": "ethereum", "token": t["token"], "coin": t["coin"], "side": "long",
                          "read_ok": False, "rows": [], "error": "conversion rate unread"})
            continue
        floor = evm_floor(t, wants, rate=rate)
        entry = cache.get(t["token"])
        entry = entry if isinstance(entry, dict) and "done" in entry else {"done": None, "pending": None}
        done, pending, error = entry.get("done"), entry.get("pending"), None
        due = not (done and _younger(done.get("read_at"), now_s, EVM_TTL_HOURS)
                   and (done.get("floor") or 0) <= floor)
        if due and clock() >= deadline:
            error = "read budget spent"
        elif due:
            resume = bool(pending and pending.get("next")
                          and _younger(pending.get("started_at"), now_s, EVM_TTL_HOURS))
            began = pending["started_at"] if resume else now
            try:
                walk = walk_evm_holders(
                    t["contract"], t["decimals"], floor, get=get, sleep=sleep, deadline=deadline,
                    clock=clock, start=pending["next"] if resume else None,
                    rows=pending["rows"] if resume else None, pages=pending["pages"] if resume else 0)
                walk = {**walk, "started_at": began, "read_at": now, "floor": floor}
                if walk["complete"]:
                    done, pending = walk, None
                else:
                    pending, error = walk, walk.get("error") or "walk stopped above the floor"
            except Exception as exc:                  # noqa: BLE001 - one token, not the run
                error = str(exc)[:200]
        cache[t["token"]] = {"done": done, "pending": pending}
        serve = done if done and _younger(done.get("read_at"), now_s, 4 * EVM_TTL_HOURS) else None
        pools.append({"pool": "ethereum", "token": t["token"], "coin": t["coin"], "side": "long",
                      "read_ok": serve is not None,
                      "read_at": (serve or {}).get("read_at"), "complete": serve is not None,
                      "pages": (serve or {}).get("pages"),
                      "pending_pages": (pending or {}).get("pages"),
                      "error": error,
                      "rows": [{"address": r["address"], "size": r["amount"] * rate,
                                "is_contract": r.get("is_contract")}
                               for r in (serve or {}).get("rows") or []
                               if not not_wallets.classify(r["address"], config=config)]})
    atomic_write_json(out_dir / "evm_holders.json", cache)

    result = hm.evaluate(wants, pools, his=his, previous=previous, now=now)

    # Close the loop on Hyperliquid for every match off it (CLAUDE.md).
    presence = {a: p for a, p in (previous.get("presence") or {}).items()
                if _younger(p.get("at"), now_s, PRESENCE_TTL_HOURS)}
    asked = 0
    for m in result["matches"]:
        m["known"] = m["address"] in his
        if m["pool"] in ("hl_spot", "hl_perp"):
            m["on_hl"] = True
            continue
        p = presence.get(m["address"])
        if p is None and not m.get("is_contract") and asked < PRESENCE_PER_RUN and clock() < deadline:
            asked += 1
            s = hl_state(m["address"], post=post)
            p = {"at": now, "read_ok": s.get("read_ok"), "role": s.get("role"),
                 "account_value": s.get("account_value"),
                 "on_hl": (s.get("role") not in (None, "missing")) if s.get("read_ok") else None}
            presence[m["address"]] = p
        m["on_hl"] = (p or {}).get("on_hl")
        m["hl"] = p

    alerted = list(previous.get("alerted") or [])
    seen = set(alerted)
    for m in result["matches"]:
        m["severity"] = hm.severity(m)
        if (m.get("on_hl") and not m["known"] and m["chance_any"] <= REGISTER_MAX_CHANCE
                and m["new"]):
            try:
                observe(m["address"], {"source": "hedge_match", "positive": True, "status": "ok",
                                       "event_id": f"hedge:{m['key']}", "coin": m["coin"],
                                       "size": m["size"], "want_size": m["want_size"],
                                       "chance_any": m["chance_any"]})
            except (ValueError, OSError) as exc:
                print(f"[hedge] registry: {exc}")
        if m["severity"] and m["key"] not in seen:
            state_now = hl_state(m["address"], post=post)
            if send(m, state_now):
                alerted.append(m["key"])
                seen.add(m["key"])

    found = [c for c in result["controls"] if c["found"]]
    read_controls = [c for c in result["controls"] if c["pool_read"]]
    doc.update(result)
    doc.update({
        "read_ok": any(p.get("read_ok") for p in pools),
        "error": None if any(p.get("read_ok") for p in pools) else "no pool could be read",
        "wants": wants,
        "pools": [{k: v for k, v in p.items() if k != "rows"} | {"holders": len(p.get("rows") or [])}
                  for p in pools],
        "perp": perp_note,
        "presence": presence,
        "alerted": alerted[-KEEP_ALERTED:],
        "control_recall": {"expected": len(result["controls"]), "read": len(read_controls),
                           "found": len(found)},
        "counts": {"matches": len(result["matches"]),
                   "hl": sum(1 for m in result["matches"] if m.get("on_hl")),
                   "hl_rare": sum(1 for m in result["matches"] if m.get("severity")),
                   "tracked": sum(1 for m in result["matches"] if m.get("tracked"))},
    })
    atomic_write_json(out_dir / "latest.json", doc)
    return doc


def main(argv=None) -> int:
    import requests

    from src import utils
    from src.cctp_feed import strict_post

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-alerts", action="store_true", help="read and record, page nobody")
    parser.add_argument("--data-dir", type=Path, default=utils.DATA_DIR)
    args = parser.parse_args(argv)

    findings = json.loads((ROOT / "research" / "connected_findings.json").read_text(encoding="utf-8"))
    tokens = findings.get("hedge_tokens") or {}
    tokens = {"hl_spot": tokens.get("hl_spot") or [], "evm": tokens.get("evm") or []}
    session = requests.Session()
    session.headers.update(HEADERS)

    def get(url, params=None):
        return session.get(url, params=params, timeout=TIMEOUT)

    def post(body):
        return strict_post(body, timeout=30, retries=2)

    if args.no_alerts:
        def send(match, state):
            return False

        def observe(address, evidence):
            return None
    else:
        from src.alerts import alert_hedge_match
        from src.candidate_registry import observe_candidate
        send, observe = alert_hedge_match, observe_candidate

    started = time.monotonic()
    doc = run(args.data_dir, config=utils.load_config(), tokens=tokens, get=get, post=post,
              send=send, observe=observe)
    if doc.get("error") and not doc.get("read_ok"):
        print(f"[hedge] {doc['error']}")
        return 0
    c, r, p = doc["counts"], doc["control_recall"], doc["perp"]
    print(f"[hedge] {len(doc['wants'])} want(s), {doc['searches']} search(es) over "
          f"{sum(1 for x in doc['pools'] if x['read_ok'])}/{len(doc['pools'])} pool(s) read; "
          f"perp: {p.get('read_this_run', 0)} read this run ({p.get('failed', 0)} failed), "
          f"{p.get('fresh_accounts', 0)}/{p.get('pool_accounts', 0)} fresh; "
          f"{c['matches']} match(es), {c['hl']} on Hyperliquid, {c['hl_rare']} rare there; "
          f"controls found {r['found']}/{r['read']} read ({r['expected']} expected); "
          f"{time.monotonic() - started:.0f}s")
    for m in doc["matches"][:12]:
        print(f"[hedge]   {m['coin']} {m['side']} {m['basis']}: {m['address']} {m['pool']}:{m['token']} "
              f"{m['size']:,.4f} vs {m['want_size']:,.4f} ({100 * m['deviation']:.3f}% off, "
              f"chance any {m['chance_any']:.3f}, on HL {m.get('on_hl')})")
    for x in doc["pools"]:
        if not x["read_ok"]:
            print(f"[hedge]   unread {x['pool']}:{x['token']} ({x['coin']}): {x.get('error')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
