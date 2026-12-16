# tests/test_pricing_by_contract.py
"""A token is its contract, not its ticker — in the direction that ACCEPTS.

Rule 2 has always been enforced one way here: `is_impostor` consults
`data/labels/token_contracts.json` to REJECT a token wearing a stablecoin's
ticker from the wrong contract. The opposite case had no path at all. A genuine
contract whose reported ticker does not match the registry fell through
`value_usd` to `(None, "unpriced")`, `classify_spam` called it
`unpriced_token`, and `sweep_wallet` dropped it — quarantined records never
reach `data/transfers/`, and the cursor advances past them, so the loss is
permanent.

Measured on the live quarantine ledger 2026-09-16: **332,636 records dropped as
`unpriced_token`**, of which 61.2% are three contracts verified on Blockscout as
genuine — Tether USDT0 (4,352,450 holders), Axelar Bridged USDC, and Aave v3
USDC. That is **33.2% of all 613,578 suppressions**, and only 5.2% of the
bucket carries an advertising-shaped symbol, which is the actual junk.

**The largest single case is one character.** Etherscan reports Tether's symbol
as `USD₮0` — U+20AE TUGRIK SIGN, not ASCII `T`. The registry entry `USDT0` is
CORRECT; `.upper()` does not fold `₮`, so it never matched, and 97,662 records
of real Tether were dropped by a glyph.

Two fixes, deliberately separate:

  * **normalise the symbol** before the registry lookup, so a homoglyph ticker
    reaches the entry that already exists;
  * **price by contract** when the registry knows it, so a genuine token is
    valued on the identity rule 2 already insists on rather than on the string
    it reports.

The second must never widen what gets priced at par on the strength of a
ticker. A contract is accepted only when `token_contracts.json` carries a
verified entry for it — the same registry, the same evidence bar, whose own
comment requires an on-chain or explorer verification per row. Anything else
is still `unpriced`, because pricing an unknown token at par is how $3.07B of
counterfeit value was booked as real.
"""

from src.chain import assets

ARB_USDT0 = "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9"
UNKNOWN = "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"

AAVE_USDC = "0x724dc807b04555b71ed48a6896b6f41593b8c637"

# The registry shape load_canonical_contracts produces: (chain, SYMBOL) -> contract
CANONICAL = {("arbitrum", "USDT0"): ARB_USDT0, ("arbitrum", "AUSDC"): AAVE_USDC}


def _no_price(symbol, date_str):
    return None


# --- symbol normalisation --------------------------------------------------

def test_the_tugrik_ticker_folds_to_the_ascii_one():
    """U+20AE is what Etherscan actually returns for Tether."""
    assert assets.normalise_symbol("USD₮0") == "USDT0"


def test_normalisation_leaves_an_ordinary_ticker_alone():
    assert assets.normalise_symbol("usdc") == "USDC"
    assert assets.normalise_symbol("  ETH ") == "ETH"


def test_a_homoglyph_stablecoin_ticker_is_priced_at_par():
    """The 97,662-record case, end to end."""
    usd, basis = assets.value_usd("USD₮0", 1000.0, "2026-09-10", _no_price,
                                  contract=ARB_USDT0, chain="arbitrum",
                                  canonical=CANONICAL)

    assert (usd, basis) == (1000.0, "stable_par")


# --- pricing by contract ---------------------------------------------------

def test_a_registry_verified_contract_is_priced_even_with_an_odd_ticker():
    """The identity that decides is the contract, which rule 2 already says."""
    usd, basis = assets.value_usd("WHATEVER", 250.0, "2026-09-10", _no_price,
                                  contract=ARB_USDT0, chain="arbitrum",
                                  canonical=CANONICAL)

    assert usd == 250.0
    assert basis == "stable_par"


def test_an_unknown_contract_claiming_a_stable_ticker_is_still_refused():
    """Rule 2's original direction must not be weakened by its new one.

    A token merely CALLED USDT0 from a contract the registry does not know is
    an impostor, and $3.07B of counterfeit value says so.
    """
    usd, basis = assets.value_usd("USDT0", 1000.0, "2026-09-10", _no_price,
                                  contract=UNKNOWN, chain="arbitrum",
                                  canonical=CANONICAL)

    assert usd is None
    assert basis == "impostor_token"


def test_an_unknown_token_is_still_unpriced_never_par():
    """The registry is the only gate. Nothing is priced for looking plausible."""
    usd, basis = assets.value_usd("SOMETOKEN", 1000.0, "2026-09-10", _no_price,
                                  contract=UNKNOWN, chain="arbitrum",
                                  canonical=CANONICAL)

    assert usd is None
    assert basis == "unpriced"


def test_a_major_that_cannot_be_priced_stays_distinguishable():
    """`price_unavailable` is not `unpriced`, and classify_spam depends on it."""
    usd, basis = assets.value_usd("ETH", 1.0, "2026-09-10", _no_price)

    assert usd is None
    assert basis == "price_unavailable"


# --- the registry rows this rests on --------------------------------------

