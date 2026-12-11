# Hedge match: who holds the other side of his book (2026-12-11)

## Why

He sizes his hedges to his shorts. On 2026-12-11 his 195,500 LINK short sat
against 195,499.95 LINK in `0xf078969e…`, his 15,721 AAVE short against
15,716.99 AAVE in the same wallet, and his 131,000 UNI short against 132,327
UNI in P160F. Holder lists sorted by balance found all three from his short
sizes alone. So a wallet holding his size, on the other side of his book, is a
fingerprint, and holder lists make it searchable venue-wide without knowing
the wallet.

Unlike portfolio overlap, a copier cannot produce it: a copier holds his
basket in his direction, never his size against it.

What is left to find (2026-12-11): BTC 400 short with 1% covered, ZEC, PUMP,
NEAR, XRP, SOL and DOGE with no known spot, and the spot he holds beyond his
HYPE, ETH and ENA shorts (a short elsewhere would square it).

## What it reads

| Pool | Source | Side | Notes |
|---|---|---|---|
| HL spot | `api.hypurrscan.io/holders/<TOKEN>`, keyless, every holder of a HyperCore spot token in one request (UBTC 25,162 holders, 0.9 s) | long | Token names pinned with their spotMeta index; a name whose index moved is refused |
| Ethereum ERC-20 | Blockscout `/api/v2/tokens/<contract>/holders`, keyless, sorted by balance | long | Walked from the top until balances fall below half his smallest size; rate tokens (sENA, wstETH, cbETH) converted to the perp coin |
| HL perps | `clearinghouseState` for accounts holding at least $1M on the leaderboard (2,219 on 2026-12-11), a rotating slice per run, plus the casebook's HL suspects every run | long or short | A position is size-matched against what he wants on that side |

## What it wants

From his aggregate book (`data/watchlist/positions.json`) and the spot his own
wallets hold (`data/connected/latest.json` hedge rows):

- a short his spot covers below 95%: a long or spot holding at the short's
  size, and at the residual when that differs by more than 2%;
- a short his spot covers at 95% or more: a **control** (his own wallets
  should be found; strangers there mean nothing);
- spot beyond a short by more than 2%: a short of the excess (perp pool);
- a perp long of his: a short of its size (perp pool).

Wants under $250K are dropped.

## How rare a match is

A match is a holding within 2% of his size. Its chance is the expected number
of strangers at least as close:

- local density: holders 2-25% from his size, plus a half-count so a sparse
  pool never reads zero, scaled to the match's deviation (never below 0.05%);
- round numbers: when his size is round (granularity at least 0.1% of it),
  the count at equally round neighbours, since holders cluster on round sizes
  (132,000.0001 UNI);
- the larger of the two; and `chance_any`, the same deviation summed over
  every search the run made (look-elsewhere).

A Hyperliquid account matching with `chance_any` at most 0.05 alerts HIGH
(an inference, never CRITICAL). Everything else is evidence: the registry
gets HL matches, the casebook records the match as kind `hedge_match`, the
digest names the count. It casts no roster vote: one vector.

## Controls

Every run reports which of his known wallets the scan found at his sizes (the
positive control). Feed health calls the detector blind when every pool fails
or when the controls stop finding him while their coins are still hedged.

## Measured at design (2026-12-11)

- HL spot: 0 holders within 2% of any of his unhedged sizes (UBTC, UZEC,
  UPUMP, USOL, UETH, UENA, UFART, UXPL, UMON); UDOGE and WXRP list no holders.
  Size bands there hold about 0.1 strangers, so a future hit would count.
- Ethereum: `0x1d5a591e…` holds 400.5295 WBTC (0.13% from 400), held since
  2024-01-11 as cold storage with 20,753 ETH, no Hyperliquid account and no
  contact with his world: the kind of coincidence one vector alone produces.
- Controls: LINK and AAVE found `0xf078969e…`; UNI found P160F (at 1%, inside
  a crowded band).
