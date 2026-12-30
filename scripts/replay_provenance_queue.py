#!/usr/bin/env python3
"""Compare account-check schedules from five local Git snapshots.

Replay the first actual batch, then use only the prior snapshot for inputs.
Simulated outcomes are extremes. These are admission counts, never the number
of accounts that a provider would resolve, and never ownership labels.
"""

import io
import json
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import run_provenance as runner  # noqa: E402
from src.boundary.perimeter import Index  # noqa: E402

CUTS = (
    "b93fd55d60893247072762ab068eed187b0389ae", "4d43557e9ab0daeba9ec33a67e8f4890ea9fb74e",
    "489bc1036e30dac7a9a0386169cdec9346ae5fdf", "268df89122adac199dea3a925bda03e062837791",
    "4452a881c84f23387b5b80e43cdc182a71d73163",
)
FILES = ("data/provenance/bridge_deposits.json", "data/correlations/cctp_pool.json",
         "data/correlations/latest.json", "data/provenance/latest.json", "data/roster/latest.json",
         "data/perimeter/latest.json", "data/newborn/latest.json", "data/dormancy/latest.json")


def observed(report):
    ts = int(datetime.fromisoformat(report["computed_at"]).timestamp())
    wallets = [r["account"] for r in report["recent"] if r["resolved_at"] == ts]
    if len(set(wallets)) != report["attempted"] or len(wallets) != report["attempted"]:
        raise ValueError("cannot recover the distinct attempted accounts from this snapshot")
    return ts, wallets


def frame(revision, *, initial=False):
    paths = [*FILES, *(["data/provenance/accounts"] if initial else [])]
    archive = subprocess.run(["git", "archive", "--format=tar", revision, "--", *paths],
                             cwd=ROOT, check=True, stdout=subprocess.PIPE)
    docs, cache = {}, {}
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
        for entry in tar:
            if not entry.isfile():
                continue
            obj = json.load(tar.extractfile(entry))
            if entry.name.startswith("data/provenance/accounts/"):
                cache.update(obj)
            else:
                docs[entry.name] = obj
    if not set(FILES).issubset(docs) or (initial and not cache):
        raise ValueError("missing frozen queue data")
    report = docs["data/provenance/latest.json"]
    ts, accounts = observed(report)
    bridge = docs["data/provenance/bridge_deposits.json"]["deposits"]
    circle = docs["data/correlations/cctp_pool.json"]["deposits"]
    core = Index(docs["data/perimeter/latest.json"]).core
    work = runner.queue(Path("data"), bridge, report, core, circle=circle,
                        read=lambda p: docs.get(p.as_posix(), {}))
    return {"revision": revision, "ts": ts, "work": work, "triggers": runner.deposit_inputs(bridge, circle),
            "observed": accounts, "capacity": report["attempted"], "cache": cache}


def admissions(frames, *, policy, outcome):
    """Use the same trigger detector and version in both simulation arms.

    Initialise attempts using the archived first batch and existing retry
    requests. Older v3 records have no event IDs. Approximate previously
    visible inputs using their timestamp relative to the saved resolution.
    """
    first = frames[0]
    cache, retries = {}, {}
    for wallet, record in first["cache"].items():
        resolved = record["resolved_at"]
        inputs = first["triggers"].get(wallet, {})
        visible = [key for key, d in inputs.items() if d["ts"] <= resolved]
        cache[wallet] = {"checked_deposits": visible, "resolved_at": resolved,
                         "retry": record.get("retry"), "resolver": runner.RESOLVER_VERSION}
        if record.get("retry"):
            runner.reschedule(retries, wallet, visible, resolved)
    yield first["observed"]
    for previous, current in zip(frames[:-1], frames[1:], strict=True):
        now = current["ts"]
        work, triggers = previous["work"], previous["triggers"]
        if policy == "fair":
            todo, _, retries = runner.schedule(work, cache, triggers, retries, now)
        else:
            # Fixed descending size plus a lead every third slot. A retry
            # stays eligible with the priority of its original deposit.
            due = []
            for item in work:
                wallet = item[2]
                rec = cache.get(wallet)
                if (not rec or rec["retry"] or now - rec["resolved_at"] >= runner.CACHE_TTL_S
                        or triggers.get(wallet, {}).keys() - set(rec["checked_deposits"])):
                    due.append(item)
            todo = runner.interleave([x for x in due if x[0] == 0], [x for x in due if x[0] != 0])
        selected = [item[2] for item in todo[:current["capacity"]]]
        for wallet in selected:
            inputs = sorted(triggers.get(wallet, {}))
            failed = outcome == "unavailable"
            cache[wallet] = {"checked_deposits": inputs, "retry": failed, "resolved_at": now,
                             "resolver": runner.RESOLVER_VERSION}
            if failed:
                runner.reschedule(retries, wallet, inputs, now)
            else:
                retries.pop(wallet, None)
        yield selected


def summary(batches, initial):
    groups = [set(batch) for batch in batches]
    seen = set()
    counts = []
    for group in groups:
        counts.append(len(group - seen))
        seen.update(group)
    return {"attempts": sum(map(len, groups)), "distinct": len(seen), "new_to_batch_sequence": counts,
            "absent_from_first_cache": len(seen.difference(initial)),
            "every_run": len(set.intersection(*groups))}


def replay(frames):
    if len(frames) < 2 or any(a["ts"] >= b["ts"] for a, b in zip(frames[:-1], frames[1:], strict=True)):
        raise ValueError("expected at least two strictly chronological snapshots")
    initial = frames[0]["cache"]
    out = {"revisions": [f["revision"] for f in frames], "initial_cache": len(initial),
           "observed": summary((f["observed"] for f in frames), initial)}
    for outcome in ("unavailable", "successful"):
        out[outcome] = {key: summary(admissions(frames, policy=key, outcome=outcome), initial)
                        for key in ("fixed", "fair")}
    return out


if __name__ == "__main__":
    start = time.monotonic()
    results = replay([frame(cut, initial=i == 0) for i, cut in enumerate(CUTS)])
    results["wall_seconds"] = round(time.monotonic() - start, 2)
    print(json.dumps(results, indent=2))
