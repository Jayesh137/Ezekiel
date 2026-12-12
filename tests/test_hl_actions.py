# tests/test_hl_actions.py
"""The explorer's action ledger: destinations, approvals, and what counts as
the account's own. Shapes captured live from the treasury on 2026-09-10."""

import json

from src import hl_actions as ha

TR = "0x1419e75330c71ce463102e6a1eb62fe80b412d5f"
T = "0x45d26f28196d226497130c4bac709d808fed4029"
HLP = "0xdfc24b077bc1425ad1dea75bcb6f8158e10df303"

ROWS = [
    {"time": 1, "user": TR, "block": 1, "hash": "0x01", "error": None,
     "action": {"type": "order", "orders": [{"a": 1}], "grouping": "na"}},
    {"time": 2, "user": TR, "block": 2, "hash": "0x02", "error": None,
     "action": {"type": "sendAsset", "signatureChainId": "0xa4b1",
                "destination": T.upper(), "token": "HYPE:0x0d01", "amount": "2000"}},
    {"time": 3, "user": TR, "block": 3, "hash": "0x03", "error": None,
     "action": {"type": "approveAgent", "signatureChainId": "0x1",
                "agentAddress": "0xE4F36D8C44564183557DB6E8EEC78EC6E2D3C9BD", "agentName": None}},
    {"time": 4, "user": TR, "block": 4, "hash": "0x04", "error": None,
     "action": {"type": "withdraw3", "signatureChainId": "0x1",
                "destination": "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef", "amount": "939039.02"}},
    {"time": 5, "user": TR, "block": 5, "hash": "0x05", "error": None,
     "action": {"type": "vaultTransfer", "vaultAddress": HLP, "isDeposit": True, "usd": 500000000000}},
    {"time": 6, "user": TR, "block": 6, "hash": "0x06", "error": None,
     "action": {"type": "vaultTransfer", "vaultAddress": "0xothervault", "isDeposit": False, "usd": 1}},
    # A validator attesting the treasury's deposit: mentions it, not its own act.
    {"time": 7, "user": "0xef2364db5db6f5539aa0bc111771a94ee47637fc", "block": 7, "hash": "0x07",
     "error": None, "action": {"type": "VoteEthDepositAction", "user": TR, "usd": 1}},
    # A stranger airdropping to it: not its own act either.
    {"time": 8, "user": "0x3d855cf5fff6eec436123d8f49e7afeac2b2a242", "block": 8, "hash": "0x08",
     "error": None, "action": {"type": "spotSend", "destination": TR, "token": "SENT:0x2c", "amount": "6000"}},
    {"time": 9, "user": TR, "block": 9, "hash": "0x09",
     "error": "Cannot switch leverage type with open position.",
     "action": {"type": "updateLeverage", "asset": 231, "isCross": True, "leverage": 3}},
    {"time": 10, "user": TR, "block": 10, "hash": "0x10", "error": "insufficient balance",
     "action": {"type": "usdSend", "destination": "0xfeedfeedfeedfeedfeedfeedfeedfeedfeedfeed", "amount": "1"}},
]


def test_own_actions_keep_the_accounts_non_trading_acts_only():
    acts = ha.own_actions(ROWS, TR.upper())
    kinds = [a["type"] for a in acts]
    assert kinds == ["sendAsset", "approveAgent", "withdraw3", "vaultTransfer",
                     "vaultTransfer", "usdSend"]
    by_hash = {a["hash"]: a for a in acts}
    assert by_hash["0x02"]["destination"] == T                 # lowercased
    assert by_hash["0x03"]["destination"] == "0xe4f36d8c44564183557db6e8eec78ec6e2d3c9bd"
    assert by_hash["0x03"]["signature_chain_id"] == "0x1"
    assert by_hash["0x04"]["amount"] == "939039.02"
    assert by_hash["0x05"]["amount"] == 500000000000
    assert by_hash["0x10"]["error"] == "insufficient balance"


def test_foreign_destinations_are_outside_the_cluster_and_not_infrastructure():
    acts = ha.own_actions(ROWS, TR)
    foreign = ha.foreign_destinations(acts, cluster={TR, T}, ignore={HLP})
    kinds = [(f["type"], f["destination"]) for f in foreign]
    # sendAsset to the target: cluster, not foreign. HLP deposit: ignored.
    # Withdrawal from another vault: money coming back, not leaving. Failed
    # usdSend: never happened. Left: the withdrawal and the agent approval.
    assert kinds == [("approveAgent", "0xe4f36d8c44564183557db6e8eec78ec6e2d3c9bd"),
                     ("withdraw3", "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef")]


