# Discovering Hyperliquid accounts through protocol roles

The [identity job](../scripts/check_identity.py) follows the public relationships a candidate names. In the saved December 9 data, 458 subaccounts named 154 masters. Of those child relationships, 373 were absent from the separate `subAccounts` enumeration. All 85 overlapping pairs agreed. The roster lacked 76 masters. Those totals include old observations, excluded accounts and unrelated traders.

## What to review

Inspect `data/identity/latest.json` after the next trace job. The new `role_review.rows` section gives the child account, master or authorising account, observation time, source and any matching enumeration. The first 1,000 rows are displayed with counts of omitted rows. The scheduler uses the full set. The [Info API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) reports current state. The observation time dates the read. This API supplies no creation transaction for these roles.

- A roster child or a newly reviewed trading or payment lead can introduce a parent. The review excludes configured anchors, known services, infrastructure, excluded addresses and negative rulings. It separates stale, conflicting and unreadable evidence. Parents do not inherit the child's scores or become search anchors.
- A fresh role naming a parent can request one follow-up slot per cycle within the existing 15-address limit. The next read checks that account's own role. Activity checks follow as capacity permits. Compare the master's `subAccounts` enumeration, dated actions and funding before drawing further conclusions. The absence of a child from another job's partial enumeration is inconclusive.
- A master can operate multiple [subaccounts](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/sub-accounts). An [API wallet](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets) is a signing address that can expire or be replaced. A delegated service is an alternative explanation for agent reuse. The separate anchor alerts now explain those limits. A [multisig](https://hyperliquid.gitbook.io/hyperliquid-docs/hypercore/multi-sig) also requires checking the threshold.
- A completed [staking link](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees#staking-linking) gives the staking user control over the trading account. The old parser expected both addresses. The documented [userFees response](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint#query-a-users-fees) gives the other address and the queried role. The [SDK schema change](https://github.com/nktkas/hyperliquid/pull/181) also distinguishes a pending request. The parser binds the missing side to the query, rejects contradictory addresses and ignores a pending request. This correction was tested on synthetic responses. No positive case was present in the saved identity snapshot.

## Polling and failure behaviour

The job can prioritise one fresh investigation and one newly named parent within the existing 15 slots. See `investigation_queue` for the ranking time, evidence, due state and priority request. The queue accepts recent tape evidence and measured, receipt-checked payments. When both methods name a wallet it goes first. A recent order can reopen a missing role recorded before that order. A provider error retains its retry delay. Both input reports expire for dispatch after 24 hours and the trading evidence itself must also be within 24 hours. The roster stays unchanged.

At 15 additional role reads per 30 minutes, uninterrupted polling allows 5,040 non-anchor reads per week. The observed queue already exceeded this. A fixed prefix could revisit the same addresses while others waited indefinitely.

The job now reserves three slots for current priorities, six for unseen addresses in admission order and six for the oldest attempts. Spare slots are reused. The first-read queue survives between runs in `pending_first_reads`. A successful read is due after seven days and a failed role after six hours. These are eligibility delays. Capacity, failed requests and missed schedules can lengthen them.

Hyperliquid [documents a shared IP limit](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits) of 1,200 weight per minute and a cost of 60 for `userRole`. Budgeting 20 each for the other four calls, including the undocumented `webData2`, makes 31 full probes cost an estimated 4,340 units. This exceeds the three-minute step budget. The job now paces at 1,080 per minute for 150 seconds, up to about 2,700 units. With 16 anchors and 15 candidates it requests roles first, leaving room for up to ten full profiles under ideal conditions. The target has first claim, other anchors rotate, and pending outside profiles compete by age. Profile information can therefore lag behind role information. Other jobs on the same IP can still cause throttling.

Use `coverage` for attempted and deferred counts, remaining eligible work, calls, nominal weight and stop reason. A failed request preserves last good fields with an error flag. Check `role_checked_at`, `role_attempted_at`, `profile_observed_at` for each endpoint and `profile_errors`. The legacy `checked_at` records the last complete profile. A role-only row can lack a profile. Only an explicit successful `missing` role means that the venue reports no account.

## Offline comparison

Run from the repository root. These commands use local data and mocked responses.

```powershell
.\.venv\Scripts\python.exe scripts/replay_role_discovery.py
.\.venv\Scripts\python.exe -m pytest tests/test_role_discovery.py tests/test_check_identity.py tests/test_hl_identity.py -q
```

The [replay](../scripts/replay_role_discovery.py) combines the working configuration, which contains later operator decisions, with December 9 snapshots through 18:29 UTC. Of 6,244 eligible addresses, 2,375 were unseen and 2,827 existing reads were due. After filtering, the review showed 19 observed relationships, 257 stale and 14 distinct parents due for follow-up. These figures measure coverage. They do not identify any new trader wallets.

| Simulated interval | Fixed prefix, first reads | Rotating, first reads | Fixed prefix, distinct addresses | Rotating, distinct addresses |
|---|---:|---:|---:|---:|
| 1 day | 38 | 288 | 720 | 720 |
| 7 days | 1,785 | 2,016 | 5,040 | 5,040 |
| 14 days | 1,785 | 2,375 | 5,055 | 6,244 |

The simulation freezes the same queue for both policies. It advances only successful role timestamps every 30 minutes. It assumes full uptime, no new arrivals, no parent expansion and all 15 slots completing each time. In week one the rotating policy reaches 231 more unseen addresses at the expense of 231 overdue revisits. The comparison measures neither ownership accuracy nor live detection latency. Track actual backlog, profile ages and failed reads after deployment.
