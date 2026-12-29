# Following credits, conversions and authority changes

**December 29, 2026.** This extends the [initial assessment](discovery-validation.md). The strongest new evidence is a set of reconciled payments. The replay found no independently confirmed new owner. Use the payment, market and role reports to decide what to inspect next. None of the new checks changes the configured anchors.

## Circle deposits

The route index previously read an instruction and the Circle message. Its general search never read the forwarder's ledger sends. The narrower [settlement verifier](../src/settlement.py) already knew how to check selected withdrawal and redeposit cases. The [new join](../src/circle_credits.py) starts from all retained incoming messages. This also covers a deposit without a known earlier withdrawal.

1. The SQD reader binds the Circle message to distinct mint, forwarding and Core events in the same HyperEVM transaction and block. A new-account fee requires its own event. The expected credit in Core units is `(burn - executed fee) × 100 - account fee`. A hook alone supplies an instructed recipient. A provider that omits the execution logs cannot confirm a credit.
2. The forwarder feed retains the original amount strings, recipient, timestamp in milliseconds, forwarder and ledger hash. The published large-deposit pool lacks these fields. It cannot serve as a substitute. The matcher compares amounts at eight-decimal precision, allowing less than half a unit of representation error. It rejects an exact half-unit tie.
3. The match must be unique in both directions by account, net units and a five-second window. A second competing send, a reused event or conflicting observations block the match. Ordinary alert copies of the same observation count once. A HyperCore ledger hash does not encode a Circle nonce. Uniqueness applies to the evidence actually collected. Missing observations can hide a competing send.
4. To name a source payment, the route index also requires a unique transfer binding, matching source chain, source transaction, burn token, body digest, sender, assigned nonce, amounts, beneficiary and executed destination hash. A completed forward hash can supply that hash when the mint field is absent. Conflicting fields stop the source join. The [Circle message format](https://developers.circle.com/cctp/references/technical-guide) and [Hyperliquid deposit guide](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/usdc) inform these checks. The issuer service is a data source. The replay independently tests its claims against receipts.

Inspect `data/routes/latest.json` under `circle_review`. The report includes the latest 100 source credits, 50 ranked leads, counts and event references. An anchor's bound payment carries more information than an address named only as a message sender. A third search looks for a measured, low-activity, noncontract sender that funded an anchor twice at least one day apart before paying a different account. Each qualifying credit must reach 100,000 USDC and the sender can have at most three observed recipients on the source chain. Known infrastructure and negative rulings are excluded. Merchants, brokers and shared treasuries remain plausible. The new search makes no ownership vote.

The scanner already imports the watch and trace observation shards. Keep that step enabled. The checkpoint still allows 5,000 raw sends. It reserves the newest half for all amounts and favours larger sends in the rest, with spare capacity returning to other rows. The shared checkpoint limit, byte trimming and provider gaps still apply. The seed queue has its own retention. No new scheduled HTTP requests are needed for this reconciliation.

### Recorded evidence

Eight transactions from the September 17 to October 29 target history reconciled **33,503,661.73 USDC** in eight net credits. The [fixture](../tests/fixtures/rotation/circle_credits.json.gz) includes filtered Arbitrum and HyperEVM receipt logs, selected issuer fields and the local ledger entries. Six of these eight issuer responses had only the forward hash. The ledger times were 349 to 481 ms after the reported HyperEVM second. Four additional recorded cases include a direct burn and extension transactions. All twelve source and destination joins succeeded. The [replay](../scripts/replay_circle_credits.py) independently checks the burn and debit before recreating the transfer binding. These are selected positives. The replay supplies no estimate of population error or current ingestion coverage.

## Ethereum conversions

The [conversion checker](../src/trace/conversions.py) searches a sender's outgoing stablecoin history for a debit of at least 100,000 nominal units and up to three later sends in another asset, within an hour and 1% of the amount. It rejects ties, ambiguous prefixes, conflicting records and shared transaction use. This screen can work even if the archive lost the incoming leg.

Every positive result requires a successful transaction by that wallet, the relevant token contracts, consistent blocks and ordered logs, exactly one input and one return involving the wallet, consecutive sender nonces and direct subsequent payments that consume the exact returned amount. The amount alone never proves a swap. A wallet may spend from previous inventory. A custodian or protocol recipient ends the path.

| Result on 116 Ethereum shards and 16 configured senders | Count | Meaning |
|---|---:|---|
| Screened proposals | 23 | A retrospective, mixed-date investigation |
| Decoded conversion and payments | 2 | 1inch V5 calldata or a fee-free USDS purchase with the module's own event, plus the token movements |
| Paired transfers | 9 | The exact receipt legs and later payments were visible. The underlying router instructions were not fully decoded |
| Unresolved | 12 | Includes a refund, a nonce gap, bridge burns, contract calls and differences in returned units |

The archived [DAI transaction](https://etherscan.io/tx/0x50279d6366ef9a0acc6cea45e6b2d7a5d97c1dec0228d51e644ff7a7001ddb47) lacked the return leg in the original wallet history. Receipt log 194 supplied 4,093,557.680899 USDC. The next two nonces paid 2,000,000 and 2,093,557.680899 USDC. One destination is a boundary. Another transaction paid 5,900,000 USDC to the target after an observed USDS purchase. A separate payment of 3,000,000.0005 USDC failed reconciliation against exactly 3,000,000 returned. The [module source](https://github.com/sky-ecosystem/dss-lite-psm/blob/main/src/DssLitePsm.sol) defines the purchase event.

The [original receipt case](../tests/fixtures/rotation/conversion.json) and [22 additional controls](../tests/fixtures/rotation/conversion_controls.json.gz) contain public Ethereum observations. The controls were examined during development. They are useful regression cases, not a blind holdout. No scheduled receipt budget was added for conversions. A manual `--archive --fetch SWAP_TX` sends up to four public hashes in one batch, at most eight RPC methods. All commands below run offline.

## Discovering the payee after a bridge mint

Four of the twelve unresolved conversion proposals included a USDC burn by `0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b`. The earlier conversions remain unresolved. Starting over at those four Ethereum transaction hashes, the [sweep checker](../scripts/check_mint_sweep.py) recovered the configured target as the payee every time. It takes no target address as input. None of the four initial issuer responses supplied a destination transaction hash.

| Ethereum burn, UTC in 2026 | Arbitrum mint in USDC | Prior USDC balance | First payment in USDC | Seconds after mint | Net HyperCore credit in USDC | Seconds from burn to ledger |
|---|---:|---:|---:|---:|---:|---:|
| [Sep 3 15:08](https://etherscan.io/tx/0xcbd911a5f1217c9dee54bdcd6bd8dcc0b6cbd7c178505960774b7f4e0a735816) | 2,200,000.000240 | 0.001142 | 2,200,000.001382 | 33 | 2,199,999.80 | 1,378.448 |
| [Sep 3 20:42](https://etherscan.io/tx/0x18e8b4ed344eb4b93399cef93ea6acc4a11983bf9b6897b09efbb8fd6d71727e) | 1,500,000 | 2,000,000 | 3,500,000 | 36 | 3,499,999.80 | 1,246.365 |
| [Sep 22 23:55](https://etherscan.io/tx/0x4d4c6c5db891fa8cb1a8ec7358ad4134184c1d16318b8705480ce056a6da4363) | 3,000,000 | 0.000170 | 3,000,000.000170 | 25 | 2,999,999.80 | 1,120.380 |
| [Sep 23 05:42](https://etherscan.io/tx/0x4b80a2da546ded7546d985f95e66620be80815e49ccacbe7db74d98e29a74097) | 3,000,000 | 0 | 3,000,000 | 36 | 2,999,999.80 | 1,247.349 |

**Exact equality between mint and payment would miss three of the four.** The sender's USDC balance closed at zero each time. The second example had a separate mint 6,692 blocks earlier. The four ledger amounts total **11,699,999.20 USDC**. The last two ledger hashes also appear in the eight-credit sample above. Count them once. These are four selected episodes involving one pair of known addresses. The times measure activity. Collector delay remains unknown.

The [verifier](../src/trace/mint_sweeps.py) uses these checks in order.

1. Verify the source caller, standard zero-fee self-directed USDC burn, token movements and immutable message fields. Search Arbitrum's transmitter by the assigned nonce, then require the indexed event and receipt to agree on the block, source domain, sender, message body, caller, finality and mint. These burns permit third-party submission. Verify the caller against the transmitter event and keep it separate from the mint recipient.
2. Find the first positive USDC transfer from the recipient. Check a direct transfer by that caller. Read the USDC balance just before the mint block and at the end of the payment block. Reconcile the exact units with inbound and outbound logs, rejecting competing movements. Zero-value transfers seen after two payments carry no weight.
3. Look up the payee's first positive USDC spend in a short window. Require an extension deposit for that payee, a second matching Circle message, HyperEVM execution and a unique HyperCore credit. The payee can have separate inventory. The sequence shows how much arrived and what the payee did next. It cannot determine which fungible units were spent or whether the sender controls the payee. A treasury settling obligations could show the same pattern.

### What happened outside the four examples

The Ethereum archive scan now returns `mint_inquiries` independently of the conversion search. It found 39 observations of payments to the USDC minter by configured accounts across 116 shards. These reduced to 22 transaction hashes, including all four examples. The combined scan took about 17 seconds locally with zero network reads. It rejects disputed transactions and retains the original exclusions for shared services. Supply a listed `source_tx` to the single-transaction checker to investigate it.

The [other 18 cases](../tests/fixtures/rotation/mint_sweep_controls.json.gz) supplied three important controls.

* Twelve target mints had a first positive spend directly to the shared extension. None supplied a new wallet. Six of these mints had a different submitting address. A search equating transaction sender with owner would introduce the same relayer six times.
* The earlier 2,000,000 mint on September 3 encountered the 1,500,000 mint before the payment. Rejecting competing movements prevented the same 3,500,000 payment and credit from counting twice.
* Five Ethereum calls specified [Circle domain 15, Monad](https://developers.circle.com/crosschain-transfers/supported-blockchains). The checker stopped before the issuer lookup. Their Arbitrum destination cannot be assumed. A worthwhile extension would check the Monad mint and subsequent events with the same standards.

These cases cover the local minter search. The records overlap in wallets and history, and design choices changed after seeing the controls. They cannot estimate a false-positive rate. The existing [Arbitrum relay search](../src/relay_watch.py) also starts from other sources. Four paths here do not bound its coverage.

The [four recorded examples](../tests/fixtures/rotation/mint_sweeps.json.gz) run offline. Add `--controls` to replay all 22. For a single live investigation, pass `--ethereum-tx` and a full source hash instead. This shares hashes, times and addresses with public services. The September 23 lookup used 17 HTTP requests and 42,124 response bytes on December 29. The reader admits up to 18 requests within a 60-second budget. An optional `--from-block 508024000` for this example bypasses the timestamp service. A server error on the SQD timestamp lookup permits one alternative block estimate from DefiLlama. Both indexes only select a search window. Historical receipts and balances require an archive-capable endpoint. Missing data, disagreement or a competing credit returns the last supported stage and a stop reason. A single run cannot establish index completeness or rule out a later reorganisation. The checker is manual and has no effect on live rankings.

## Historical authority

The replica sweep now saves execution status before historical records are combined. Inspect `data/replica/latest.json` under `authority_review`. The [interval builder](../src/replica_authority.py) orders commands by block and position, checks the signing account and network, and separates agent slots and multisig thresholds. Contradictory copies and ambiguous ordering are withheld. Expiry, replacement, zero-address removal, policy changes and dated role observations can bound an interval. A later negative read supplies an upper bound. Missing end times give no evidence of continued authority. A common service can reuse a key.

The archived monitored set produced 29 explorer grants with no reported error. A later replacement bounded 22, a role observation bounded four and a frontend expiry bounded two. One end remained unknown. Two legacy replica records lacked status and one command failed. None of these three qualified. No cross-account lead appeared in this review. The explorer results lack independent execution confirmation. An event-time cutoff cannot recover the original collector's knowledge time.

## Searching without a transfer

The [market search](../scripts/replay_market_neighbors.py) compares scanner profiles using inverse-frequency weights and at least three shared markets. Popular venues carry less weight. A tied first place abstains. Results do not become new search seeds automatically.

The retrospectively selected pair `64b766b0` and `091159a8` ranked 14th and 30th in opposite directions on November 15. By December 9 the ranks were 1st and 4th among 3,368 alternatives, versus 20th and 115th using Jaccard similarity. A separate test started with six dated order leads. The weighted search added four distinct watch addresses including one later operator addition already found through payments. There was no new combined recovery from this result.

The future-market test held out at least 42 days. Among 27 eligible profiles the weighted method found 37 of 179 previously absent markets. Popularity found 36 and matched popularity found 35. The methods selected 210, 216 and 216 markets respectively. This is insufficient evidence to replace a live monitoring slot. Keep market neighbours as a manual search.

## Prospective evaluation and next work

The identity job considers verified payments, recent order witnesses and newly observed Circle credits. Order plus funding ranks ahead of either alone when due. Two funding observations do not count as two independent families for that priority. A new order or credit can reopen an earlier missing role. The existing 15 additional role slots and retry rules still apply.

The [history](../src/review_outcomes.py) lives in `data/identity/latest.json` under `review_outcomes`. It keeps up to 2,000 recent first-ranked wallets, their original ranks, evidence families, event times, first attempted and completed role reads, first subsequent operator decisions and observed reversals. Daily counters record report freshness for up to 365 days. Fresh reports can still have source gaps. The evaluator excludes future observations, ignores decisions dated before exposure and reports unresolved outcomes separately. First appearance within the top ten is a rank cohort, not an experiment with exactly ten reviews per day. A role check can return missing. An operator ruling can change.

The checkout predates this history. Start measuring after deployment, then compare independently reviewed cases at equal investigation budgets. Sample unresolved and lower-ranked accounts without revealing their detector to reviewers. Prioritise a backfill for missing execution logs, then test a migration hypothesis against contemporaneous copiers and independent treasuries. Spend additional provider budget only after measuring extra corroborated paths per 100 reads.

## Reproduce

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py scripts/replay_circle_credits.py
& $py scripts/replay_conversions.py --controls
& $py scripts/replay_conversions.py --archive --controls
& $py scripts/check_mint_sweep.py --controls
& $py scripts/replay_replica_authority.py
& $py scripts/replay_market_neighbors.py --validate
& $py scripts/evaluate_review_outcomes.py
& $py -m pytest -q tests/test_circle_credits.py tests/test_conversions.py tests/test_mint_sweeps.py tests/test_market_neighbors.py tests/test_replica_authority.py tests/test_review_outcomes.py
```

The market comparison requires the three local Git revisions named in its script. The archive and authority reports reflect the available checkout. The fixture runs require no local operational checkpoint.
