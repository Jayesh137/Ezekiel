"""The Connected page's merge (src/connected.py) and its builder.

Network-free; the builder test writes only under tmp_path."""

import json

import pytest

from scripts import build_connected as bc
from src import connected as cn

T = "0x45d26f28196d226497130c4bac709d808fed4029"
TREASURY = "0x1419e75330c71ce463102e6a1eb62fe80b412d5f"
P160F = "0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b"
SUSPECT = "0x36715f6408819492c27c1a1538156af9a2bfe963"
DEPOSIT = "0x8570c2aebf16ebe51690674cc7116dac6f0eb68e"
OUTSIDER = "0xda0932d2a880bafa82bc2ac41ab0caafc5544f52"
SOL = "3ZhLGSCbnm1jsgfviS8fXmdzD1Z55MduG38Rgy6y9G9s"
PAYEE = "8dQH1VxZnD6N8iigY5EsjXbFyoETppzFEmVUfS7XKhMp"

CONFIG = {"target_wallet": T, "known_self_wallets": [TREASURY, P160F],
          "casebook_rulings": {P160F: {"verdict": "him", "note": "relays", "at": "2026-12-09"}}}


def rows_by_address(doc):
    return {r["address"]: r for r in doc["wallets"]}


def test_config_is_ground_truth_over_every_reading():
    """A wallet he is ruled to own stays HIS however a detector reads it:
    the casebook ranks P160F as a suspect and the roster calls it POSSIBLE."""
    casebook = {"cases": [{"address": P160F, "rank": 1, "p": 0.01, "tier": "POSSIBLE",
                           "hl": {"on_hl": False, "value": 0.0, "probe_ok": True}}]}
    roster = {"wallets": [{"wallet": P160F, "tier": "POSSIBLE", "vectors": ["transfer"]}]}
    doc = cn.build({}, CONFIG, casebook=casebook, roster=roster)
    row = rows_by_address(doc)[P160F]
    assert row["status"] == "his"
    assert row["group"] == "his_wallets"          # no Hyperliquid account of its own
    assert row["ruling"]["verdict"] == "him"
    assert row["tier"] == "POSSIBLE"              # the reading is still shown
    assert row["hl"]["on_hl"] is False


def test_a_not_him_ruling_rules_a_suspect_out():
    config = {**CONFIG, "casebook_rulings": {SUSPECT: {"verdict": "not_him", "note": "a desk"}}}
    roster = {"wallets": [{"wallet": SUSPECT, "tier": "POSSIBLE", "vectors": ["transfer"]}]}
    row = rows_by_address(cn.build({}, config, roster=roster))[SUSPECT]
    assert (row["status"], row["group"]) == ("ruled_out", "ruled_out")


def test_a_weaker_reading_never_overwrites_a_stronger_one():
    """A deposit address of his that an outsider also paid is still his."""
    sentinels = {"sentinels": {DEPOSIT: {"reason": "conduit", "class": "quiet",
                                         "cluster_paid_usd": 231e6, "chains": ["ethereum"]}},
                 "known_senders": {DEPOSIT: [T, OUTSIDER]},
                 "sharers": [{"sentinel": DEPOSIT, "address": OUTSIDER, "usd": 249993.84,
                              "count": 1, "assets": ["USDC"], "chains": ["ethereum"]}]}
    doc = cn.build({}, CONFIG, sentinels=sentinels)
    dep, out = rows_by_address(doc)[DEPOSIT], rows_by_address(doc)[OUTSIDER]
    assert (dep["status"], dep["group"]) == ("his", "deposit")
    assert dep["sentinel"]["outside_senders"] == [OUTSIDER]       # the cluster is not "outside"
    assert (out["status"], out["group"]) == ("linked", "linked")
    assert out["flows"][0]["usd"] == pytest.approx(249993.84)