def test_the_verified_contracts_are_in_the_registry():
    """Each row was read on-chain in this session; see its `verified` field.

    A wrong entry here quarantines real money or prices a forgery at par, so
    the registry's own comment requires per-row verification rather than a
    plausible-looking address.
    """
    import json
    from pathlib import Path

    rows = json.loads(
        (Path(__file__).resolve().parents[1]
         / "data" / "labels" / "token_contracts.json").read_text())["tokens"]
    by_contract = {r.get("contract", "").lower(): r for r in rows}

    for contract in (ARB_USDT0,
                     "0xeb466342c4d449bc9f53a865d5cb90586f405215",   # Axelar USDC
                     "0x724dc807b04555b71ed48a6896b6f41593b8c637",   # Aave v3 USDC
                     "0x40d16fc0246ad3160ccc09b8d0d3a2cd28ae6c2f",   # GHO
                     "0x6c3ea9036406852006290770bedfcaba0e23a0e8"):  # PYUSD
        assert contract in by_contract, contract
        assert by_contract[contract].get("verified"), contract


# --- par is a property of the CONTRACT, never of the ticker ----------------

def test_a_par_contract_is_valued_at_par_without_its_ticker_being_known():
    """`aArbUSDCn` is in no ticker registry and never will be.

    This is the whole reason par is keyed on the contract: Aave's aToken
    reports a symbol nothing could enumerate, while its contract is catalogued
    and verified.
    """
    usd, basis = assets.value_usd("aArbUSDCn", 5000.0, "2026-09-10", _no_price,
                                  contract=AAVE_USDC, chain="arbitrum",
                                  canonical=CANONICAL,
                                  par_contracts={AAVE_USDC})

    assert (usd, basis) == (5000.0, "stable_par")


def test_a_counterfeit_borrowing_a_par_tokens_ticker_is_not_priced():
    """The hole that adding these symbols to STABLES would have opened.

    A token calling itself GHO from a contract nobody verified must stay
    unpriced. Widening the ticker list would have priced it at par on every
    chain that has no registry row — rule 2's own failure mode, reintroduced
    by the fix for rule 2's opposite direction.
    """
    usd, basis = assets.value_usd("GHO", 1_000_000.0, "2026-09-10", _no_price,
                                  contract=UNKNOWN, chain="arbitrum",
                                  canonical=CANONICAL,
                                  par_contracts={AAVE_USDC})

    assert usd is None
    assert basis == "unpriced"


def test_par_contracts_are_loaded_from_the_registry():
    from pathlib import Path

    par = assets.load_par_contracts(
        Path(__file__).resolve().parents[1]
        / "data" / "labels" / "token_contracts.json")

    assert AAVE_USDC in par
    assert "0x6c3ea9036406852006290770bedfcaba0e23a0e8" in par   # PYUSD


def test_only_rows_declaring_par_are_par(tmp_path):
    """A registry row is not par just for existing — USDC's rows are not."""
    import json

    p = tmp_path / "reg.json"
    p.write_text(json.dumps({"tokens": [
        {"chain": "arbitrum", "symbol": "AUSDC", "contract": AAVE_USDC, "par": True},
        {"chain": "ethereum", "symbol": "USDT", "contract": UNKNOWN},
    ]}))

    assert assets.load_par_contracts(p) == {AAVE_USDC}


def test_the_sweep_threads_par_contracts_into_valuation(monkeypatch):
    """Injected like `canonical`, for the reason collect.py's docstring gives.

    Reading the registry inside the sweep would make a test's result depend on
    the repository it runs in; and a guard the sweep never hands over is worth
    nothing, which is what the 796-record lookalike case already showed.
    """
    seen = {}

    def spy(symbol, amount, date_str, price_lookup, **kwargs):
        seen.update(kwargs)
        return 1.0, "stable_par"

    from src.chain import collect
    monkeypatch.setattr(collect, "value_usd", spy)

    collect.normalise_row(
        {"from": "0x1", "to": "0x2", "value": "1", "timeStamp": "1",
         "blockNumber": "1", "hash": "0xh", "tokenSymbol": "aArbUSDCn",
         "contractAddress": AAVE_USDC, "tokenDecimal": "6"},
        {"name": "arbitrum", "chain_id": 42161, "native": "ETH"},
        "erc20", lambda s, d: None,
        canonical=CANONICAL, par_contracts={AAVE_USDC})

    assert seen.get("par_contracts") == {AAVE_USDC}


def test_a_cyrillic_usdc_is_NOT_folded_onto_the_real_one():
    """The reason SYMBOL_HOMOGLYPHS is a measured map and not a confusable fold.

    Live on the substrate: `USDС` at 0xb4094bd2..., 5,134 records, where the
    final character is U+0421 CYRILLIC CAPITAL LETTER ES, not Latin C. It is a
    forgery, and it is the exact mirror of the Tether case that motivated
    normalisation — same trick, opposite intent.

    A general "fold confusables to ASCII" rule would turn it into USDC, which
    is in STABLES, and price a counterfeit at par: rule 2's $3.07B failure
    reached through the fix for rule 2's other direction. So homoglyphs are
    added one at a time, each with the measurement that justified it, and this
    test fails the moment somebody generalises it.
    """
    cyrillic = "USDС"

    assert assets.normalise_symbol(cyrillic) != "USDC"

    usd, basis = assets.value_usd(cyrillic, 1_000_000.0, "2026-09-10", _no_price,
                                  contract="0xb4094bd2ba706361ee9064f97a3bfaaf9b2f7715",
                                  chain="arbitrum", canonical=CANONICAL)
    assert usd is None
    assert basis == "unpriced"


