# src/connected.py
"""Every wallet tied to him, on any chain: the Connected page's one file.

The deliverable is his Hyperliquid wallets, but the owner asked to SEE all of
it in one place: his wallets on other chains, the venues he trades off
Hyperliquid, his deposit addresses, relays, the suspects, the wallets one
family of evidence links to him, the history and what was ruled out, with the
evidence and a link for every address. It also shows how his book is hedged.
A short that his own wallets cover with spot is a hedge, not a bet, and
copying it alone takes a position he does not hold.

This module merges what the detectors already measured with the curated,
sourced findings in research/connected_findings.json. It decides nothing. A
status here is a reading: config is ground truth, a tier is an inference. It
casts no vote and alerts nobody. Pure: callers pass the loaded documents, and
scripts/build_connected.py does the I/O and the balance reads.
"""

from __future__ import annotations

import re

from src import not_wallets

EVM = re.compile(r"^0x[0-9a-fA-F]{40}$")
BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

STATUS_ORDER = ("his", "suspect", "linked", "historical", "ruled_out")
DEFAULT_GROUPS = ("his_hl", "his_wallets", "venues", "deposit", "relays", "leads",
                  "linked", "history", "ruled_out")
CASEBOOK_TOP = 15          # the Casebook page lists every suspect; this one the strongest
KEEP_FLOWS = 12
KEEP_EVIDENCE = 12
HEDGED_LOW, HEDGED_HIGH = 0.9, 1.1
UNHEDGED_BELOW = 0.25
DUST_SHARE = 1e-6          # a holding below a millionth of the short is not listed


def kind_of(address) -> str | None:
    """'evm', 'solana' or None for a value that is not a complete address."""
    if not isinstance(address, str):
        return None
    a = address.strip()
    if EVM.match(a):
        return "evm"
    if BASE58.match(a):
        return "solana"
    return None


def norm(address) -> str:
    """EVM addresses compare lowercased; base58 is case-sensitive and kept."""
    a = (address or "").strip()
    return a.lower() if kind_of(a) == "evm" else a


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _short(a: str) -> str:
    return f"{a[:6]}...{a[-4:]}" if a and len(a) > 12 else (a or "")


class _Book:
    """The entries under construction, keyed by normalised address. An address
    that is no one's wallet (the zero address of a mint, a precompile, a token
    contract: src/not_wallets.py) is never an entry."""

    def __init__(self, config: dict | None = None):
        self.rows: dict[str, dict] = {}
        self.config = config or {}

    def get(self, address: str, **seed) -> dict | None:
        key = norm(address)
        if not kind_of(key):
            return None
        if kind_of(key) == "evm" and not_wallets.classify(key, config=self.config):
            return None
        row = self.rows.get(key)
        if row is None:
            row = {"address": key, "kind": kind_of(key), "label": seed.get("label") or _short(key),
                   "group": None, "status": None, "basis": [], "headline": "", "evidence": [],
                   "sources": [], "chains": [], "hl": None, "tier": None, "vectors": [],
                   "reasons": [], "casebook": None, "perimeter": None, "ruling": None,
                   "_hl": [],
                   "sentinel": None, "solana": None, "flows": [], "money_usd": 0.0,
                   "curated": False}
            self.rows[key] = row
        return row


def _set_status(row: dict, status: str, group: str | None, basis: str, *, force=False) -> None:
    """Raise a row's status only toward stronger evidence, unless forced.

    Config and an operator ruling force, and what they set is final: a
    detector reading later in the merge adds its basis and changes nothing.
    Everything else is a reading, and a weaker one never overwrites a
    stronger one."""
    if force:
        row["status"] = status
        row["group"] = group or row["group"]
        row["_locked"] = True
    elif not row.get("_locked") and (
            row["status"] is None
            or STATUS_ORDER.index(status) < STATUS_ORDER.index(row["status"])):
        row["status"] = status
        if group:
            row["group"] = group
    elif row["group"] is None and group:
        row["group"] = group
    if basis and basis not in row["basis"]:
        row["basis"].append(basis)


def _add(row: dict, key: str, values) -> None:
    for v in values or []:
        if v and v not in row[key]:
            row[key].append(v)


