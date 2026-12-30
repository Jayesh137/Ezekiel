"""Bounded public verification of selected rotation hypotheses."""

from __future__ import annotations

import time
from collections import Counter

import requests

from src import circle_flows as cf
from src import core_routes, settlement
from src import relay_watch as rw
from src.boundary import bridge2, hyperevm

ARBITRUM = "https://portal.sqd.dev/datasets/arbitrum-one"
IRIS = "https://iris-api.circle.com/v2/messages"
MAX_CALLS = 18
SECONDS = 55
RETRY_S = 3600
RECHECK_S = 3600  # one repeat observation of a recent match, no finality guarantee


def public_window(start, stop, operation, *, request=None, max_calls=MAX_CALLS, seconds=SECONDS,
                  clock=time.monotonic, sleep=time.sleep, progress=None):
    """Shared read budget for one episode across bounded block ranges.

    The hourly retry queue handles throttling. A missing block, provider
    failure or expired budget is never interpreted as an empty search.
    """
    request = request or requests.request
    started = clock()
    deadline = started + seconds
    calls = size = 0
    provider_error = None
    iris_queries = 0
    ranges = {}
    historical = bool(progress and progress.begin(start, stop))
    retry_at = 0

    def pause(delay):
        if calls >= max_calls or clock() + delay >= deadline:
            raise TimeoutError("public read budget")
        sleep(delay)

    def public(method, url, **kwargs):
        nonlocal calls, size, retry_at
        wait = retry_at - clock()
        if wait > 0:
            pause(wait)
        remaining = deadline - clock()
        if calls >= max_calls or remaining < 0.5:
            raise TimeoutError("public read budget")
        calls += 1
        r = request(method, url, timeout=(min(4, remaining / 3), min(12, remaining / 2)), **kwargs)
        size += len(r.text.encode("utf-8"))
        if r.status_code in (429, 529):
            try:
                headers = getattr(r, "headers", {}) or {}
                delay = float(headers.get("retry-after", headers.get("Retry-After", 0)))
                retry_at = clock() + max(0, delay)
            except (TypeError, ValueError):
                pass
        if r.status_code == 529 and method == "POST":
            return r  # sqd_read handles overloads, with pause and public enforcing the limits
        if r.status_code != 200:
            raise OSError(f"HTTP {r.status_code}")
        return r

    def fetch(domain, tx):
        nonlocal provider_error, iris_queries
        if provider_error is not None:
            return None
        before = calls
        try:
            payload = public("GET", f"{IRIS}/{domain}", params={"transactionHash": tx}).json()
            if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
                raise ValueError("malformed Iris response")
            return payload
        except (OSError, ValueError) as exc:
            # Public payments remain observable if the issuer is offline.
            # Hold the remaining issuer lookups for this episode's retry.
            provider_error = str(exc)[:180] or type(exc).__name__
            return None
        finally:
            iris_queries += calls - before

    def scan(name, portal, selectors):
        def block(ts):
            key = [portal, "timestamp", ts]
            if historical:
                saved = progress.get(key)
                if type(saved) is int and saved > 0:
                    return saved
            for attempt in range(3):
                try:
                    value = public("GET", f"{portal}/timestamps/{ts}/block").json()["block_number"]
                    if type(value) is not int or value <= 0:
                        raise ValueError("invalid timestamp lookup")
                    if historical:
                        progress.put(key, value)
                    return value
                except OSError as exc:
                    if str(exc) != "HTTP 529" or attempt == 2:
                        raise
                    pause(2 ** attempt)

        if name not in ranges:
            ranges[name] = [block(start), block(stop + 1) - 1]
        lo, hi = ranges[name]
        if not 0 < lo <= hi or hi - lo > 40_000:
            raise ValueError("inconsistent block bounds")
        query = {"fields": {"block": {"number": True, "timestamp": True},
                            "log": {"address": True, "topics": True, "data": True,
                                    "transactionHash": True, "logIndex": True}},
                 "logs": selectors}
        endpoint = portal + ("/finalized-stream" if historical else "/stream")
        key = [endpoint, lo, hi, query]
        if historical:
            saved = progress.get(key)
            if isinstance(saved, list):
                return saved
        blocks = hyperevm.sqd_read(query, lo, hi, portal=portal, clock=clock, deadline=deadline,
                                   sleep=pause, post=lambda _url, body: public("POST", endpoint, json=body))
        rows = []
        prev, last_ts = lo - 1, start
        for b in blocks:
            number, ts = b["header"]["number"], b["header"]["timestamp"]
            if (type(number) is not int or type(ts) is not int
                    or not (prev < number <= hi and last_ts <= ts <= stop)):
                raise ValueError("block out of requested range")
            prev, last_ts = number, ts
            if not isinstance(b.get("logs", []), list):
                raise ValueError("malformed logs")
            rows.extend({**hyperevm._rpc_log(b, log), "timeStamp": hex(ts)}
                        for log in b.get("logs", []))
        if historical:
            progress.put(key, rows)
        return rows

    try:
        if not 0 < stop - start <= 3600 + bridge2.LEDGER_LAG_S:
            raise ValueError("invalid episode bounds")
        outcome = operation(scan, fetch)
        if provider_error:
            outcome.update(status="partial", provider_error=provider_error, iris_queries=iris_queries)
    except (OSError, hyperevm.EvmReadError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        outcome = {"status": "unavailable", "error": str(exc)[:180], "ownership": "unverified"}
    if historical:
        try:
            progress.finish(keep=outcome["status"] in ("unavailable", "partial"))
        except OSError:
            outcome["progress_write_failed"] = True
    return {**outcome, "requests": calls, "response_bytes": size, "ranges": ranges,
            "reused": progress.reused if historical else 0,
            "history_mode": "finalized" if historical else "standard",
            "elapsed_s": round(clock() - started, 3)}


def read(lead, **options):
    """Cross-chain verification for one split-funding lead."""
    def inspect(scan, fetch):
        core = scan("hyperevm", hyperevm.SQD_PORTAL, [
            {"address": [cf.MESSAGE_TRANSMITTER_V2],
             "topic0": [cf.TOPIC_MESSAGE_RECEIVED, cf.TOPIC_MESSAGE_SENT]},
            *core_routes.SELECTORS])
        recipients = [rw.pad(x) for x in (lead["anchor"], lead["wallet"], rw.EXTENSION)]
        arb = scan("arbitrum", ARBITRUM, [
            {"address": [rw.USDC], "topic0": [rw.TRANSFER], "topic1": recipients[:2]},
            {"address": [rw.USDC], "topic0": [rw.TRANSFER], "topic2": recipients},
            {"address": [cf.MESSAGE_TRANSMITTER_V2], "topic0": [cf.TOPIC_MESSAGE_RECEIVED]},
            {"address": [rw.TOKEN_MESSENGER_V2], "topic0": [rw.DEPOSIT_FOR_BURN_V2],
             "topic2": [rw.pad(rw.EXTENSION), rw.pad(lead["wallet"])]}])
        return settlement.verify(lead, core, arb, fetch)

    return public_window(lead["exits"][0]["ts"] - 15, lead["match_ts"] + 15, inspect, **options)


def _episode(row):
    return (row["anchor"], row["wallet"],
            tuple((r["hash"], r["ts"], r["amount"], r["via"], r.get("nonce"))
                  for r in row["exits"] + row["deposits"]))


def attach(rows, previous, now, verify):
    """Check at most one eligible lead. Preserve proofs across late enrollment."""
    prior = list(previous.get("findings", []))
    prior += [p["funding"] for p in previous.get("research_pairs", []) if p.get("funding")]
    cache = {_episode(r): r["settlement"] for r in prior if r.get("settlement")}
    eligible, due = [], []
    for row in rows:
        if (row.get("priority") != "review" or any(d["via"] != "cctp" for d in row["deposits"])
                or any(e["via"] != "system_send" or e.get("nonce") is None for e in row["exits"])):
            continue
        eligible.append(row)
        old = cache.get(_episode(row))
        if old:
            mature = row["match_ts"] + RECHECK_S
            if old["status"] == "matched" and old.get("proof_version") != settlement.PROOF_VERSION:
                old = {**old, "status": "partial", "recheck_pending": True}
            if old["status"] == "matched" and old.get("checked_at", 0) < mature:
                old = {**old, "recheck_after": mature}
                if now >= mature:
                    old.update(status="partial", recheck_pending=True)
            row["settlement"] = old
            if old["status"] == "matched" or now < old.get("retry_after", 0):
                continue
        if now - row["match_ts"] >= 60:
            due.append(row)
    requests_made = attempts = reused = 0
    if verify and due:
        # Fresh unexamined episodes go first. A permanently unsupported
        # chain cannot keep more recent candidates from being investigated.
        row = min(due, key=lambda r: ((r.get("settlement") or {}).get("checked_at", 0),
                                      not r.get("corroboration"), -r["match_ts"], r["wallet"]))
        old = row.get("settlement") or {}
        try:
            result = verify(row)
        except OSError as exc:
            result = {"status": "unavailable", "error": str(exc)[:180], "ownership": "unverified"}
        requests_made = result.get("requests", 0)
        reused = result.get("reused", 0)
        attempts = 1
        n = old.get("attempts", 0) + 1
        result.update(checked_at=now, attempts=n, proof_version=settlement.PROOF_VERSION)
        if result["status"] == "matched" and now < row["match_ts"] + RECHECK_S:
            result["recheck_after"] = row["match_ts"] + RECHECK_S
        elif result["status"] != "matched":
            result["retry_after"] = now + min(86400, RETRY_S * 2 ** min(n - 1, 5))
        if old.get("status") == "partial" and result["status"] == "unavailable":
            result = {**old, "retry_after": result["retry_after"], "attempts": n,
                      "last_error": result.get("error"), "last_failed": now, "checked_at": now,
                      "evidence_at": old.get("evidence_at", old.get("checked_at"))}
        row["settlement"] = result
    counts = Counter((r.get("settlement") or {}).get("status", "pending") for r in eligible)
    return {"eligible": len(eligible), "attempted": attempts, "requests": requests_made, "reused": reused,
            **{s: counts[s] for s in ("matched", "partial", "unavailable", "pending")}}
