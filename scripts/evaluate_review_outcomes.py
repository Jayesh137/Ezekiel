"""Evaluate the prospective queue from a local identity report, without network calls."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.review_outcomes import evaluate
from src.utils import DATA_DIR


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DATA_DIR / "identity/latest.json")
    parser.add_argument("--as-of-ms", type=int)
    args = parser.parse_args()
    history = json.loads(args.input.read_text(encoding="utf-8-sig")).get("review_outcomes")
    if not history:
        print("No prospective review history in this snapshot. No performance estimate is available.")
        return
    print(json.dumps(evaluate(history, as_of_ms=args.as_of_ms), indent=2))


if __name__ == "__main__":
    main()
