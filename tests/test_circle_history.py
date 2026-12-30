"""Start from one public system send. No deposit pool or trading data."""

import json
from copy import deepcopy

import pytest

from scripts import check_rotations
from src import bridge_history, candidate_registry, circle_flows, relay_watch
from src.trace import hl_ledger
from tests.test_bridge_history import NOW, ledger
from tests.test_core_routes import sample


def source(doc):
    a = doc["meta"]["a"]
    return dict(hl_ledger.exits(doc["ledger"], a)[0], wallet=a)


class Window:
    """Honour every submitted filter. The request log also checks search order."""

    def __init__(self, doc):
        self.doc = doc
        self.calls, self.filters = [], []

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url))
        if "iris-api" in url:
            tx = kwargs["params"]["transactionHash"]
            found = next((r for r in self.doc["iris"] if r["sourceTxHash"] == tx), {"messages": []})
            return self._response(json.dumps(found))
        name = "arbitrum" if "arbitrum-one" in url else "hyperevm"
        logs = self.doc[name]
        blocks = sorted({int(r["blockNumber"], 16) for r in logs})
        if method == "GET":
            cut = int(url.split("/")[-2])
            n = min((int(r["blockNumber"], 16) for r in logs if int(r["timeStamp"], 16) >= cut),
                    default=blocks[-1] + 1)
            return self._response(json.dumps({"block_number": n}))

        body = kwargs["json"]
        self.filters.append((name, body["logs"]))
        def matches(event, selector):
            return all((event["address"] if key == "address" else (event["topics"] + [None] * 4)[int(key[-1])])
                       in values for key, values in selector.items())
        stream = []
        for n in blocks:
            if not body["fromBlock"] <= n <= body["toBlock"]:
                continue
            all_rows = [r for r in logs if int(r["blockNumber"], 16) == n]
            selected = [{**r, "logIndex": int(r["logIndex"], 16)} for r in all_rows
                        if any(matches(r, f) for f in body["logs"])]
            if selected or n == body["toBlock"]:
                stream.append({"header": {"number": n, "timestamp": int(all_rows[0]["timeStamp"], 16)},
                               "logs": selected})
        return self._response("\n".join(map(json.dumps, stream)))

    @staticmethod
    def _response(body):
        return type("Reply", (), {"text": body, "status_code": 200, "json": lambda _: json.loads(body)})()


def test_historical_circle_search_starts_at_a_nonce_and_finds_a_partial_sweep():
    doc = sample()
    reader = Window(doc)
    debit = source(doc)
    result = bridge_history.read(debit, request=reader)
    assert result["status"] == "complete" and result["requests"] == len(reader.calls) <= 12
    route, = result["routes"]
    assert route["wallet"] == doc["meta"]["b"] and route["ownership"] == "unverified"
    peer = relay_watch.pad(route["wallet"])
    arb = [f for name, f in reader.filters if name == "arbitrum"]
    assert peer not in str(arb[0]) and peer in str(arb[1])
    assert route["withdrawal"]["ledger_hash"] == debit["hash"]
    assert route["withdrawal"]["amount"] == 3999999.8
    assert route["withdrawal"]["gross"] == 4000000
    assert route["withdrawal"]["via"] == route["deposit"]["via"] == "cctp"
    assert route["deposit"]["amount"] == route["ordered_capacity_usd"] == route["paid_usd"] == 300000
    assert route["deposit"]["core_amount"] == 299999.8
    assert route["deposit"]["protocol_message_id"] != route["withdrawal"]["protocol_message_id"]
    assert len(route["parent_event_ids"]) >= 13
    assert route["payments"][0]["ts"] == 1796481521
    assert "credit_ts" not in route and "credit_hash" not in route


def test_only_material_unspent_legs_use_the_public_issuer_allowance():
    reader = Window(sample())
    result = bridge_history.read(source(reader.doc), request=reader, max_calls=10)
    # The payee made three deposits. The first exhausts the payment, the
    # second lacks sufficient remaining principal, and the third is unrelated
    # to this withdrawal. The other two have no claim on the issuer budget.
    assert result["status"] == "complete" and len(result["routes"]) == 1
    assert len([url for _, url in reader.calls if "iris-api" in url]) == 2
    assert result["requests"] == 10


@pytest.mark.parametrize("problem", ["nonce", "wrong_anchor", "missing_mint", "expired", "no_forward",
                                      "duplicate_burn", "reversal", "wrong_issuer", "spent", "service", "limit"])