def _hl_from_casebook(hl: dict | None) -> dict | None:
    """The casebook's probe: portfolio value (spot and staking included), role, birth."""
    if not isinstance(hl, dict):
        return None
    return {"source": "casebook", "read_ok": bool(hl.get("probe_ok", True)),
            "read_at": hl.get("probed_at"), "on_hl": hl.get("on_hl"),
            "value": _num(hl.get("value")), "month_volume": _num(hl.get("month_volume")),
            "birth_ms": hl.get("birth_ms"), "role": hl.get("role")}


def _hl_from_perimeter(hl: dict | None) -> dict | None:
    if not isinstance(hl, dict):
        return None
    value, spot = _num(hl.get("account_value")), _num(hl.get("spot_usdc"))
    vol = _num(hl.get("all_time_volume"))
    ok = bool(hl.get("read_ok"))
    return {"source": "perimeter", "read_ok": ok, "read_at": hl.get("checked_at"),
            "on_hl": bool(value or spot or vol) if ok else None,
            "value": (value or 0) + (spot or 0) if ok else None}


def _book_numbers(book: dict | None) -> dict:
    book = book or {}
    return {"positions": len(book),
            "long_usd": sum(abs(_num(p.get("value")) or 0) for p in book.values()
                            if p.get("side") == "long"),
            "short_usd": sum(abs(_num(p.get("value")) or 0) for p in book.values()
                             if p.get("side") == "short")}


def _hl_from_watch(w: dict) -> dict:
    """The close watch: perp account value across every dex, the book, last fill."""
    ok = bool(w.get("read_ok"))
    return {"source": "close watch", "read_ok": ok, "read_at": w.get("checked_at"),
            "on_hl": (w.get("role") not in (None, "missing")) if ok else None,
            "perp_value": _num(w.get("account_value")), "role": w.get("role"),
            "last_fill_ms": w.get("last_fill_ms"), "size_ratio": _num(w.get("size_ratio")),
            "agents": len(w.get("agents") or []), "subaccounts": len(w.get("subaccounts") or []),
            **(_book_numbers(w.get("book")) if ok else {})}


def _reading(row: dict, reading: dict | None) -> None:
    if reading:
        row["_hl"].append(reading)


_PREFER = ("casebook", "close watch", "positions", "perimeter")


def merge_hl(readings: list[dict] | None) -> dict | None:
    """Every Hyperliquid reading of one address, merged. Pure.

    `value` prefers the casebook's portfolio value (spot and staking count:
    the treasury is $35M with a perp account worth one cent), then the watch's
    perp value; `perp_value` and the book come from the watch. A failed read
    never sets a field, and with nothing read `on_hl` is None, not False."""
    if not readings:
        return None
    ok = [r for r in readings if r.get("read_ok")]

    def pick(field, order=_PREFER):
        for src in order:
            for r in ok:
                if r.get("source") == src and r.get(field) is not None:
                    return r[field], src, r.get("read_at")
        return None, None, None

    said = [r["on_hl"] for r in ok if r.get("on_hl") is not None]
    value, source, at = pick("value")
    if value is None:
        value, source, at = pick("perp_value")
    out = {"on_hl": True if any(said) else (False if said else None),
           "value": value, "value_source": source, "value_at": at,
           "read_ok": bool(ok), "sources": sorted({r.get("source") for r in readings}),
           "read_at": max((r.get("read_at") or "") for r in readings) or None}
    for field in ("perp_value", "role", "birth_ms", "month_volume", "positions", "long_usd",
                  "short_usd", "last_fill_ms", "size_ratio", "agents", "subaccounts"):
        out[field] = pick(field)[0]
    return out


def _flow(direction, counterparty, *, asset=None, amount=None, usd=None, count=None,
          first=None, last=None, via=None) -> dict:
    return {"direction": direction, "counterparty": counterparty, "asset": asset,
            "amount": _num(amount), "usd": _num(usd), "count": count, "first": first,
            "last": last, "via": via}


# --- hedges -------------------------------------------------------------------

