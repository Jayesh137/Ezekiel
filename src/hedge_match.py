"""Hedge match: a wallet holding his size on the other side of his book. Pure.

He sizes his hedges to his shorts: on 2026-12-11 his 195,500 LINK short sat
against 195,499.95 LINK in 0xf078969e, his 15,721 AAVE short against 15,716.99
AAVE in the same wallet, and his 131,000 UNI short against 132,327 UNI in
P160F. Holder lists sorted by balance found all three from his short sizes
alone, so a holding at his size, opposite his position, is a fingerprint that
can be searched for venue-wide. A copier cannot fake it: a copier holds his
basket in his direction, never his size against it.

This module decides what he is looked for at (`wants`), whether a holding
matches (`find_matches`), and how many strangers would sit that close by
chance (`chance`, `chance_any`). scripts/check_hedge_match.py reads the pools.
Spec: docs/superpowers/specs/2026-12-11-hedge-match-design.md.
"""

from __future__ import annotations

import math

MIN_WANT_USD = 250_000.0
# A short his own spot covers this much is a positive control: his wallets
# should be found at its size, and a stranger there explains nothing.
COVERED = 0.95
# A holding within this share of his size is a match.
NEAR = 0.02
# Sizes this close are the same size: chance is never scaled below it.
DELTA_MIN = 5e-4
# Local density is read from holders between CORE and WINDOW away from his
# size; the core is the match's own band and is never density.
CORE = 0.02
WINDOW = 0.25
# A size is round when its 1-2-5 step is at least this share of it.
ROUND_MIN = 1e-3
ROUND_NEIGHBOURS = 4
# A Hyperliquid account matching with chance_any at or below this pages HIGH.
RARE = 0.05
# A match rarer than this is evidence beyond its own file: the roster carries
# it, the casebook scores it, and a Hyperliquid one joins the candidate
# registry. A round size many accounts hold (5,000 ETH read 0.38 on
# 2026-12-11) stays in data/hedge_match/ only.
EVIDENCE_MAX_CHANCE = 0.25


def _num(x) -> float | None:
    if isinstance(x, bool) or x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _want(coin, side, basis, size, price) -> dict:
    return {"coin": coin, "side": side, "basis": basis, "size": size, "price": price,
            "usd": size * price if price is not None else None}


def wants(aggregate: dict | None, hedges: list[dict] | None, *,
          min_usd: float = MIN_WANT_USD) -> list[dict]:
    """What a hedge of his would hold, coin by coin.

    `aggregate` is the close watch's aggregate book (coin -> size, side,
    net_value). `hedges` are the Connected view's rows: the spot his own
    wallets hold per coin and whether every balance read succeeded. A failed
    read makes the spot a lower bound, so that coin is searched as if he held
    none (rule 5: unread is never covered).
    """
    spot, holdings = {}, {}
    for h in hedges or []:
        value = _num(h.get("spot"))
        if h.get("coin") and h.get("complete") is True and value is not None:
            spot[h["coin"]] = value
            holdings[h["coin"]] = h.get("holdings") or []
    out = []
    for coin, pos in sorted((aggregate or {}).items()):
        size = _num((pos or {}).get("size"))
        usd = _num((pos or {}).get("net_value"))
        if not size or usd is None:
            continue
        usd = abs(usd)
        price = usd / abs(size)
        if pos.get("side") == "short":
            short = abs(size)
            held = spot.get(coin)
            if held is None:
                if usd >= min_usd:
                    out.append(_want(coin, "long", "short", short, price))
                continue
            if held / short >= COVERED:
                row = _want(coin, "long", "control", short, price)
                # Findable only where ONE holding of his sits at the short's
                # size; a hedge split across wallets can never match one.
                row["expect"] = [
                    {"wallet": (x.get("wallet") or "").lower(), "chain": x.get("chain"),
                     "token": x.get("token")}
                    for x in holdings[coin]
                    if _num(x.get("underlying")) is not None
                    and abs(_num(x["underlying"]) - short) <= NEAR * short]
                out.append(row)
            else:
                if usd >= min_usd:
                    out.append(_want(coin, "long", "short", short, price))
                residual = short - held
                if residual * price >= min_usd and abs(residual - short) > NEAR * short:
                    out.append(_want(coin, "long", "residual", residual, price))
            excess = held - short
            if excess > NEAR * short and excess * price >= min_usd:
                out.append(_want(coin, "short", "excess", excess, price))
        elif pos.get("side") == "long" and usd >= min_usd:
            out.append(_want(coin, "short", "long", abs(size), price))
    return out