def test_summary_counts_kinds_chain_ids_and_agents():
    acts = ha.own_actions(ROWS, TR)
    foreign = ha.foreign_destinations(acts, cluster={TR, T}, ignore={HLP})
    s = ha.summarise(TR, acts, foreign, None)
    assert s["read_ok"] is True
    assert s["kinds"] == {"sendAsset": 1, "approveAgent": 1, "withdraw3": 1,
                          "vaultTransfer": 2, "usdSend": 1}
    assert s["signature_chain_ids"] == {"0xa4b1": 1, "0x1": 2}
    assert s["agents_approved"] == ["0xe4f36d8c44564183557db6e8eec78ec6e2d3c9bd"]
    assert [f["type"] for f in s["foreign_destinations"]] == ["approveAgent", "withdraw3"]


def test_fetch_reports_failures_as_errors_not_empty():
    class R:
        status_code = 500

        def json(self):
            return {}

    rows, err = ha.fetch_actions(TR, post=lambda *a, **k: R())
    assert rows == [] and err == "HTTP 500"

    class OK:
        status_code = 200

        def json(self):
            return {"type": "userDetails", "txs": ROWS}

    rows, err = ha.fetch_actions(TR, post=lambda *a, **k: OK())
    assert err is None and len(rows) == len(ROWS)


def test_record_appends_once_per_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(ha, "ACTIONS_DIR", tmp_path / "actions")
    acts = ha.own_actions(ROWS, TR)
    assert ha.record(TR, acts) == 6
    assert ha.record(TR, acts) == 0


# --- sendToEvmWithData: Hyperliquid's native Circle/CCTP withdrawal ---------
#
# Captured live from the target on 2026-09-12. The ledger shows it only as a
# spot `send` to 0x2000...0000; the explorer payload is the ONLY place the
# real recipient and destination chain appear, and `destinationChainId` is a
# Circle CCTP domain (3 = Arbitrum), not an EVM chain id. Every one of his six
# sends ($30M) landed at his own Arbitrum address as a Circle mint within the
# minute — but the action can name any recipient on any CCTP chain.

CCTP_SELF = {
    "time": 1789096580307, "user": T, "block": 1143240322, "hash": "0x159d", "error": None,
    "action": {"type": "sendToEvmWithData", "signatureChainId": "0xa4b1",
               "hyperliquidChain": "Mainnet", "token": "USDC", "amount": "7000000",
               "sourceDex": "spot", "destinationRecipient": T.upper(),
               "addressEncoding": "hex", "destinationChainId": 3, "gasLimit": 200000,
               "data": "0x", "nonce": 1789096563140}}
CCTP_FOREIGN = {
    "time": 1789096580308, "user": T, "block": 1143240323, "hash": "0x159e", "error": None,
    "action": {"type": "sendToEvmWithData", "signatureChainId": "0xa4b1",
               "hyperliquidChain": "Mainnet", "token": "USDC", "amount": "2500000",
               "sourceDex": "spot",
               "destinationRecipient": "0xABCDEFabcdefABCDEFabcdefABCDEFabcdefABCD",
               "addressEncoding": "hex", "destinationChainId": 6, "gasLimit": 200000,
               "data": "0x", "nonce": 1789096563141}}
CCTP_SOLANA = {
    "time": 1789096580309, "user": T, "block": 1143240324, "hash": "0x159f", "error": None,
    "action": {"type": "sendToEvmWithData", "token": "USDC", "amount": "1000000",
               "sourceDex": "spot",
               "destinationRecipient": "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv",
               "addressEncoding": "base58", "destinationChainId": 5, "gasLimit": 0,
               "data": "0x", "nonce": 1789096563142}}


def test_a_cctp_send_names_its_recipient_and_destination_chain():
    acts = ha.own_actions([CCTP_SELF, CCTP_FOREIGN, CCTP_SOLANA], T)
    by_hash = {a["hash"]: a for a in acts}
    assert by_hash["0x159d"]["destination"] == T                  # lowercased hex
    assert by_hash["0x159d"]["destination_chain"] == "arbitrum"
    assert by_hash["0x159d"]["destination_domain"] == 3
    assert by_hash["0x159d"]["amount"] == "7000000"
    assert by_hash["0x159d"]["token"] == "USDC"
    assert by_hash["0x159e"]["destination_chain"] == "base"
    # A base58 address is case-sensitive: kept verbatim, never lowercased.
    assert by_hash["0x159f"]["destination"] == "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv"
    assert by_hash["0x159f"]["destination_chain"] == "solana"


def test_an_unknown_cctp_domain_is_named_not_dropped():
    row = {**CCTP_FOREIGN, "action": {**CCTP_FOREIGN["action"], "destinationChainId": 99}}
    a = ha.own_actions([row], T)[0]
    assert a["destination_chain"] == "domain-99" and a["destination_domain"] == 99