def test_merge_hl_prefers_portfolio_value_and_a_failed_read_sets_nothing():
    """The treasury is $35M on Hyperliquid while its perp account holds one cent."""
    merged = cn.merge_hl([
        {"source": "close watch", "read_ok": True, "read_at": "2026-12-09T19:00", "on_hl": True,
         "perp_value": 0.01, "positions": 0},
        {"source": "casebook", "read_ok": True, "read_at": "2026-12-07T17:00", "on_hl": True,
         "value": 34_965_279.9},
        {"source": "perimeter", "read_ok": False, "read_at": "2026-12-09T20:00", "on_hl": None,
         "value": None}])
    assert merged["value"] == pytest.approx(34_965_279.9)
    assert merged["value_source"] == "casebook"
    assert merged["perp_value"] == 0.01
    assert merged["read_at"] == "2026-12-09T20:00"
    unread = cn.merge_hl([{"source": "casebook", "read_ok": False, "on_hl": False, "value": 0.0}])
    assert unread["on_hl"] is None and unread["value"] is None      # "could not tell", not "none"
    assert cn.merge_hl([]) is None


def test_hedges_read_coverage_and_never_call_an_incomplete_read_unhedged():
    aggregate = {
        "LINK": {"size": -195_500, "side": "short", "net_value": -2_000_000, "wallets": [T]},
        "HYPE": {"size": -433_080, "side": "short", "net_value": -26_932_942, "wallets": [T]},
        "BTC": {"size": -400, "side": "short", "net_value": -19_899_200, "wallets": [T]},
        "ZEC": {"size": -5_227, "side": "short", "net_value": -2_000_000, "wallets": [T]},
        "SP500": {"size": 1_000, "side": "long", "net_value": 7_190_600, "wallets": [T]},
    }
    holdings = [
        {"wallet": "f078", "coin": "LINK", "token": "LINK", "underlying": 195_499.95},
        {"wallet": T, "coin": "HYPE", "token": "HYPE", "underlying": 104_180.6},
        {"wallet": TREASURY, "coin": "HYPE", "token": "HYPE", "underlying": 599_661.4},
        {"wallet": P160F, "coin": "BTC", "token": "WBTC", "underlying": 2.09},
        {"wallet": T, "coin": "BTC", "token": "WBTC", "underlying": 0.0},
        {"wallet": TREASURY, "coin": "BTC", "token": "cbBTC", "underlying": 1e-12},
        {"wallet": T, "coin": "ZEC", "token": "ZEC", "underlying": 10.0},
        {"wallet": P160F, "coin": "ZEC", "token": "ZEC", "underlying": None, "error": "timeout"},
        {"wallet": T, "coin": "SP500", "token": "x", "underlying": 5.0},
    ]
    rows = {h["coin"]: h for h in cn.hedge_rows(aggregate, holdings)}
    assert "SP500" not in rows                                 # a long has nothing to hedge
    assert rows["LINK"]["reading"] == "hedged"
    assert rows["HYPE"]["reading"] == "net_long"
    assert rows["HYPE"]["coverage"] == pytest.approx(703_842 / 433_080)
    assert rows["HYPE"]["net_usd"] > 0
    assert rows["BTC"]["reading"] == "unhedged" and rows["BTC"]["complete"]
    assert [h["token"] for h in rows["BTC"]["holdings"]] == ["WBTC"]   # zero and dust are not listed
    assert [h["error"] for h in rows["ZEC"]["holdings"]] == [None, "timeout"]  # a failed read is
    assert rows["ZEC"]["reading"] == "unknown" and not rows["ZEC"]["complete"]
    assert list(rows) == ["HYPE", "BTC", "LINK", "ZEC"]         # largest short first

    summary = cn.book_summary(aggregate, list(rows.values()), "2026-12-09")
    assert summary["positions"] == 5
    assert summary["short_usd"] == pytest.approx(50_832_142)
    covered = 26_932_942 + 2.09 * 19_899_200 / 400 + 195_499.95 * 2_000_000 / 195_500 \
        + 10 * 2_000_000 / 5_227
    assert summary["hedged_short_usd"] == pytest.approx(covered)
    unread = cn.book_summary(aggregate, [], "2026-12-09")        # balances not read
    assert unread["hedged_short_usd"] is None and unread["hedged_share"] is None


