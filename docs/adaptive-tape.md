# Finding a trader after order sizes change

The live market filter originally used a single repeated size per coin across all stored history. A coin fell out when no size accounted for at least 80% of orders. A trader working several campaigns at different sizes can therefore remove a market from surveillance by continuing to trade it. In the local archive the target bought DOGE in runs of 8,000 units on Nov 14, then 6,000 on Nov 25.

## What to inspect

The [scheduled tape collector](../scripts/collect_tape.py) requests up to eight more markets from the same SQD feed. The [selector](../src/adaptive_tape.py) counts taker orders over the preceding 120 days and keeps markets with at least 15 orders outside the lifetime size table, most recently traded first. These limits reuse the existing cadence horizon and minimum program length. Eight is a resource limit. A market can qualify even when other coins interleave with every order and fragment an apparent run.

The new list at `data/tape/adaptive_review.json` retains the newest qualifying run per wallet, newest 100 wallets first. It appears after a successful SQD collection. The existing collector also records a summary in `data/tape/latest.json` under `adaptive_review`. Read the two files together. A fresh lead can request an independent [role check](role-discovery.md) within the existing budget.

* Inspect the wallet, coin, direction, repeated size and first and last order IDs, hashes and millisecond timestamps. The evidence indicates similar execution. A common client or independent bot could generate it. Check the order history, agent permissions and money trail independently.
* The screen groups each wallet's orders separately by coin and side and breaks on gaps over 30 seconds. It requires at least 50 positive gaps shorter than ten seconds, a 25th percentile and median within 0.10 and 0.40 seconds of the prior target, and the [existing regularity and repeated-size tests](../src/execution_program.py). An exact match to the lifetime size goes through the existing search. Very short runs, native TWAPs, unidentifiable orders and missing cadence references abstain.
* `measured` counts runs with comparable cadence. `matches` counts matching runs before the per-wallet limit. Inspect `target_cadence`, `unusable_orders`, `unread_markets`, `deferred_markets`, `extra_orders`, feed bytes, completion and block lag. A stale signature or delayed cursor can leave part of the intended market set unread. The actual review reference predates the first observed taker window's UTC day. The websocket fallback lacks order IDs and skips this review.
* No review result gets a registry vote, alert, configuration change or automatic attribution. Configured anchors, exclusions, service addresses and explicit positive or negative casebook rulings leave the review list. Extra markets stay outside the original census, newcomer alert and co-firing streams. The shared order reconstruction fix affects all SQD consumers.

## Why order identity matters