# --- a stablecoin ticker is priced only where a contract vouches for it -----
#
# Measured 2026-12-16: where the registry had no row for (chain, ticker),
# `is_impostor` could not judge and `_price_as` priced the TICKER at par. On
# Arbitrum, whose Tether reports `USD₮0`, any token calling itself `USDT` was
# a dollar: 22,865 records from 387 contracts at $4.39 quadrillion, among them
# 296 copies of a $5.8M GCR deposit. On Ethereum "United States Doge Service"
# (ticker USDS) was booked at $2.72B.

def _registry():
    import pathlib

    from src.chain.assets import load_canonical_contracts, load_par_contracts
    path = pathlib.Path(__file__).parent.parent / "data" / "labels" / "token_contracts.json"
    return load_canonical_contracts({}, path), load_par_contracts(path)


def test_a_stable_ticker_no_row_vouches_for_is_unpriced_not_par():
    canon, par = _registry()
    usd, basis = assets.value_usd("USDT", 5_827_017.40, "2025-11-23", _no_price,
                                  contract="0x5135c6572cce27dec1c645a2b8d8aad887d07f7d",
                                  chain="arbitrum", canonical=canon, par_contracts=par)
    assert (usd, basis) == (None, "unpriced")


def test_an_unvouched_ticker_is_never_called_a_forgery():
    """The registry cannot say it is one: kept as an edge, not quarantined."""
    canon, _par = _registry()
    assert assets.is_impostor("USDT", "0x413f1661a78a9675c95e33d63b0c90dbd747c43b",
                              "arbitrum", canon) is False


def test_the_real_contract_still_prices_through_its_par_row():
    """Arbitrum Tether reporting plain USDT is vouched for by its contract."""
    canon, par = _registry()
    assert assets.value_usd("USDT", 10.0, "2026-12-16", _no_price, contract=ARB_USDT0,
                            chain="arbitrum", canonical=canon,
                            par_contracts=par) == (10.0, "stable_par")


def test_a_caller_that_judges_nothing_is_unchanged():
    assert assets.value_usd("USDT", 10.0, "2026-12-16", _no_price) == (10.0, "stable_par")
    assert assets.value_usd("DAI", 10.0, "2026-12-16", _no_price, contract=UNKNOWN,
                            chain="ethereum") == (10.0, "stable_par")


def test_a_meme_coin_wearing_a_stable_ticker_is_refused():
    canon, par = _registry()
    usd, basis = assets.value_usd("USDS", 2_716_321_166.0, "2026-10-01", _no_price,
                                  contract="0xa14f8837f8043686dc3e2386314885b9c3d14c04",
                                  chain="ethereum", canonical=canon, par_contracts=par)
    assert usd is None and basis == "impostor_token"


import pytest  # noqa: E402


@pytest.mark.parametrize("chain, symbol, contract", [
    ("ethereum", "USDE", "0x4c9edd5852cd905f086c759e8383e09bff1e68b3"),
    ("ethereum", "SUSDE", "0x9d39a5de30e57443bff2a8307a4256c8797a3497"),
    ("ethereum", "DAI", "0x6b175474e89094c44da98b954eedeac495271d0f"),
    ("ethereum", "USDS", "0xdc035d45d973e3ec169d2276ddab16f1e407384f"),
    ("ethereum", "FDUSD", "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409"),
    ("ethereum", "FRAX", "0x853d955acef822db058eb8505911ed77f175b99e"),
    ("ethereum", "TUSD", "0x0000000000085d4780b73119b644ae5ecd22b376"),
    ("base", "USDE", "0x5d3a1ff2b6bab83b63cd9ad0787074081a52ef34"),
    ("base", "USDe (wrapped)".split()[0], "0x6ff492ec3bb2af03eab5a5765383c3451bf744e2"),
    ("monad", "USDT0", "0xe7cd86e13ac4309349f30b3435a9d337750fc82d"),
    ("arbitrum", "USDC.e", "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8"),
])
def test_his_genuine_stables_keep_their_dollars(chain, symbol, contract):
    """Every stable his wallets moved by ticker alone (509 records, $1.55B on
    2026-12-16) is vouched for by a registry row, so none loses its value."""
    canon, par = _registry()
    usd, basis = assets.value_usd(symbol, 1_000.0, "2026-12-16", _no_price, contract=contract,
                                  chain=chain, canonical=canon, par_contracts=par)
    assert (usd, basis) == (1_000.0, "stable_par")


def test_arbitrum_usdt_has_no_row_on_purpose():
    """0x413f1661 (882M supply, 4 KB of code) could not be judged; a row would
    quarantine it. Unvouched, every plain-USDT token there is unpriced."""
    canon, _par = _registry()
    assert ("arbitrum", "USDT") not in canon
