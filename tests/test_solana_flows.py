# tests/test_solana_flows.py
"""The Solana decoder, pinned on three of his real transactions (fetched
2026-12-09, stored whole under tests/fixtures/)."""

import json
from pathlib import Path

from src import solana_flows as sf

FIX = Path(__file__).parent / "fixtures"
OWNER = "3ZhLGSCbnm1jsgfviS8fXmdzD1Z55MduG38Rgy6y9G9s"
TOKEN_ACCOUNT = "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv"
P160F = "0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b"


def _tx(name):
    return json.loads((FIX / name).read_text())


def test_a_circle_mint_names_its_payer_on_the_source_chain():
    """P160F's $999,999 from Ethereum on 2025-01-19: the positive control the
    old watch could not see, because the v1 MessageTransmitter ID it was given
    from memory ("…YBi8M") is not the one on chain ("…TKaecd")."""
    row = sf.decode(_tx("solana_circle_in_p160f.json"), {OWNER}, {TOKEN_ACCOUNT})
    assert row["circle_in"] == [{
        "source_domain": 0, "payer": P160F, "payer_raw": "0x" + "0" * 24 + P160F[2:],
        "payer_kind": "evm", "recipient": TOKEN_ACCOUNT, "amount_usd": 999_999.0,
        "cctp_version": 1}]
    assert "Circle CCTP" in row["programs"]


def test_a_circle_burn_names_its_recipient():
    row = sf.decode(_tx("solana_circle_out_p160f.json"), {OWNER}, {TOKEN_ACCOUNT})
    assert row["signed_by_him"] is True
    [out] = row["circle_out"]
    assert out["destination_domain"] == 0 and out["recipient"] == P160F
    assert out["amount_usd"] == 999_999.0 and out["hl_account"] is None


def test_rent_for_circles_message_account_is_not_a_payment():
    """A burn creates an account owned by Circle's program for its message; the
    rent it pays read as a 0.0029 SOL 'payment to a person' on every burn."""
    row = sf.decode(_tx("solana_circle_out_p160f.json"), {OWNER}, {TOKEN_ACCOUNT})
    assert row["he_paid"] == []


def test_a_usdc_payment_to_a_person_is_read_with_its_owner():
    row = sf.decode(_tx("solana_paid_8dqh.json"), {OWNER})
    assert row["he_paid"] == [{"to": "8dQH1VxZnD6N8iigY5EsjXbFyoETppzFEmVUfS7XKhMp",
                               "asset": "USDC", "mint": sf.USDC_MINT, "amount": 4_500_000.0,
                               "direct": True, "create_account": False}]
    assert sf.net_flows(_tx("solana_paid_8dqh.json"), {OWNER}).get("USDC") == -4_500_000.0


def test_a_failed_transaction_moves_nothing():
    tx = _tx("solana_paid_8dqh.json")
    tx["meta"]["err"] = {"InstructionError": [0, "Custom"]}
    row = sf.decode(tx, {OWNER})
    assert row["failed"] is True and row["he_paid"] == [] and row["circle_in"] == []


def test_the_curve_check_tells_a_wallet_from_a_token_account():
    assert sf.on_curve(OWNER) is True
    assert sf.on_curve(TOKEN_ACCOUNT) is False


def test_a_bytes32_party_is_an_evm_address_when_left_padded():
    raw = bytes(12) + bytes.fromhex(P160F[2:])
    assert sf.bytes32_party(raw)["address"] == P160F
    assert sf.bytes32_party(sf.b58decode(OWNER))["address"] == OWNER
