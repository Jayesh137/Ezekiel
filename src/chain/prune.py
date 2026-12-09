# src/chain/prune.py
"""Drop substrate records held only because a definitive SERVICE was swept.

Measured 2026-12-08: the substrate had grown from 6.23M records (2026-11-13) to
17.84M. 8.86M of them sat on a service's side alone - 6.28M from one bot - swept
before the walk knew it was a service (measured-busy addresses and contracts
were merged into the walk's services only after it ran). The graph step read
them all, peaked at 13 GB and outgrew its 20-minute cap. The walk no longer
sweeps a service (transfer_graph.walk_services); this removes what it already
stored.

A record is PRUNED only when all of these hold:
  * some side of it was swept (a cursor exists), and every swept side is a
    definitive service: measured busy, or bytecode;
  * no side is protected: his wallets, the watched wallets, his private deposit
    addresses, his perimeter, the roster's leads;
  * no non-service side is ANCHORED, i.e. appears in any record kept on its own
    merits. That is what keeps deposit inference whole: a deposit address is
    recognised by its forward into a swept hot wallet, a record on the hot
    wallet's side alone, and it is kept because the deposit address appears
    elsewhere.

Only SEALED days (`.jsonl.gz`) are rewritten: today's `.json` is appended to by
the watch workflow, which runs in another concurrency group. Every file is read
strictly before anything is written; one unreadable file stops the whole prune,
because a record it holds might be the anchor that keeps another. What was
pruned stays in git history at the commit the run started from, which the
manifest names (scripts/prune_substrate.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.chain.collect import ARCHIVE_SUFFIX, decode_records, substrate_files, write_records

# A run is due when a service has been swept that no earlier prune covered, or
# this long after the last one (days seal and roll after they are written).
REPRUNE_DAYS = 7


class PruneError(RuntimeError):
    """The substrate could not be read in full; nothing was rewritten."""


@dataclass
class Plan:
    root: Path
    swept: set
    services: set
    protected: set = field(default_factory=set)


def _sides(rec: dict) -> tuple[str, str]:
    return (rec.get("src") or "").lower(), (rec.get("dst") or "").lower()


def _service_only(src: str, dst: str, plan: Plan) -> bool:
    sides = {src, dst} - {""}
    swept = sides & plan.swept
    return bool(swept) and swept <= plan.services and not (sides & plan.protected)


def _files(root: Path) -> list[Path]:
    root = Path(root)
    if not root.exists():
        return []
    return [p for d in sorted(x for x in root.iterdir() if x.is_dir()) for p in substrate_files(d)]


def _decode(path: Path) -> list:
    try:
        records = decode_records(path)
    except (OSError, ValueError, EOFError) as exc:
        raise PruneError(f"{path}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(records, list):
        raise PruneError(f"{path}: not a record list")
    return records


def run(plan: Plan, *, dry_run: bool = False) -> dict:
    """Prune `plan.root`. Returns the counts; raises PruneError before writing
    anything if any stored file cannot be read."""
    files = _files(plan.root)
    total = 0
    anchored: set = set()
    for path in files:                       # pass 1: what is anchored, strictly
        for rec in _decode(path):
            if not isinstance(rec, dict):
                continue
            total += 1
            src, dst = _sides(rec)
            if not _service_only(src, dst, plan):
                anchored.add(src)
                anchored.add(dst)
    anchored.discard("")

    pruned = rewritten = kept_anchored = 0
    by_service: dict[str, int] = {}
    for path in files:                       # pass 2: rewrite sealed days only
        if not path.name.endswith(ARCHIVE_SUFFIX):
            continue
        day = path.name[: -len(ARCHIVE_SUFFIX)]
        if (path.parent / f"{day}.json").exists():
            continue                         # crash window: the .json is authoritative
        records = _decode(path)
        keep = []
        dropped = 0
        for rec in records:
            if isinstance(rec, dict):
                src, dst = _sides(rec)
                if _service_only(src, dst, plan):
                    if ({src, dst} - plan.services - {""}) & anchored:
                        kept_anchored += 1
                    else:
                        dropped += 1
                        for w in {src, dst} & plan.swept & plan.services:
                            by_service[w] = by_service.get(w, 0) + 1
                        continue
            keep.append(rec)
        if dropped:
            pruned += dropped
            if not dry_run:
                write_records(path, keep)
                rewritten += 1
    return {"records_before": total, "records_pruned": pruned, "files_rewritten": rewritten,
            "kept_for_an_anchored_side": kept_anchored, "anchored": len(anchored),
            "by_service": dict(sorted(by_service.items(), key=lambda kv: -kv[1])),
            "dry_run": dry_run}


def due(swept_services: set, manifest: dict, now: datetime | None = None) -> bool:
    """Whether a prune has anything to do, without reading the substrate."""
    now = now or datetime.now(UTC)
    done = {(a or "").lower() for a in (manifest or {}).get("services_pruned") or []}
    if {(a or "").lower() for a in swept_services} - done:
        return True
    try:
        last = datetime.fromisoformat((manifest or {})["last_run"])
    except (KeyError, TypeError, ValueError):
        return True
    return now - last >= timedelta(days=REPRUNE_DAYS)
