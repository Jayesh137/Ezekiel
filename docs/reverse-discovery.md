# Finding related accounts before enrollment

## Result and decision

The most useful change was to **start from a recipient's deposit and work backwards**, even when neither address is on the watchlist. Combine the review lists from that search, recurring payments and order comparisons. Keep each lead next to its evidence, alternative explanations, gaps and cheapest independent check. Require an address-specific decision before treating a lead as an anchor.

On the Dec 9 archive these searches surfaced **7 of 13 later operator additions in 29 distinct addresses**. The direct-contact search alone surfaced 2 in 9. The extra searches spend more review slots. Five of six proposed payment paths could be reconstructed from public records. Only one of those five pairs subsequently had both endpoints enrolled. Even a carefully verified payment leaves ownership open.

These are retrospective retrieval results for a selected trader. Several operator decisions reflect the same GCR hypothesis, development used some of the later cases, and other accounts have no independent label. The results cannot estimate ownership precision, false-positive rate, total recall or a calibrated probability. The [main assessment](wallet-intelligence-upgrade.md) covers the system, earlier controls, alternative hypotheses and roadmap.

## Where the seven came from

Freeze the configuration, roster, registry, observations, token classifications and service evidence at Git revision `4452a881c84f23387b5b80e43cdc182a71d73163`, Dec 9 at 18:32:06 UTC. Three starting addresses were available. After generating lists, compare them against the later dated `him` rulings that also became configured anchors. The joint replay refuses a different commit, cutoff or anchor set. It uses the historical token list. Later public receipt checks are separate from candidate selection.

| Search added in order | New addresses | Running review list | Later additions retrieved out of 13 | Additional matches, shortened |
|---|---:|---:|---:|---|
| Direct payment contacts | 9 | 9 | 2 | `160f6ef9`, `41ba52ee` |
| Recurring payment counterparties | 2 | 11 | 4 | `2bb7d1c7`, `793a3e8a` |
| Comparable order profiles | 6 | 17 | 5 | `64b766b0` |
| Unlinked payments, both endpoints | 12 | 29 | 7 | `091159a8`, `ffbd3e51` |

The union deduplicates addresses. There is no cross-method score. Four of the twelve unlinked endpoints were absent from both the roster and trace registry. Only **`ffbd3e51`** among those four was later enrolled. The underlying data already contained that address in the leaderboard and as a payer in a cached total. The gain came from asking a different question of that data.

Six additions escaped. The bounded graph did not reach `a05800f6`. A later inspection found a DAI/USDC conversion and split, including $2M to `793a3e8a` and $2,093,557.68 to `373d7f33`. The latter is a deposit destination where further attribution stops. Four addresses (`54d796f9`, `37cbd9eb`, `317fc9cc`, `51396d7f`) had little usable early evidence beyond a bulk leaderboard observation. That first observation cannot date account creation. The search found no qualifying signal for `3216c586`. Misses warrant independent observation and a future test with a frozen budget.

## Reverse search and verification

1. [Nominate](../src/venue_relays.py) a uniquely referenced Bridge2 or Circle credit of at least $100,000. Both accounts must have been observed by the cutoff. Find a single plausible Arbitrum payer within 1% or $2 of the credit in the preceding hour. Require at least two payments. Old resolver v3 aggregates are hints. Current v5 requires distinct eligible USDC transaction references and respects the earlier on-chain payment cutoff.
2. Exclude self-payments, known recipients, rejected wallets, measured contracts, known services, busy infrastructure and deposit destinations. A missing classification remains uncertain. Conflicting payer evidence or repeated credit references disqualify the proposal. Keep up to 50 ordered by prior payer enrollment, credit size and reference. A former lead subsequently enrolled can point the anchored search at an actual withdrawal.
3. Request the payer ledger, then the recipient ledger. Require one plausible exit with a nonce, a valid hash, and the correct amount and time from an hour before credit through the earlier of credit and 60 seconds after the first payment. Quarantine overlapping claims on the same exit. Match the recipient's credit by reference, time and amount. Preserve mismatches.
4. [Reconstruct the route](../src/bridge_history.py) independently using actual payout, payment, bridge, mint or forwarding events and the final ledger credit. Keep a time-ordered upper bound on the portion the exit could have paid. Distinguish fees, other funds and any unexplained excess. No identity vote, configuration change or trader alert follows from this search.
5. [Revisit](../scripts/check_rotations.py) using at most one spare nomination within the two research-ledger slots. Active splits and anchored history have priority for the single verification window. Unlinked checks use `venue_rechecks.json`. An enrollment can move an investigation to anchored history, where it must meet that route's requirements again.