def round_step(size: float) -> float:
    """The coarsest 1-2-5 unit `size` is a whole multiple of (to 1e-8)."""
    n = round(abs(size) * 1e8)
    if n <= 0:
        return 0.0
    k = len(str(n))
    for exp in range(k, -1, -1):
        for m in (5, 2, 1):
            p = m * 10 ** exp
            if p <= n and n % p == 0:
                return p / 1e8
    return 1e-8


def chance(values, size: float, deviation: float) -> dict:
    """Expected strangers within `deviation` of `size`, from the pool `values`.

    The larger of two readings: the local density (holders 2-25% away, plus a
    half count so a sparse pool never reads zero) scaled to the deviation, and,
    for a round size, the count at its equally round neighbours, because
    holders cluster on round sizes.
    """
    d = max(float(deviation or 0.0), DELTA_MIN)
    sizes = [v for v in (_num(x) for x in values or []) if v is not None]
    n_local = sum(1 for v in sizes if CORE * size < abs(v - size) <= WINDOW * size)
    local = (n_local + 0.5) / (2 * (WINDOW - CORE)) * 2 * d
    rounded = 0.0
    step = round_step(size)
    if size > 0 and step / size >= ROUND_MIN:
        neighbours = [size + j * step for j in range(-ROUND_NEIGHBOURS, ROUND_NEIGHBOURS + 1)
                      if j and 0.5 * size <= size + j * step <= 2 * size]
        if neighbours:
            rounded = sum(sum(1 for v in sizes if abs(v - s) <= d * s)
                          for s in neighbours) / len(neighbours)
    return {"local": local, "round": rounded, "chance": max(local, rounded)}


def find_matches(want: dict, rows: list[dict], *, his: set, near: float = NEAR):
    """(matches, controls): holdings within `near` of the wanted size.

    `rows` are one pool's holdings on the wanted side, each {"address",
    "size", ...}. A wallet of his is a control (the scan found him), never a
    match, and never part of the strangers' density.
    """
    size = float(want["size"])
    strangers = [r["size"] for r in rows if r.get("address") not in his]
    found, controls = [], []
    for r in rows:
        held = _num(r.get("size"))
        if held is None or size <= 0:
            continue
        dev = abs(held - size) / size
        if dev > near:
            continue
        row = {**r, "coin": want["coin"], "side": want["side"], "basis": want["basis"],
               "want_size": size, "deviation": dev}
        if r.get("address") in his:
            controls.append(row)
        else:
            row["chance"] = chance(strangers, size, dev)["chance"]
            found.append(row)
    found.sort(key=lambda m: m["deviation"])
    return found, controls


def chance_any(searches, deviation: float) -> float:
    """The same deviation's chance summed over every search the run made:
    how many strangers would sit this close somewhere (look-elsewhere)."""
    return sum(chance(values, size, deviation)["chance"] for values, size in searches)


def tracks(his_before: float, his_after: float, held_before: float,
           held_after: float) -> bool | None:
    """Whether a matched holding moved by his amount when his size moved.

    None when he did not move (inside 2%): there was nothing to follow. A
    holding that follows him across a resize is a second reading in time,
    which a one-off coincidence of size does not produce.
    """
    moved = his_after - his_before
    if abs(moved) <= NEAR * abs(his_before):
        return None
    return abs((held_after - held_before) - moved) <= NEAR * abs(moved)


def severity(match: dict) -> str | None:
    """HIGH for a rare match on a Hyperliquid account; otherwise evidence.

    An inference about him, so never CRITICAL. A contract has no key and a
    known wallet is a control; `on_hl` None (unread) is not on Hyperliquid.
    """
    p = _num(match.get("chance_any"))
    if (match.get("on_hl") is True and not match.get("known") and not match.get("is_contract")
            and p is not None and p <= RARE):
        return "HIGH"
    return None


# --- one run ------------------------------------------------------------------

POOL_CHAIN = {"hl_spot": "hyperliquid", "ethereum": "ethereum"}
KEEP_SIZES = 10
KEEP_PAST = 100


def match_key(m: dict) -> str:
    return ":".join(str(m.get(k)) for k in ("pool", "token", "coin", "side", "basis", "address"))


