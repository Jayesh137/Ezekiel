"""Investigate one Ethereum USDC self-mint or replay recorded examples offline."""
import argparse
import gzip
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.check_circle_flows import RPC_URL
from src import circle_flows as cf
from src import relay_watch as rw
from src.chain.bridges import RPC_HOSTS
from src.core_routes import WORD
from src.settlement_reader import ARBITRUM, IRIS
from src.trace.mint_sweeps import investigate

CASES = Path(__file__).resolve().parents[1] / "tests/fixtures/rotation/mint_sweeps.json.gz"
CAP = 18
# The sequencer's public RPC can serve event ranges while lacking old receipts.
ARBITRUM_HISTORY = RPC_HOSTS["arbitrum"][1]


class ProviderUnavailable(OSError):
    """Upstream server failure. Rate limits and client errors stay separate."""


class PublicReads:
    """Read-only. Single attempt per request. A refusal leaves a partial path."""

    def __init__(self, session, start_block=None):
        self.session = session
        self.start_block = start_block
        self.deadline = time.monotonic() + 60
        self.calls = self.size = 0

    def request(self, method, url, **kwargs):
        left = self.deadline - time.monotonic()
        if self.calls >= CAP or left < 1:
            raise TimeoutError("verification budget exhausted")
        self.calls += 1
        response = self.session.request(method, url, timeout=(min(4, left/3), min(10, left/2)),
                                        allow_redirects=False, **kwargs)
        self.size += len(response.content)
        if response.status_code >= 500:
            raise ProviderUnavailable(f"provider returned HTTP {response.status_code}")
        if response.status_code != 200:
            raise OSError(f"provider returned HTTP {response.status_code}")
        return response.json()

    def rpc(self, method, params, url="https://arb1.arbitrum.io/rpc"):
        body = {"jsonrpc": "2.0", "method": method, "params": params, "id": self.calls + 1}
        reply = self.request("POST", url, json=body)
        if (not isinstance(reply, dict) or reply.get("id") != body["id"] or reply.get("error")
                or reply.get("result") is None):
            raise OSError(f"{method} unavailable")
        return reply["result"]

    def start_height(self, ts):
        if self.start_block is not None:
            return self.start_block
        try:
            height = self.request("GET", f"{ARBITRUM}/timestamps/{ts}/block")["block_number"]
        except ProviderUnavailable as exc:
            # A second timestamp index is only a hint for the event range.
            # Neither index can supply the destination transaction or a credit.
            hint = self.request("GET", f"https://coins.llama.fi/block/arbitrum/{ts}")
            if type(hint.get("timestamp")) is not int or abs(hint["timestamp"]-ts) > 30:
                raise ValueError("timestamp index outside window") from exc
            height = hint["height"]
        if type(height) is not int or height <= 0:
            raise ValueError("invalid start height")
        return height

    def __call__(self, key, *args):
        def logs(lo, hi, address, topics):
            result = self.rpc("eth_getLogs", [{"address": address, "topics": topics,
                                                "fromBlock": hex(lo), "toBlock": hex(hi)}])
            if not isinstance(result, list) or len(result) >= 1000:
                raise ValueError("log window incomplete")
            return result

        if key in ("source", "payment"):
            url = RPC_HOSTS["ethereum"][0] if key == "source" else ARBITRUM_HISTORY
            return {"tx": self.rpc("eth_getTransactionByHash", [args[0]], url),
                    "receipt": self.rpc("eth_getTransactionReceipt", [args[0]], url)}
        if key in ("iris", "second_iris"):
            domain = 0 if key == "iris" else 3
            return self.request("GET", f"{IRIS}/{domain}", params={"transactionHash": args[0]})
        if key == "lookup":
            ts, nonce = args
            height = self.start_height(ts)
            return logs(height, height+9998, cf.MESSAGE_TRANSMITTER_V2, [cf.TOPIC_MESSAGE_RECEIVED, None, nonce])
        if key in ("mint", "deposit"):
            return self.rpc("eth_getTransactionReceipt", [args[0]], ARBITRUM_HISTORY)
        if key == "core":
            return self.rpc("eth_getTransactionReceipt", [args[0]], RPC_URL)
        if key in ("out", "forward"):
            wallet, height = args
            return logs(height, height+(7199 if key == "out" else 1200), rw.USDC, [rw.TRANSFER, rw.pad(wallet)])
        if key == "incoming":
            wallet, start, end = args
            return logs(start, end, rw.USDC, [rw.TRANSFER, None, rw.pad(wallet)])
        if key == "balance":
            wallet, *blocks = args
            call = {"to": rw.USDC, "data": "0x70a08231" + rw.pad(wallet)[2:]}
            return [{"token": rw.USDC, "wallet": wallet, "block": n,
                     "value": self.rpc("eth_call", [call, hex(n)], ARBITRUM_HISTORY)} for n in blocks]
        if key == "ledger":
            wallet, ts = args
            return self.request("POST", "https://api.hyperliquid.xyz/info", json={
                "type": "userNonFundingLedgerUpdates", "user": wallet,
                "startTime": (ts-5)*1000, "endTime": (ts+6)*1000})
        raise KeyError(key)


def replay(controls=False):
    with gzip.open(CASES) as f:
        rows = json.load(f)
    if controls:
        with gzip.open(CASES.with_name("mint_sweep_controls.json.gz")) as f:
            rows.extend(json.load(f)["controls"])
    return [investigate(row["hash"], lambda key, *_, fixture=row: fixture[key],
                        as_of_ms=1798588800000) for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ethereum-tx", type=str.lower, help="live public lookup for one source hash")
    mode.add_argument("--controls", action="store_true", help="also replay the other recorded minter debits offline")
    parser.add_argument("--from-block", type=int, help="optional Arbitrum block at or just before the burn")
    args = parser.parse_args()
    if args.ethereum_tx is None:
        if args.from_block is not None:
            parser.error("--from-block requires --ethereum-tx")
        result = {"network_calls": 0, "paths": replay(args.controls)}
    else:
        if not WORD.fullmatch(args.ethereum_tx) or not int(args.ethereum_tx, 16):
            parser.error("supply the full Ethereum transaction hash")
        if args.from_block is not None and args.from_block <= 0:
            parser.error("supply a positive Arbitrum height")
        with requests.Session() as session:
            get = PublicReads(session, args.from_block)
            row = investigate(args.ethereum_tx, get, as_of_ms=int(time.time()*1000))
            result = {"network_calls": get.calls, "response_bytes": get.size, "paths": [row]}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