| Snapshot UTC | Cached accounts | Leaderboard addresses | Credits with competing payers | Unlinked pairs | Distinct endpoints | Outside roster and registry |
|---|---:|---:|---:|---:|---:|---:|
| Oct 7 09:20:53 · `f8df3ba4900c` | 276 | 49,428 | 1 | 6 | 10 | 3 |
| Dec 9 18:32:06 · `4452a881c84f` | 1,065 | 57,225 | 9 | 6 | 12 | 4 |
| Dec 13 01:52:25 · `0dde39904dfe` | 1,084 | 57,525 | 9 | 5 | 10 | 3 |

The February pair ranked third in October and first in December. The required stored inputs were available by **Oct 7 at 09:02:18 UTC**, roughly 66 days before the Dec 12 enrollment. This is a retrospective opportunity. There was no alert on Oct 7. A stored observation can be months later than the actual transfer. By Dec 13 the payer had already been enrolled, and none of the remaining five unlinked pairs recovered either subsequent addition.

### Challenges conducted after freezing the lists

The [ledger observations](../tests/fixtures/rotation/venue_windows.json) cover every Dec 9 multi-payment proposal and all 36 comparable single-payment cases. Five of six proposals and **17 of 36** single-payment comparisons had a plausible payer exit. Tightening to $2 leaves 3 of 6 and 16 of 36. These groups differ in size and may include genuine flows in both. A near-exact amount is a poor basis for attribution.