def want_key(w: dict) -> str:
    return f"{w['coin']}|{w['side']}|{w['basis']}"


def _serves(want: dict, pool: dict) -> bool:
    if pool.get("coin") != want["coin"] or pool.get("side") != want["side"]:
        return False
    if want["basis"] != "control":
        return True
    return any(e.get("token") == pool.get("token") and e.get("chain") == POOL_CHAIN.get(pool.get("pool"))
               for e in want.get("expect") or [])


def evaluate(wants: list[dict], pools: list[dict], *, his: set, previous: dict | None = None,
             now: str) -> dict:
    """Serve every want from the pools that hold its coin on its side.

    A control is served only by the pools holding the token his own wallet
    holds there, and strangers at a control's size are not matches: his own
    spot already squares that short. `previous` is the last run's result, for
    each match's history and for following his resizes (`tracks`).
    """
    previous = previous or {}
    before = {m.get("key"): m for m in previous.get("matches") or []}
    his_before = previous.get("his_sizes") or {}
    searches, matches, controls, unsearched = [], [], [], []
    for w in wants:
        serving = [p for p in pools if _serves(w, p)]
        read = [p for p in serving if p.get("read_ok")]
        if w["basis"] == "control":
            for e in w.get("expect") or []:
                holders = [p for p in serving if p.get("token") == e.get("token")]
                hit = None
                for p in holders:
                    if not p.get("read_ok"):
                        continue
                    rows = [{**r, "pool": p["pool"], "token": p["token"]} for r in p.get("rows") or []]
                    _, own = find_matches(w, rows, his={e["wallet"]})
                    hit = hit or (own[0] if own else None)
                controls.append({"coin": w["coin"], "wallet": e["wallet"], "chain": e.get("chain"),
                                 "token": e.get("token"),
                                 "pool_read": any(p.get("read_ok") for p in holders),
                                 "found": hit is not None,
                                 "deviation": hit["deviation"] if hit else None})
            continue
        if not read:
            unsearched.append({k: w.get(k) for k in ("coin", "side", "basis", "size", "usd")})
            continue
        for p in read:
            rows = [{**r, "pool": p["pool"], "token": p["token"]} for r in p.get("rows") or []]
            found, _ = find_matches(w, rows, his=his)
            searches.append(([r["size"] for r in rows if r.get("address") not in his], w["size"]))
            matches.extend(found)

    sizes_now = {want_key(w): w["size"] for w in wants}
    for m in matches:
        m["chance_any"] = chance_any(searches, m["deviation"])
        m["key"] = match_key(m)
        old = before.get(m["key"]) or {}
        m["new"] = not old
        m["first_seen"] = old.get("first_seen") or now
        m["last_seen"] = now
        sizes = list(old.get("sizes") or [])
        if not sizes or sizes[-1][1] != m["size"]:
            sizes.append([now, m["size"]])
        m["sizes"] = sizes[-KEEP_SIZES:]
        m["tracked"], m["untracked"] = old.get("tracked", 0), old.get("untracked", 0)
        wk = f"{m['coin']}|{m['side']}|{m['basis']}"
        prior = old.get("size")
        if old and his_before.get(wk) is not None and prior is not None:
            follows = tracks(his_before[wk], sizes_now[wk], prior, m["size"])
            if follows is True:
                m["tracked"] += 1
            elif follows is False:
                m["untracked"] += 1
    matches.sort(key=lambda m: (m["chance_any"], m["deviation"]))

    current = {m["key"] for m in matches}
    past = [p for p in previous.get("past") or [] if p.get("key") not in current]
    past += [{**m, "lapsed_at": now} for k, m in before.items() if k and k not in current]
    by_address: dict = {}
    for m in matches:
        row = by_address.setdefault(m["address"], {"coins": set(), "joint_chance": 1.0})
        if m["coin"] not in row["coins"]:
            row["coins"].add(m["coin"])
            row["joint_chance"] *= min(1.0, m["chance_any"])
    return {"matches": matches, "controls": controls, "unsearched": unsearched,
            "searches": len(searches), "his_sizes": sizes_now, "past": past[-KEEP_PAST:],
            "by_address": {a: {"coins": sorted(r["coins"]), "joint_chance": r["joint_chance"]}
                           for a, r in by_address.items() if len(r["coins"]) > 1}}