def test_his_solana_flows_attach_to_both_ends():
    labels = {"addresses": {SOL: {"role": "cluster", "kind": "wallet"},
                            PAYEE: {"role": "lead", "kind": "wallet"}}}
    solana = {"wallets": [{"address": SOL, "read_ok": True, "role": "cluster", "kind": "wallet"}],
              "summary": {"circle_in": [{"payer": T, "source_domain": "3", "count": 24,
                                         "usd": 23_751_990.0, "first": 1, "last": 2}],
                          "payees": [{"address": PAYEE, "asset": "USDC", "count": 3,
                                      "amount": 18_670_000.0, "first": 3, "last": 4}],
                          "payers": [{"address": PAYEE, "asset": "USDC", "count": 5,
                                      "amount": 14_245_250.1, "first": 5, "last": 6}]}}
    rows = rows_by_address(cn.build({}, CONFIG, solana=solana, solana_labels=labels))
    sol, payee, target = rows[SOL], rows[PAYEE], rows[T]
    assert sol["kind"] == "solana" and "solana" in sol["chains"]
    assert {(f["direction"], f["counterparty"]) for f in sol["flows"]} == \
        {("in", T), ("out", PAYEE), ("in", PAYEE)}
    assert target["flows"][0]["via"] == "Circle from Arbitrum to his Solana wallet"
    assert payee["status"] == "linked" and payee["money_usd"] == pytest.approx(18_670_000.0)


def test_only_complete_addresses_are_listed():
    """A shortened label must never become a row, or a link built from it."""
    findings = {"wallets": [{"address": "0x45d2...4029", "label": "short", "status": "his"},
                            {"address": "not an address", "label": "x"},
                            {"address": T.upper().replace("0X", "0x"), "label": "Target",
                             "status": "his", "group": "his_hl"}]}
    doc = cn.build(findings, CONFIG)
    assert [r["address"] for r in doc["wallets"]] == [T, TREASURY, P160F]
    assert doc["wallets"][0]["target"] is True


def test_a_relay_finding_lists_the_outside_account_it_credited():
    outside = "0x" + "ab" * 20
    relays = {"relay_addresses": [SUSPECT],
              "findings": [{"kind": "relay_into_outside_account", "route": "cctp_extension",
                            "depositor": SUSPECT, "hl_account": outside, "amount_usd": 5e6}]}
    rows = rows_by_address(cn.build({}, CONFIG, relays=relays))
    assert (rows[SUSPECT]["group"], rows[SUSPECT]["status"]) == ("relays", "linked")
    assert (rows[outside]["group"], rows[outside]["status"]) == ("leads", "suspect")


def test_read_evm_records_a_failed_read_as_unread_never_zero():
    tokens = [{"coin": "ETH", "chain": "ethereum", "token": "wstETH", "contract": "0xc",
               "decimals": 18, "rate": {"call": "0x035faf82"}},
              {"coin": "BTC", "chain": "ethereum", "token": "WBTC", "contract": "0xd",
               "decimals": 8, "rate": {"call": "0xdead"}}]

    def call(chain, method, params, deadline=None):
        data = params[0].get("data") if method == "eth_call" else None
        if data == "0x035faf82":
            return hex(int(1.25 * 10**18))
        if data == "0xdead":
            raise RuntimeError("no host answered")
        if params[0]["data"].endswith(P160F[2:]):
            raise RuntimeError("timeout")
        return hex(2 * 10**18)

    rows = bc.read_evm(tokens, [T, P160F], call=call)
    ok = next(r for r in rows if r["token"] == "wstETH" and r["wallet"] == T)
    assert ok["amount"] == 2.0 and ok["underlying"] == pytest.approx(2.5)
    bad = next(r for r in rows if r["token"] == "wstETH" and r["wallet"] == P160F)
    assert bad["underlying"] is None and "timeout" in bad["error"]
    assert all(r["underlying"] is None and "rate unread" in r["error"]
               for r in rows if r["token"] == "WBTC")