| Date in 2026 | Payer → recipient | USDC paid | Maximum supported by the observed exit | Recipient ledger USDC | Public witness |
|---|---|---:|---:|---:|---|
| Feb 5 | `ffbd3e51` → `091159a8` | 6,999,999.009999 | 6,999,999 | 6,999,999.01 | [Bridge2 payments](../tests/fixtures/rotation/bridge2.json) |
| Aug 19 | `10d7da93` → `2d891ef0` | 1,455,248.370806 | 1,454,248.569596 | 1,455,248.17 | [Source](https://hyperevmscan.io/tx/0x1120cf5ecc5361c25459bde9014f973105403c44f900b13057a4b8770efd63b2) and [forwarded mint](https://arbiscan.io/tx/0x0e8e656ba4af7eb6051495405764a58af359297cb948c05b03ddb759ed57db6b) |
| Oct 12 | `d4c7294d` → `8802fdc3` | 2,179,999.007732 | 2,179,999 | 2,179,998.80 | Bridge2 payout and [Circle return](https://arbiscan.io/tx/0x15418d94fe83b628b550dd0ebfdda9f4388a180f5dc26f131ed1174e6483d6c5) |
| Nov 13 | `d582221f` → `e9ec1d90` | 1,079,810 | 1,078,759.80 | 1,079,809.80 | [Direct burn](https://arbiscan.io/tx/0x8b39ab105549a87e91c5d6d9a87c35f7f393ee23afee8d185f9174ad9e221fdb) and [execution](https://hyperevmscan.io/tx/0x348fec6c5db97eb09ff3ce133daca551544ccf4ae27fe27ddf5a683edbc595ad) |
| Nov 15 | `ce93fb68` → `8e096995` | 4,141,364.887079 | 4,141,364.88 | 4,141,364.68 | [USDC burn](https://arbiscan.io/tx/0x47fdfaeaa39e125713adf1f83f5c357b1f6ba8de62702be8714c17423c571ab7) |
| Sixth proposal | `3dc90837` → `e7d5a10d` | — | — | — | No matching payer exit in the observed hour |

The Nov 13 path has $1,050.20 of payments beyond what this exit can supply. Other inventory or an unobserved inflow could cover it. The accounting does not assign that excess to the withdrawal. A separate $350 send 114 seconds later is excluded. Even within the upper bound, fungible balances prevent a claim about which dollars moved.

The four additional Circle routes exposed two blind spots. A direct burn can transfer USDC to the [deployed Arbitrum TokenMinterV2](https://developers.circle.com/cctp/references/contract-addresses) via the [token messenger](https://github.com/circlefin/evm-cctp-contracts/blob/master/src/v2/TokenMessengerV2.sol). Requiring an extension payment missed it. The August service response exposed only the completed forwarding transaction on each leg. [Circle's forwarding guide](https://developers.circle.com/cctp/source-swap/integrate) suggests a receipt check. This implementation requires consistent domain, nonce, message digest, destination execution and payment evidence. A successful status or destination hash alone is insufficient.

**Read cost.** The 42 payer windows returned 16,213 decoded bytes. Five recipient windows added 2,205 bytes and the extra recipient check used 799. Across 26 bounded diagnostic and verification attempts on the four additional Circle paths, 151 archived requests returned 49 successes and 102 HTTP 529 responses, totalling 7,678,286 decoded bytes. The successful final passes used 22 new requests and 23 previously saved steps. Two extra diagnostic reads of a receipt and Circle message used 5,668 and 3,023 bytes. The February case reused earlier evidence. The offline joint replay took 3.59 seconds locally with no provider calls.

[Route checkpoints](../src/route_resume.py) retain bounded historical responses for matching queries for up to seven days, with a 2 MiB stored cap. Only requests older than 24 hours use the [finalized stream](https://docs.sqd.dev/en/portal/introduction/finalized-and-recent-data). Recent ranges can [reorganize](https://docs.sqd.dev/en/portal/introduction/blockchain-forks). The verifier refreshes issuer answers, respects numeric retry delays on 429/529, and shares the 18-request, 55-second soft budget with anchored checks. Completed old misses can be retried under proof version 2. A read failure remains an unavailable observation. These limits constrain recovery speed on a congested public service.

## Order profiles that were falling out of review

The Dec 9 calibration archive had 1,000 samples. Of the 703 using schema `2026-09-26.2`, 299 addresses were distinct and **zero had order data**. An order comparison against that population has no measured rarity. The [review pass](../src/behaviour_review.py) therefore compares like with like inside the selected scanner population. Rankings describe that population only.

* Use one documented, current-schema score per eligible WATCH wallet, stripped of bonuses. Require a measured order profile, identical dimension sets and coherent timestamps within the configured 21-day window. Exclude existing votes, vetoes, configured wallets, services, rulings and the 20 held-out controls.
* Require at least 50 **other** comparable wallets and at least 99% of them strictly below this score. Ties count against the candidate. Prefer the strongest rank on even UTC hours and rotate alternatives on odd hours. Use at most one existing review slot after the payment leads. Expired evidence, a veto or a new ruling cancels eligibility. The recheck itself adds zero weight.
* Of 5,881 retained records, 409 were comparable in four groups and 135 were in undersized groups. The rest had exclusions, missing orders, old schemas or unsuitable timestamps. The six highest qualifying results on Dec 9 included `64b766b0`, first of 232 in its comparison group and previously 4,051st of 6,169 on the roster. Its Nov 23 08:07:10 UTC score of 0.6436 survived a partial Dec 9 read as a dated observation.

At a fixed 25-slot budget the historical selection retrieved 0 later additions on Dec 8 and Dec 9. The revised selection retrieved 1 on each date, the same account. It retrieved none on Oct 4, Oct 15 or Nov 15. On Dec 13 the relevant account ranked first of 181, while rotation selected an alternative. Shortening the Dec 9 lookback to 7 or 14 days loses the hit. A 30-day lookback keeps it. This sensitivity and the single repeated case argue for a review rule only. There were 20 distinct leads across the six cuts. Changing the archive reader's buffer to 64 KiB took that replay from 369.98 to 16.03 seconds locally with identical non-timing output. Machine load differed.

## Rechecking the origin of funds

The [audit](../scripts/audit_provenance.py) found **91 of 1,065** archived resolver v3 accounts with a purported source after the deposit. Among 9,976 source rows, 430 of 1,716 second-hop Hyperliquid sources and 15 of 219 first-gas rows occurred entirely later. The archive also had 87 records marked complete despite read errors, and 1,948 sources with only unpriced information. Its latest findings list was empty. These are defects in the available evidence, with no demonstrated false alert.

[Resolver v5](../src/boundary/provenance.py) bounds upstream transfers by the event each would have funded, including the intermediate transfer on a second hop. A first gas payment, dust, an unpriced asset or a distant contact can supply context. An EVM funding vote requires registered USDC in the preceding hour and at least the larger of $10,000 and 20% of the relevant amount. Duplicate references, cycles, contradictory rows and reuse are checked. An extension deposit additionally needs account-specific hook data and a matching transfer and burn. Preserve entry time, source time, value, chain, references, gaps and subsequent reclassification separately. Earlier resolvers cannot issue fresh provenance notices.

The 448 archived Unit credits referenced only 358 distinct account, chain and source combinations. There were 52 repeated references across 29 accounts. [Unit operations](https://docs.hyperunit.xyz/developers/api/operations/) can name a destination by sender and nonce. Require a completed operation, compatible token and account, time agreement and a unique match in both directions. A transaction hash or a timestamp alone can cover multiple actions. [Hyperliquid's nonce model](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets) also makes the signing context important.

### Who gets a read

The [provenance job](../scripts/run_provenance.py) keeps its 30 slots and 200-second budget. Up to one slot per four is reserved for due retries, with 30-minute to six-hour backoff. Fresh work shares capacity with older accounts. Where possible include the deposit that triggered the investigation among the six credits, even if a larger past deposit would have displaced it. Paged ledger reads reopen the final millisecond and mark gaps when skipping ahead to a trigger. A public check retrieved 524 rows for the target. A busy control returned two full 2,000-row pages with three rows at their shared boundary. Those three requests returned 1,598,510 bytes. A full page cannot prove the history ends there.

The [queue replay](../scripts/replay_provenance_queue.py) uses five snapshots on Dec 9, starting with 1,063 cached accounts and 150 total attempts. The observed jobs tried only 32 distinct accounts and repeated 29 in all five runs. Each simulation below uses the same admission budget. It does not simulate end-to-end provider latency or decision accuracy.

| Assumed outcome for each attempt | Prior selection, distinct | Revised selection, distinct | Absent from initial cache, prior → revised |
|---|---:|---:|---:|
| Every read unavailable | 31 | 144 | 1 → 49 |
| Every read successful | 119 | 144 | 9 → 49 |

The simulation took 10.19 seconds with zero provider requests. The next operational metric is completed, independently checked episodes per 100 actual reads. A broader admission list alone does not demonstrate that improvement.

### What a label can support

With the checkout's filters and address-specific rulings, rebuilding the GCR perimeter yielded six configured members and 17 review-only associates. Previously the same inputs could add 11 identities and six deposit destinations alongside the six configured members. A separate measured deposit or specific operator decision can still carry its own role. A label alone cannot authorize a transfer vote, fund a downstream trace, hide an observed anchor payment, or add casebook weight. Stored evidence retains its references. The casebook invalidates a historical item supported solely by such labels and can restore it after a fresh independent reading.

A quiet payer sharing an exchange destination is a lead. The recipient may serve a broker, merchant or multiple customers. The [Ethereum deposit reuse study](https://www.ifca.ai/fc20/preproceedings/31.pdf) suggests a hypothesis. [Address expiry](https://support.kraken.com/in/articles/201647713-cryptocurrency-deposit-address-expiry) and [pooled custody](https://www.chainalysis.com/blog/blockchain-analysis-trace-through-service-exchange/) limit it. No identity can be read through an exchange's private ledger. [Hyperliquid account roles](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) distinguish a user or subaccount from an agent or vault. A role alone cannot demonstrate trading.

The saved Dec 9 watch report said clean with 11 unreadable checks. The new report marks incomplete coverage. Delivery is tracked separately from observation. A failed notification survives a read outage, then the system rechecks current evidence and rulings. A later service classification or rejection can cancel a pending notice. Successful deliveries are deduplicated. The tests use injected senders.

## Which funds actually returned

The [movement replay](../scripts/audit_movements.py) answers a different question from the Dec 9 enrollment test. It uses the 16 **current** anchor buckets and the stored target ledger. A pass over 9,602,178 stored records in 671 files took 123 seconds and retained 7,863 appearances in those buckets, including overlap. The correlator now reuses that read for system sends. Replaying the retained projection took 0.61 seconds. This excludes data acquisition.

| Test against 524 target ledger rows | Old 45-day, 2% rule | Transaction match |
|---|---:|---:|
| Credits assigned | 176 | 176 |
| Right payment and credit reference | 81 | 176 |
| Right type of payment, different credit | 40 | 0 |
| Other outbound movement consumed the credit | 55 | 0 |
| Real payments left unpaired | 55 | 0 |

The new [reconciliation](../src/movements.py) requires the same transaction, owner, Arbitrum USDC contract, [Bridge2 destination](https://hyperliquid.gitbook.io/hyperliquid-docs/hypercore/usdc), amount and event order. Gross credit value was $383,447,848.82. In 56 rows the ledger carried a decimal tail of at most 0.0000000004 USDC. The ledger tolerance is one billionth of a USDC, with exact micro-units on chain. The observed credit lag was 2–52 seconds. Duplicate reads cannot spend a credit twice. Conflicting observations prevent a match. The audit found three conflicting record identities and 1,340 unpriced or invalid rows.

Of 55 reopened outbounds, eight ($23,014,819.05 gross) passed the custody-gap filters at $100,000, taking the stored list from 188 to 196. Four paid the forwarding service `373d7f33` and four the exchange deposit address `8570c2ae`. None identifies the customer on the other side. Across the file 433 possible returns remain visible as competing explanations. Reopened amounts are gross exposure to investigate, with no estimate of distinct capital or ownership.

On a separate check of the 5,778 stored Bridge2 deposits against 1,065 historical provenance records, 55 credits shared the account and transaction. **None** had identical timestamps. All 55 passed transaction, exact amount and order checks with lags of 4–37 seconds. All 2,970 cross-pair substitutions failed, as did 55 one-micro-unit changes and 55 payments moved to one second after the credit. These tests verify the join only. Old resolver results remain ineligible for new votes. An earlier funder must precede the payment itself. A balance increase during the credit delay cannot have financed that payment.

[Correlation](../src/correlator.py) assigns fresh Circle and Bridge2 deposits jointly. A collision with a retained pool stays visible. Shared services, possible returns, competing assignments and incomplete fresh reads are review-only. A busy sender alone cannot name an exchange. Require a deposit-family match to label the same exchange. The recovery page shows the two times, transaction references, alternatives and coverage. Deposit alerts use a heuristic similarity score and describe the unresolved custody gap. This changes the earlier critical ownership wording. No live notices were sent.

### Checking the payout endpoint

An isolated [public ledger read](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) through Dec 22 UTC returned 1,038 rows across 16 configured addresses in 16 calls, 271,411 decoded bytes and about 51 seconds. Five empty responses leave activity unknown. These are later observations, excluded from the earlier retrieval tests. The 226 deposits, 187 withdrawals and 29 USDC system sends are distinct categories. A system send may be a HyperEVM transfer.

The stored index covered 151 of the 187 withdrawal records. The other 36 totalled $155,313,950.508652. Of those, 33 had a [Bridge2 finalized withdrawal](https://github.com/hyperliquid-dex/contracts/blob/master/Bridge2.sol) and a matching USDC transfer in the receipt, two used the [legacy bridge](https://arbiscan.io/address/0xc67e9efdb8a66a4b91b1f3731c75f500130373a4) and bridged USDC.e in 2023, and one needed block logs. All observed payout destinations agreed with the originating addresses. That result concerns the first payment only.

* The March 23 [payout](https://arbiscan.io/tx/0xad420037d11a512f63084b3ad9c21df4517a364c45100aab49e839e55fb0467f) for $2,851,536.686819 hit an RPC receipt storage error. Matching the block, transaction and both events recovered the endpoint.
* On Dec 13, [a $998,999 payout](https://arbiscan.io/tx/0xca761f11037857a3e1e07d354031f6da451883b8133264c7d980e12f9294a9d0) went back to `64b766b0`. Its earlier $1,196,066.36 forwarder credit does not identify an upstream payer. The two checks covered 5,030 and 6,294 seconds respectively with no direct outbound native Arbitrum USDC transfer. Other assets, later transfers and exchange activity remain open.
* Ledger delays of 62 and 63 seconds in [April 2024](https://arbiscan.io/tx/0x26aca57856696fa4dfb42f302f24843b447d8a776eab2ce7a2149a988d7a7604) and [February 2025](https://arbiscan.io/tx/0x04ba0bb84c86fda8abe6ff550c24cd8430fc90df11740db0a66c85cd59bf77cb) exceeded a one-minute lookup. The named Bridge2 payout lookup allows 300 seconds with matching transaction, user, nonce and amount. Circle and nomination limits stay unchanged.

The public check did not refresh the operational cache. A separate local dry run reported zero fresh anchor ledgers out of 16. Check feed age and provider gaps before interpreting silence.

### A real forwarding counterexample

On April 12, 2025, the configured account `37cbd9eb` sent six HYPE, PURR and HFUN transfers to `0c170aa3` worth $2,989,486.86 at the recorded inbound prices. All six appear in both account histories. Within 49–365 seconds of each one, the recipient sent exactly the same token quantity to `156fdf14`. An earlier 1.1 USDC credit came from another address. The project incident log already described the forwarding route. The [13 retained observations](../tests/fixtures/rotation/hypercore_sweeps.json) reproduce it independently of that label. The public account role was `user`. The [HYPE system address](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/hyperevm/hypercore-less-than-greater-than-hyperevm-transfers) in the sender's earlier history is infrastructure.

In an isolated one-anchor replay, the single unmatched credit defeated the original all-payments rule. The trace engine recorded the recipient as quiet, attributed the whole inflow and queued a new reach. With the same input, the [new check](../src/trace/patterns.py) recorded six paired forwards, stopped propagation and produced no new reach or deposit vote. It shows both transaction references and the unmatched credit on Trace. A separate spend reopens the question on refresh. The strict deposit rule remains unchanged.

The additional rule requires at least three uniquely paired whole-quantity transfers to one destination within ten minutes each, two material payments, and only positive unmatched USDC totalling less than $100. These are conservative review thresholds. The other 1,712 non-anchor ledger buckets in the checkout produced one strict result and zero additional flags. That test has no independent ownership labels. Automated treasury consolidation can look similar, and a forwarder changing assets or splitting payments can escape detection.

## Reproduction and limits

Use a checkout with the historical Git objects. From PowerShell at the repository root, the following commands use local data and fixtures. No keys or notifications are required. The graph step previously used about 1 GB of temporary disk and 1,252 seconds while other tests ran. Keep it separate so later analyses can reuse that result.

```powershell
$py = '.\.venv\Scripts\python.exe'
$dir = 'data/.local/replay'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
& $py scripts/replay_counterparties.py --compare-current-tokens --receipts tests/fixtures/rotation/ethereum_payments.json | Set-Content -Encoding utf8 "$dir/graph.json"
& $py scripts/replay_behaviour_review.py --all-cuts --counterparties "$dir/graph.json" | Set-Content -Encoding utf8 "$dir/style.json"
& $py scripts/replay_venue_relays.py --counterparties "$dir/graph.json" --behaviour "$dir/style.json" | Set-Content -Encoding utf8 "$dir/joint.json"
& $py scripts/audit_provenance.py
& $py scripts/audit_movements.py
& $py -m pytest -q tests/test_anchor_payouts.py tests/test_forwarding_review.py
& $py scripts/replay_provenance_queue.py
& $py scripts/replay_wallet_discovery.py --details --schedule-trials 500
```

The raw provenance audit reads the local shards and will change with a refreshed checkout. The replay cutoffs are fixed. Changing today's dated operator decisions changes the comparison set. Use the ledger windows, hashes and retained event indices to challenge each positive finding.

This workspace also holds the isolated public observations in the ignored directory `data/.local/ezekiel-review`. With that export present, run `& $py scripts/audit_anchor_payouts.py data/.local/ezekiel-review` to compare the 16 ledger reads to the stored payout index, receipts and block logs. The command makes no network calls. A zero RPC log timestamp needs a separately matched block number and hash. The two included fixture samples exercise legacy and modern payouts without requiring the full export.

Public capacity is a constraint. [Hyperliquid's weights](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits) depend on methods and returned rows. [Etherscan's change log](https://docs.etherscan.io/changelog) documents a shared free pool on Arbitrum from Nov 1 and a paid tier for most HyperEVM community requests from Dec 1. No additional paid provider is enabled. Before a provider upgrade, count failed windows by distinct episode and price the exact missing blocks, historical receipts and execution traces.

For a new model or rule, freeze the next period before examining outcomes, retain blinded controls, and compare at the same review and provider budgets. Separate rank, time to first evidence, time to a usable lead, payment verification, and independently adjudicated control. [Linkage quality guidance](https://www.gov.uk/government/publications/joined-up-data-in-government-the-future-of-data-linking-methods/quality-assessment-in-data-linkage) explains why acceptance rates alone are inadequate. [Temporal fingerprints](https://arxiv.org/abs/2407.04350) motivate a comparison within the same client and market regime. Their reported performance does not transfer to these accounts.
