import gzip
import json
from collections import Counter

import pytest

from scripts import check_mint_sweep as command
from src.trace import conversions, mint_sweeps

OTHER = "0x" + "ab" * 20
TARGET = "0x45d26f28196d226497130c4bac709d808fed4029"
NOW = 1798588800000


def case():
    with gzip.open(command.CASES) as f:
        return json.load(f)[2]


def run(row, now=NOW):
    return mint_sweeps.investigate(row["hash"], lambda key, *_: row[key], as_of_ms=now)


def test_discover_the_recipient_and_reconcile_previous_inventory():
    paths = command.replay()
    assert len(paths) == 4
    assert {r["stage"] for r in paths} == {"credit"}
    assert {r["payee"] for r in paths} == {TARGET}
    assert [r["seconds_after_mint"] for r in paths] == [33, 36, 25, 36]
    assert [r["seconds_to_credit"] for r in paths] == [1378.448, 1246.365, 1120.380, 1247.349]
    assert [r["previous_units"] for r in paths] == [1142, 2000000000000, 170, 0]
    assert sum(r["credit"]["core_units"] for r in paths) == 1169999920000000
    assert all(r["ownership"] == "unverified" and r["research_only"] and
               r["paid_units"] == r["previous_units"] + r["minted_units"] for r in paths)
    assert len({r["credit"]["ledger_hash"] for r in paths}) == 4
    for r in paths:
        assert len(r["parent_event_ids"]) == len(set(r["parent_event_ids"]))
        assert r["credit"]["protocol_message_id"] != r["protocol_message_id"]