def hedge_rows(aggregate: dict | None, holdings: list[dict] | None) -> list[dict]:
    """His perp shorts set against the spot his own wallets hold. Pure.

    `aggregate` is the close watch's aggregate book (coin -> size, side,
    net_value, wallets). `holdings` are balance reads, one per (wallet, token):
    `underlying` in the perp coin's units, or None when the read failed. A
    failed read makes the row incomplete: its spot figure is then a lower
    bound, and a low coverage cannot be called unhedged (rule 5).
    """
    by_coin: dict[str, list[dict]] = {}
    for h in holdings or []:
        by_coin.setdefault(h.get("coin"), []).append(h)
    out = []
    for coin, rows in sorted(by_coin.items()):
        pos = (aggregate or {}).get(coin) or {}
        size = _num(pos.get("size"))
        if not size or pos.get("side") != "short":
            continue
        short = abs(size)
        price = abs(_num(pos.get("net_value")) or 0.0) / short if short else None
        read = [h for h in rows if _num(h.get("underlying")) is not None]
        complete = len(read) == len(rows)
        spot = sum(_num(h["underlying"]) for h in read)
        coverage = spot / short if short else None
        if coverage is None:
            reading = "unknown"
        elif coverage >= HEDGED_HIGH:
            reading = "net_long"
        elif coverage >= HEDGED_LOW:
            reading = "hedged"
        elif not complete:
            reading = "unknown"
        elif coverage >= UNHEDGED_BELOW:
            reading = "partly_hedged"
        else:
            reading = "unhedged"
        net = spot - short
        out.append({
            "coin": coin, "short": short, "short_usd": abs(_num(pos.get("net_value")) or 0.0),
            "price": price, "spot": spot, "coverage": coverage, "reading": reading,
            "complete": complete, "net": net, "net_usd": net * price if price else None,
            "perp_wallets": pos.get("wallets") or [],
            # Zero and dust balances count toward completeness but are not
            # listed; a failed read always is.
            "holdings": sorted(
                ({"wallet": h.get("wallet"), "chain": h.get("chain"), "token": h.get("token"),
                  "amount": _num(h.get("amount")), "rate": _num(h.get("rate")),
                  "underlying": _num(h.get("underlying")), "error": h.get("error")}
                 for h in rows if _num(h.get("underlying")) is None
                 or _num(h.get("underlying")) >= short * DUST_SHARE),
                key=lambda r: -(r["underlying"] or 0)),
        })
    return sorted(out, key=lambda r: -(r["short_usd"] or 0))


def book_summary(aggregate: dict | None, hedges: list[dict] | None, at: str | None) -> dict | None:
    """His aggregate Hyperliquid book in a few numbers, and how much of the
    short side his own spot covers."""
    if not isinstance(aggregate, dict):
        return None
    rows = []
    for coin, p in aggregate.items():
        v = _num(p.get("net_value"))
        if v is None:
            continue
        rows.append({"coin": coin, "side": p.get("side"), "size": _num(p.get("size")),
                     "usd": abs(v), "wallets": p.get("wallets") or []})
    rows.sort(key=lambda r: -r["usd"])
    short_usd = sum(r["usd"] for r in rows if r["side"] == "short")
    long_usd = sum(r["usd"] for r in rows if r["side"] == "long")
    # No hedge rows means the balances were not read: the coverage is unknown,
    # never 0% (rule 5).
    covered = None
    if hedges:
        covered = 0.0
        for h in hedges:
            if h.get("price") and h.get("coverage") is not None:
                covered += min(h["spot"], h["short"]) * h["price"]
    return {"at": at, "positions": len(rows), "short_usd": short_usd, "long_usd": long_usd,
            "hedged_short_usd": covered,
            "hedged_share": covered / short_usd if short_usd and covered is not None else None,
            "top": rows[:15]}


# --- the merge ----------------------------------------------------------------