[Hyperliquid's exchange API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint) accepts batches. [Its Info API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) shows zero transaction hashes for native TWAP slices and identifies `@107` as spot. [SQD's schema example](https://sqd.dev/learn/hyperliquid-liquidations-data/) lists both `oid` and `twapId`. The provider also documents a limitation in identifying forced exits. A taker close alone does not establish voluntary execution.

The [SQD reader](../src/fills_feed.py) now requests both fields. It combines crossing fills by account, coin, side and order ID. It removes duplicate trade records using account plus the [exchange's time, coin and trade ID tuple](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions). Older data can fall back to a nonzero hash. Hash grouping on the websocket remains approximate. The review requires an order ID and nonzero hash and rejects native TWAPs. In a synthetic batch and slice test, two zero-hash orders and two sharing a nonzero hash remain four orders. A repeated fill counts once.

## Offline replay

From the repository root, run the [replay](../scripts/replay_adaptive_tape.py) against local target fills.

```powershell
.\.venv\Scripts\python.exe scripts/replay_adaptive_tape.py --details --venue-control --start 2026-10-01 --end 2026-12-05
.\.venv\Scripts\python.exe -m pytest -q tests/test_adaptive_tape.py tests/test_fills_feed.py tests/test_collect_tape_feed.py
```

Each UTC day's selector and reference use only earlier trading days. Hide the target's address and run the held-out trades through the original exact-size filter and the expanded search. The end date is exclusive.

| Event-time control, 12 active days | Original | Expanded |
|---|---:|---:|
| Taker orders on selected markets, out of 3,757 | 647 (17.2%) | 3,359 (89.4%) |
| Days with at least one match, out of 12 | 3 | 4 |

One additional day supplied the gain across four 20-minute window alignments shifted by 0, 5, 10 and 15 minutes. In aligned windows on Nov 25 the DOGE run from order 615819834838 to 615833442892 qualified. The simulated window ended 2,110 seconds after the day's first order. Real collector lag is unmeasured. The first 340 orders on an unseen `xyz:MU` market on Oct 12 stayed outside the selector. All four simulations found zero additional timing matches when order intervals were halved within each window. An unrelated client reproducing the same timing and sizes can pass by construction.

This is an exploratory self-retrieval test. The local history informed the design. Event time cannot show which files the live collector had at each historical instant. Neither address ownership nor population false positives, precision, recall or live delivery are established. A separate earlier [client census](../data/execution_program/cadence_census.json) already measured two in-band wallets among 104 measurable accounts. It used a different comparison and cannot calibrate the new rule. Capture prospective counts by market and match candidates against similarly active bots before considering any promotion.

The replay took roughly 7–10 seconds locally with no network reads. Live processing keeps the existing 40-request limit and 60-minute block range per run. The 120 MB stream budget is checked between responses and a final page can exceed it. Extra coins and fields can increase payloads and lag. The collector saves reports before advancing its cursor. The writes are atomic per file, so a crash between writes can still replay part of an earlier census. The review list deduplicates by wallet. No live job or paid provider was used to measure these results.

## Independent feed check on December 27

A separate keyless [SQD](https://portal.sqd.dev/datasets/hyperliquid-fills/head) read of 600 recent blocks returned 260 fills with integer order IDs. Nineteen carried a TWAP ID. The reader reconstructed 89 crossing orders. Three successful historical requests then supplied the controls below with the same fields. The table counts events after trimming the surrounding blocks to each 20-minute UTC window on Nov 25.

| Start | Blocks requested, inclusive | Scope | Fills | Taker orders | Distinct takers | Other measurable runs | Other matches |
|---|---|---|---:|---:|---:|---:|---:|
| 03:00 | 1233767589–1233789589 | 52 selected markets | 81,098 | 23,008 | 2,771 | 11 | 0 |
| 03:20 | 1233786577–1233804420 | DOGE only | 1,772 | 756 | 46 | 0 | 0 |
| 03:40 | 1233803100–1233821040 | 52 selected markets | 46,946 | 14,296 | 1,578 | 11 | 0 |

The target was measurable in all three windows and matched only in the middle. Its 659 DOGE orders had gap quartiles p25 1.696 s and p50 1.802 s. The prior profile gave 1.611 s and 1.740 s. The result survived using the public feed's order IDs and sizes. The window was chosen because of the known size change. Other takers have no independent labels, and only 22 other runs were measurable. The absence of other matches in this small sample gives no population error rate.

The [compressed fixture](../tests/fixtures/rotation/cadence_control.json.gz) retains the earlier reference and all wallet, market and side streams with at least 51 reconstructed taker orders, before any timing or repeated-size filter. Shorter streams cannot supply 50 gaps. It retains subject order IDs and hashes, substitutes wallet keys and other participants' order identifiers, and records whether TWAP IDs were present. The replay recomputes program outcomes. Counts of raw fills, takers and bytes are stored measurements. The three successful responses totalled 43,450,132 characters including padding around the time windows.

Several wider central queries and two of four smaller market groups returned incomplete results with HTTP 529. No partial sample is counted as full coverage. The retry path also had an inclusive endpoint error. A synthetic 1,501-block refusal used to repeat 60 times. With one retry allowed, the fixed path asks for 1,501 once and 1,500 twice, honours the wait and leaves the cursor unchanged. The report counts all `refusals` separately from `overloads` at the smallest range.
