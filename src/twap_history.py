"""Sparse closed order pairs indexed by UTC day of the second instruction."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime

from src import twap_mirror as tm
from src.utils import atomic_write_json


def checked_orders(actions, start, stop):
    """A dropped competitor can manufacture a unique match. Reject the page."""
    seen = {}
    for a in actions:
        if (not isinstance(a, dict) or a.get("type") != "twapOrder"
                or type(a.get("block")) is not int or not start <= a["block"] <= stop
                or type(a.get("index")) is not int or a["index"] < 0
                or type(a.get("time")) is not int or a["time"] <= 0
                or a.get("status") not in ("ok", "err")):
            raise ValueError("unidentified TWAP action")
        k = a["block"], a["index"]
        if seen.setdefault(k, a) != a:
            raise ValueError("conflicting TWAP action")
    accepted = [a for a in seen.values() if a["status"] == "ok" and not a.get("vault_address")]
    rows = tm.twap_rows(accepted)
    if len(rows) != len(accepted):
        raise ValueError("malformed TWAP instruction")
    return rows


def _day(ms):
    return datetime.fromtimestamp(ms // 1000, UTC).date().isoformat()


def _read(path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc["schema"] != "twap-pairs/1" or not isinstance(doc["pairs"], list):
        raise ValueError(f"invalid TWAP archive {path.name}")
    for p in doc["pairs"]:
        a, b = p["a"], p["b"]
        if (not a.get("ref") or not b.get("ref") or a["time"] > b["time"]
                or _day(b["time"]) != path.stem or not tm.is_mirror(a, b)
                or p["key"] != tm.pair_key(a, b)):
            raise ValueError(f"invalid pair in {path.name}")
    return doc["pairs"]


def merge(pairs):
    """Combine overlapping observations without repricing or reusing an order."""
    keys, refs = {}, {}
    for p in pairs:
        key = p["key"]
        old = keys.setdefault(key, p)
        for side in ("a", "b"):
            ref = tm.row_key(p[side])
            if old[side] != p[side] or refs.setdefault(ref, key) != key:
                raise ValueError(f"conflicting closed order {ref}")
    return sorted(keys.values(), key=lambda p: (p["b"]["time"], p["key"]))


def write(directory, pairs):
    by_day = defaultdict(list)
    for p in pairs:
        if p["a"].get("ref") and p["b"].get("ref"):
            by_day[_day(p["b"]["time"])].append(p)
    updates, added = [], 0
    for day, items in by_day.items():
        path = directory / (day + ".json")
        old = _read(path) if path.exists() else []
        matched = merge([*old, *items])
        if old != matched:
            updates.append((path, matched))
            added += len(matched) - len(old)
    for path, rows in updates:
        atomic_write_json(path, {"schema": "twap-pairs/1", "pairs": rows}, compact=True)
    return added


def for_anchors(directory, watermark, anchors, previous):
    """Read all days on enrollment, only newly populated days otherwise."""
    added = anchors - set(previous.get("anchors") or [])
    prior = previous.get("history_days") or {}
    days, pairs = {}, []
    for path in sorted(directory.glob("????-??-??.json")):
        if path.stem < _day(watermark - tm.ARCHIVE_MS) or path.stem > _day(watermark):
            continue
        days[path.stem] = path.stat().st_size
        wanted = anchors if prior.get(path.stem) != days[path.stem] else added
        if wanted:
            pairs.extend(p for p in _read(path) if p["a"]["time"] >= watermark - tm.ARCHIVE_MS
                         and p["b"]["time"] <= watermark
                         and wanted.intersection((p["a"]["user"], p["b"]["user"])))
    return days, pairs


def for_deposits(directory, deposits, cutoff_ms):
    """Only consult days and participants within reach of a funding episode."""
    by_day = defaultdict(set)
    for r in deposits:
        if not isinstance(r.get("wallet"), str):
            continue
        # Orders can span one hour, starting up to an hour after a credit.
        ts = r["ts"] * 1000
        for delta in (-3600000, 7200000):
            by_day[_day(ts + delta)].add(r["wallet"].lower())
    for day, wallets in by_day.items():
        path = directory / (day + ".json")
        if path.exists():
            for p in _read(path):
                if (cutoff_ms - tm.ARCHIVE_MS <= p["a"]["time"] and p["b"]["time"] <= cutoff_ms
                        and wallets.intersection((p["a"]["user"], p["b"]["user"]))):
                    yield p