def build(findings: dict | None, config: dict, *, perimeter=None, sentinels=None,
          casebook=None, roster=None, watchlist=None, positions=None, solana=None,
          relays=None, trace=None, solana_labels=None, holdings=None, base=None, base_history=None,
          inputs: dict | None = None, computed_at: str | None = None) -> dict:
    """The Connected page's document. Pure."""
    book = _Book(config)
    findings = findings or {}
    target = norm(config.get("target_wallet"))
    known = [norm(a) for a in config.get("known_self_wallets") or []]
    rulings = {norm(a): r for a, r in (config.get("casebook_rulings") or {}).items()}
    cluster = {target, *known} - {""}

    # 1. Curated findings: the sourced write-ups, kept verbatim.
    for f in findings.get("wallets") or []:
        row = book.get(f.get("address"), label=f.get("label"))
        if row is None:
            continue
        row.update({"label": f.get("label") or row["label"], "headline": f.get("headline") or "",
                    "curated": True})
        _add(row, "evidence", f.get("evidence"))
        _add(row, "sources", f.get("sources"))
        _add(row, "chains", f.get("chains"))
        _set_status(row, f.get("status") or "linked", f.get("group"), "research (sourced write-up)")

    # 2. Config: ground truth, and the operator's rulings.
    if target:
        row = book.get(target, label="Target")
        _set_status(row, "his", "his_hl", "config: target", force=True)
    for a in known:
        row = book.get(a)
        if row is None:
            continue
        _set_status(row, "his", row["group"] or "his_wallets", "config: known_self_wallets",
                    force=True)
    for a, r in rulings.items():
        row = book.get(a)
        if row is None:
            continue
        verdict = (r or {}).get("verdict") if isinstance(r, dict) else r
        note = (r or {}).get("note") if isinstance(r, dict) else None
        row["ruling"] = {"verdict": verdict, "note": note,
                         "at": (r or {}).get("at") if isinstance(r, dict) else None}
        if verdict == "not_him":
            _set_status(row, "ruled_out", "ruled_out", "operator ruling: not him", force=True)
        elif verdict == "him":
            _set_status(row, "his", row["group"] or "his_wallets", "operator ruling: him",
                        force=True)
        else:
            _set_status(row, "suspect", row["group"] or "leads", "operator ruling: unsure")
    for w in config.get("watch_wallets") or []:
        a = w.get("address") if isinstance(w, dict) else w
        row = book.get(a)
        if row is None:
            continue
        _set_status(row, "suspect", "leads", "config: watch_wallets (under close watch)")
        if isinstance(w, dict) and w.get("why"):
            _add(row, "evidence", [f"Watched because: {w['why']}"])

    # 3. The perimeter: his world as measured roles and weights.
    for a, m in ((perimeter or {}).get("members") or {}).items():
        row = book.get(a)
        if row is None:
            continue
        role = m.get("role")
        row["perimeter"] = {"role": role, "weight": m.get("weight"), "why": m.get("why")}
        _reading(row, _hl_from_perimeter(m.get("hl")))
        if role == "deposit":
            _set_status(row, "his", "deposit", f"perimeter: deposit ({m.get('why') or ''})".strip())
        elif role == "identity":
            _set_status(row, "his", "his_wallets", "perimeter: identity")
        elif role in ("sink", "funder"):
            _set_status(row, "linked", "linked", f"perimeter: {role} (measured quiet)")
        elif role == "associate":
            _set_status(row, "linked", "linked", "perimeter: associate (at least $1M both ways)")
    for a, money in ((perimeter or {}).get("associates") or {}).items():
        row = book.get(a)
        if row is None:
            continue
        paid, got = _num(money.get("paid_him_usd")), _num(money.get("he_paid_usd"))
        if paid:
            row["flows"].append(_flow("in", "him (config wallets)", usd=paid, via="L1 transfers"))
        if got:
            row["flows"].append(_flow("out", "him (config wallets)", usd=got, via="L1 transfers"))
        row["money_usd"] = max(row["money_usd"], (paid or 0) + (got or 0))
    families = (perimeter or {}).get("exchange_families") or {}

    # 4. Deposit sentinels: his private deposit addresses and who else pays them.
    sdoc = sentinels or {}
    known_senders = sdoc.get("known_senders") or {}
    for a, s in (sdoc.get("sentinels") or {}).items():
        row = book.get(a)
        if row is None:
            continue
        outside = sorted({norm(x) for x in known_senders.get(a) or []} - cluster)
        row["sentinel"] = {"reason": s.get("reason"), "class": s.get("class"),
                           "cluster_paid_usd": _num(s.get("cluster_paid_usd")),
                           "since": s.get("since"), "outside_senders": outside,
                           "forwards_to": families.get(f"deposit:{a}") or []}
        _add(row, "chains", s.get("chains"))
        row["money_usd"] = max(row["money_usd"], _num(s.get("cluster_paid_usd")) or 0)
        _set_status(row, "his", "deposit", "deposit sentinel (measured quiet, paid by his wallets)")
    for sh in sdoc.get("sharers") or []:
        row = book.get(sh.get("address"))
        if row is None:
            continue
        sentinel = sh.get("sentinel") or ""
        row["flows"].append(_flow("out", sentinel, asset=", ".join(sh.get("assets") or []) or None,
                                  usd=sh.get("usd"), count=sh.get("count"),
                                  first=sh.get("first_ts"), last=sh.get("last_ts"),
                                  via="paid his deposit address"))
        _add(row, "chains", sh.get("chains"))
        row["money_usd"] = max(row["money_usd"], _num(sh.get("usd")) or 0)
        _set_status(row, "linked", "linked", f"paid his deposit address {_short(sentinel)}")

    # 5. The trace engine: deposit addresses his money reached, and his funders.
    for d in (trace or {}).get("deposit_addresses") or []:
        row = book.get(d.get("address"))
        if row is None:
            continue
        if d.get("hub"):
            _add(row, "evidence", [f"Forwards to hub {d['hub']} (trace engine)"])
        _set_status(row, "his", "deposit", f"trace engine: {d.get('kind') or 'deposit address'}")
    for f in (trace or {}).get("funders") or []:
        row = book.get(f.get("address"))
        if row is None or f.get("class") == "service":
            continue
        row["flows"].append(_flow("in", "him (config wallets)", usd=f.get("paid_him_usd"),
                                  via="paid him (trace engine)"))
        row["money_usd"] = max(row["money_usd"], _num(f.get("paid_him_usd")) or 0)
        _set_status(row, "linked", "linked", "funder of his (trace engine)")
    for r in (trace or {}).get("reached_hl_accounts") or []:
        a = r.get("address") if isinstance(r, dict) else r
        row = book.get(a)
        if row is not None:
            _set_status(row, "suspect", "leads", "his money reaches it through quiet hops (trace engine)")

    # 6. The casebook's strongest suspects join (every case attaches in 8).
    cases = (casebook or {}).get("cases") or []
    for c in cases:
        if c.get("rank") and c["rank"] <= CASEBOOK_TOP and not c.get("excluded"):
            row = book.get(c.get("address"))
            if row is not None:
                on_hl = (c.get("hl") or {}).get("on_hl")
                _set_status(row, "suspect", "leads" if on_hl is not False else "linked",
                            f"casebook #{c['rank']}")

    # 7. The roster: tiers, vectors and reasons.
    for w in (roster or {}).get("wallets") or []:
        a = norm(w.get("wallet"))
        tier = w.get("tier")
        strong = tier in ("CONFIRMED", "PROBABLE", "POSSIBLE")
        if a not in book.rows and not strong:
            continue
        row = book.get(a)
        if row is None:
            continue
        row["tier"] = tier
        row["vectors"] = list(w.get("vectors") or [])
        row["reasons"] = list(w.get("reasons") or [])[:6]
        _add(row, "chains", ((w.get("evidence") or {}).get("chains")))
        totals = (w.get("evidence") or {}).get("totals") or {}
        moved = (_num(totals.get("received_from_target_usd")) or 0) \
            + (_num(totals.get("sent_to_target_usd")) or 0)
        row["money_usd"] = max(row["money_usd"], moved)
        if strong and not w.get("known_self"):
            on_hl = next(((c.get("hl") or {}).get("on_hl") for c in cases
                          if norm(c.get("address")) == a), None)
            _set_status(row, "suspect", "leads" if on_hl is not False else "linked",
                        f"roster {tier} on {', '.join(w.get('vectors') or []) or 'no vector'}")

    # 8. Every listed address: its case file, and the live readings.
    for c in cases:
        row = book.rows.get(norm(c.get("address")))
        if row is None:
            continue
        row["casebook"] = {"rank": c.get("rank"), "p": _num(c.get("p")),
                           "p_ceiling": _num(c.get("p_ceiling")), "headline": c.get("headline"),
                           "tier": c.get("tier"), "peak_tier": c.get("peak_tier"),
                           "families": sorted((c.get("families") or {}).keys()),
                           "followable": c.get("followable"), "opened_at": c.get("opened_at"),
                           "excluded": c.get("excluded")}
        _reading(row, _hl_from_casebook(c.get("hl")))
        if not row["headline"]:
            row["headline"] = c.get("headline") or ""
    watch = watchlist or {}
    for w in watch.get("wallets") or []:
        row = book.rows.get(norm(w.get("address")))
        if row is not None:
            _reading(row, _hl_from_watch(w))
    target_value = next((_num(w.get("target_value")) for w in watch.get("wallets") or []
                         if _num(w.get("target_value")) is not None), None)
    books = (positions or {}).get("books") or {}
    if target and target in book.rows:
        _reading(book.rows[target], {
            "source": "close watch", "read_ok": target_value is not None,
            "read_at": watch.get("computed_at"), "on_hl": True if target_value else None,
            "perp_value": target_value, "role": "user"})
    for a, positions_book in books.items():
        row = book.rows.get(norm(a))
        if row is not None and isinstance(positions_book, dict):
            _reading(row, {"source": "positions", "read_ok": True,
                           "read_at": (positions or {}).get("computed_at"),
                           **_book_numbers(positions_book)})

    # 9. His Solana wallet: Circle in and out, payees and payers.
    labels = (solana_labels or {}).get("addresses") or {}
    his_sol = next((a for a, v in labels.items()
                    if (v or {}).get("role") == "cluster" and (v or {}).get("kind") == "wallet"), None)
    summary = (solana or {}).get("summary") or {}
    sol_row = book.get(his_sol) if his_sol else None
    for w in (solana or {}).get("wallets") or []:
        row = book.get(w.get("address"))
        if row is None:
            continue
        _add(row, "chains", ["solana"])
        row["solana"] = {"read_ok": w.get("read_ok"), "last_activity": w.get("last_activity"),
                         "role": w.get("role"), "kind": w.get("kind")}
        if w.get("role") == "lead":
            _set_status(row, "linked", "linked", "Solana watch: lead")
    domains = {"0": "Ethereum", "1": "Avalanche", "2": "OP", "3": "Arbitrum", "5": "Solana",
               "6": "Base", "7": "Polygon", "10": "Unichain", "11": "Linea", "14": "World Chain",
               "15": "Monad", "19": "HyperEVM"}
    for c in summary.get("circle_in") or []:
        via = f"Circle from {domains.get(str(c.get('source_domain')), 'domain ' + str(c.get('source_domain')))}"
        if sol_row is not None:
            sol_row["flows"].append(_flow("in", c.get("payer"), asset="USDC", usd=c.get("usd"),
                                          count=c.get("count"), first=c.get("first"),
                                          last=c.get("last"), via=via))
        row = book.get(c.get("payer"))
        if row is not None and his_sol:
            row["flows"].append(_flow("out", his_sol, asset="USDC", usd=c.get("usd"),
                                      count=c.get("count"), first=c.get("first"),
                                      last=c.get("last"), via=f"{via} to his Solana wallet"))
    for c in summary.get("circle_out") or []:
        via = f"Circle to {domains.get(str(c.get('destination_domain')), 'domain ' + str(c.get('destination_domain')))}"
        if sol_row is not None:
            sol_row["flows"].append(_flow("out", c.get("recipient"), asset="USDC", usd=c.get("usd"),
                                          count=c.get("count"), first=c.get("first"),
                                          last=c.get("last"), via=via))
        row = book.get(c.get("recipient"))
        if row is not None and his_sol:
            row["flows"].append(_flow("in", his_sol, asset="USDC", usd=c.get("usd"),
                                      count=c.get("count"), first=c.get("first"),
                                      last=c.get("last"), via=f"{via} from his Solana wallet"))
    for direction, key in (("out", "payees"), ("in", "payers")):
        for p in summary.get(key) or []:
            row = book.get(p.get("address"))
            if row is None:
                continue
            usd = p.get("amount") if p.get("asset") in ("USDC", "USDT") else None
            if sol_row is not None:
                sol_row["flows"].append(_flow(direction, p.get("address"), asset=p.get("asset"),
                                              amount=p.get("amount"), usd=usd, count=p.get("count"),
                                              first=p.get("first"), last=p.get("last"),
                                              via="Solana transfer"))
            row["flows"].append(_flow("in" if direction == "out" else "out", his_sol,
                                      asset=p.get("asset"), amount=p.get("amount"), usd=usd,
                                      count=p.get("count"), first=p.get("first"),
                                      last=p.get("last"), via="Solana transfer with his wallet"))
            _add(row, "chains", ["solana"])
            row["money_usd"] = max(row["money_usd"], _num(usd) or 0)
            _set_status(row, "linked", "linked",
                        "his Solana wallet paid it" if direction == "out" else "paid his Solana wallet")

    # 10. The relay tripwire: who carried his money into a deposit, and for
    # whom, on Arbitrum (relays) and on Base (the Base watch's tip and history).
    relay_docs = [d or {} for d in (relays, base, base_history)]
    for a in [a for d in relay_docs for a in d.get("relay_addresses") or []]:
        row = book.get(a)
        if row is not None:
            _set_status(row, "linked", "relays", "relay tripwire: carried his money into a Hyperliquid deposit")
    for f in [f for d in relay_docs for f in d.get("findings") or [] if isinstance(f, dict)]:
        dep = book.get(f.get("depositor"))
        if dep is not None:
            dep["flows"].append(_flow("out", f.get("hl_account"), asset="USDC",
                                      usd=f.get("amount_usd"), via=f"{f.get('route')} deposit"))
            _add(dep, "chains", [f.get("chain") or "arbitrum"])
        acct = book.get(f.get("hl_account")) if f.get("hl_account") else None
        if acct is not None and norm(f.get("hl_account")) not in cluster:
            _set_status(acct, "suspect", "leads",
                        f"relay tripwire: his money credited this Hyperliquid account ({f.get('kind')})")
            acct["flows"].append(_flow("in", f.get("depositor"), asset="USDC",
                                       usd=f.get("amount_usd"), via=f"{f.get('route')} deposit"))

    # Finish every row.
    group_ids = [g.get("id") for g in findings.get("groups") or []] or list(DEFAULT_GROUPS)
    for row in book.rows.values():
        row["hl"] = merge_hl(row.pop("_hl"))
        row.pop("_locked", None)
        if row["status"] is None:
            row["status"] = "linked"
        if row["group"] not in group_ids:
            row["group"] = _default_group(row)
        if row["kind"] == "evm" and "hyperliquid" not in row["chains"] \
                and (row.get("hl") or {}).get("on_hl"):
            row["chains"].insert(0, "hyperliquid")
        if row["kind"] == "solana" and "solana" not in row["chains"]:
            row["chains"].append("solana")
        row["flows"] = sorted(row["flows"], key=lambda f: (-(f.get("usd") or 0),
                                                           -(f.get("amount") or 0)))[:KEEP_FLOWS]
        row["evidence"] = row["evidence"][:KEEP_EVIDENCE]
        row["target"] = row["address"] == target
    rows = sorted(book.rows.values(), key=lambda r: _order(r, group_ids))

    hedges = hedge_rows((positions or {}).get("aggregate"), holdings)
    counts = {"wallets": len(rows),
              "by_status": {s: sum(r["status"] == s for r in rows) for s in STATUS_ORDER},
              "by_group": {g: sum(r["group"] == g for r in rows) for g in group_ids},
              "on_hl": sum(bool((r.get("hl") or {}).get("on_hl")) for r in rows),
              "solana": sum(r["kind"] == "solana" for r in rows)}
    return {
        "schema": 1,
        "computed_at": computed_at,
        "target": target,
        "groups": findings.get("groups") or [{"id": g, "title": g, "blurb": ""} for g in group_ids],
        "wallets": rows,
        "hedges": hedges,
        "book": book_summary((positions or {}).get("aggregate"), hedges,
                             (positions or {}).get("computed_at")),
        "counts": counts,
        "inputs": inputs or {},
        "notes": findings.get("_comment") or [],
    }


def _default_group(row: dict) -> str:
    if row["status"] == "his":
        return "his_hl" if (row.get("hl") or {}).get("on_hl") else "his_wallets"
    if row["status"] == "ruled_out":
        return "ruled_out"
    if row["status"] == "historical":
        return "history"
    if row["status"] == "suspect":
        return "leads" if (row.get("hl") or {}).get("on_hl") is not False else "linked"
    return "linked"


def _order(row: dict, group_ids: list) -> tuple:
    g = group_ids.index(row["group"]) if row["group"] in group_ids else len(group_ids)
    rank = (row.get("casebook") or {}).get("rank")
    value = (row.get("hl") or {}).get("value") or 0
    return (g, not row.get("target"), STATUS_ORDER.index(row["status"]),
            rank if rank else 10_000, -(row.get("money_usd") or 0) - value, row["label"].lower())