def test_read_hyperliquid_never_reads_an_empty_answer_as_a_zero_balance():
    """utils.hl_post answers [] on failure: that must be an unread, not 0 HYPE."""
    answers = {"spotClearinghouseState": {"balances": [{"coin": "HYPE", "total": "92760.9"}]},
               "delegatorSummary": {"delegated": "506900.5", "undelegated": "0",
                                    "totalPendingWithdrawal": "0"}}

    def post(body):
        return [] if body["user"] == T else answers[body["type"]]

    rows = bc.read_hyperliquid([{"coin": "HYPE", "token": "HYPE", "spot": "HYPE", "staked": True}],
                               [T, TREASURY], post=post)
    target, treasury = rows
    assert target["underlying"] is None and "balances" in target["error"]
    assert treasury["underlying"] == pytest.approx(599_661.4)


def test_the_builder_writes_only_its_own_file_and_names_what_it_could_not_read(
        tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "casebook").mkdir(parents=True)
    (data / "casebook" / "latest.json").write_text(json.dumps(
        {"computed_at": "2026-12-09T18:00Z",
         "cases": [{"address": SUSPECT, "rank": 2, "p": 0.02, "tier": "POSSIBLE",
                    "hl": {"on_hl": True, "value": 6e6, "probe_ok": True}}]}))
    (data / "roster").mkdir()
    (data / "roster" / "latest.json").write_text("{not json")
    findings = tmp_path / "findings.json"
    findings.write_text(json.dumps({"groups": [{"id": g, "title": g} for g in cn.DEFAULT_GROUPS],
                                    "wallets": []}))
    monkeypatch.setattr(bc.utils, "DATA_DIR", data)
    monkeypatch.setattr(bc.utils, "load_config", lambda: CONFIG)
    monkeypatch.setattr(bc, "FINDINGS", findings)
    assert bc.main(["--no-balances"]) == 0
    doc = json.loads((data / "connected" / "latest.json").read_text())
    assert doc["inputs"]["casebook"]["ok"] is True
    assert doc["inputs"]["roster"]["ok"] is False                 # unreadable, said so
    assert doc["inputs"]["perimeter"] == {"ok": False, "at": None, "error": "missing"}
    assert rows_by_address(doc)[SUSPECT]["status"] == "suspect"
    assert doc["hedges"] == [] and "balances" not in doc["inputs"]
    assert sorted(p.name for p in data.iterdir()) == ["casebook", "connected", "roster"]


def test_an_address_that_is_no_ones_wallet_is_never_listed():
    zero = "0x" + "0" * 40
    sentinels = {"sentinels": {DEPOSIT: {"reason": "conduit", "cluster_paid_usd": 1e6}},
                 "sharers": [{"sentinel": DEPOSIT, "address": zero, "usd": 22_063_050.91,
                              "count": 9, "assets": ["DAI"], "chains": ["ethereum"]},
                             {"sentinel": DEPOSIT, "address": OUTSIDER, "usd": 249_993.84,
                              "count": 1, "assets": ["USDC"], "chains": ["ethereum"]}]}
    rows = rows_by_address(cn.build({}, CONFIG, sentinels=sentinels))
    assert zero not in rows and OUTSIDER in rows


def test_a_relay_found_on_base_is_listed_with_its_chain():
    outside = "0x" + "cd" * 20
    base = {"relay_addresses": [],
            "findings": [{"kind": "relay_into_outside_account", "route": "cctp_direct", "chain": "base",
                          "depositor": SUSPECT, "hl_account": outside, "amount_usd": 4_990.0}]}
    rows = rows_by_address(cn.build({}, CONFIG, base=base))
    assert (rows[outside]["group"], rows[outside]["status"]) == ("leads", "suspect")
    assert "base" in rows[SUSPECT]["chains"]
    rows = rows_by_address(cn.build({}, CONFIG, base_history=base))
    assert (rows[outside]["group"], rows[outside]["status"]) == ("leads", "suspect")


def test_build_connected_reads_both_base_files():
    from scripts import build_connected
    assert build_connected.INPUTS["base"][0] == "base/latest.json"
    assert build_connected.INPUTS["base_history"][0] == "base_history/latest.json"