def test_an_unobservable_or_contested_leg_cannot_create_a_circle_recipient(problem):
    doc = sample()
    debit = source(doc)
    peer = doc["meta"]["b"]
    if problem == "nonce":
        debit["nonce"] += 1
    if problem == "wrong_anchor":
        debit["wallet"] = "0x" + "3" * 40
    if problem == "missing_mint":
        doc["arbitrum"] = [r for r in doc["arbitrum"] if r["topics"][:2] != [
            relay_watch.TRANSFER, "0x" + "0" * 64]]
    if problem == "expired":
        for r in doc["iris"]:
            r["messages"][0]["status"] = "pending"
    if problem == "no_forward":
        doc["hyperevm"] = [r for r in doc["hyperevm"] if r["address"] != relay_watch.CCTP_FORWARD_HOOK]
    if problem == "duplicate_burn":
        burn = next(r for r in doc["arbitrum"] if r["topics"][0] == relay_watch.DEPOSIT_FOR_BURN_V2)
        doc["arbitrum"].append({**burn, "logIndex": "0xff01"})
    if problem == "reversal":
        for r in doc["arbitrum"]:
            if r["topics"][:2] == [relay_watch.TRANSFER, relay_watch.pad(debit["wallet"])]:
                r["topics"][1:] = r["topics"][1:][::-1]
    if problem == "wrong_issuer":
        for r in doc["iris"]:
            if r["sourceTxHash"] in {e["transactionHash"] for e in doc["arbitrum"]}:
                r["messages"][0]["destinationMintTxHash"] = "0x" + "7" * 64
    if problem == "spent":
        payment = next(r for r in doc["arbitrum"] if r["topics"][:2] == [
            relay_watch.TRANSFER, relay_watch.pad(debit["wallet"])])
        doc["arbitrum"].append({**payment, "transactionHash": "0x" + "c" * 64,
                                 "topics": [*payment["topics"][:2], relay_watch.pad("0x" + "9" * 40)],
                                 "data": f"0x{4000000000000:064x}", "logIndex": "0x0"})
    reader = Window(doc)
    result = bridge_history.read(debit, request=reader, max_calls=3 if problem == "limit" else 18,
                                 blocked=lambda w: w == peer and problem == "service")
    assert not result.get("routes")
    if problem == "limit":
        assert result["status"] == "unavailable" and result["requests"] == 3
    if problem == "service":
        assert all(relay_watch.pad(peer) not in str(f) for _, f in reader.filters)


def test_no_external_pool_is_needed_but_the_peers_own_ledger_must_confirm_the_forward(tmp_path):
    doc = sample()
    a, peer = doc["meta"]["a"], doc["meta"]["b"]
    reader = Window(doc)
    def follow(d, *, blocked):
        return bridge_history.read(d, request=reader, blocked=blocked)
    def observe(credits=None):
        ledger(tmp_path, a, {a: doc["ledger"][:1], peer: credits or []}, research=[peer] if credits else [])
        return check_rotations.run(tmp_path, {"target_wallet": a}, NOW, follow=follow)
    first = observe()
    assert first["ledger_queue"] == [peer] and first["bridge_routes"][0]["credit_status"] == "pending"
    assert not candidate_registry.iter_candidates(tmp_path)
    calls = len(reader.calls)
    credit = doc["ledger"][3]
    assert credit["delta"]["user"] == circle_flows.FORWARDER
    for field, value in [("user", a), ("destination", a), ("token", "HYPE"), ("amount", "300000")]:
        bad = deepcopy(credit)
        bad["delta"][field] = value
        assert observe([bad])["bridge_routes"][0]["credit_status"] != "credited"
    assert observe([{**credit, "time": credit["time"] - 60000}])["bridge_routes"][0]["credit_status"] != "credited"
    rival = {**credit, "hash": "0x" + "a" * 64}
    assert observe([credit, rival])["bridge_routes"][0]["credit_status"] == "conflicting"
    report = observe([credit])
    row, = report["bridge_routes"]
    assert row["credit_status"] == "credited" and row["credit_hash"] == credit["hash"]
    assert row["credit_hash"] in row["parent_event_ids"] and not report["ledger_queue"]
    assert report["registered"] == 1 and observe([credit])["registered"] == 0
    assert len(reader.calls) == calls and row["ownership"] == "unverified"
    record, = candidate_registry.iter_candidates(tmp_path)
    assert record["observations"][0]["research_only"]
