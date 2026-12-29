"""Review Ethereum asset changes and adjacent disbursements. No operational writes."""

import argparse
import gzip
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_trace_engine import evidence_context  # noqa: E402
from src.chain import collect  # noqa: E402
from src.chain.activity import is_busy  # noqa: E402
from src.trace import conversions, direct_payments  # noqa: E402
from src.trace.counterparties import ADDRESS  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/rotation/conversion.json"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def archive(data, config, focus, cutoff):
    """Read one Ethereum archive. A bad shard aborts the replay."""
    context = evidence_context(config, set(), data)
    excluded = context["services"] | context["inferred"] | context["review_excluded"]
    excluded.update(key.split(":")[1] for key, code in context["code"].items()
                    if key.startswith("ethereum:") and code is True)
    excluded.update(key.split(":")[1] for key, activity in _read(data / "labels/address_activity.json").items()
                    if key.startswith("ethereum:") and (activity.get("is_contract") or is_busy(activity)))
    files = collect.substrate_files(data / "transfers/ethereum")
    if not files:
        raise ValueError("missing Ethereum history")

    def observations():
        for file in files:
            rows = collect.decode_records(file)
            if not isinstance(rows, list):
                raise ValueError(f"malformed history in {file}")
            for row in rows:
                if row.get("src") in focus:
                    yield row

    report = conversions.nominate(observations(), focus, excluded, cutoff)
    report["coverage"].update(files=len(files), compressed_and_plain_bytes=sum(f.stat().st_size for f in files))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true", help="search stored Ethereum history instead of the fixture")
    parser.add_argument("--controls", action="store_true",
                        help="use the December 29 receipt set and the original split payment, offline")
    parser.add_argument("--wallet", action="append", type=str.lower,
                        help="focus on a sender in the archive, repeatable. Default is the configured accounts")
    parser.add_argument("--receipts", type=Path, help="offline JSON with payments keyed by transaction hash")
    parser.add_argument("--fetch", metavar="SWAP_TX",
                        help="check one nominated group with a public RPC batch, only with --archive")
    args = parser.parse_args(argv)
    started = time.monotonic()
    if not args.archive and (args.fetch or args.wallet):
        parser.error("--fetch and --wallet require --archive")
    if sum(map(bool, (args.fetch, args.receipts, args.controls))) > 1:
        parser.error("choose one of --fetch, --receipts or --controls")
    fixture = _read(FIXTURE) if not args.archive else {}
    if args.archive:
        config = _read(ROOT / "config.json")
        focus = {w.lower() for w in (args.wallet or [config["target_wallet"], *config["known_self_wallets"]])}
        if not all(ADDRESS.fullmatch(w) and int(w, 16) for w in focus):
            parser.error("invalid sender")
        report = archive(ROOT / "data", config, focus, int(time.time()))
    else:
        report = conversions.nominate(fixture["archive"], set(fixture["focus"]),
                                      set(fixture["boundaries"]), int(time.time()))
    evidence = _read(args.receipts) if args.receipts else fixture
    documents = evidence.get("payments", {})
    if args.controls:
        with gzip.open(FIXTURE.with_name("conversion_controls.json.gz")) as f:
            controls = json.load(f)
        documents = {**_read(FIXTURE)["payments"], **controls["payments"]}
        if not args.archive:
            report = {"proposals": report["proposals"] + controls["proposals"],
                      "coverage": {"proposed": len(report["proposals"]) + len(controls["proposals"])}}
        report["control_provenance"] = controls["provenance"]
    coverage = report["coverage"]
    coverage.update(rpc_calls=0, source="archive" if args.archive else "selected fixture")
    if args.fetch:
        selected = [r for r in report["proposals"] if r["debit"]["tx_hash"] == args.fetch.lower()]
        if len(selected) != 1:
            parser.error("select a unique swap transaction from the archived proposals")
        row, = selected
        hashes = [e["tx_hash"] for e in [row["debit"], *row["payments"]]]
        coverage["rpc_calls"] = len(hashes) * 2
        documents = direct_payments.read(hashes)
        report["checked_at"] = datetime.now().astimezone().isoformat()
    elif evidence:
        report["receipt_provenance"] = evidence.get("provenance")
    counts = Counter()
    for row in report["proposals"]:
        result = conversions.verify(row, documents)
        row["check"] = result
        counts[result["status"]] += 1
    coverage.update(counts=dict(counts), elapsed_seconds=round(time.monotonic() - started, 3))
    report["limitation"] = ("Near-par amounts only nominate transactions for checking. A match supports a "
                            "swap and later payments. Paired transfers show token movements only. "
                            "Existing inventory, transfers by allowance, "
                            "custody and unrelated payment obligations remain possible. No ownership vote.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