def test_a_cctp_send_to_a_foreign_recipient_is_foreign_and_to_self_is_not():
    acts = ha.own_actions([CCTP_SELF, CCTP_FOREIGN, CCTP_SOLANA], T)
    foreign = ha.foreign_destinations(acts, cluster={T}, ignore=set())
    assert [(f["hash"], f["destination_chain"]) for f in foreign] == [
        ("0x159e", "base"), ("0x159f", "solana")]
    # The cluster may hold a non-EVM address of his; matching is exact there.
    foreign = ha.foreign_destinations(
        acts, cluster={T, "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv"}, ignore=set())
    assert [f["hash"] for f in foreign] == ["0x159e"]


def test_summary_carries_the_chain_of_a_foreign_cctp_send():
    acts = ha.own_actions([CCTP_FOREIGN], T)
    foreign = ha.foreign_destinations(acts, cluster={T}, ignore=set())
    s = ha.summarise(T, acts, foreign, None)
    assert s["foreign_destinations"][0]["chain"] == "base"
    assert s["kinds"] == {"sendToEvmWithData": 1}


# --- multi-sig: signers and co-signed accounts are control, like agents ------
#
# Shapes from the Hyperliquid API: `convertToMultiSigUser.signers` is a JSON
# STRING, and a `multiSig` action names the account inside `payload`.

SIGNER = "0x" + "5a" * 20
OTHER = "0x" + "6b" * 20

CONVERT = {
    "time": 20, "user": TR, "block": 20, "hash": "0x20", "error": None,
    "action": {"type": "convertToMultiSigUser", "signatureChainId": "0xa4b1",
               "hyperliquidChain": "Mainnet",
               "signers": json.dumps({"authorizedUsers": [T, "0x" + SIGNER[2:].upper()],
                                      "threshold": 1}),
               "nonce": 20}}
COSIGN = {
    "time": 21, "user": TR, "block": 21, "hash": "0x21", "error": None,
    "action": {"type": "multiSig", "signatureChainId": "0xa4b1", "signatures": [],
               "payload": {"multiSigUser": OTHER, "outerSigner": TR,
                           "action": {"type": "usdSend"}}}}


def test_a_multisig_conversion_names_every_signer():
    act = ha.own_actions([CONVERT], TR)[0]
    assert act["parties"] == [T, SIGNER]
    assert act["destination"] == T


def test_an_outside_signer_is_foreign_even_behind_a_signer_of_his():
    """One cluster signer listed first must not hide a stranger listed second."""
    foreign = ha.foreign_destinations(ha.own_actions([CONVERT], TR), cluster={TR, T})
    assert [(f["type"], f["destination"]) for f in foreign] == [
        ("convertToMultiSigUser", SIGNER)]


def test_signing_for_another_account_is_foreign():
    act = ha.own_actions([COSIGN], TR)[0]
    assert act["parties"] == [OTHER]
    foreign = ha.foreign_destinations([act], cluster={TR, T})
    assert [(f["type"], f["destination"]) for f in foreign] == [("multiSig", OTHER)]


def test_a_multisig_among_his_own_wallets_is_not_foreign():
    row = {**COSIGN, "action": {**COSIGN["action"],
                                "payload": {"multiSigUser": T, "outerSigner": TR}}}
    assert ha.foreign_destinations(ha.own_actions([row], TR), cluster={TR, T}) == []


def test_an_unparseable_signer_list_names_nobody_and_does_not_raise():
    row = {**CONVERT, "action": {**CONVERT["action"], "signers": "not json"}}
    act = ha.own_actions([row], TR)[0]
    assert act["parties"] == [] and act["destination"] is None


def _act(h, t, dest="0x" + "7" * 40):
    return {"hash": h, "time": t, "type": "usdSend", "destination": dest, "user": "0x" + "1" * 40}


def test_news_is_only_what_the_store_has_not_seen():
    acts = [_act("0xa", 1_000), _act("0xb", 2_000)]
    assert [a["hash"] for a in ha.news(acts, {"0xa"})] == ["0xb"]


def test_a_wallets_first_reading_is_a_baseline_not_news():
    # A wallet the collector has never read: its window is its past.
    assert ha.news([_act("0xa", 1_000)], set(), first=True) == []


def test_an_empty_store_is_not_a_first_reading():
    # P160F is read every run and has never acted on Hyperliquid: its first
    # action is news, though nothing of it is stored.
    assert [a["hash"] for a in ha.news([_act("0xa", 1_000)], set())] == ["0xa"]


def test_actions_from_before_a_wallet_joined_his_set_are_its_past():
    # GCR's accounts joined on a ruling; the replica tip may store a new action
    # of theirs first, so the store is not empty when the explorer's older
    # window arrives. The ruling's time, not the store, says what is past.
    acts = [_act("0xold", 1_000_000), _act("0xnew", 3_000_000)]
    assert [a["hash"] for a in ha.news(acts, {"replica:1:2"}, joined_s=2_000)] == ["0xnew"]