def test_full_minter_screen_independent_of_conversions_and_no_double_counting():
    with gzip.open(command.CASES.with_name("mint_sweep_controls.json.gz")) as f:
        rows = json.load(f)["archive"]
    focus = {v["src"] for v in rows}
    result = conversions.nominate(rows, focus, set(), NOW // 1000)
    seeds = result["mint_inquiries"]
    assert not result["proposals"] and len(rows) == 39 and len(seeds) == 22
    assert result["coverage"]["duplicates"] == 17
    assert [s["ts"] for s in seeds] == sorted({s["ts"] for s in seeds}, reverse=True)
    paths = command.replay(controls=True)
    assert {r["source_tx"] for r in paths} == {s["source_tx"] for s in seeds}
    assert Counter(r.get("stop") for r in paths) == {
        "destination outside Arbitrum": 5, "competing balance movements": 1,
        "unsupported payment boundary": 12, None: 4,
    }
    assert sum(r.get("third_party_submission", False) for r in paths) == 6
    assert all("payee" not in r and "credit" not in r for r in paths if r.get("stop"))
    assert len({r["credit"]["ledger_hash"] for r in paths if "credit" in r}) == 4


def test_minter_screen_rejects_conflicts_boundaries_and_future_rows_per_transaction():
    with gzip.open(command.CASES.with_name("mint_sweep_controls.json.gz")) as f:
        row = json.load(f)["archive"][0]
    valid = dict(row, tx_hash="0x" + "12" * 32)
    focus, ts = {row["src"]}, row["ts"]
    rows = [row, valid, dict(row, amount=7)]
    for more in [rows, [row, valid, dict(row, spam=True)], [row, valid, dict(row, removed=True)]]:
        lead, = conversions.nominate(more, focus, set(), ts)["mint_inquiries"]
        assert lead["source_tx"] == valid["tx_hash"]
    assert not conversions.nominate(rows, focus, focus, ts)["mint_inquiries"]
    assert not conversions.nominate(rows, focus, set(), ts-1)["mint_inquiries"]


def test_timestamp_fallback_is_bounded_and_cannot_override_rate_limits(monkeypatch):
    reader = command.PublicReads(None)

    def request(_, url):
        if "coins.llama.fi" in url:
            return {"timestamp": 100, "height": 200}
        raise command.ProviderUnavailable("HTTP 529")

    monkeypatch.setattr(reader, "request", request)
    assert reader.start_height(100) == 200
    with pytest.raises(ValueError, match="outside window"):
        reader.start_height(200)

    def limited(*args):
        raise OSError("HTTP 429")

    monkeypatch.setattr(reader, "request", limited)
    with pytest.raises(OSError, match="429"):
        reader.start_height(100)
    assert command.PublicReads(None, 123).start_height(100) == 123


@pytest.mark.parametrize("issue,stage", [
    ("failed", "unresolved"), ("other_caller", "unresolved"), ("issuer", "unresolved"),
    ("no_destination", "burn"), ("wrong_destination", "burn"), ("duplicate", "burn"),
    ("other_domain", "burn"), ("removed", "burn"), ("wrong_hash", "burn"),
    ("missing_balance", "mint"), ("wrong_balance", "mint"), ("other_token", "mint"),
    ("sweep_short", "mint"), ("other_income", "mint"), ("second_payment", "mint"),
    ("delegated", "mint"), ("amount", "mint"), ("removed_forward", "sweep"),
    ("different_credit", "sweep"), ("multiple_credits", "sweep"), ("bad_core", "sweep"),
    ("other_deposit", "sweep"), ("before_credit", "sweep"),
    ("forward_reorg", "sweep"), ("wrong_finality", "burn"), ("caller_mismatch", "burn"),
])
def test_bad_observations_stop_at_the_last_supported_stage(issue, stage):
    row, now = case(), NOW
    if issue == "failed":
        row["source"]["receipt"]["status"] = "0x0"
    elif issue == "other_caller":
        row["source"]["tx"]["from"] = OTHER
    elif issue == "issuer":
        row["iris"]["messages"][0]["eventNonce"] = "0x" + "a" * 64
    elif issue == "no_destination":
        row["lookup"].clear()
    elif issue == "wrong_destination":
        row["iris"]["messages"][0]["destinationMintTxHash"] = row["hash"]
    elif issue == "duplicate":
        row["lookup"] *= 2
    elif issue == "other_domain":
        row["mint"]["logs"][-1]["data"] = "0x" + "e"*64 + row["mint"]["logs"][-1]["data"][66:]
    elif issue == "removed":
        row["mint"]["logs"][0]["removed"] = True
    elif issue == "wrong_hash":
        row["lookup"][0]["blockHash"] = row["hash"]
    elif issue == "wrong_finality":
        for log in [row["lookup"][0], row["mint"]["logs"][-1]]:
            log["topics"][3] = f"0x{1000:064x}"
    elif issue == "caller_mismatch":
        row["mint"]["from"] = OTHER
    elif issue == "missing_balance":
        del row["balance"]
    elif issue == "wrong_balance":
        row["balance"][0]["block"] += 1
    elif issue == "other_token":
        row["balance"][0]["token"] = OTHER
    elif issue == "sweep_short":
        row["balance"][1]["value"] = "0x" + "0"*63 + "1"
    elif issue == "other_income":
        row["incoming"] *= 2
    elif issue == "second_payment":
        row["out"] *= 2
    elif issue == "delegated":
        row["payment"]["tx"]["authorizationList"] = [1]
    elif issue == "amount":
        row["payment"]["tx"]["input"] += "01"
    elif issue == "removed_forward":
        row["forward"][0]["removed"] = True
    elif issue == "forward_reorg":
        row["forward"][0]["blockHash"] = row["hash"]
    elif issue == "different_credit":
        row["ledger"][0]["delta"]["destination"] = OTHER
    elif issue == "multiple_credits":
        row["ledger"].append(dict(row["ledger"][0], hash=row["hash"]))
    elif issue == "bad_core":
        row["core"]["logs"][-1]["blockHash"] = row["hash"]
    elif issue == "other_deposit":
        row["second_iris"]["sourceTxHash"] = row["hash"]
    elif issue == "before_credit":
        now = row["ledger"][0]["time"] - 1
    result = run(row, now)
    assert result["stage"] == stage and "stop" in result and "credit" not in result
    if stage != "sweep":
        assert "payee" not in result


def test_transport_failure_keeps_the_mint_and_never_invents_a_payment():
    row = case()
    def fetch(key, *_):
        if key == "balance":
            raise TimeoutError("provider timeout")
        return row[key]
    result = mint_sweeps.investigate(row["hash"], fetch, as_of_ms=NOW)
    assert result["stage"] == "mint" and result["stop"] == "provider timeout"
    assert "payee" not in result
    reader = command.PublicReads(None)
    reader.calls = command.CAP
    with pytest.raises(TimeoutError):
        reader("source", row["hash"])
