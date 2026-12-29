"""An interrupted historical investigation may reuse complete finalized queries only."""

import json

from src import bridge_history, settlement_reader
from src.route_resume import MAX_BYTES, RETENTION, RouteProgress
from tests.test_bridge_history import NOW, Reader, sample
from tests.test_circle_history import Window, source
from tests.test_core_routes import sample as circle_sample


def test_resume_after_a_budget_stop_rechecks_issuer_and_expires_on_success(tmp_path):
    file = tmp_path / "progress.json"
    raw = circle_sample()
    reader = Window(raw)
    debit = source(raw)
    first = bridge_history.read(debit, request=reader, progress=RouteProgress(file, NOW), max_calls=4)
    assert first["status"] == "unavailable" and first["requests"] == 4
    assert file.stat().st_size < MAX_BYTES
    assert reader.calls[2][1].endswith("/finalized-stream")
    before = len(reader.calls)
    second = bridge_history.read(debit, request=reader, progress=RouteProgress(file, NOW+3700))
    assert second["status"] == "complete" and second["routes"][0]["wallet"] == raw["meta"]["b"]
    assert second["reused"] == 4 and second["requests"] == len(reader.calls) - before
    assert any("iris-api" in url for _, url in reader.calls[before:])
    assert all("hyperliquid-mainnet" not in url for _, url in reader.calls[before:])
    # The issuer is a separate source. Historical SQD results must not cache its verdict.
    assert not json.loads(file.read_text())["entries"]
    third = bridge_history.read(debit, request=reader, progress=RouteProgress(file, NOW+7200))
    assert third["reused"] == 0 and third["requests"] == second["requests"] + 4


def test_request_filters_network_bounds_and_window_are_part_of_identity(tmp_path):
    file = tmp_path / "progress.json"
    raw, debit = sample()
    reader = Reader(raw)
    def run(d=debit, calls=3, now=NOW):
        return bridge_history.read(d, request=reader, progress=RouteProgress(file, now), max_calls=calls)
    assert run()["status"] == "unavailable"
    assert run({**debit, "wallet": "0x" + "3"*40}, calls=0)["reused"] == 2  # bounds only
    assert run({**debit, "ts": debit["ts"] + 2}, calls=0)["reused"] == 0
    restored = run(calls=1)
    assert restored["status"] == "complete" and restored["reused"] == 3
    assert restored["requests"] == 1 and len(restored["routes"]) == 1
    assert run()["status"] == "unavailable"
    assert run(now=NOW+RETENTION+1)["reused"] == 0
    file.write_text('{"entries":{"bad":{"packed":"invalid"}}}')
    assert run()["reused"] == 0
    file.write_text("{")
    assert run()["reused"] == 0


def test_near_head_never_reuses_a_response_or_switches_the_endpoint(tmp_path):
    file = tmp_path / "progress.json"
    raw, debit = sample()
    urls = []
    reader = Reader(raw)
    def query(method, url, **options):
        urls.append(url)
        return reader(method, url, **options)
    for _ in range(2):
        result = bridge_history.read(debit, request=query, max_calls=3,
                                     progress=RouteProgress(file, debit["ts"] + 7200))
        assert result["status"] == "unavailable" and result["reused"] == 0
    assert not file.exists()
    assert len(urls) == 6 and all("finalized" not in u for u in urls)


def test_bad_or_incomplete_page_cannot_become_a_saved_search(tmp_path):
    file = tmp_path / "progress.json"
    raw, debit = sample()
    reader = Reader(raw)
    def broken(method, url, **kwargs):
        if method == "POST":
            return Window._response('{"header":{"number":1,"timestamp":1}}')
        return reader(method, url, **kwargs)
    first = bridge_history.read(debit, request=broken, progress=RouteProgress(file, NOW))
    assert first["status"] == "unavailable"
    next_try = bridge_history.read(debit, request=reader, progress=RouteProgress(file, NOW+3600))
    assert next_try["status"] == "complete" and next_try["reused"] == 2
    assert next_try["requests"] == 2


def test_provider_cooldown_respects_header_without_crossing_deadline():
    class Busy:
        status_code = 529
        headers = {"retry-after": "10"}
        text = ""
    def run(duration):
        calls = []
        clock = [0.]
        def query(*args, **kwargs):
            calls.append(clock[0])
            return Busy()
        def sleep(delay):
            clock[0] += delay
        result = settlement_reader.public_window(100, 130, lambda scan, fetch: scan(
            "arbitrum", settlement_reader.ARBITRUM, []), request=query, seconds=duration,
            clock=lambda: clock[0], sleep=sleep)
        assert result["status"] == "unavailable" and clock[0] < duration
        return calls
    assert run(24) == [0., 10., 20.]
    assert run(6) == [0.]
