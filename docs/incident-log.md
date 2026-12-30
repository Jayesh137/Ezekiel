# Ezekiel — incident log

The dated record of findings, fixes, measurements and retractions, moved
verbatim out of `CLAUDE.md` on 2026-09-28 (it had pushed that file past the
context-file size limit). `CLAUDE.md` keeps the standing state and the rule
each incident taught; this file keeps the evidence. Append new write-ups here.
Claims below are as of their dates — later entries correct earlier ones, and
the roster, not this file, is the authority on any wallet's tier.

---

**Where his money actually goes (decoded 2026-09-10, not inferred):** $66.5M
"to infrastructure" at the CCTP extension was him depositing into his own HL
account through Circle (the hook data names him); $22.75M went to a Solana
wallet of his (`2xm4bb8K…`); $10M by CCTP and $320M through Socket went to
himself on other chains; $152.6M sits in Aave on Arbitrum and he also uses
Pendle, Morpho and Paraswap. **He does DeFi**, so the approval-fingerprint
rejection below rested on a false premise and is reopened. The genuine shared
exchange deposit address is `0x8570c2ae…` (an EOA forwarding 100% to Binance),
shared with `0xf078969e…`, which is a personal wallet two-way with the target
at $135M/$148M and now grades MIGRATION_CANDIDATE; `0x160f6ef9…` sent him
$100.56M and is a person too. Both were INFRASTRUCTURE on fan degree before
whole-chain activity was measured.

**The watch is fed by the ROSTER, not just by hand (2026-09-12).** It read one
address chosen by hand out of 348, and `0xf078969e…` — **CONFIRMED as his at
0.84**, two-way with him at $155M/$135M and sharing his Binance deposit address
— had nothing reading it per-wallet. The close watch is the only instrument
that asks a wallet for its NAMED agents, sub-accounts, withdrawal destinations,
HyperEVM nonce and size against his; leaving a confirmed wallet out of it is
the migration this project exists to catch, happening somewhere nobody looks.
`watched()` now takes the roster and appends every CONFIRMED/PROBABLE wallet
after the operator's list, marked `source: "roster"` — being watched stays a
QUESTION and never leaks into `known_self_wallets`. POSSIBLE is excluded (140
of them, one weak vector each), services are excluded, and the TARGET is
excluded because the collector already reads him and a second writer on
`data/actions/` is a lost update. Capped at **6** to protect the cadence, which
is the watch's whole value: 60-73s for one wallet, ~20-30s each once swept.
Live, this took the watch from 1 wallet to 3.

**Under close watch: `0xdd53c5297309130ab5fe5623dc905752e3342b13`.** It opened
at zero on 2026-08-17, two days into a six-day silence of the target's (his p90
gap is five days), ran $999 → $51.3M in three weeks, and matches his exits on
amount and timing — two independent vectors, so PROBABLE, and deliberately *not*
a `known_self_wallet`: that list is operator ground truth, this is a question
under observation. **Read the roster, not this paragraph, for its tier.** As of
2026-09-12 it grades POSSIBLE on ONE vector: the amount-correlation match is an
older reading outside the current 14-day window, and only the dormancy handoff
(0.4286) is live. PROBABLE is what two agreeing vectors bought when both were
supported; re-asserting it here by hand would fit the tier to the story. Baseline 2026-09-11: role `user`, **$49.87M**, 0 agents, 0
sub-accounts, **0 withdrawals ever**, HyperEVM nonce 0, 24 Arbitrum transactions.
Every dollar it holds came from two addresses and every dollar it sends goes to
the Hyperliquid bridge.

**Correction 2026-09-12: "0 agents" was a missing read, not a fact — and it was
rule 5 in the one place it costs most.** An account holds agents in TWO fields.
`webData2.agentAddress` is the UNNAMED frontend agent; **`extraAgents` is the
NAMED list, which is where an API wallet appears.** `read_wallet` asked the
first plus the explorer's `approveAgent` actions and never the second, so the
watch serialised `"agents": []` while **`agent-2026-08-17`
(`0x1e8695b7261ff0b422ccf46f0ccf093fad308c3a`)** was live to 2026-12-07. The
explorer cannot cover for this: 300 actions, unpageable, so a birth-day
approval on a wallet trading this hard has long rolled out — it is not in
`data/actions/` at all. Net effect: the watch's `new_agent` CHANGE was dead for
named agents on precisely the wallets busy enough to be worth watching, and a
shared agent is the only vector here strong enough to CONFIRM alone.
`scripts/check_watchlist.py` now calls `extraAgents` (reusing
`agent_links.normalise_agents`), `tests/test_check_watchlist.py` covers it —
the script had no tests at all — and the stored record was seeded so a
three-week-old approval is not reported as a transition, the same rule
`changes()` already applies to `vaults_led`, `dexes` and `hyperevm_nonce`.
**When adding a field to a watch, ask which OTHER endpoint answers for it.**

**Nothing compared its size with his, and the hand-comparison that noticed
was wrong (fixed 2026-09-12).** The watch read its value every eleven minutes
and never asked what the TARGET was worth, so the plainest reading of a
migration in progress — capital leaving him and appearing somewhere else —
could only be got by hand-diffing two files. Done that way it said the watched
wallet held **$53.2M against his $24.1M, 2.21x**, and that figure is FALSE: it
summed his perp and `xyz` from `data/account/latest.json` and omitted **$44.7M
of spot USDC**. His account on 2026-09-12 is $17.5M perp + $6.7M `xyz` +
**$44.7M spot USDC = $68.9M**.

Read properly — both sides through one function, live, across every dex plus
spot — the first real reading is **$54,074,595 against $62,536,023, a ratio of
0.86x**, and the check correctly fired nothing. So the wallet has NOT outgrown
him; it is at 0.86x and the band is 1.15x. The vector is a forward tripwire,
not a finding. Its value was proving the hand figure wrong within a minute of
going live.

`snapshot` now carries `target_value` and `size_ratio`, and `changes` reports
`outgrew_target` on the crossing. Three things decided deliberately:

- **Both sides are read by one function** (`check_watchlist.account_value`),
  across the same live dexes plus spot. The stored `data/account/latest.json`
  was the tempting source and is the wrong one: it holds only the CONFIGURED
  dexes and is written by a best-effort cron, so it would divide two different
  quantities and could manufacture a crossing out of a stale file.
- **A band at 1.15x, not parity.** Both are live books — he fell 42% in one day
  on $138M notional while `withdrawable` stayed $0.00, which is the market
  marking him, not money moving. At parity the pair would flap across the line
  on noise like that.
- **An ABSENT previous ratio counts as below the band, not as a first reading
  to skip.** This is the opposite of the `extraAgents` seeding decision: that
  was a three-week-old approval whose transition had already passed, where this
  would be a live state nobody had been told. A repeat after an outage costs one
  alert a day against the 24h cooldown; a missed crossing costs the mission. It
  rates HIGH, not CRITICAL — a size ratio is an inference, not a contact with
  his world. (This was decided expecting the first run to alert at 2.21x. It
  did not, because that number was wrong — the rule stands on its own reasoning,
  not on the case that prompted it.)

Nothing reads `data/watchlist/latest.json` on the dashboard, so the ratio is in
the record and the run log, and reaches the operator through the alert.

**That agent is bot-shaped, and it leans away from him.** Named for the
wallet's own birth day, so approved at funding: API-driven from day one, where
the target signs from the web frontend (unnamed `agentAddress`, 94.6% `Ioc`
manual TWAP slices). `userRole` on it answers `agent → 0xdd53c529…` and nothing
else, so there is **no shared-agent link to the target** today. Weigh it against
the amount/timing match rather than discarding either: he could run a bot on a
second account, and all three earlier correlation leads were bots too and were
style-vetoed.

**Its first CONTACT was an exchange, and that is rule 9 again.** The watch fired
CRITICAL on `0xd7a827fb…` because the roster held it at POSSIBLE — while it
carries **590,836 transactions and 489,454 token transfers on Arbitrum**. Fan
degree never caught it because the cluster used it twice; it is now measured,
cached and graded infrastructure. Two consequences, both built: `transfer_graph`
now spends twelve whole-chain readings a run on the **highest-value unmeasured**
addresses rather than only fan-flagged ones, and the watch measures every
counterparty before alerting — busy is shared infrastructure and never a
contact, unmeasured still alerts, and only his own addresses (target, known
self, a private deposit address) rate CRITICAL; a roster tier is an inference,
so it rates HIGH.

**Then the roster fed the watch and the vector ate itself (fixed 2026-09-12).**
Adding CONFIRMED wallets to the watch — right, and the fix directly above —
pointed the contact vector at wallets whose counterparties **are** his world by
construction. The first run after it landed pushed **39 contact alerts in six
seconds** (29 HIGH, 10 CRITICAL), burying that day's four real CRITICALs: a
six-day silence, a CCTP recipient outside the cluster, a Socket destination
outside the cluster, and an 84% migration candidate. That is the INFO-flood
lesson again — "how an operator learns to swipe the channel away" — arriving
this time at CRITICAL, where it costs most.

Three defects, each independently wrong, measured on the stored record:

- **A contact SETTLES a question, so a settled wallet has nothing to report.**
  `alert_watchlist_contact` says so in its own docstring: the wallet is watched
  because two inferences agreed, and an observed transfer is the third vector
  that decides it. For a wallet already CONFIRMED as his there is no question
  left, and "a known wallet of his touched another known wallet of his" is a
  tautology with a siren on it. `watchlist.contacts_are_news` now gates the
  alert on `settled` — set by `watched()` from `known_self_wallets` and roster
  CONFIRMED. **PROBABLE stays unsettled**: it is still a question, and a contact
  is exactly what would settle it. So is every `config.watch_wallets` entry, per
  the rule that the operator's list is ground truth and the watch is a question.
  All 38 stored contacts came from settled wallets; `0xdd53c529…`, the wallet
  the vector was built for, fired none.
- **A wallet was its own contact.** A watched wallet is itself in `world` —
  usually *why* it is watched — and `contacts()` had no notion of a subject.
  Two of the 38.
- **`roster: POSSIBLE` counted as his world.** 29 of the 38. POSSIBLE is 140
  wallets on one weak vector each, which is precisely why `WATCHED_TIERS`
  already refuses to spend the fast job reading them; treating the same tier as
  evidence on the way back in contradicted that judgement in the same file.
  `check_watchlist.WORLD_TIERS` is now CONFIRMED/PROBABLE, matching it.

Replayed against the live record: **38 alerts → 0**, with the contacts still
written to `data/watchlist/latest.json` (6→3 and 32→4 rows) and still on the
dashboard. Only the buzz stops, which is the policy INFO already follows.

**The frontier was re-walking half the address space, forever (fixed
2026-09-12).** `expanded_ledger` — the memory of which wallets are finished, and
the only thing stopping the walk repeating hop 1 every run — was written as
`sorted(explored)[:max_ledger]`. Sorting a set of COMPLETED WORK and cutting the
tail makes retention alphabetical, so a saturated ledger keeps the lowest
addresses and silently drops everything above them. Live on 2026-09-12 it held
exactly 2,000 entries topping out at `0x7bfa…`, and **all nine wallets expanded
that run sorted above it** — every one discarded, re-queued, and re-swept on the
next run, out of a lookup budget that stops on time and never drains. The
ledger now keeps insertion order and trims from the FRONT, so eviction drops the
work finished longest ago. Replayed on the live file: remembered **0 of 9 → 9 of
9**.

This is the same defect `tests/test_frontier_retention.py` was opened for —
truncating the pending queue by `(depth, address)` — fixed there and left
standing in the second place that truncates. **When a cap trims a collection,
ask what the sort order MEANS**: for a queue it is chase priority, for a ledger
it is age, and in neither is it the address.

The cap moved 2,000 → **20,000** at the same time, because it is not a tuning
knob here: the live explored set was already **2,017**, so the ledger shed work
every run whichever end it dropped. Eviction order decides *which* work is
forgotten; only headroom stops work being forgotten at all. At ~44 bytes an
address inside a 71MB graph file the headroom is free.

**A chain the API plan refuses was re-asked for every wallet, every run (fixed
2026-09-12).** Etherscan's free tier refuses base, optimism and bsc outright,
and CLAUDE.md has said since 2026-09-11 that `unsupported_sources` is "never
retried, always reported". The code reported it and retried it anyway: the
refusal is discovered reactively, per chain, per wallet, with nothing
remembering the answer. Measured on the live sweep — 10 wallets, 373 calls —
**90 of them (24%) went to those three chains and every one came back refused**,
at 3 calls each because a refusal on the first record kind did not stop the
other two. `sweep_wallet` now takes a `plan_refused` map shared across the
wallets of one run and breaks out of the kind loop on a plan refusal, so the
same sweep costs **3 calls instead of 90**. Wired into the frontier, the
backfill and the close watch.

**One slow wallet held the entire walk, and the step then retried it forever
(fixed 2026-09-12).** With the ledger fixed the graph step still failed on its
6-minute cap on every run from 05:05 UTC — 369 seconds against a 150s internal
budget, having printed **nothing at all** between the seed counts and the
timeout. Bisecting by hand ruled out the cheap explanations (frontier setup and
ranking over 155,541 edges is 10.6s; `records_for` averages 1.3s a wallet) and
could go no further, because nothing said where the time went.

So the diagnostic came first: **one line per lookup carrying the wallet, the
depth and the elapsed clock, plus `_phase` around expansion, bytecode
labelling, activity verification and deposit inference** (reporting on
`finally`, because the phase most likely to be killed is the slow one). It
answered on its first run (34680963132): lookups 1-8 took 33.7s at 1.3-7s
each, then lookup 9 — `0x892785f3…` at depth 4 — started and never came back.

The frontier had handed that one wallet every second left in the walk, and
nothing could take it back. **This is the exact case the "an internal
`time_budget_seconds` cannot cover this" rule was written about.** The cost is
not one slow wallet, it is a livelock: the walk stops so the other 195 queued
wallets get nothing; the STEP is killed so the graph is never written; the
frontier therefore never advances past the wallet that hung it; and it is
retried on every run after. The `expanded_ledger` bug again, by another road —
and discovery, the only vector that reaches an address nobody has seen, had
been dead for three hours.

Three bounds, nesting, each cutting a different link:

- **`LOOKUP_SECONDS` = 45s.** `sweep_budget` is built PER LOOKUP from the time
  left to the deadline, not once for the whole walk. Well above the 1.3-7s a
  healthy lookup takes, small enough that three pathological wallets still
  leave the walk time to finish and **persist** — which is what actually
  carries the frontier past them.
- **`timeout=(10, 30)`** on `etherscan_get` and `hl_post`. A scalar is one
  number doing two jobs, and a slice cannot interrupt a request already in
  flight, so this is the only bound on a stalled socket.
- **The graph step 6 → 10 minutes.** A step that fails on every run is not a
  backstop, it is an outage: a killed step writes nothing at all.

**What is pinned is the ORDER, not the numbers** — lookup slice < walk budget <
step timeout — because the three live in three different files and only their
nesting is the invariant.

Live after the fix: the run **succeeds**, `0x892785f3…` costs 46s instead of
the run, **13 lookups instead of 9**, 155 new edges, expansion 152.7s /
labelling 9.2s / activity 10.1s / inference 0.2s, and `expanded_ledger` broke
past its old wall to **2,019 entries** with every wallet expanded that run
remembered.

Two things kept deliberately: it is **per-run and in-memory, never persisted**,
so an upgraded API plan is picked up by the next run with nothing to invalidate
by hand (contrast `expanded_ledger`, which does need clearing); and a skipped
chain still appears in `unsupported_sources` every wallet, carrying the API's
own words — a chain that vanished from the summary would read as "nothing
there", which is rule 5. Only a PLAN refusal short-circuits; a rate limit is
degradation we retry out of, and merging those two once stalled the frontier
for two days.

**The ranking that feeds every bounded budget was sorting on the ADDRESS, and
it starved the leads (fixed 2026-09-12).** Five defects, one cascade, found by
asking why the wallet under close watch carried zero vectors.

It began with a regression. Splitting the candidate pools gave
`run_correlation` a `pools` dict and a rule that a pool not read this run keeps
its stored block — but every file written before the split had no `pools` key
at all, only a flat `matches` list, which IS the bridge pool's answer.
`_stored_pools` found nothing to preserve and overwrote it. Measured on the
stored record: **7-10 matches on every run up to 02:14, then 0 on every run
after 05:58**, with the bridge block absent entirely. Nothing had cleared the
bridge pool; it had stopped being asked and its last answer was gone. The
recovery path was analyze.yml — a daily cron, and the one workflow the local
dispatcher did not drive. The lost reading included a **0.9974** match, a $2.2M
deposit 4.4 hours after a $2.2M exit. It is restored, through the migration
rather than by hand, and `_stored_pools` is keyed on the ABSENCE of a bridge
block rather than the presence of the legacy list — the same rule the alert
shards follow, because the file is rewritten carrying both shapes and the other
keying would fold its own output back in every run.

Then the loss propagated, because **the roster ranks by evidence already found
and four detectors take the top N of that ranking**. `0xdd53c529…` lost its
correlation vector, fell PROBABLE → WATCH, and at WATCH sorted **166th of 180**
— outside the caps of 40 in `check_dormancy`, `check_comovement` and
`check_portfolio_overlap`, and outside the 120 in `check_agents`. The cut-off
was a wallet carrying confidence **0.0311**. So dormancy, the vector added FOR
that wallet and named in its own docstring, had never once scored it; its
agent `0x1e8695b7…` was not in the agent index at all, while
`linked_to_target: {}` read as a measured no. Two vectors became none and the
wallet the operator names by hand became one of 165 strangers.

**A cap on a ranking of evidence-already-found starves the wallets with no
evidence yet — which is the population this project hunts.** A wallet he has
just migrated to is the newest, quietest, least-connected thing on the list:
exactly the shape the ranking puts last. `roster.detector_candidates` now pins
`config.watch_wallets` and `known_self_wallets` ahead of roster order and never
trims them; the cap protects an API budget, and silence about a wallet a human
named is not a saving.

Underneath that, the sort itself was wrong. `confidence` is produced by the
transfer graph alone, so a wallet reached by correlation, dormancy or an
explicit link carries **0.0 by construction** — rule 6 inside the ranking.
Measured live: **124 of 181 non-infrastructure wallets (69%) sat at exactly
0.0, and 75 tied inside POSSIBLE**, so the sort fell through to its last key,
the wallet address. Which leads a bounded budget looked at was being decided by
leading hex digits: the 0.9974 correlation lead survived at #102 against a cap
of 119 because it begins `0x7f`, while the 0.6839 lead sat at #130 and was
cut — holding **33 live named agents in a `chip_oe*` family** that nothing had
ever indexed. `roster.evidence_strength` now ranks on the best score any vector
gives a wallet, with tier and vector COUNT still primary (two agreeing vectors
must outrank one loud one) and the address demoted to a deterministic
last-resort tiebreaker. **The `expanded_ledger` rule, third time: when a cap
trims a collection, ask what the sort order MEANS.** For a chase queue it is
priority, and an address is not one.

Live after the fixes: the leads moved **#102/#130/#81/#166 → #2/#3/#5/#6**, the
agent index went **15 → 49 agents**, `0xdd53c529…` scored a dormancy handoff of
**0.4286** (started 2 days into a 6-day silence) and returned WATCH → POSSIBLE,
and portfolio overlap went from 2 wallets with an open book to 7. The
shared-agent answer is still **no** — `0x1e8695b7…` resolves to `0xdd53c529…`
and nobody else — but it is now a measured no rather than an absent read, which
is the difference rule 5 exists for.

**Two things deliberately NOT done.** The `evidence_strength` maximum is taken
over different scales and is **not a confidence**: it must never be stored as
one or compared against a threshold, only used to order a queue. And the tier
`0xdd53c529…` now holds is **POSSIBLE on one vector, not the PROBABLE this file
claimed** — the amount-correlation match behind that grading is an older
reading outside the current 14-day window. Promoting it back by hand would be
fitting the tier to the story.

**A wallet that LOSES evidence must not look like one that never had any.** The
cascade above was invisible for hours because the roster is rebuilt from
scratch every run — right, so that a change inside one detector cannot silently
move a tier — and a wallet whose evidence lapses is therefore rewritten as
though the evidence never existed. `roster.carry_peak_tier` now records
`peak_tier` and `tier_dropped_from`, counted as `demoted_count` and printed in
the run log. **Recorded, never alerted**: a lost inference is a fact about our
own coverage, not a contact with his world, and grading a wallet INFRASTRUCTURE
is a measurement that outranks an inference rather than a demotion. Rule 5 over
time.

**And the sibling call nobody guarded.** `extraAgents` was checked for a failed
read; the `webData2` call beside it was not. `utils.hl_post` returns `{}` when
its retries are exhausted, `parse_web_data({})` answers `agent_address: None`,
and that is indistinguishable from a wallet that has authorised nobody — so a
timeout silently removed a frontend agent while `unreadable` stayed 0. Observed
during a live run that logged a read timeout on api.hyperliquid.xyz. webData2
is the ONLY endpoint reporting the agent that actually signs orders, and two
accounts driven by one are the same browser session: the CONFIRM-alone vector.
A successful read always carries a document, so an empty payload is only ever a
failure — `agent_links.webdata_is_unreadable` says so and the caller counts it.
**When one call in a pair is guarded, ask what guards the other.**

**The new-dex CRITICAL fired on the dex he has always used (fixed
2026-09-12).** `new_dexes` correctly answers "no news" on a first reading, but
it returns only the DIFF — so `check_new_dex`, computing `known | fresh`, stored
an **empty** baseline and threw the live reading away. The next run read that
empty file as "he trades no dexes" and `xyz` fired `CRITICAL: Target Opened A
Book On A New Dex (xyz)` at 07:28 UTC. A false alarm at the top severity, on
the alarm for a migration inside Hyperliquid — the INFO-flood lesson again,
arriving where it costs most. `live_dexes` is now split out so the caller can
seed what he is actually on; an unreadable account still never overwrites the
stored set.

**analyze.yml and scan.yml are dispatched now.** A daily cron is the most
droppable kind: GitHub delivered a 30-minute cron a median of 198 minutes
apart, and a once-a-day job that gets dropped is gone for a day. analyze.yml is
the ONLY thing that reads the Arbitrum bridge pool, rebuilds the fingerprint
and runs the GCR wallet tripwire. Their dispatch intervals are their own crons
(60 and 1440 minutes), so the two schedulers agree rather than doubling up, and
the existing group-busy check keeps them off a busy `data-commit`.

**The Circle pool is behind and that is a backfill, not a fault.** Measured
across six commits it advances ~2.7 days of feed per run and stood at
2026-08-27 against a 14-day correlation window opening 08-29 — so it
contributes nothing yet and says so, `candidates_considered: 0` under an
explicit `candidate_pool_error`. That is the correct shape: a pool that could
not be read whole has not cleared anyone, it has not looked. **Do not widen
`cctp_time_budget_seconds` to hurry it** — the step timeout, the internal
budget and the pacing are a nested order, and it reaches the present on its own
within a run or two.

**Three alerts about HIM could not buzz at all (fixed 2026-09-12).** The
severity token in a subject is not decoration — it IS the routing key.
`_send_webhooks` and `_github_issue_fallback` both gate on
`ESCALATING_SEVERITIES`, and `_health_bearing` treats an unclassifiable subject
as health-bearing precisely so an alert nobody can read is never assumed
harmless. Put those together and a word outside the vocabulary is the worst of
both: the alert reaches **no channel at all**, falls through to email (which has
never delivered), and then marks the whole system unhealthy for failing.

Three live paths invented their own words:

- **`alert_risk_level`** interpolated `risk.py`'s level straight into the
  subject, so the unified migration-risk alert went out as `ELEVATED`. It fired
  at **08:51 and 09:08**, reached nobody both times, and left `healthy: false`
  with the dashboard announcing ALERTING IS DOWN — while every CRITICAL that day
  arrived on ntfy in seconds. Risk CRITICAL now maps to CRITICAL and ELEVATED to
  HIGH, with the level still named in the subject so nothing is lost.
- **`alert_account_value_drop`** — "Possible Liquidation" — used `WARNING`. Now
  HIGH, not CRITICAL: the cause is an inference, as the 52% "drop" on 2026-09-11
  that was really a perp-to-spot transfer showed.
- **`alert_target_silence`** used `WARNING`. Now HIGH, since
  `alert_target_dormant` is the one calibrated on his own rhythm and already
  rates CRITICAL.

Guarded two ways, because a static reader cannot tell a safe variable from an
unsafe one: every **literal** severity in `alerts.py` must be routable, and
every function feeding an interpolated `{severity}` slot is exercised over its
whole domain. `discovery_severity` and the watch-contact severity were checked
and are fine — the test exists so the next invented word fails in CI rather than
in the field.

**This is the INFO-flood lesson inverted.** There, an alert buzzed when policy
meant it not to; here, three alerts about him could not buzz at all — and both
faults present identically in `data/alerts/latest.json`, as a health flag that
is wrong for a reason of our own making. **Ask `_severity_of`, not "did an alert
fire".**

**A wallet can now ARRIVE above the size band, and nothing reported it (fixed
2026-09-12).** `changes()` returns `[]` with no previous record. That is right
for agents, sub-accounts, dexes and vaults — announcing a three-week-old
approval as a transition is the `extraAgents` seeding mistake — and the size
ratio is the documented exception, because a missed crossing costs the mission
while a duplicate costs one alert a day against the 24h cooldown.

But that exception was written for an absent **field** on a known wallet. Since
the roster began feeding the watch, the absent thing can be the whole **record**:
a wallet promoted to CONFIRMED or PROBABLE arrives already sized, and the early
return skipped the one field meant to survive it. Measured live:
`0x5b5d5120…` was promoted PROBABLE on two independent vectors, entered the
watch on its first read holding **$230,394,643 against his $61,084,699 — 3.77x
against a band of 1.15** — and `changes` was empty. A wallet worth nearly four
times his appearing in his world is the plainest migration shape there is, and
the tripwire built for exactly that said nothing.

A first reading now evaluates the size ratio and nothing else. **The stored 3.77
will not re-fire**, so that particular crossing stays unannounced in the
channels; it is written here instead. **When a rule says "an absent X counts as
below", ask whether X can be absent because the whole RECORD is new.**

**`0x5b5d51203a0f9079f8aeb098a6523a13f298c060` is the roster's first PROBABLE,
and it is worth reading properly.** Two independent vectors: it **shares the
target's original funding source**, and an exit amount re-appears as a deposit
(0.5674 confidence, 249.2h gap, **18 competing deposits** — which is why the
confidence is only middling). It also scores **0.8293 behavioural with no style
veto** and was the top stranger in the 2026-09-10 backtest, but that casts no
vote while the backtest fails, and a high behavioural score on a wallet drawn
FROM the scan's top scorers is close to circular. It holds $230M, runs two named
agents, trades `perp` and `xyz`, has a HyperEVM nonce of 18 and no withdrawal
destinations. It is now under close watch automatically. **No transfer to or
from the target has ever been observed** — the correlation re-linked it across a
gap on amount and timing alone.

**And that last sentence was the whole problem: one lapsing vector deleted the
other (fixed 2026-09-16).** Of the eleven detector files `build_roster` reads,
every vector had its own — correlation from `correlations/`, shared agent from
`agent_links/`, dormancy from `dormancy/`, HL-native from `hl_transfers/`,
behavioural from `candidates/`, an explicit link from `identity/`. **Linkage
alone had none.** It was readable only off `transfer_graph/nodes[].evidence`,
so a wallet the BFS did not reach could not carry it however true it was.

This wallet reached the target at depth 1 through an inferred **correlation
edge and nothing else**. When its amount-correlation decayed — 0.6346, 0.634,
0.5513, then below `min_confidence` and gone at **2026-09-15 06:31** — the edge
went with it, the wallet stopped being reachable, the node vanished, and the
roster lost `linkage` AND `transfer` in the same run as `correlation`:
**PROBABLE → WATCH with zero vectors**, and out of the close watch, which takes
only CONFIRMED/PROBABLE. A $230M wallet stopped being watched and nothing said
why.

The shared funder had not changed and has not changed since. Both it and the
target were first funded by **`0xf92402bb…`**, and `data/labels/first_funders.json`
still says so. **A permanent fact was being stored in a volatile container.**

That inverts the roster's premise. Tiers reward INDEPENDENT vectors agreeing,
and `_read`'s own docstring says "the point of five vectors is that four still
say something" — but here one detector lapsing silently deleted another
detector's finding. **Two vectors that can fail together were never two
vectors.** `roster.linkage_from_first_funders` now reads the funder cache
directly, with an unresolved funder refusing to match (rule 5 — otherwise every
wallet with an unresolved funder matches the target on `None == None`) and an
excluded/service funder linking nobody (rule 9 — a Binance hot wallet would
hand the vector to everyone it ever paid).

Live: **four** wallets share that funder and regain linkage; the roster goes
348 → 349, POSSIBLE 126 → 130, WATCH 47 → 44. `0x498216a2…` was not in the
roster at all and is now surfaced by linkage alone.

**RETRACTED the same evening: that funder is an exchange hot wallet.**
`0xf92402bb…` has **2,282,986 transactions on Arbitrum** — nobody had measured
it, and "excluded" meant only the hand-kept config lists. The container fix
above stands; the fact it protected was never evidence. See "The first
PROBABLEs after the backtest passed were all false" below.

Two outcomes worth stating separately. `0x5b5d5120…` returns WATCH →
**POSSIBLE, not PROBABLE** — its correlation genuinely lapsed, and restoring
the tier by hand would be fitting the tier to the story, the same refusal this
file already records for `0xdd53c529…`. And once the behavioural vector votes
again, **`0x12e16e3dc4a4fb3c802be62105f15783eb95f92a` becomes PROBABLE on two
genuinely independent vectors** — behavioural 0.702 with no style veto, plus
the shared funder — and enters the close watch automatically. It was the top
candidate feeding `risk.py` once the target was removed from that list.
**RETRACTED: neither vector was real.** The 0.702 is a single scan from
2026-06-30 under a scorer the backtest never validated, and the funder is an
exchange hot wallet. It is WATCH with no vectors. Details below.

**When a detector's finding is only reachable through ANOTHER detector's
output, the two are one vector wearing two names.** Ask what file a vector
would be read from if every other detector were switched off.

**The stored graph outgrew GitHub, so every trace run lost its work (fixed
2026-09-12).** `data/transfer_graph/latest.json` reached **107 MB against a hard
limit of 100 MiB**, and from **09:27 UTC every "Trace Fund Flows" run computed
the graph and then had its push declined by the pre-receive hook** — failing the
whole job — **12 consecutive runs over six hours**, the last success at
08:52. Discovery is the only vector that reaches an
address nobody has seen, and it had stopped being able to save anything.

Note the units: the limit is 100 **MiB** = 104.86 MB. The version sitting on
origin was 104.23 MB — 99.4 MiB, under by a hair — so the file had only just
crossed, and the failure looked sudden while the cause had been building for
weeks.

**81.4 MB of it was `edges`: 212,457 of them, one node alone carrying 44,196
`edge_ids`.** Nothing reads that array back. `collect_known_edges()` rebuilds
every edge from `data/transfers/` on each run, and `annotate_changes`,
`select_alerts`, `advance_alert_state` and `migrate_graph` never touch it. Its
only consumers are the alert body — the earliest **15** of a node's edges, taken
from the IN-MEMORY graph before the save — and the dashboard, which sorts a
node's edges newest-first and shows **40**. The file was carrying 212,457 edges
to serve a maximum of 40.

`trim_edges_for_storage` keeps the **200 most recent per node**, applied at the
SAVE only so `fire_alerts` still reads everything: **107.23 MB → 8.43 MB**, with
`expanded_ledger` (2,037) and `frontier_queue` (176) — the state the next run
depends on — untouched.

**`edge_count`, `node.totals.edge_count` and `node.edge_ids` are deliberately
NOT trimmed.** How many transfers were observed is a fact; which details we kept
is a storage decision. A truncated list that reads as complete would understate
a wallet's activity, and that is the direction that loses a migration — rule 5,
pointed the expensive way. The file declares
`edges_truncated`/`edges_per_node_cap`/`edges_stored`, and the dashboard now
takes its count from `totals` and says when it is showing only the most recent
held on file.

**The substrate is compacted (2026-09-16).** `data/transfers/` was **416 MB
in the seven days since 2026-09-09**, nothing pruned it, and
`ethereum/2026-09-10.json` stood at **76.69 MB against GitHub's 100 MiB hard
blob limit** — 27 MiB of headroom on a store growing ~59 MB a day. A file over
that line is refused by the pre-receive hook, which fails the push AFTER the
run has done its work; that is the failure that cost twelve consecutive trace
runs when the graph file crossed it on 09-12.

Sealed days now roll to `<date>.jsonl.gz` **in place**. Live: **416.1 MB →
68.4 MB in 28.4s**, 21 days, 563,304 records, 0 unreadable, and the five
wallets checked before and after return **byte-identical** records through
`records_by_wallet`.

Three decisions worth keeping:

- **In place, not an `archive/` subdirectory** like the snapshot roller. Sealed
  days are still AMENDED: `quarantine_impostor_tokens` marks newly-found
  counterfeit contracts as spam on old records (rule 2) and `reprice` fills in
  prices it could not resolve at sweep time. An archive out of the way would
  have silently removed both abilities.
- **A day holding BOTH encodings reads from the `.json`.** That pair is the
  crash window between writing the archive and deleting the original, and the
  original is authoritative. Reading both doubles every record in the day — and
  amount matching is the correlator's whole basis, so a duplicated exit is one
  that can be matched twice, against a deposit with no real exit behind it.
- **`decode_records` raises where `read_records` returns `[]`.** The rewriters
  need the distinction: reprice says it in its own comment — "a file we cannot
  read is not a file we may rewrite" — and reports the path in
  `files_unreadable`. A corrupt archive decoding to `[]` would look like an
  empty day, be skipped silently, and vanish from the count that exists to say
  we are blind. Rule 5, deciding whether a file gets rewritten.

**The reader that nearly got missed is the whole lesson.** Four readers glob
the substrate directly and were easy to find. The fifth, `collect_known_edges`
— **the function that rebuilds the ENTIRE graph** — reached it through
`utils.load_all_records`, a generic dated-file reader whose `*.json` glob makes
no mention of transfers anywhere. Measured live the moment compaction landed:
a chain directory of seven sealed days plus today returned **26,001 records
instead of ~300,000**, with no error raised anywhere. The graph would have been
rebuilt from one day of history and reported itself healthy — an absence
wearing the clothes of an answer, which is rule 5 again at the largest possible
scale. It is now read through `substrate_files`; `record_key` returns None for
a chain directory, so `load_all_records` was deduping nothing there and the
swap loses no behaviour.

**When you change a storage format, grep for the readers that do not name the
store.** The ones that say `transfers` are the easy half.

No workflow change was needed: `compact_data.py --apply` already runs in
analyze.yml and `git add data/` stages deletions (verified: 21 deletions and 21
additions). **The next file to watch is `data/transfers_spam/latest.json` at
38.4 MB**, now the largest single file in the repo.

**The quarantine ledger was the largest file in the repo, and nothing read it
(fixed 2026-09-16).** `data/transfers_spam/latest.json` held **130,099 address
entries covering 611,811 suppressed records at 38.9 MB**, growing ~5 MB a day —
about **thirteen days from the 100 MiB blob limit**. It is also rewritten WHOLE
on every run, 200 commits so far, so each run added another ~38 MB blob. Read
by nothing: not `src/`, not `scripts/`, not the dashboard, not
`data/index.json`. The transfer-graph edges again — 212,457 carried to serve a
maximum of 40 — in the file that replaced it at the top of the list.

**61.5% of the entries had been seen exactly once** and the top 1,000 covered
54.4% of all suppressions, so the tail paid for itself in nothing. Capped at
the **2,000 loudest**, which is also the right axis for the file's one human
purpose, stated in `spam.rollup`: a legitimate token the registry does not know
yet should stay visible so it can be added to `assets.py` — and such a token is
one that keeps turning up. Live: **38.86 MB → 0.61 MB, 63.7x**, with
`suppressed_total` and every per-reason figure identical before and after.

**The number that had to change shape first.** `suppressed_total` was
`sum(e["count"] for e in merged)` — a sum over the STORED list, correct only
while the list was complete. Trimming it as written would have silently shrunk
the count of what we threw away, so the ledger of our own blindness would have
started under-reporting **at the moment it started saving space**. It is a
persisted running total now, with per-reason totals beside it, both seeded from
the legacy file with no recount needed: the old sum WAS the running total,
because it summed a complete list.

**And one figure is deliberately absent: the number of distinct addresses ever
seen.** Once an entry is evicted a re-sighting cannot be told from a first
sighting, so it cannot be maintained exactly. Rule 5 cuts both ways — a number
that cannot be exact is left out rather than published as fact. `entries_stored`,
`entries_cap` and `entries_truncated` are declared instead, the same way the
graph declares `edges_truncated`.

**Ask what an aggregate is a sum OVER before capping the thing it sums.** A
total computed from the collection you are about to trim is not a total any
more, and it will not complain.


**Real money was being quarantined, and it had been since 2024 (fixed
2026-09-16).** Reading the ledger above answered the question it exists for.
Quarantined records **never reach `data/transfers/` and the cursor advances
past them**, so every one of these is a permanently lost edge.

**Two independent defects, both found in one file.**

**1. Pricing decided by TICKER, so genuine tokens were called noise.**
`value_usd` matched `symbol` against 25 entries (14 `STABLES`, 11 `MAJORS`);
anything else returned `(None, "unpriced")`, which `classify_spam` turns into
`unpriced_token`. **332,636 records went that way, and 61.2% are three
contracts verified on Blockscout as genuine**: Tether USDT0 (4,352,450
holders), Axelar Bridged USDC, Aave v3 USDC — **33.2% of all 613,578
suppressions**. Only 5.2% of the bucket carries an advertising-shaped symbol,
which is the actual junk.

**The largest single case is one character.** Etherscan returns Tether's symbol
as **`USD₮0` — U+20AE, TUGRIK SIGN**, not ASCII `T`. The registry entry `USDT0`
is CORRECT and `.upper()` does not fold `₮`, so **97,662 records of real Tether
were dropped by a glyph.** `normalise_symbol` now folds NFKC plus a homoglyph
map that is extended **only as cases are measured** — a speculative fold maps a
forgery onto a genuine ticker, which is rule 2 pointed the expensive way.

Rule 2 had only ever been enforced in the REJECTING direction: `is_impostor`
uses `token_contracts.json` to refuse a token wearing a known ticker from the
wrong contract. Nothing used it to ACCEPT a genuine contract reporting an
unexpected ticker — and Aave's aToken calls itself `aArbUSDCn`, which no ticker
registry could ever carry. `canonical_symbol` and `load_par_contracts` are that
missing direction.

**Par is keyed on the CONTRACT, and the first attempt got this wrong.** Adding
`AXLUSDC`/`AUSDC`/`GHO`/`PYUSD` to `STABLES` passed every test and was caught
only by replaying the fix against the live ledger: a counterfeit `GHO` at
`0x7dff7269…` priced at par, because a ticker in `STABLES` prices **any**
contract reporting it on **any** chain with no registry row. That is rule 2's
own $3.07B failure mode, reintroduced by the fix for rule 2's opposite
direction. Par now attaches to a contract carrying `"par": true` in the
registry, verified on-chain per row, and `STABLES` was left alone.

Replayed against the live ledger: **204,563 of 332,636 records (61.5%) would
now be kept**, and the counterfeit GHO is not among them.

**2. The classifier convicted the TARGET himself.** The ledger held
`address: 0x45d26f28…, reason: lookalike, mimics: 0x45d2e417…, asset: USDC`,
token `0xaf88d065…` — **the canonical Arbitrum USDC named in our own
config.json** — **796 records, 2024-06-13 to 2026-08**.

**Correction, measured after the fix: those 796 were almost certainly NOT
lost, and the first write-up here said they were.** `forged_side` has always
protected the SWEPT wallet, so the target was never convicted in his own
sweep — only in sweeps of third wallets, where he is a counterparty. But a
transfer involving him is fetched by HIS sweep too, which stores it. The
quarantined copy was the third-party duplicate. Verified after a full
`--reset` re-read of the cluster: his USDC went 1,444 → 1,489, not 1,444 →
2,240, and his ledger entry still reads exactly 796 with nothing added.

The defect is real and the fix stands — a local per-sweep count must not
settle a global question of identity, and the ledger now correctly records
the TWIN as mimicking the target rather than the reverse. But the population
it actually costs is **a counterparty that is never swept in its own right**,
which is most of the frontier, not the cluster. **Do not quote the 796 as lost
records.** On Arbitrum he has 688
transactions and 9,625 token transfers against the twin's 59 and 698: he is
14x the more active address, and the twin is the poisoner.

`is_lookalike` ranks by volume **inside one sweep's `counterparty_volume`** — a
local count answering a global question about identity, which is rule 9 in a
different file, and `chain/activity.py` exists to answer it whole-chain.
`forged_side` already refused to convict the SWEPT wallet and says why at
length; but when a third wallet is swept the target is merely a counterparty
and becomes eligible again. `spam.ground_truth_addresses` now makes
`config.target_wallet` and `known_self_wallets` immune, threaded through all
four `sweep_wallet` call sites.

**Ground truth is CONFIG only, never a roster tier** — a tier is measurement,
and letting one detector's inference silence another is the coupling the
linkage fix was about. And the immunity is **one-sided**: it stops a protected
address being called the forgery and still catches whatever forges it, because
these are precisely the addresses worth poisoning.

**Neither fix recovers what was lost.** The records are gone and the cursors
advanced past them, so this is forward-looking only. Recovering the ~204,000
records and the 796 needs a re-sweep with `--reset` on the affected chains, or
a targeted backfill of the cluster — an API-budget decision for the operator,
deliberately **not** taken here.

**The recovery re-sweep, and what it actually bought (2026-09-16).**
`substrate-backfill.yml` dispatched with `full_reset=true` — the instrument
already existed, so no new code. It reset cursors for the 2 cluster wallets,
swept 6 chains, and cost **51 API calls in 2.5 minutes**, not the hour budgeted.

Measured against a baseline taken before it ran:

| wallet | records | counterparties | new assets |
|---|---|---|---|
| target `0x45d26f28…` | 1,490 → **1,623** | 53 → **54** | aArbUSDCn 82, GHO 2, PYUSD 3 |
| `0x1419e75…` | 114 → **205** | 37 → **38** | aArbUSDCn 34, GHO 12 |

**224 records and 2 previously unseen counterparties**, every one of them a
token the contract-pricing fix admitted. Real, and an order of magnitude below
what the ledger headline suggested.

**The headline numbers were never the cluster's.** USDT0's 97,662 and
axlUSDC's 72,667 are totals across **every wallet ever swept** — 208 and
growing — so a cluster re-sweep could not have recovered them and it was wrong
to imply otherwise. Recovering those means re-sweeping the frontier, which is
a different and much larger spend.

**Two bounds worth knowing before the next one.** `watch.yml` sits in its own
concurrency group, so the fastest tripwire keeps running through a backfill;
only collect/trace/scan queue, which is inside GitHub's measured 198-minute
cron variance. And the run's FIRST push attempt failed — the retry loop
settled it, and the commit landed, but a `gh run view` of the last fifteen
commits did not show it because automated commits had already stacked on top.
**Check `merge-base --is-ancestor`, not a log window.**

**"We could not price it" no longer means "destroy it" (2026-09-16, operator
decision).** Quarantining `unpriced_token` was rule 6 at the wrong end of the
pipe: the rule forbids pricing a missing value as 0.0 because zero is invisible
to every threshold, and the same reasoning forbids deleting the record. A
transfer between two addresses is an observed edge whether or not we know what
it was worth, and discovery — the only vector that reaches an address nobody
has seen — runs on edges, not on dollars.

**The decision is made on `value_basis`, never on the absence of a number.**
Three states used to collapse into one `amount_usd is None` test and two of
them are real money:

| basis | meaning | now |
|---|---|---|
| `price_unavailable` | a major we could not price today | kept (already was) |
| `unpriced` | a token we do not value at all | **kept** |
| `impostor_token` | PROVEN forgery wearing a ticker | still quarantined |

**That third row is the trap.** The old test covered both "we cannot value it"
and "we have proven it counterfeit", so admitting the first by that test would
have admitted forgeries too — rule 2's $3.07B lesson undone through the door
opened for rule 6.

**Two gates had to move, not one.** `classify_spam` decides what is STORED;
`normalise_transfer_record` independently dropped `amount_usd is None` before
the graph ever saw it, so fixing only the first would have changed nothing
visible. The invariant that made dropping look necessary — "an unpriced token
must never satisfy a value threshold" — is preserved by the value STAYING None:
every consumer reads `or 0`, which is the right reading for a minimum.

**`edge_passes_dust` is the one place `or 0` was wrong.** Dust means MEASURED
and tiny; unknown is a different statement, and collapsing them would have
deleted from the graph exactly what the substrate had just stopped deleting,
one function later.

**Measured, and larger than the change that prompted it.** Edges went
**326,886 → 619,877**, and 203,279 of the 277,208 newcomers are **ETH**. Those
are `price_unavailable` majors that were always STORED and always dropped at
the graph gate — so the graph had been blind to frontier ETH movement all
along. The node budget did not degrade: 299 nodes before and after, all three
key wallets retained, and every one of the 82 nodes that swapped out had **$0
direct flow** with the target. Graph build 42.7s, stored file 16.7 → 22.1 MB.

**The frontier walks unvalued edges too (operator decision, 2026-09-16).**
The two filters diverged for one day — an unvalued edge was a graph edge but
not walkable — on the argument that walking one spends an Etherscan lookup.

**What settled it is that these are permanently unvaluable, not temporarily
so.** 260,006 of the 277,208 unvalued edges are ETH/WETH, and measured against
the price cache **only 641 of them fall on a date we have a price for**: every
ETH miss is dated 2020-07-25 to 2025-09-14, every date inside CoinGecko's free
365-day window is already priced, and there are **zero misses inside it**. So
"wait for a price" was never going to arrive, and refusing to walk them meant
refusing to follow the target's ETH history at all.

**The starvation I expected did not happen, and the reason is worth keeping.**
`_frontier_priority` weights value at 0.45 from `received_usd`, so I expected
ETH-reached wallets to score ~0 and never be walked. They do not, because
`received_usd` is the wallet's WHOLE inbound profile, not the edge that reached
it: a wallet found down an unvalued ETH edge still carries every valued edge it
has. Measured on the live graph — depth-1 candidates 33 → 38, and the best
newcomer ranks **#11 of 38 at priority 0.8109 on $92M received**. No ranking
change was needed, and the one I had drafted would have been a fix for a
problem that does not exist.

**It costs ranking time, which is the real price.** Walkable edges go 340,626 →
617,834, and `_frontier_priority` runs ~10ms per candidate against the index
(EdgeIndex build 0.53s). A full 2,000-deep queue therefore costs ~20s of the
150s walk budget where it cost ~5s. The walk stops on time, so that is fewer
lookups per run, not a failure — but it is the thing to watch if discovery
slows.

**The classifier change is forward-looking.** `unpriced` tokens are not in the
substrate yet — nothing re-fetches what the cursor has passed. The +277,208 is
entirely `price_unavailable` majors already on disk.

**A day's substrate is a SET of files now, because one file could not be
bounded (fixed 2026-09-16).** Run 35082536547 swept 25 wallets, stored 345,100
genuinely new records — the `known_ids` dedupe correctly held back all 615,375
already held — and then died in `Commit and push`:

    [size] OVER LIMIT data/transfers/ethereum/2026-09-16.json is 233.74 MiB

`check_repo_size.py` refused the push, nothing was committed, and **1,229 API
calls and 25 minutes were lost**. The guard did its job; the design behind it
did not. A day's collection was one file, so the only bound on that file was
how much the sweep happened to collect — and `--reset` collects everything.

`append_transfer_records` rolls to `<day>.p2.json`, `<day>.p3.json` at
**40 MiB**, which leaves room for a further whole append on top of a shard
already at the bar. Nothing downstream changed: `substrate_files` keys a day
off the filename, so a shard is just another day to every reader, and
`compact_transfers` rolls each to its own `.jsonl.gz`.

Two properties, either of which re-creates the bug if missed:

- **A single append is itself split.** Rolling only BETWEEN appends leaves the
  hole open — one wallet-chain can legitimately return
  `max_pages_per_kind` x `page_size` x 3 kinds = 150,000 rows, ~102 MB at the
  measured 683 bytes a record, on a fresh empty shard.
- **Dedupe covers the whole DAY.** `append_records` dedupes against the one
  file it writes, so a naive split re-stores into `<day>.p2` a record already
  in `<day>.json` — the duplication `known_ids` had just removed, one layer
  down.

**And the volume estimate that led here was wrong, which is the lesson worth
keeping.** The frontier re-sweep was sized from the quarantine ledger's 332,636
`unpriced_token` count — but that ledger only ever recorded what INCREMENTAL
sweeps encountered. A full-history re-read hits far more: 25 wallets alone
exceeded the estimate for all 229. Extrapolated, the frontier is ~3.2M records
and roughly 2.2 GB. **A number measured under one access pattern does not size
a different one.**

Measured per wallet the distribution is heavily skewed: a single-wallet reset
of `0xf078969e…` (CONFIRMED) cost **27 API calls and stored 1,930 records** in
two minutes, where the 25-wallet batch stored 345,100. Re-sweeping is cheap
per wallet and expensive in aggregate, so **target it rather than sweeping the
frontier wholesale.**

**Keeping unpriced records opened a hole, and the fix is the same signal
pointed the other way (2026-09-16).** Address-poisoning was always caught —
`forged_side` compares addresses. SYMBOL poisoning never had to be: a token
calling itself `UЅDС` with a Cyrillic Ѕ and С is in no registry, so it priced
as `unpriced` and was quarantined for that reason. Once unpriced records became
worth keeping, the forgeries came with them.

Measured right after the first targeted re-sweeps: **314 records across 11
forged symbols** — `USDС`, `UЅDС`, `ÚSDС`, `UЅDC`, `ÚЅDС`, `USḌC`, `EТH`,
`ЕТН`, `UЅDT`, `WBТC`, and one padded with invisible U+180E. Their value stays
None so rule 2's money protection held and no dollar figure moved, but they
become graph EDGES linking a wallet to whoever sent the poison.

**A confusable fold is WRONG for pricing and RIGHT for detection**, and each
direction is only safe because the other exists:

- **Pricing never folds.** `USDС` folded onto `USDC` prices a counterfeit at
  par — the $3.07B lesson. `SYMBOL_HOMOGLYPHS` stays a measured map with its
  one entry (U+20AE, Tether's own `USD₮0`), and a test pins that the Cyrillic
  case must NOT fold there.
- **Detection folds hard.** `confusable_fold` strips combining marks, maps
  look-alike Cyrillic/Greek letters to Latin, and discards non-alphanumerics.
  A symbol that folds onto a ticker we price while not BEING that ticker is
  disguised on purpose.

**Equality, never containment — an earlier version used a substring and flagged
every legitimate DeFi token.** `aUSDC`, `gtUSDC`, `variableDebtEthUSDC`,
`yDAI+yUSDC+yUSDT+yTUSD` and `vAMM-WETH/USDC` are real Aave, Morpho and Yearn
tokens that merely CONTAIN a ticker; they fold to themselves. Replayed live:
**314 caught, 34,373 genuine unpriced records kept** — full precision, nothing
real lost.

`quarantine_impostor_tokens` checks it too, because nothing re-reads a stored
record's classification except that pass: without it the 314 already on disk
stay graph edges for ever.

**A classifier that destroys its input needs the same evidence bar as an
alert.** Both defects were invisible for months because the only trace left
behind was an address and a count, in a file nothing read.

**Still not fixed, and made worse by this:** `_load_cached`'s 256 MiB ceiling
counts FILE bytes while holding PARSED objects. With the substrate 6x smaller
on disk the ceiling stops being protective — 68 MB of `.gz` parses to the same
~575 MB of heap it always did.

**Two general rules.** A repo that commits its own output on every run has a
size budget, and nothing was watching it — the check is cheap and belongs in CI
before the push, not in a pre-receive hook's rejection. And when a file has to
shrink, ask **who actually reads the part that is large**: here the answer was
"nobody, across runs" and the 92% reduction cost no consumer anything.

**Keeping unpriced records let airdrop spam become graph edges (fixed
2026-09-16, the same day).** The first trace run after `ea1c20f2c` (11:02 UTC)
replaced **161 of 299 graph nodes** and graded the Ethereum USDC contract,
vitalik.eth and Polygon's USDT/USDC/WETH contracts as OPERATIONAL_COUNTERPARTY,
with 129 zero-confidence nodes hanging off inbound airdrops to the CONFIRMED
`0xf078969e…` (swept with `--reset` that morning) — `$ USDCNotice.com <- Visit
to secure your wallet`, `BITLORD`, `SPXDOG`. At ~0.1 confidence they
outranked genuine zero-confidence leads in `detector_candidates`.

**An ERC-20 Transfer's `from` is whatever the token contract writes.** For a
token we know nothing about that is the contract's claim, not an observed act —
rule 2 at the level of an edge. `normalise_transfer_record` now admits an
`unpriced` record only when its SENDER is a swept wallet (its own outbound).
The substrate keeps every record, so the operator decision stands, and an edge
returns the day its sender is swept. `price_unavailable` majors are never
gated. Replayed: those contracts leave the graph and nodes backed only by
unpriced tokens halve, **157 → 79**. The write-up above that "every node that
swapped out had $0 direct flow" was true and was the wrong question: what came
IN was the harm.

**And the node budget was admitting by FILE ORDER (fixed 2026-09-16).** Found
while measuring the above: `build_graph` walked each BFS level in adjacency
order, so once `max_nodes` bit, the order edges were read off disk decided who
entered the graph — and the roster, and every detector budget behind it. Each
level is now offered whole and admitted by value moved with the level above,
unvalued after valued, address last. Replayed old vs new with production
inputs: **depth-2 value $1.84B → $2.25B, wallets at $1M+ 50 → 73, $0 wallets
114 → 73**, key wallets unchanged, 0 alerts selected either way. **The
`expanded_ledger` rule, fourth time: when a cap trims a collection, ask what
the sort order MEANS.**

**The substrate outgrew its own cache, and the linkage phase was reading it
once PER WALLET (fixed 2026-09-16).** `trace.yml` failed on 4 of its last 10
runs — 2026-09-14 02:28, then 09-15 16:02, 19:44 and 09-16 00:53 — every one
of them "Rebuild transfer graph has timed out after 10 minutes". A failed step
SKIPS the steps behind it, so each failure also cost the six detectors that
follow the graph: identities, agents, dormancy, portfolio overlap, the roster
and the accounting.

The log looked like a hang and was not. `_phase` timed expansion (99.3s),
bytecode labelling (9.8s), activity verification (10.3s) and deposit inference
(0.4s) — and then printed **nothing for seven minutes and fifty-two seconds**
before the final summary, which it reached one second before the kill. The work
was finishing and being thrown away on the line.

The unmeasured phase is `_substrate_linkage`. It called
`get_outbound_addresses` per wallet, which calls `records_for`, which walks
**every record on every chain** to find the ones touching one address. So the
cost is O(swept wallets x whole substrate) and **both terms grow on their
own**: the frontier took swept wallets from 61 on 09-12 to **208** on 09-16,
and `data/transfers/` gains a file a day per chain and is never pruned.

What turned a slow phase into a failing one is a cliff. `_load_cached` holds
parsed files under a **256 MiB** ceiling; the substrate reached **394 MB**, so
the LRU can no longer hold a single pass and every wallet re-parses most of the
files. Measured on the live data: **9.519s per wallet against 0.263s with
eviction disabled, a 36x penalty.** The phase cost 344-472s of a 600s cap while
every other phase together cost ~130s — so the step sat exactly on the boundary
and crossed it as the substrate grew, which is why it failed intermittently
rather than always.

`collect.records_by_wallet` now answers for many wallets in ONE walk — a
sibling of `records_for` rather than a second implementation, for the reason
that function's docstring already gives about three spam rules. Measured
end-to-end on live data: the phase goes **472s → 66.2s**, of which the walk
itself is **5.5s for all 208 wallets**. Equivalence was checked against
`records_for` on nine wallets including the target: identical record ids in
identical order, identical outbound sets, 0 mismatches.

**Raising the cache ceiling is NOT the fix, and that is the general rule here.**
It buys one step against a substrate that grows daily, and the ceiling counts
FILE bytes while holding parsed objects — 394 MB of JSON measured at **575 MB
of heap**, so the real cost of the knob is not the number written on it.
Reading the substrate once removes the wallet term instead, which is what makes
the phase indifferent to how large the substrate gets. **This makes the
un-compacted `data/transfers/` above less urgent for linkage and no less urgent
for everything else** — the frontier, the tracer, the correlator and four
scripts still call `records_for` in a loop, bounded by budgets rather than by
being cheap.

**And the instrumentation rule was scoped on the wrong property.** `_phase` was
applied to the four phases that make external calls, on the reasoning that
those are the ones that can block. The phase that actually failed the step
makes no external calls at all, which is exactly why it was invisible for eight
minutes. It is now timed. **Time a phase because it can be slow, not because it
can block.**


**One failing step took five others down with it, and the reasoning to prevent
that was already written one step away (fixed 2026-09-16).** A workflow step
with no `if:` carries an implicit `success()`, so a single failure skips the
whole remainder of the job. While the graph step was timing out on 4 of
trace.yml's last 10 runs, **each failure also skipped the six detectors behind
it** — identities, agents, dormancy, portfolio overlap, the roster and the
accounting. `Commit and push` already carried the right rule in its own
comment — "a step that failed costs its own reading, not the whole run's" —
and it had never been extended to the detectors it was written about.

That is the stalled-frontier shape again: nothing in a run summary says "six
detectors did not run". The job goes red for the one step that failed, and the
five silent absences look like nothing happening.

Every detector step in `trace.yml` (16), `scan.yml` (3) and `analyze.yml` (10)
now carries `!cancelled() && steps.deps.conclusion == 'success'`. Three
deliberate choices:

- **`!cancelled()`, not `always()`.** `always()` also runs while the job is
  being CANCELLED, when the runner is tearing down and the seconds left belong
  to `Commit and push` — which keeps `always()`, because persisting what
  exists is the thing worth doing in every state.
- **Still gated on the environment.** A failed `pip install` is not an
  independent sibling, it is a broken interpreter, and sixteen ImportErrors is
  noise rather than resilience. Hence `id: deps` and a named gate.
- **Failures are not hidden.** A step that runs and fails still fails the JOB,
  so `failure()` still opens the issue and the run still shows red. Only the
  cascade is removed — and `continue-on-error`, which WOULD hide it, is
  asserted absent.

Safe because `utils.save_latest` is write-then-rename: a killed step leaves
`latest.json` wholly old or wholly new, never truncated, so a later step reads
a stale-but-valid file — the documented "a file not updated this run keeps the
previous value" case. **Had the write not been atomic this fix would have been
wrong**, and that is the thing to check first next time.

**One step is deliberately NOT independent, and it is the reason to reason
about each one rather than paste the condition in.** `analyze.yml`'s
`Reprice stored transfers` prices by SYMBOL, and its only defence against a
counterfeit is `_needs_price`'s `not rec.get("spam")` — **the flag the
Quarantine step immediately above it sets.** Run it after a FAILED quarantine
and impostor records are looked up by ticker and booked as real money: rule 2,
which once booked $3.07B of counterfeit value, reached this time through a CI
condition. It stays gated on `steps.quarantine`.

The distinction worth keeping: every other step here loses only FRESHNESS when
a predecessor fails — "runs after repricing so exits are valued" means a
correlator that sees fewer priced exits, which is yesterday's answer, not a
wrong one. That one loses CORRECTNESS. **Ask which of the two a step loses
before making it independent.**

**Looking for the cascade found the same rule broken at the other end, in the
two most expensive places.** `backfill.yml` and `substrate-backfill.yml` were
the only committing workflows whose `Commit and push` lacked `if: always()` —
and they are the LONGEST jobs in the repo (48-60 minutes) and the ones that
advance sweep CURSORS. A step failure fifty minutes in therefore discarded
every cursor the sweep had advanced, so the next run restarted from block 0.
That is the livelock `--reset` was fixed for and that
`test_chain_budget.py` reasons about for job CANCELLATION, still wide open for
the ordinary step failure. All seven committing workflows now persist what
they finished.

**And the suite's own CI had the same cascade, which is how it was found.**
`test.yml` ran `Lint` before `Tests` with no condition, so **one unused import
failed Lint and the 1362-test suite was skipped — on two consecutive pushes,
including the one fixing all of the above.** Both went red for a lint error
while nothing in CI had run the tests at all. "Fail fast" saves about three
minutes of runner time and costs the answer to the only question CI is asked;
`Lint`, `Tests`, the dashboard's `Unit tests` and its `Build` now all report
independently. **Run `python -m ruff check src/ tests/ scripts/` before
pushing — the suite passing locally is not the same as CI being green.**

`tests/test_workflow_step_independence.py` pins all of it — and every
assertion was checked by breaking the thing it guards and confirming it names
the offender, because a workflow test that has never failed is only a claim.

**The HL account surface: three endpoints nobody asked the candidates (built
2026-09-16).** `subAccounts`, `referral` and `userVaultEquities` were read for
the target (collector) and the ≤6 watched wallets, and nowhere else. Measured
over the 25 strongest roster wallets before building: **31 sub-account
addresses under 5 of them, none in the roster, the graph or the identity
cache**, one — "funding-test" under `0x7fdafde5…` — holding $1.26M. A
sub-account is an address the owner can copy on Hyperliquid directly: the
deliverable's exact shape, and nothing read it. Live first run: **120 wallets
in 172.6s, 0 unreadable, 35 sub-accounts, 7 referral pairs.**

What each finding is worth, decided on rules already in this file:

- **A sub-account** exists only because its master created it. Between a
  cluster wallet (config only — target + `known_self_wallets`) and anyone
  else, it is `explicit_link` and CONFIRMs alone, alerting CRITICAL. Among
  candidates, `roster.apply_operator_groups` tiers a master and its
  sub-accounts on the UNION of their vectors — each vector still comes from
  its own detector, attributed to accounts one person provably runs. Services
  neither lend nor borrow. A sub-account gets a roster row at ≥$1,000, and
  EVERY sub-account of a PROBABLE-or-better group gets one: an empty
  sub-account of his is where he would move next.
- **A referral** is chosen by whoever types the code: association, never
  control. With the cluster it is ONE vote (`VECTOR_REFERRAL`), alerting HIGH,
  and only on a QUIET code — ≤10 accounts, **measured, never assumed**; an
  influencer's code links everyone who used it (rule 9), and one of the seven
  referrers had 5,000. Between two strangers it is `referral_pair` evidence,
  and on a quiet code the other side gets a roster row, so every per-wallet
  detector starts asking about it.
- **A vault deposit** is evidence only, HLP and `hl_shared_destinations` removed.

**Reads go through `cctp_feed.strict_post`, never `utils.hl_post`.**
`hl_post`'s failure sentinel for `userVaultEquities` is `[]` — byte-identical
to "deposits into no vault" — so a timeout would have serialised as a measured
absence. A failed read is `null` in `readings` and counted; `[]` is a real
none. A failed alert is queued in `undelivered_alerts` and retried, because
diffing against the previous report alone would lose it — the link is already
on file by the next run. An absent previous report counts as EMPTY (the
size-ratio decision, not the `extraAgents` one): the cluster had no such link
when this was built, so there is nothing to seed and nothing to swallow.

**What its first run found — a habit, not the target.** Five of the seven
referral codes have ≤3 accounts on them, and in **three pairs the referrer and
the referred account were born on the SAME DAY**:

| referred (roster) | referrer | born | code users | referrer holds |
|---|---|---|---|---|
| `0x5b5d5120…` (the $230M ex-PROBABLE) | `0xb83de012…` | 2025-02-26 | 3 | **$77.7M perp + $99.1M spot** |
| `0x12e16e3d…` (top risk candidate) | `0x264fe26f…` | 2025-09-17 | 1 | $8K spot |
| `0x498216a2…` | `0x498255da…` (same `0x4982` prefix) | 2026-07-29 | 1 | $4K |

**All three referred wallets are the ones sharing the target's original funder
`0xf92402bb…`** — three of the four wallets on that vector. Opening two
accounts on one day and referring one from the other is an operator's habit,
and it recurs across exactly the population linked to him. It does NOT link
any of them to the target: he has no code and no referrer, and a habit shared
by strangers is not identity. But **`0xb83de012…` is a ~$177M Hyperliquid
account almost certainly run by whoever runs `0x5b5d5120…`**, and nothing
watched it. Whether it joins `config.watch_wallets` is the operator's call.
(Correction, same day: the "funder" these three share is an exchange hot wallet
with 2.28M transactions — so the population is "withdrew from the same exchange",
not "linked to him". The same-day referral habit is still real; its link to the
target was never there.)

**The first PROBABLEs after the backtest passed were all false (fixed
2026-09-16).** The backtest passed at 17:10 and the 20:17 roster counted the
behavioural vector for the first time: **PROBABLE 1 → 7**, and those seven
filled the close watch. Every one of them was false, for three independent
reasons — each a rule this file already states, broken one call away from where
it was enforced.

1. **A shared funder was never measured (rule 9).** `compute_linkage` checked
   every shared DESTINATION against whole-chain activity and never checked the
   shared FUNDER beside it. The target's first funder `0xf92402bb…` has
   **2,282,986 Arbitrum transactions**; five wallets held a linkage vote for
   having withdrawn from the same exchange. Now both `substrate_linkage` (which
   measures the funder FIRST, because one reading decides a vote for every
   wallet sharing it) and the roster's `funder_exclusions` require a measured
   quiet funder; unmeasured is excluded until measured. Funded directly BY the
   target needs no measurement.
2. **The behavioural vote read scores the validated scorer never produced.**
   All seven voting wallets carried a **single scan from 2026-06-30 or 07-01**
   — no `order_profile` dimension, before the flat-wallet leverage fix — never
   re-scored because a wallet that leaves the scan population never is. The
   same June number was `risk.py`'s top candidate and the "trades like the
   target" line in the graph's CRITICAL email. `persist_candidate` now stamps
   `scoring_schema`; `utils.candidate_scored_by_current_scorer` gates the
   roster vote, risk's top candidate, the graph's behavioural evidence and the
   tracer's combined alert. The stored scores stay on disk and on the
   dashboard; they just decide nothing.
3. **Two hops through a stranger voted `transfer`.** The vector was
   `transfer_count > 0`, true of every node the walk reaches. **110 rows** held
   it at depth 2 with $0 direct flow, two of them PROBABLE: `0x3b2d7db2…` and
   `0xddea9827…`, paired with a dormancy handoff. Both are accounts of **a
   market maker** — referred through code `MMREFCSI`, running code `XYZSET9`,
   agents `XYZ_SET11`/`APTS`, 100% client order ids, quoting `xyz` equity
   perps — reached through its hub `0x84abc08c…`, which the target paid
   **$999,999.80 once, on 2026-09-10**. Every one of the group's 123 decoded
   CctpExtension deposits credits its own account. A market maker opens
   accounts constantly, so some are born inside his silences.
   `roster.transfer_touches_cluster` now requires an observed transfer with the
   target, or a path whose previous hop is a config `known_self_wallet`; reach
   alone is kept as `graph_reach_only` evidence (rule 7) and does not vote.

Replayed on the live data before landing: **PROBABLE 7 → 0, POSSIBLE 140 → 25,
WATCH 41 → 159**; both CONFIRMED wallets unchanged; `0x12e16e3d…` → WATCH with
no vectors and its four sub-accounts leave the roster. The close watch also now
ranks with `roster.rank_key` rather than graph confidence (0.0 by construction
for any non-graph vector — the defect `evidence_strength` fixed, left standing
in `watched()`) and gives an operator group one slot, not five.

**The honest state is that nothing outside the config cluster is PROBABLE.**
That is a finding, not a failure: a tier nobody can defend spends the close
watch on the wrong wallets and teaches the operator that PROBABLE means nothing.

**Two leads worth keeping from the same investigation.**

- **`0xda0932d2a880bafa82bc2ac41ab0caafc5544f52` is the only outsider ever to pay
  his private Binance deposit address `0x8570c2ae…`** — $249,993.84 on
  2024-07-31. Its whole life is that day: gas and $249,999.84 USDC from two
  exchange hot wallets (~2.8M transactions each), five `buyExactShares` calls to
  a FixedERC20Pool, a **$6 deposit into Hyperliquid** (its HL account is born
  that day and has never traded), then everything to his deposit address. A
  deposit address belongs to one exchange account, so this is his account being
  funded — by him through a fresh wallet, or by someone paying him. It never
  traded, so it is not a copy target. **Nothing surfaced it** because
  `0x8570c2ae…` is graded a conduit SERVICE and linkage scores only SWEPT
  wallets' outbound — the deposit address's own sweep holds every sender, and
  nobody reads that side. A sentinel on his private deposit addresses (new
  sender → CRITICAL) is the vector this points at; the treasury paid into
  `0x8570c2ae…` as recently as 2026-08-15, so the address is live.
- **Settled no: `0x9430801e…`** sends ETH to five of his conduits across three
  chains, which looks like gas funding by him. It has 1.4M Arbitrum and 3.6M
  Ethereum transactions: an exchange gas feeder.

**$31.8M of his went to Monad in the month to 2026-09-15, and nothing could see
it (found 2026-09-16).** `0xf078969e…` (CONFIRMED) burned USDC through Circle to
**domain 15** five times — 08-15 $5.0M, 08-27 $6.8M, 08-28 $7.0M, 09-11 $7.0M,
09-15 $6.0M — each minted to its own address. Nothing decoded that wallet's
bridging (config wallets only) and the decoder's hand-kept domain map stopped
at "domain-15". **Domain 15 is Monad** (Circle's own table). Read straight from
`rpc.monad.xyz` (chain id 143): the wallet holds **0 USDC and 217,812 MON** and
has signed **18 transactions** there — so the money was moved on inside Monad,
to somewhere this project cannot yet see. Earlier it used Unichain (domain 10,
2025-04/05) and Socket the same way.

**Followed the same evening, and it is a yield loop back into the SAME account —
not a migration.** Monad's public RPC caps `eth_getLogs` at 100 blocks, so each
tranche was followed from its known burn time: four of five were minted to
`0xf078969e…` 16-25 minutes after the burn and **supplied in full to Aave V3 on
Monad** within minutes (`Pool.supply`, pool `0x69a5f9ad…`, aToken `aMonUSDC`
`0x35a73bac…`). The fifth (09-11) did not mint within the hour scanned. The
wallet holds **$11.82M aMonUSDC** now, so ~$20M came back out. The substrate
shows where: Circle mints back to `0xf078969e…` on Arbitrum/Ethereum, each
followed within a minute by the TARGET's own CctpExtension deposit into his own
Hyperliquid account — 08-27 16:49 **$5,005,143.73** back ($4,999,590.26 sent
08-15 plus ~$5.5K of twelve days' interest), deposited 16:49:56 as $5,005,143.75;
09-14 20:36 $6,000,000 back, deposited 20:37. The outbound legs start the same
way: a Circle withdrawal from HL mints at the target's Arbitrum address
(08-28 21:34, 09-11 03:16, 09-15 22:21) and `0xf078969e…` burns the same amount
to Monad three to seven minutes later. **Idle trading capital parked in lending
between trades, returning to the account the owner already copies.** The
lesson for the risk score: capital leaving HL in size is his routine treasury
management, so an outbound flow is not by itself a migration signal — follow
it to where it lands. Built the
same day: the full Circle domain table, bridge decoding for CONFIRMED wallets
(history as a baseline), foreign landings alerting once instead of every 72h,
and Monad in `config.chains` with its USDC contract registered FIRST (read
on-chain) so a counterfeit there cannot be priced at par. **Whether Etherscan's
free tier serves chain 143 is measured by the first sweep** — read
`unsupported_sources` before assuming the Monad substrate is complete.

**$84.6M of counterfeit value was still priced as real (fixed 2026-09-17).**
Found by asking what `0xf078969e…`'s large EOA counterparties were: several
were vanity look-alikes of the real ones (`0x5c2ccbdf…a210f` beside
`0x5c2c1aa8…a210f`, `0xffd6d9df…91636` beside `0xffd62ae3…91636`,
`0x8579b784…0eb68e` beside his own deposit address `0x8570c2ae…0eb68e`) — and
the substrate booked them as paying or being paid millions. Two holes in rule 2:

- **Polygon "USDT" had no registry row**, so the ticker priced at par from any
  contract: 15 contracts, $54.3M, `0x26c68e12…` (supply one trillion — the
  counterfeit signature the registry's own comment already named) alone $53.7M.
  It was left out because Tether's contract reads `USDT0`; that contract IS
  Tether's Polygon USDT after the migration, so it is now filed under both
  tickers and everything else is an impostor.
- **An ERC-20 calling itself "ETH" priced at ETH's close.** Native ETH has no
  contract on Ethereum, Arbitrum, Base or Optimism: 25 contracts, ~$30.5M, one
  sender each. `assets.CANONICAL_CONTRACTS` now files ETH there as `native`
  only (Optimism's legacy OVM ETH predeploy excepted), so `is_impostor` catches
  every contract and never a native record.

Dry run of `quarantine_impostor_tokens.py`: **316 records, $84,635,116.82**.
The same stored-record pass analyze.yml runs daily applies it.

**`0xf078969e…` joined `known_self_wallets` (2026-09-17, operator-delegated).**
The evidence is no longer an inference stack: two-way with the target at
$135M/$148M, pays the same private Binance deposit address as the target and
the treasury ($114.8M), and runs the Circle round trip that parks his idle HL
capital in Aave on Monad and returns it to his own account. As config ground
truth it gets the collector's explorer read (a send or withdrawal to an outside
address alerts CRITICAL), spam immunity, Circle-withdrawal pairing, and the
hop-through-a-config-wallet transfer vote.

**That vote now needs real money (`self_flow_usd` ≥ $1,000).** Replayed before
the promotion, the path-based rule would have lifted 72 wallets WATCH →
POSSIBLE; 56 of them had moved $0 or dust with `0xf078969e…` — poisoners,
including vanity look-alikes of the target (`0x45d27089…`, `0x45dc921e…`,
`0x45dd380d…`). The graph now records each node's valued flow with his config
wallets and the roster requires $1K; the smallest genuine counterparty moved
$97,430. Adjacency is where a poisoner lives, not evidence.

**When a rule is enforced in one branch, check the branch beside it** — the
funder beside the destination, the scorer beside the backtest, the reach beside
the transfer. All three were found by asking why a PROBABLE was PROBABLE.

**Four silent defects, found while probing for new vectors (fixed 2026-09-17).**

- **A conversion to multi-sig would have been thrown away.** The collector has
  asked `userToMultiSigSigners` since 2026-09-10 and read the answer as a list.
  It is `null` or `{"authorizedUsers": [...], "threshold": n}`, so a signer —
  an address that can act for the account, which is identity — could never
  have been recorded. `agent_links.multisig_signers` separates null (none) from
  anything else (unreadable), the close watch now reads signers as agents, and
  the explorer parser and the relay recognise the two multi-sig actions.
- **The watch priced the target $6.7M light.** `check_watchlist.account_value`
  summed the main dex's margin and spot USDC; a HIP-3 dex keeps its own margin,
  so live it read him at **$59.6M against $66.3M held**, inflating every watched
  wallet's size ratio ~11% towards the 1.15 band. It now uses
  `utils.account_value_components` (perp + every HIP-3 dex + spot USDC), and a
  failed read raises instead of counting as $0.00.
- **`utils.hl_post` never raises.** When every retry fails it answers `[]` if
  the request type contains "user", else `{}`. The watch read `{}` from
  `extraAgents` and `subAccounts` as "none". Each read now checks the answer has
  the shape a real answer has. **Before trusting an empty result from
  `hl_post`, ask which sentinel that request type gets.**
- **"Stopped trading xyz" cost 5 risk points while he held the xyz book.** His
  last xyz fill was 2026-08-14; four xyz positions (~$13.2M notional) were
  still open. Holding is not leaving: `risk._xyz_abandoned` is now False while
  `data/account/latest.json` shows an open xyz position.

**An exchange or a contract could reach the operator's phone, and eight did
(fixed 2026-09-22).** The owner asked for "only the most highly probable
wallets" and, reading the live roster to answer, the list he was being shown
held **five exchange-scale addresses** (110,535 to 929,361 transactions) and
**three named contracts** — `DeusdMerkleDistributor`, `BoringSolver`,
`GnosisSafeProxy`. Each was POSSIBLE on a real `transfer` vector, and each was
put to him as a wallet that might be his.

Neither kind can be caught from inside our own substrate. Fan degree only sees
wallets we swept, so an exchange the cluster paid twice never trips it — rule 9,
which already cost a false PROBABLE on a funder with 2,282,986 transactions —
and **code is not a fan-out pattern at all**, so a Gnosis Safe with 35
transactions looks exactly like a quiet personal wallet. Only the whole-chain
reading answers, and `roster.services_from_activity` now applies both verdicts
at tiering: busy → service, contract → service, config ground truth immune.
Live: candidates **35 → 27**.

**A contract flag must NOT bury an address Hyperliquid knows as a trader.**
The first version of the guard graded `0xb798aef7…` INFRASTRUCTURE — and that
address is an **EOA on Arbitrum (108 txs), a contract on Ethereum (649 txs),
and a live HL account holding $9.7M with 2,000 fills**. One address can be
both, and code on some other chain does not unmake a trading account. Removing
it would have deleted precisely what the mission is for. Caught by replaying
the guard against the live roster before it landed, never by a unit test —
**replay a filter against production data before trusting it**.

**And nothing was measuring the candidates.** 18 of the 35 had no reading on
any chain, because the graph spends its measurement budget on the
highest-VALUE unmeasured addresses, which is a different set from "the wallets
the operator is being shown". `scripts/measure_candidates.py` gives the
candidate list its own bounded pass (15 addresses / 90s, keyless Blockscout),
wired into trace.yml before the roster build.

**The phone lists only wallets Hyperliquid has heard of (2026-09-22).** The
deliverable is an address that trades on HL, and **18 of 33 leads on the phone
had no HL account at all** — nothing the owner could follow. `review.js`
excludes `hl_role == "missing"` and keeps an unreadable role (rule 5: failed is
not absent), counting both in a footnote. They stay in the roster, where one
opening an HL account is itself news.

**The detector budget was being spent off-Hyperliquid.** `detector_candidates`
ranked by evidence alone, so the shared-agent index — the one vector strong
enough to CONFIRM a wallet alone — covered 120 wallets and **missed 6 of the 13
leads that actually hold HL accounts**, while carrying addresses with none.
Wallets HL knows now sort first, unreadable roles rank with them, and an
address with no account is deferred rather than dropped. Live: HL leads inside
the cap **7/13 → 15/15**.

**What asking every HL-native vector about those leads actually returned: a
measured no (2026-09-22).** Across the 13 HL-present leads plus the config
cluster — `extraAgents`, `webData2`, `subAccounts`, `referral`, `portfolio`,
`userFills`: **0 shared agents, 0 shared agent-name families, 0 sub-account
crossings, 0 referrals by a cluster wallet.** Three leads carry someone else's
referral code (`XYZSET9`, `REF8888GO`, `MMREFCSI`) and none is his. Two leads
run agent fleets — `0xf5d81a135f` with **102 agents and 20 sub-accounts**,
`0x60a8c761f3` with 10 — which is a market maker's shape, not a person's.
So the strongest vector in the project has now been asked about every lead that
can be the deliverable, and the answer is no. **Nothing outside the config
cluster is above one vector.**

**A new agent OF HIS was never announced, and that is the CONFIRM-alone vector
(fixed 2026-09-22).** His frontend agent is now
`0x6f4e393f490f8b5f8bfb63eb44fe9d6bd2f0f191` where this file recorded
`0x98cf3fee…` approved 2026-08-31, and **no agent alert exists in the last 60
delivery shards**. `collect_agents` has stored the answer since 2026-09-10 and
nothing ever diffed it: `watchlist.changes` is the project's ONLY agent diff,
and the target is deliberately outside the close watch because a second writer
on `data/actions/` is a lost update. So the one signal strong enough to confirm
a wallet alone was being recorded and thrown away for him.

`collector.new_agents` diffs the stored record and `alert_new_target_agent`
fires on ADDITIONS only — an agent falling off is an expiry, and an unreadable
endpoint presents identically, so alerting on a disappearance would fire on our
own blindness. An absent previous record is a baseline (the `extraAgents`
seeding rule; the size-ratio exception does not apply, because an agent is a
fact about the past rather than a live state nobody has been told). A NAMED
agent (`extraAgents`, an API wallet) is CRITICAL; the unnamed frontend agent is
HIGH, because it rotates when he signs in again — measured twice in the week to
2026-09-22, and a weekly CRITICAL for logging in is how an operator learns to
swipe the channel away.

**And the same rule-5 hole was in the collector, one call from where it was
already fixed.** `collect_agents` called `parse_web_data(hl_post(...))` with no
guard, so an exhausted-retry `{}` answered `agent_address: None` — recorded as
"he has authorised nobody". `agent_links.webdata_is_unreadable` has existed
since 2026-09-12 for exactly this, and the collector never used it. The stored
history shows it: his agent record reads `none` between two real agents.
**When one call in a pair is guarded, ask what guards the other** — third time
this file has recorded that sentence.

---

**The execution-program vector — his slicer is a script, not manual TWAP
(2026-09-29).** CLAUDE.md had called his execution "manual TWAP" since
2026-09-10. Measured over his 168,170 stored fills / 92,402 reconstructed
orders: **53,630 of 57,580 historical orders are taker `Limit`/`Ioc`, no client
id, `reduceOnly` false, with the limit priced EXACTLY 5.0% through the book**
(99.4% within ±0.3%). That is the hyperliquid-python-sdk `market_open` default,
`DEFAULT_SLIPPAGE = 0.05` (verified in the SDK's `exchange.py`, which sends
`{"limit": {"tif": "Ioc"}}` at `ref * (1 ± slippage)` and no cloid). He closes
with `market_open` too (`reduceOnly` false, not `market_close`). The program
fires **one round base size per coin** — his CLIP TABLE — at a ~1.7s median
cadence (p10 ~1.55s) in runs of tens to 3,000+ orders. The treasury
`0x1419e75…` shows the manual precursor of the same habit: 37 × 500 HYPE
`FrontendMarket` orders ~2.5s apart. His ~8% `FrontendMarket` orders are web-UI
clicks. No `twapId` and no `builderFee` on any of his fills.

What travels to a new wallet is the clip table — the exact size per coin (ZEC 1,
SILVER 20, NEAR 250, BTC 0.1, HYPE 40, XRP 1000, LINK 100, PUMP 200000,
FARTCOIN 3000, DOGE 10000). Anyone can fire a 5% IOC; almost nobody reproduces
his whole size table. **Rarity measured 2026-09-28: 0 of 248 large active
accounts (≥$250k, top week volume) carried the full signature**; 5 ran a
constant-clip cadence only and 3 of those were manual clickers. A 10-minute
full-venue tape sample (658 markets, one websocket, ~52 trades/s, 3,133 wallets)
held 131 taker sequences ≥15 orders, 3 with constant clip and cadence, 0 with
the full signature. Constant clip alone is not specific; the clip table plus the
5% offset is.

Built as a first-class vector: `src/execution_program.py` (signature extraction
and clip-table comparison, self-compare 1.0 on his real data, recovering his
38-coin table), `scripts/check_execution_program.py` (live detector in
`trace.yml`, before the roster so its matches vote the same run) and
`scripts/census_execution_program.py` (measures the population distribution in
`analyze.yml`, writing `data/execution_program/census.json`). Bound by the same
discipline as the fuzzy behavioural score: it is a BEHAVIOUR vote
(`execution_program`, category `behaviour`), so it corroborates a
financial/protocol vote and never reaches PROBABLE alone (rule 9 — a shared bot
or frontend is the confounder), and it casts NO vote until the census has
MEASURED the match rare (rule 4 — `is_discriminating` returns False without a
census, however perfect the match, and requires the ratio to beat the
population's 99th percentile over ≥3 shared clips). A missing/flat/unread wallet
is `insufficient_data`, never a 0.0 score (rules 5, 6). Alerts:
`alert_execution_program_match` routes CRITICAL when the wallet already carries
an independent financial/protocol vector (two vectors agree), HIGH for a
census-rare match alone; both are clamped to the routing vocabulary. 47 new
tests; full suite 1917 passing.

**Why this matters for the mission:** the linkage vectors all need him to leave a
connection — a transfer, a shared deposit address, an authorised agent. The
execution program needs none: a wallet funded from anywhere and traded by his
own script is caught by HOW it trades. It is the one net that catches a wallet he
kept deliberately clean, provided he keeps using the SDK. If he switches tooling
the vector goes silent — which is itself worth knowing.

---

**Builder/frontend fingerprint — measured and rejected as a discovery channel
(2026-09-29).** Hyperliquid publishes a keyless per-builder fills dataset at
`stats-data.hyperliquid.xyz/Mainnet/builder_fills/<builder>/<YYYYMMDD>.csv.lz4`
(columns: time, user, coin, side, px, sz, crossed, tif, counterparty, closed_pnl,
twap_id, builder_fee). His `0xf078969e…` approved the builder `0x1924b856…`
("BasedApp") on 2026-01-02, so the idea was: the set of accounts trading through
the same app is a small, enriching candidate pool.

Measured over 6 days (2026-09-22 → 27): the BasedApp feed carries ~200-260
distinct users/day, **623 distinct over the window** — small enough to check all
against his clip table with zero per-wallet API calls. **But his cluster is absent
from it** (target, treasury, `0xf078969e…` — none appear in 6 days), and the
target pays **0 builder fee on every one of his fills**, so he does not trade
through any builder and cannot appear in any builder feed. The channel therefore
cannot catch HIM unless he adopts a builder on a new wallet, which is not his
current behaviour. Not wired in. Worth knowing the feed exists: it is a free
source of fills-WITH-counterparties (which `userFills` lacks) should a future
vector need counterparties for the ~600 accounts that do use a builder. Re-check
only if the target starts paying a builder fee.

---

**Correlator self-loop cleanup via observed-return reconciliation (2026-09-29).**
The correlator surfaced his outbounds to Monad as unresolved "exits" that then
matched same-size deposits at other wallets, on the assumption they were his
Aave/Monad yield loop. `movements.reconcile_movements` now resolves a cluster
outbound as `self_roundtrip` when an equal-size deposit (within 2%) returns to his
own HL account within 45 days — an OBSERVED return, never an inference. Measured on
live data: **176 round-trips totalling $383M** now resolve as internal instead of
feeding the exit pool, with zero over-filter risk, because a genuine exit does not
come back (rule 7) — the "an outbound with no return stays an exit" test pins this.

A correction to the earlier framing: not every Monad outbound is a round-trip. The
specific $6M Monad outbound `0x7867fd62…` does NOT return size-matched, so it
remains a genuinely unresolved exit — and its $6M match at `0xeaad1c35…` is
therefore a real (if low-confidence, single-vector POSSIBLE) lead the mission wants
surfaced, not noise to suppress. Aggregated or split round-trips that do not
size-match are left as leads on purpose; catching those needs source-chain-attributed
deposits (a larger change with over-filter risk), deliberately not done.

---

**Position-handoff strengthened to a rarity-weighted BASKET signal (2026-09-29).**
`successor_hypotheses._handoffs` already matched his position reductions against a
candidate's additions on the same coin+direction within 3 days, one-to-one. But a
single-coin handoff (he sells BTC, someone buys BTC) is market noise, and the old
priority counted it the same as a distinctive multi-coin basket. `basket_handoff`
now clusters a candidate's handoffs into a 24h window and scores the coin set by
calibrated rarity (`calibration.market_rarity_bonus`, which compounds several coins
with diminishing returns and gives common coins zero weight). A BTC/ETH basket
earns nothing; his memory-chip pair book (long SP500/XYZ100, short MU/SKHX) moving
to one account together earns a real bonus that lifts that candidate's
investigation priority. Still `research_only`/`promotable: false` — it reorders the
research queue, it does not mint a roster tier, so no rule-4 exposure. Result rows
now carry `handoff_basket`. The behavioural handoff a copy-trader cannot fake is
now weighted by how distinctive the basket is, not merely whether one coin moved.

---

**Scale-invariant execution signature — hardening the flagship against rescaling
(2026-09-29).** The execution-program vector matched his EXACT per-coin clip sizes,
so the cheapest evasion is to rescale every clip (NEAR 250→500, ZEC 1→2), and the
recall test already showed his absolute sizes drift ~50% over months. Measured what
survives a rescale/drift: his per-coin clip NOTIONALS keep the same rank ordering —
Spearman rho of pre/post-cutoff structure ran -0.07, 0.26, **0.90, 0.89** across
splits (strong and rising toward recent windows), while exact-size match sat at
~0.5 and coin-set overlap at ~0.17. So the rank of his per-coin sizes is the
invariant, not the sizes themselves.

`signature` now carries `clip_notionals` (modal clip × typical price per coin);
`compare` adds `notional_structure_rho` (Spearman rank correlation over shared
clip coins, magnitude-robust — unlike raw cosine, which the biggest coin
dominates); `is_discriminating` clears the bar by EITHER the exact clip match
beating `ratio_p99` OR the rank structure beating a measured `rho_p99` (the
census now measures both distributions); `recall` reports which path recognised
each split. A uniform rescale preserves ranks exactly (rho 1.0), so a migrated
wallet that rescales its clips is still caught. Both gated by the census (rule 4),
so a non-discriminating rho self-disables. Recall on live data rose from
caught_rate 0 to 0.75 once the census populated; the recent-migration split is
recognised at rho 1.0. Full suite 1955.

---

**Copier-cohort sensor — built, measured, and found NO cohort (2026-09-29).** Idea:
his copiers are a sensor he cannot control; if a cohort shifts from his wallet to a
new account, that account is his successor. `src/copier_cohort.py` measures who
opens his positions shortly after him, guarded by a time-shuffled placebo, coin
rarity, lead-lag, and (rule 5) opportunities counted only within each candidate's
observed fill window.

First run said "cohort 0" but with follow=0 AND placebo=0 for all 116 — a coverage
artifact: top-volume accounts churn their newest ~2,000 fills in under a day and
never overlap his 60-day opening history. Fixed to hash-sample the leaderboard and
treat no-overlap as insufficient, then re-measured **validly**: 106 read, **65
measured** (≥8 overlapping opportunities), **cohort 0**. The strongest follower
matched **2 of his 61 openings** (follow 0.033 vs placebo 0.003) — noise. Nobody in
the measurable large-account population copies him, which fits his documented
anti-copy OPSEC (blurred positions, "do not copytrade me", visibility is -ev).

A real measured-no, correcting the earlier premature "untestable (21-day window)".
Bounds: 65 large accounts whose recent fills overlap his openings — not the whole
venue; sub-leaderboard retail copiers and busy accounts (whose 2,000-fill window is
too short) are not covered, and covering them needs the live trade tape, i.e. a
host. **The machinery is merged but deliberately NOT wired** (no cohort to watch;
phase 2 shift-detector not built). Re-run `scripts/check_copier_cohort.py` if the
tape ever becomes available; do not wire it on the current data.

---

**Live-tape discovery for the execution vector (2026-09-29).** With the always-on
host declined (staying on GitHub Actions), the real-time behavioural net is
recovered as a SAMPLER rather than a 24/7 stream: `tape.yml` runs a bounded ~150s
websocket window each ~20 min (driven by the keeper/PC dispatcher, added to both in
sync). `src/tape.py` reconstructs each taker's orders from the trade feed (which
names both sides) and `program_clip_hits` flags any wallet running a program-shaped
burst at one of his EXACT per-coin clip sizes — reusing the execution vector's own
`program_runs`. A hit becomes an `execution_program_tape` candidate the census-gated
detector examines fully next trace run; the tape raises no alerts of its own (a
single-coin live burst is a lead, not proof), so it adds coverage without a noisy
path. It reaches wallets off the leaderboard and off the roster with no per-wallet
API call — the population a migration lands in. Cadence was separately verified
already good: the keeper drives watch every ~10 min and trace every ~30 min right
now (the old 198-min cron figure is obsolete). Live smoke: 41 of his markets, 60s,
3,992 trades → 2,308 taker orders → 675 takers, 0 false hits in a quiet window.
Needs `requirements-stream.txt` (websockets); a trade in the gap between windows is
still caught later by the other vectors, not instantly.

---

**The frontier was dead for 15 of 17 days, behind an alarm that fired daily
(2026-10-04).** No wallet was expanded from 2026-09-16 to 09-27 or from 09-29
08:12 to this fix. `alert_discovery_stalled` reported it HIGH fifteen times, up
to 248.9h; every run's `health.expansion` read `failed`, 5 lookups, 0 wallets,
`could not read bsc, monad`.

Cause: the per-lookup call budget was `len(chains) * 3` — three record kinds per
chain — while a frontier sweep also spends a probe per Etherscan chain and, on a
Blockscout chain, a newest-block completeness check per kind. When Base and
Optimism moved to keyless Blockscout readers (09-26/27) a wallet active on the
usual chains spent all 21 calls (arbitrum 4, ethereum 4, base 6, optimism 6,
polygon 1) before BSC was probed. BSC and Monad were then budget-exhausted on
EVERY wallet; exhaustion is not a plan refusal, so they were DEGRADED, and a
degraded chain deferred the whole wallet — throwing away the chains just read,
re-queueing it, and failing identically next run. The same class as the
2026-09-10 unsupported/degraded merge, reached by a different route: a
deterministic per-chain failure plus all-or-nothing wallet accounting.

Fix (`transfer_graph.lookup_call_budget`, `tests/test_frontier_lookup_budget.py`):
the budget is the chain plan itself (probe + kinds for Etherscan, kinds +
completeness for Blockscout) plus one further page per kind — 53 calls for the
7 production chains, bounded so endless history still stops; and a lookup that
read SOME chains is kept and walked, its unread chains revisited within the hour
through the refresh schedule and still reported degraded. A lookup that read
nothing stays deferred.

Found during a tracing review the same day, which also measured what the dead
walk had left unexamined: of 992 direct counterparties (>= $1K) of the three
cluster wallets, 936 had never been swept — 109 contracts carrying $1.9B and 10
quiet EOAs carrying $48.6M. Hand-tracing four of them with keyless APIs found a
second private Binance deposit address (`0x841b9e4f…`, 2023, $39.4M, 12 txs
ever), a Hyperliquid-internal exchange deposit address (`0x4aecac3b…`, UENA
forwarded in 11s to hub `0x1f6093d3…`), a Binance -> fresh wallet -> cluster hop
(`0x68797748…`, $6M), and a wallet co-funded by `0xf078969e…` and `0x793a3e8a…`
within two hours (`0x734c9213…`, $5.5M into ApolloX/Aster) — none an HL trading
account, all reachable, none surfaced. The redesign this motivated is specified
separately.

**Rule:** a per-unit budget is derived from the unit's actual plan, never a fixed
multiple of something that later changes; and partial success is progress — a
unit that read part of its sources must keep what it read and retry the rest,
or one deterministic failure anywhere becomes a total outage.

---

**The trace engine, phase 1 (2026-10-04).** Built to the spec in
`docs/superpowers/specs/2026-10-04-trace-engine-design.md` after the frontier
review above. Three production dry runs (read-only, no sweeps, no alerts) shaped
it, and each found a real defect before anything was wired:

1. HL rows alone made token contracts look like people: `0x5d3a1ff2…` ($68M from
   `0xf078969e…`) and `0x6e4141d3…` were "HL accounts reached". An address seen
   on L1 now needs an L1 measurement (or the bytecode cache) to be quiet.
2. It ignored what the project already knew: `0x8570c2ae…` read as a quiet
   wallet because the deposit sentinels, graph conduits, roster INFRASTRUCTURE
   and the 320 wallets the frontier had swept were not passed in.
3. The shared-payee link fired 14 times through `0x160f6ef9…`, a busy personal
   wallet paid by mints, Binance hot wallets and WETH. A payee must now be
   measured single-purpose (≤ 100 txs, ≤ 4 distinct senders) and a boundary
   never counts as a sender.

Also: `chain.labels.infer_deposit_addresses` anchors its 24h window from the
FIRST inflow to the LARGEST forward, so a deposit address used for weeks (his
`0x841b9e4f…`, 2023) reads as a wallet; the engine judges deposit by deposit
(`patterns.l1_deposit_hot`).

Third dry run, 199s inside a 240s budget: 60 HL ledger reads, 25 whole-chain
readings, 321 addresses, 14,203 edges; found the HyperCore deposit address
`0x4aecac3b…` (hub `0x1f6093d3…`) from config alone, 7 quiet funders including
`0x68797748…`, and two co-funders of `0xffd62ae3…` (which paid him $18M) —
`0x5c2c1aa8…` paid it $4M two minutes after the cluster did. Asked of
Hyperliquid, none of `0xffd62ae3…`, `0x5c2c1aa8…`, `0x7eb59373…` is an account
(all endpoints answered empty): L1 trails for the engine's sweep units, not
results.

---

**Transaction legs measured, not built; a zero-counter trap fixed (2026-10-04).**
Phase 2 of the trace engine was to read every transfer inside his transactions
and their signers. Measured first: 117 contract-facing transactions read in
full via Blockscout (80 of `0xf078969e…`'s on Ethereum, 37 of the target's on
Arbitrum). Third-party recipients: `0x37305b1c…` (21 legs, 1.47M token
transfers), `0xe8736af1…` (6, 897K), `0x6efa3205…` (7) and three that appeared
once with 983–5,341 transfers — solvers and market makers filling his swaps.
Foreign signers: relayers (`0x7ddb0773…`, 218K txs; `0x99f5a2e5…`). No
single-purpose third party in the sample, so the vector is recorded as measured
and not built; built instead is an L1 refresh of quiet wallets still holding
his money (every 3 days, incremental from cursors).

One reading said a signer was quiet: `0x153e996e…`, 0 transactions on Arbitrum.
It is a Circle relayer calling `receiveMessage` every few minutes — Blockscout's
counter simply had not been computed. A zero for an address seen SENDING is now
treated as unmeasured in the engine and in `deposit_sentinels.classify`, where a
"quiet" sender pages CRITICAL.

---

**The trace engine pushed the trace job past its ceiling (2026-10-05).** Within a
day of going live the engine's registry held 63,660 addresses and a run read
1.2M edges in 345s against a 240s budget; the job then hit its 25-minute limit,
so `Match execution program` was cancelled and **the roster and accounting were
skipped on every cancelled run** (trace runs 16:45–18:59 UTC, all cancelled).
Causes, each fixed test-first:

1. Every address his money touched was remembered, down to cents. The registry
   now keeps only his wallets, anything read or swept, and addresses holding
   >= $1K of his money — pruned on entry and on exit (63,660 -> 1,603).
2. Units were spent on crumbs; now only on >= $1K or unvalued direct transfers.
3. A wallet read quiet on one chain and unread on another counted as quiet, so
   the engine swept busy wallets (one held 131K records). Quiet now needs a
   reading on EVERY chain the address was seen on (rule 9).
4. Every swept wallet's full history was loaded every pass, and each load was a
   full pass over the 1.7M-record substrate. Histories now load only for
   wallets holding his money (one depth deeper per pass), a wallet past 5,000
   stored records is a busy boundary, and the runner indexes the substrate once
   per run (`SubstrateIndex`).
5. "Reached" listed a busy trader holding $344K of his money that was 0.07% of
   its $490M inflow (`0x8d4d699a…`). Reach now also needs his money to be >= 5%
   of the account's inflow.

Production dry run from the bloated live state after the fixes: 124s inside a
180s budget (lowered from 240), 25,064 edges, one substrate pass, all unit
budgets spent. The job ceiling is raised 25 -> 35 minutes as a backstop, since
the job's healthy runtime grew by the engine's step.

---

**Tracing measured, then rebuilt around Hyperliquid's edge (2026-10-06).** Asked
to make fund tracing drastically better, the first job was to measure why it
found nothing:

| Measurement | Result |
|---|---|
| All 412 L1 counterparties (>= $50K) of the three config wallets, put to HL | 16 exist there and **none trades** — `0x160f6ef9…` ($180M two-way) included |
| How the 72 newborn >= $1M HL accounts were funded | Circle 35 · account-to-account send 16 · Unit 9 · HyperEVM 6 · Bridge2 6 |
| Correlator exits | $3.39B "unresolved" — mostly DeFi he still holds, bridges to himself, and his own withdrawals whose ledger row has no destination |
| Trace engine's last run | 0 HL accounts reached; the whole 180s budget spent |

Walking his money forward is exhausted: another account of his sits behind a
custody gap or has no flow link at all. So tracing now watches the edge, from
both sides (spec `docs/superpowers/specs/2026-10-06-boundary-trace-design.md`):
his world as one table (`src/boundary/perimeter.py`); every Bridge2 withdrawal
attributed to the account that made it (`scripts/check_boundary.py`, watch.yml);
every large new account's money traced back to its first boundary
(`scripts/run_provenance.py`, trace.yml); the correlator restricted to
custody-gap exits and route physics; and a dashboard Trace page.

**Found while building: a latent false CRITICAL in `circle_flows`.** A Circle
withdrawal burned by USDC's forwarder names the forwarder as `messageSender`,
so a withdrawal into his world read as an outsider paying him. The withdrawer
now comes from the USDC system address's ledger, matched on the exact amount.

**The production dry run caught what the tests could not, each fixed test-first:**

1. **The perimeter held none of his four private deposit addresses.** The
   roster tiers them INFRASTRUCTURE ("conduit: forwards 100% … to
   infrastructure") and `load_services` read that tier as "service"; the same
   leak made the correlator call every exit to `0x8570c2ae…` a contract.
   Services now come from labels and config only, as the engine's own list
   does. A roster tier is never ground truth, in either direction.
2. **All 30 boundary findings were false.** 27 were USDC's forwarder delivering
   his own Circle deposits — every later one would have paged CRITICAL — 2 were
   spam airdrops (MAX, LATINA) whose senders would have received `transfer`
   votes, and 1 was his payment to his own HyperCore deposit address. The
   forwarder and vaults are not accounts; an unpriced token sent into his world
   is not a payment; the roster's `transfer` vote now needs its $1K bar here too.
3. **Every retro Circle read failed:** a three-topic getLogs needs
   `topic0_2_opr`, not only the consecutive pairs.
4. **The watch step ran 441s against its 240s limit**, and provenance spent
   216s on one account: a throttled call slept 10+20+30+40s, the last after its
   final try, and nothing bounded the run. Each step now runs on one clock (140s
   and 200s), backoff is 2/5/10s, and a record cut short by a 429 keeps its
   findings and is re-resolved next run instead of hiding the account for the
   7-day TTL. Rerun under a fully throttled Blockscout: 131s and 192s, cursors
   kept, the failures reported.
5. **Blockscout's Arbitrum index has a hole:** blocks 507,912,970 to about
   508,546,9xx, 2026-09-22 21:41 to 09-24 20:07 UTC. It answers "Not found" for
   those blocks, "No logs found" for getLogs over them — the words of an empty
   range — and its block-by-time answers the last block before the hole, 22
   hours off. With a key, logs, the head and block-by-time come from Etherscan
   first; a Blockscout block-by-time answer is checked against the block's own
   timestamp; a whole-history read that fills a page is refused; an empty hop is
   unresolved, never "unrelated". **Any keyless Blockscout read of Arbitrum
   across that window, anywhere in this project, is suspect.**
6. **A credit "from the forwarder" is Circle's deposit wallet, not only a Circle
   message.** The dry run's "unresolved" $15.3M account had paid in its own
   HyperEVM USDC. The payer is read on HyperEVM in the credit's own block (the
   credit lands 0.36s after it): from Circle's CctpForwarder it is a message
   whose `MessageReceived`, in the same transaction, names the source chain and
   sender; otherwise it is a HyperEVM holder, whose funders are read through
   Etherscan on chain 999.
7. **The VM job map had drifted from the workflows** (`test_vm_jobs`).

Measured and left alone: all six engine funders are `unknown`, because rule 9
counts a wallet quiet only once it is measured on every chain it was seen on, so
the perimeter's `funder` role is empty in production; four of the six are
associates anyway.

Dry-run numbers: perimeter 13 members (core 3, deposit 5, identity 1,
associate 4), 9 put to HL, none active outside the core. Boundary, first run
before the fixes: 2,132 withdrawals in 345,601 blocks, 30 findings, all false;
after them, rerun under a fully throttled Blockscout: 0 findings in 131s, the
cursor kept and the failures reported. Provenance under the same throttle: 2
accounts in 192s — `0x1cb5b5c2…` ($15.3M) final `unresolved` (paid in from its
own HyperEVM address, whose funders need the Etherscan key), `0x96de0254…` six
Circle messages from the Arbitrum extension, marked for retry. Correlator
exits on the same data: **1,458 worth $3.388B before, 92 worth $0.275B after** —
91 of them into his four private exchange deposit addresses ($219.9M to
`0x8570c2ae…`), one $0.3M to a person (`0x1aa522b9…`), and all 146 of his HL
withdrawals resolved by nonce to his own addresses. What is left is exactly the
money that can come back out of an exchange into a new account.

**The first live runs (2026-10-06, after merging PR #63) found two more.** The
watch step read 2,136 Bridge2 withdrawals over 345,601 blocks and the 150 core
withdrawals by nonce through Etherscan in 35s, and the perimeter step took 40s.
But (1) that watch run came before any trace run had built the perimeter, so
on the config-only fallback his own payment to his HyperCore deposit address
`0x4aecac3b…` read as "his world funded an outside account" and **paged HIGH
— a false alert, delivered**. Findings true only if the far address is not his
are now held on the fallback and told only if they still stand once the
perimeter exists, and stored findings are judged again every run. And (2) the
provenance step crashed in 30s: with the key set, Bridge2 deposits now come
from Etherscan, whose getLogs writes zero as a bare `"0x"` (`logIndex`,
`transactionIndex`), and a deposit's USDC transfer is usually the first log of
its transaction. Neither could show in a keyless local dry run — **a reader
switched to a new source needs a run against that source before it ships.**

The next runs, now on Etherscan, found three more (PRs #66 and after):
Blockscout's v2 API answers **403 Forbidden to the GitHub runner**, so the
provenance and retro readers (inbound transfers, first gas, transaction logs)
read Etherscan first with the key; the key's plan is **3 calls a second** and
`utils.etherscan_get` paced 4, handing the refusal back as a failed read — it
now paces 0.34s and waits out a per-second refusal; and the **zero address sat
in his exchange family** (it "paid him" every USDC mint and is busy), so an
account funded by a mint read `same_exchange`, while mints, `0x2222…` and
Circle's deposit wallet came back as hop-1 funders. First successful live
provenance run: 28 accounts in 206s, 21 marked to retry the reads it could not
make.

Reading the live verdicts found the last two (PR #68): accounts that paid in
from **their own address** through Hyperliquid's Arbitrum extension read as
their own hop-1 source, pushing their real funders to hop 2; and the **Bridge2
contract** ("paid him" every HL withdrawal) sat in his exchange family as if
it were an exchange. And both caches outlived their code — perimeter families
are rebuilt by a daily pass and provenance records live 7 days — so the fixes
would have waited a day and a week; `RULES_VERSION` and `RESOLVER_VERSION` now
make a fix land on the next run. **A cache that outlives its code needs a
version stamp.** After #68, live: families rebuilt at once (`paid_him` 60 -> 11
entries, neither the zero address nor the bridge), the Bridge2 deposit feed
current to the head, the correlator's two pools complete (1,204 + 1,353
candidates, 0 matches against the 92 exits — a real no), and four large new
accounts (`0x96de0254…` $20.4M, `0xcfe27294…` $18.0M, `0x60a8c761…` $37.0M,
`0xd978850b…` $7.5M) traced to `0xee7ae85f…`, the Binance hot wallet his own
deposit address forwards into: `same_exchange`, evidence only — Binance is
everybody's exchange.

**The rule: index the edge, not the graph.** A table of his addresses joined
against a global feed of every crossing costs one lookup per event and scales
with the table; a forward walk costs a sweep per wallet, and its yield had
fallen to zero.

---

**The scanner's discovery checkpoint stopped saving for three days (2026-10-03
to 10-06, issue #57).** Every scan failed at "Prepare discovery checkpoint":
`compressed discovery checkpoint exceeds artifact budget`. Retention caps
ROWS (250,000 fills, 100,000 observations, 100,000 market events) and the
artifact budget is BYTES (48 MiB compressed); the last two checkpoints that
saved were 47.7 and 47.9 MiB, the store was 262 MiB with fills (92.9 MiB of
raw JSON) and observations (51 MiB) both exactly at their caps, and from then
on nothing fit. Because observation shards are deleted only after a saved
checkpoint, 465 piled up, and each run imported the same oldest 40 and threw
the work away with the failed snapshot - discovery was frozen on Oct 3 while
the shards ran toward their 7-day expiry. Fixed by `snapshot_within_budget`:
the owner's checkpoint is trimmed oldest-first (never active backfills, never
authority, never a shard) until it fits. On a copy of the real checkpoint under
a 44 MiB test budget: 2 rounds, 36,659 fills and 21,591 observations, 40.9 MiB,
all 22,199 authority snapshots kept. Found on the way: an empty protected list
made `wallet NOT IN (NULL)` - never true - so the first version trimmed no fill
at all. **A cap in rows does not bound bytes; a budget in bytes needs a byte
check before it is enforced.**

---

**The execution census never accumulated (2026-09-29 to 2026-10-06).** Commit
`bb21cb3092` moved the census state from gitignored `data/.local/` into the
committed tree so the population would build across ephemeral Actions runs. It
added the new `STATE = …/census_state.json` line above the old one and left
`STATE = DATA_DIR / ".local" / "execution_census.json"` in place, and the second
assignment won. Every run started from an empty state, walked the same
hash-ordered accounts and wrote `measured 1 / attempted 83` (2026-10-05), so
`is_discriminating`, which needs 20, never passed and the `execution_program`
vector could not vote. No test pinned the path; CI stayed green. Found while
designing the candidate study (spec 2026-10-06). **When a fix moves a path, test
the path.**

---

**Hyperliquid presence was judged on perp margin (found 2026-10-07).** The
identity row's `account_value` is `webData2`'s perp margin, and it reads 0 for
an account whose collateral sits in spot. The candidate study's plan used it as
"Hyperliquid-present" and would have excluded the POSSIBLE lead `0x84abc08c0e…`
($9.37M in spot, $80.0M of volume in 30 days, $0 of margin). The transfer graph
did the same: it marked 19 Hyperliquid users in the target's graph as not
trading, and five of them traded in the last 30 days (volume from $2K to $111M).
`0x84abc08c0e…` received $999,999.80 straight from the target on 2026-09-10
(UTC). Measured on their orders, three tag every order with a client ID (maker
bots: `0x84abc08c0e…`, `0x4c78a97cef…`, `0x07ae8551be…`) and two are web-UI
traders with no client IDs - `0xb663c9b86c…` (2,000 of 2,000 orders
FrontendMarket, in his markets xyz:SP500 and ZEC, account since emptied) and
`0x4a89709691…` (about 80% FrontendMarket) - and he clicks the web UI himself
(about 8% FrontendMarket), so their order habits do not exclude them. A new
wallet of his that kept its collateral in spot would never have read as trading
in his graph, nor been protected from the conduit pass, and the 2026-10-06
reading that "16 exist on HL, 0 trade" among his 412 depth-1 counterparties was
wrong for at least `0x84abc08c0e…`. Fixed by storing `portfolio`'s total value
and 30-day volume on every identity row (`hl_identity.parse_activity`, copied
into the roster as `hl_total_value` and `hl_month_volume`), and by judging graph
presence with `transfer_graph.trades_on_hl`: role `user` or `subAccount`, and
volume in the 30 days before the row was read or perp margin when it was read.
Holding value is not trading - the CONFIRMED config wallet `0x1419e75330…` holds
$56.7M and traded nothing in 30 days - and a row probed before the fields
existed is still judged on perp margin until it is probed again. That is the
reach limit: the conduit-pass protection sees only addresses the identity probe
refreshes, and the graph's conduits were not in the probe rota (one was), so
none carried `month_volume` (9 of its 145 traded $196.5M on Hyperliquid in 30
days): the first fix did not reach the case the exemption exists for. Fixed by
queueing the graph's conduits for the identity probe right after the roster's
leads (`scripts/check_identity.py`, 15 a run), and then by queueing the graph's
nodes ahead of the conduits, in the graph's own order: 182 of its 299 nodes had
never been probed either, so whether a wallet the target funded now trades on
Hyperliquid could not be known for them. At 15 a run, the nodes and then the
conduits (7 of the 145 are also nodes) take about 30 runs to read once.
**Perp margin is not presence: "trades there" is 30-day volume, "holds value
there" is total value - both live in `portfolio`, not `marginSummary`.**

---

**The execution-program CRITICAL path could never fire (2026-09-29 to
2026-10-07).** `scripts/check_execution_program.py`'s `roster_vector_map` read
each roster row's `address`, but every roster row is keyed `wallet` (measured
2026-10-07: 2,635 of 2,635), so the map was always empty,
`has_independent_vector` was always False, and "a match plus an independent
vector -> CRITICAL" (CLAUDE.md's execution-program row) could only ever page
HIGH. Its tests passed a hand-built map and never went through the function.
Found while the candidate study wired its tooling vote into the same vector;
fixed in commit `4d3b1bea9c` (reads `wallet`, falls back to `address`), with a
test through the roster's real shape. No discriminating match existed in that
window (the census measured 1 account of the 20 it needs), so no alert was
lost. **A reader of another writer's file is tested through that writer's real
shape, never a hand-built stand-in.**

The same fix made the next hole reachable, and the final review of the branch
found it (2026-10-07): `roster.detector_candidates` puts `known_self_wallets` in
the candidate set and a config wallet carries transfer and linkage vectors by
construction, so once the census becomes discriminating the treasury or
`0xf078969e...` reproducing his clip table would have paged CRITICAL "two vectors
agree", a false identification of a wallet already known. `build_report` now
marks a config wallet's match `known_self` and `decide_alerts` caps it at HIGH;
the alert says it is a KNOWN wallet of his now running his program, not a new
identification, and keeps the `execprog_<wallet>` cooldown key. The independence
filter is pinned too (a `bool(vectors)` mutant survived every test): a match
whose roster vectors are only `execution_program` and/or `behavioural` is HIGH,
never CRITICAL, so the study's own vote cannot corroborate itself. **When a fix
revives a dead path, audit what the path now permits, not only that it fires.**

---

**The study's T2 would have called any slicer his (found 2026-10-07, before it could
vote).** Spec §8.2 counted a stranger that cannot produce T2's rhythm (or T3's clip
strength) as a non-match toward the 200 strangers, and judged a candidate at the
looser of its own distance and his median month. The first production runs measured
the panel: **73 of 74 census strangers ran no slicer at all.** Counted as non-matches,
they made any rhythm "rare", so T2 measured "runs a slicer" — which T1 already
measures — while claiming an evidence ratio of ~65. Replayed on the real panel scaled
past 200, one studied wallet read tooling **FOR** on T2 alone: `0x02745fb27d...`, 100%
client order ids (he uses none), rhythm 0.70 from his against his median month's 0.39.
It would have cast an `execution_program` vote on the day the panel calibrated
(~2026-10-11), and his own months would have "passed" self-recall on T2 instead of on
his program signature. The operator decided, before any T2/T3 result existed, that a
stranger which cannot produce a statistic is **unmeasured** for that test, as an
undecidable style already was for T1: `calibration.judge_continuous` judges only
finite stranger values and stays `uncalibrated` until 200 produce the statistic, and
`panel_context` reports that count. On the same scaled panel his months read FOR on
T1 (LR 74), and the bot reads neutral. T2 now calibrates only once 200 slicers have
been measured, and T3 once 200 clip-comparable strangers have, so for now only T1 can
say FOR. **A non-match you could not measure is a non-match you assumed: when most of
a panel cannot produce a statistic, counting them as non-matches measures only whether
the statistic exists.** The Phase 2 gate (`scripts/check_phase2_ready.py`) holds
Phase 2 back on acceptance 3's negative half too: no wallet showing a trait he never
shows may read FOR or MIXED.

---

**The project found suspects and then forgot them (measured 2026-10-08; the casebook
fixes it).** The four strongest leads of September — `0xdd53c529...`,
`0x5b5d5120...`, `0xb83de012...`, `0x12e16e3d...` — all sat at WATCH with **zero
vectors and zero reasons**, positions 601-902 of 2,735; `peak_tier` was the only
trace that anything had ever been found, and `0x4aecac3b...` (the trace engine's
HyperCore deposit address) sat at #1,458. Every detector rewrites its `latest.json`
whole and the roster is rebuilt from scratch, so a lapse erased the evidence itself.
One lapse was not even a loss of coverage: `0xdd53c529...`'s dormancy handoff (born
two days into a six-day silence, score 0.43) disappeared because his p90 gap moved
from 5 to 6 days as his history grew, so the six-day silence stopped counting as
anomalous while the detector re-checked the wallet every run. The fact was permanent;
only the yardstick moved. **A detector's latest.json is a reading, not a memory.**
`src/casebook/` keeps a case file per suspect, forever: each evidence item with when
it was first and last seen and whether it is current, standing (a protocol fact),
lapsed (seen live, gone 24 h, cause unknown), refuted (a detector re-checked and found
nothing), historical (from git history) or invalidated. `scripts/backfill_casebook.py`
read all **592 roster versions** (one unreadable, skipped) in 7 minutes at ~63 MB:
**831 cases, 3,264 events, 5.4 MB**; 697 unknown, 2 known, 132 later graded a service
or not a wallet, and 301 rejected rows on record.

**The ranking is a Bayesian log-odds over a declared table, and evidence against
subtracts.** Prior 1:1,000; each kind has a log10 likelihood-ratio band and a basis
(only the candidate study's tooling LR is measured; direct transfers are estimated from
"2 of 412 depth-1 counterparties are his"); a family never sums its items, a second
family in a category counts half, and the three bands (now / central / ceiling) separate
what stands today from what history could support. Two calibration checks are reported
and were not tuned to: his known wallets rank **3rd** among 697 unknown cases on their
evidence alone, and the unknown cases' probabilities sum to **0.78** (a calibrated model
expects about 0.5-3). The September leads rank ~633 of 697: their positive evidence is
all historical (counted only in the ceiling, up to ~35% for `0xdd53c529...`) and each
carries a current style veto (they trade 6-12x more often than he does). The strongest
current suspects on Hyperliquid were the `0xb2f7374b...` / `0xd4758770...` /
`0x4196dc4a...` sub-account family ($22.5M; born two days into a 10-day silence of his)
and `0x3b2d7db2...` (born one day into a 9-day silence). The first live dry run read 30
of them on Hyperliquid with no failure and raised no event (a first read is a baseline).

**Keyless addresses were taking detector slots.** `roster.detector_candidates` (40
slots for dormancy, identity, agents and the HL surface) gave two to token contracts —
USDC on Base (`0x833589fc...`, #12, ranked up by 65 `funding_route` observations) and
USDC.e on Polygon (`0x2791bca1...`, #17) — and the behavioural scanner was scoring the
zero address, a party to venue trades. `src/not_wallets.py` now grades system addresses,
precompiles, canonical tokens (each confirmed on Blockscout or by reading `symbol()`
on-chain: Blockscout answered 403 for Arbitrum, Base and Polygon) and the pricing
registry as not wallets; the roster makes them INFRASTRUCTURE, the route index skips
them, market discovery excludes the configured addresses. Two existing test fixtures had
used `0x2222...2222` (HYPE's system address) and `0x5555...5555` (WHYPE, confirmed
on-chain) as ordinary wallets. **An address with no key is never a suspect.**

**What the casebook watches.** Each trace run re-reads due suspects with `portfolio`
(~70 under a 150 s budget; the dry run measured 2 s a read): never-read first, the top 25
every 12 h, accounts every 3 days, addresses with no account every 7. A suspect that
opens an account, starts trading after 30 quiet days or grows past $1M raises an event,
and for the top 25 or anything at ~1% and up, an alert — CRITICAL while he is in an
unusual silence (the dormancy-handoff shape), HIGH otherwise. Its best 8 Hyperliquid
suspects are pinned into every per-wallet detector after the operator's own pins, so a
lead the roster forgot is still measured. Spec:
`docs/superpowers/specs/2026-10-08-casebook-design.md`; format: `data/casebook/README.md`.

**A permanent record must be able to say "this no longer counts".** Self-review found
the `invalidated` status defined and never set: a funder later measured busy kept its
vote for ever. Every run now re-judges each item that rests on another address against
the whole-chain readings, whether or not a new roster arrived — the first version did it
only on a new roster, so a measurement landing on a quiet day changed nothing. It is
reversible, and only a measurement can reverse it: an address missing from the table,
or a table that cannot be read, keeps its verdict, because "we could not tell" is not
"measured quiet" (rule 5). The first replay invalidated four items, all "shares his
first funder" on the 2.28M-transaction hot wallet `0xf92402bb...` behind the referral
twins — carried over from roster versions before 2026-09-16, when the roster still
reported funders nobody had measured — and two of those cases were still explaining
their rank with the roster's own "Shares the target's original funding source". The
reason line now says what stopped counting and why, the CLI and its SQLite export carry
`invalid_reason`, and the funder item no longer claims "measured quiet".

**The backfill replayed the first day's rosters, and their money was void (found
2026-10-08, after go-live).** Every roster version from 2026-09-10 (the first in git,
06:27-15:33 UTC) was computed before that day's fixes: counterfeit tokens were priced as
real until 07:37, and until 17:54 a token quantity was booked as dollars (1,030,689,918 MAX
as $1.03B), every HL-native record counted three times and shared contracts read as private
deposit addresses. No roster ran between 15:33 and 2026-09-11 15:59, so "last seen
2026-09-10" marks exactly the evidence only those rosters reported. The casebook was
showing it: `0x207700bd...` "sent $1,030,689,919", and three `0x160...` look-alikes of
`0x160f6ef9...` credited with $45M, $17M and $6M of what was almost certainly counterfeit
USDC from address poisoning. History never counts in the central band, so no suspect's
likelihood was wrong, but the ceilings broke ties among the cases at the base odds (the
look-alikes sat at ranks 84-86) and the text stated amounts this project had already
proved false. `cases.void_pre_fix` now marks such money, linkage and correlation items
`invalid_reason` every run, drops peaks taken that day (an event keeps the figure), and
names the kind rather than the amount in the reason line. Replayed on `main`: 36 items, 23
peaks, no central or now band moved. **A backfill inherits every fault the history held;
when a fix lands, ask what the replay of the days before it still says.**

**A forgery of his own wallet reached POSSIBLE and casebook #3 (found 2026-10-08,
verifying the casebook's go-live).** `0xf078170f…f19e` shares the first and last four hex
characters of `0xf078969e…f19e`, his known self-wallet: address poisoning. The target's
daily Arbitrum sweep held three spoofed transfers "from" him of 7,999,999.81 of a fake
USDC whose symbol is Lisu, Armenian and Cherokee look-alike letters joined by invisible
Khmer vowels, plus 1e-9 ETH dust both ways and a phishing "claim" token. All were stored
as clean money: `spam.is_lookalike` anchors only on the volume each counterparty moved
inside the batch being swept, and this batch held nothing with `0xf078969e…`; his declared
wallets were passed in only as protection from being called forgeries, never as anchors.
The roster then counted the edges as a transfer with the target (any amount) and its
first funder as the target, two votes on $0. A replay of the rule on `main` found four
forgeries in the live roster (two POSSIBLE) and eight among the casebook's cases, five
of them from roster history the roster no longer lists (two copies of the treasury
`0x1419e753…`, three of the target), still ranked 78-201. Now `spam.lookalike_of` makes
his declared wallets anchors at collection for records proven to carry nothing (9 of that
day's stored records; ETH dust whose price could not be fetched is left alone, unknown not
nothing), the roster grades their forgeries INFRASTRUCTURE ("forgery of his wallet …:
address poisoning"; records kept, non-destructive), and the casebook excludes them on every
run whether or not the roster lists them. All three spare a look-alike that moved real
money with him (≥ $1K): it might be his own vanity wallet, the very thing hunted, and a
human tells that apart from a poisoner he paid. The first version convicted every record
on the anchor; the pre-push hook's `test_spam_ground_truth` caught it destroying a $1,000
transfer, and the rule was narrowed rather than the test. Two gaps the same records exposed were
followed up the next day (below): the homoglyph fold now maps these Lisu/Armenian/Cherokee
letters, and the dust turned out to matter only where its price was NEVER fetched. **An anchor that has to turn
up in the same batch as its forgery is a net with a hole the size of a quiet day.**

**Two leads voted on ETH dust whose price was never fetched (2026-10-09).** Asked to check
every POSSIBLE lead whose transfer vote showed under $1K of money with the target, eleven
came back from a query of the roster alone, and that count was wrong: the roster row
carried the target totals but not `self_flow_usd`, the config-wallet money a two-hop
vote rests on, and six of the eleven had moved $16K-$120M with his wallets; two more were
real Hyperliquid sends to him ($963, $31) and one a sub-account of the account he paid
$1M. Two were noise: `0x1606060b…` (1e-7 ETH to the target, 2026-06-01) and `0x3779a5d7…`
(0.0001515 ETH, 2025-07-23), both stored `price_unavailable` and never repriced (the free
price tier serves 365 days, and the 2026-06-01 group had never been asked). The graph keeps
an unvalued edge on purpose, since discovery runs on edges, and `edge_passes_dust` lets an
unknown value through; the vote read any edge with the target. Bounding the value with
the highest cached price was considered and dropped: POL's nine cached days top out at
$0.11, far under its history, so it would delete real transfers. Instead a transfer with
the target now votes only from $1 MEASURED (`roster.DIRECT_MIN_USD`), the existing
principle that an unvalued edge can never satisfy a value threshold; a $5 test transfer
still votes and gas funding keeps its own linkage vote. Replayed on `main`: 12 graph nodes
lose the vote, 171 keep it, none gains, and only those two change tier (POSSIBLE to WATCH;
the rest are services or forgeries). The casebook now reads `graph_reach_only` without a
transfer vote as a refutation, so their items end `refuted`, not `lapsed`. The row now
carries `self_flow_usd`, and the homoglyph fold maps the measured letters. The repricing
gap itself was smaller than recorded: the graph re-judges dust from the stored value every
build, so a repriced record was always caught. **When a lead looks unbacked, read the
record the vote was computed from, not the summary written beside it.**

**The scan paged HIGH twice for a benign listing lag (2026-10-08/09).** Three scan runs
(10-08 12:18 and 13:33, 10-09 12:46 UTC) failed in the step "Acknowledge persisted
observations and bound artifact storage" (`scripts/discovery_artifacts.py cleanup`): it
lists the repo's artifacts and refuses to prune unless the checkpoint uploaded about half
a second earlier is in the list, and GitHub's listing had not caught up (6 artifacts in
all, newest first, so not pagination). Nothing was lost: the refusal keeps every
artifact, and each next run restored the very checkpoint the failed one could not see
(11550337811, 11553934672, 11617427754). The first failure each day opened "[pipeline]
scan workflow failing" (#78, #83) and pushed HIGH to the operator's phone; the 13:33
failure fell inside that issue's 6-hour re-ping window. A first read of the log blamed
the push step, because the echoed script carries the text "cannot rebase: You have
unstaged" in a comment; the push had in fact succeeded after one rebase. `cleanup` now
re-lists up to four times, 10 s apart, before concluding the checkpoint is missing; a
checkpoint that never appears still refuses, and a test pins the wait inside the step's
2-minute limit. Its JSON reports `listings`: 1 is the normal case, more is the lag being
absorbed. The lag is intermittent: none of the 61 runs from 10-09 14:01 to 10-12 failed
on it. **Grep a CI log for what the run printed, not for what its script says in
comments.**

**The sharpest vector was muted by its own census, and the tape was being thrown
away (2026-10-12).** The execution-program vote waited for a p99 over 20 COMPARABLE
controls — strangers carrying a constant-clip table on two or more of his coins —
and after 252 leaderboard reads there were 2. At that rate (one per ~125 reads) the
vote was years off, while the thing the census was failing to measure was the
rarity itself: almost nobody runs a fixed-clip slicer on his coins. A stranger can
reproduce his sizes only if it is comparable, so P(match) ≤ P(comparable), and
P(comparable) is a binomial proportion measured over 252 reads whose Wilson 95%
upper limit is 2.85%. `execution_program.bounded_rare` lets a STRONG match (ratio
≥0.75 over ≥3 clips, or rank-structure rho ≥0.9 over ≥4 coins — the identity of 4
is 1 in 24 by chance, of 3 it is 1 in 6) vote when that ceiling is ≤5% (LR ≥20); no
bar moved and the bound assumes every comparable stranger would match in full.
`rarity_path` names the path and the alert says which coins matched — round sizes
on majors are common, ZEC 1 / SILVER 20 / NEAR 250 are not. `merge_census` takes
the LARGER ceiling of two populations, because the detector's candidates are drawn
from wallets trading his markets, where comparability is likelier than on the
leaderboard at large. The committed `census.json` was regenerated from the committed
state so the gate reads the bound on the next trace run. **A statistic that cannot
form is sometimes the measurement.**

The tape (`tape.yml`, a ~150 s window of his 43 markets every run) saw 461 distinct
takers in a 90 s probe — 7-19 on each of his `xyz:` markets — and kept nothing but an
exact-clip burst. `src/tape_census.py` folds every window into a bounded per-wallet
sketch (sizes per coin, first/last seen; 3,000 wallets, ~0.5 MB compact, comparable
sketches evicted last) and reads it three ways: a second execution census on the
takers of his markets (the reference class the detector actually draws from), a
venue-wide screen for his table or its rank structure (hits become `tape_census`
candidates, and `check_execution_program.select_candidates` now reserves a slice for
registry leads — a registry-only wallet carries no vector and sorted below every
wallet with one, so a tape hit was otherwise never read), and newcomers in size on a
rare market whose REAL birth is read from `portfolio` and judged against his
silences — the closed anomalous gaps and, new, the one open right now, which
`handoff_score` cannot see because it is not yet a gap in his day list. A newcomer
born inside one alerts through the dormancy detector's own alert and key. Live
120 s probe: 700 wallets sketched, 7 judgeable, 0 comparable, 15 newcomers ≥$25K,
8 births read, none in a silence (he traded that day — correct).

And one quiet digest a day (`src/digest.py`, `scripts/send_digest.py`, watch.yml at
07:00 UTC, LOW priority, outside delivery health): the owner could not tell a quiet
day from a dead system, because only CRITICAL and HIGH reach the phone. Rendered
from production data on the first run it said: last fill 8 h ago, silence 0 d
against p90 7 d, $84.3M, 0/0/21 beyond his known wallets, gate closed (ceiling
unmeasured until the regenerated census landed), and the two pages of the previous
24 h — the 9.3-day silence and the stalled frontier.

**The mission was widened (2026-10-12, operator's instruction).** It had read "find
this trader's other Hyperliquid wallets, and catch him the moment he moves to a new
one"; the operator asked for the project to "track in general / identify his other
wallets (to help with copy trading him)", not only the migration. The deliverable is
now the COMPLETE, CURRENT set of Hyperliquid wallets he operates, each with its
evidence — a migration is the urgent special case of a new member appearing, and a
wallet he already runs beside this one is the other failure. Reflected in CLAUDE.md
(mission, "what counts as a result", a rule that an idle CONFIRMED wallet stays in
the set), README, PRD, the dashboard home, the phone-facing daily digest (a "His
other wallets" line read off the close watch: known and CONFIRMED only, never a
wallet watched as a question) and the project memory. No detector changed: every
vector already produced "a wallet of his" rather than "a migration".

---

**Discovery had been dead for almost a month, and the stall alert could only see the
last six days of it (found 2026-10-13).** The transfer graph's frontier queue read
**0 on every run from between 2026-09-14 (80 queued, 8 expanded) and 2026-09-18**, and
stayed there: `ok`, 0 lookups, 0 eligible, run after run, while the ledger of finished
wallets sat at 2,219 → 2,232. Two defects, one in each half of the walk.

*The frontier could only shrink.* A wallet at depth 2 or deeper entered the walk only
through `frontier_queue`, written by the run that expanded its parent. The parent then
sat in `expanded_ledger` for ever, and nothing ever re-queued its children — a refresh
re-sweeps a ledger wallet but queues only edges it has never seen. So the moment the
queue reached zero (here by draining normally; a lost file, a schema migration or a cap
would do the same) depth-2+ discovery was over for good, and every run reported `ok`
because an empty frontier is what "finished" looks like. The stored (trimmed) edges
alone named 182 unexplored, non-service recipients of explored wallets; replayed offline
over the full 1,497,741-edge set the rebuilt frontier held **68,336 pending wallets** (of
the 2,000 retained by chase priority: 554 at depth 2, 1,432 at depth 3, 14 at depth 4),
with `0xd4758770…` — a casebook suspect, $51.4M — third. The walk had been declaring the
graph complete at `max_depth_reached 2` against a configured 4.
`expand_frontier` now REBUILDS the frontier from the edges on every run
(`_ledger_children`: every expandable edge from a ledger wallet to a wallet not in the
ledger, at the parent's walk depth + 1, services excluded); the persisted queue is a
cache of that, never the only copy, and `frontier_reseeded` reports how many pending
wallets the queue had lost. Truncation stops being permanent for the same reason.

*The refresh schedule livelocked on services.* `schedule_refreshes` takes the ten most
overdue ledger wallets each run. A service suppressed by the walk is written into the
ledger (`explored[w] = None`), so it joins the schedule — and when its turn came it was
suppressed again without `record_refresh`, so it stayed due and held the same slot on
the next run. By 2026-10-13 the ten oldest due entries were all exchange contracts and
routers (`0x88888c03…`, the zero address, 1inch's `0x1111111254…`), **all 2,232 wallets
were overdue (99–371 h) and only 25 had ever been successfully re-read.** The schedule
now skips services (and the target) before it draws the slice, and the suppressed
branch records the check anyway.

*Why the alert saw six days of it.* `alert_discovery_stalled` keys on `wallets_expanded`,
which a refresh also sets, so the five "failed" refresh lookups of 2026-09-30/10-03 and
the two of 2026-10-08 each reset the clock. It then fired correctly on 10-10, 10-11 and
10-12 (36.7 h, 61.0 h, 85.7 h) and nobody acted on it, including the session that put it
in the first daily digest. The alert was right; what was missing was the diagnosis above.
Two costs of the rebuild, found by the same replay: ranking a level with the raw edge
list was O(edges) per wallet (the walk's own priority call now uses the `EdgeIndex` the
final ranking already had, built once), and the preparation ran on the LOOKUP clock, so
the replay deferred every lookup as "time budget exhausted" having made none — the walk's
clock now starts at the first lookup and `prepare_seconds` is reported (measured: expandable
filter 5 s, service detection 10 s, depths 1 s, children 2 s, index 1 s), and the per-pass
service recount (10 s each, once per refresh pass and per level) runs only after a pass that
added edges. A `transfer graph` blind check (`feed_health._graph`) reports a walk that spends
no lookup for six hours with a ledger behind it. Tests: `tests/test_frontier_rebuild.py`.
**A collection that can only shrink dies silently; make it a function of the facts it is
derived from, and ask what RECORDS a step that skips.**

*Verified live, and one more thing found (run 38331502967, 01:29 UTC).* The first run with
the rebuild made 4 lookups, 13,530 new edges, `frontier_reseeded` 69,956, 2,000 retained,
`0xd4758770…` third in the queue, preparation 3.8 s. All four lookups were REFRESHES: due
re-sweeps run first, each costs 20-40 s across seven chains, and the 150 s walk was spent
before any of the 70,235 pending wallets got a look — the schedule would have starved the
frontier for ever. Refreshes now stop at half the walk's time (`REFRESH_TIME_SHARE`); a
deferred one stays due and leads the next run. **When two queues share one budget, neither
may be allowed to spend all of it.**

---

**The tape was a 12% sample, and a keyless feed of every fill on the venue was
sitting in public (found 2026-10-14).** Asked to research broadly, the session
audited Hyperliquid's full info surface against the 28 request types the code uses
and measured two external sources. The explorer websocket (`explorerTxs`) is NOT
the order flow (82 BTC orders from 31 users against 138 BTC trades from 99 takers in
40 s; 97% post-only) and is rejected as a program screen. **SQD's public portal**
(`portal.sqd.dev/datasets/hyperliquid-fills`) is the real thing: every fill, with its
user, filtered server-side by coin or user, real-time, back to block 750,000,000, no
key. 20 min of his 43 markets came back as 63,318 fills from 2,718 distinct takers
(15.6 MB) in one request in one second; the first unfiltered probe hit an overload
(HTTP 529, `retry-after: 10`) twice before answering. `src/fills_feed.py` reads it
strictly (a failure raises; an empty page is never "the present") behind a block
cursor that never moves past an unread range; `scripts/collect_tape.py` now folds
every fill since the last run — ≤60 min, 3x the cadence — into the same sketches,
census and newcomer path, the websocket window as fallback. Live dry run (sandboxed):
56,612 fills, 14,695 taker orders, 2,227 takers over 1,208 s in 18 s end to end,
judgeable sketches 165 (was 7), comparable 6 (was 0). Two consequences: the tape
census will reach its 200-judgeable bar within a day instead of never, and "rare
market" could no longer be a fixed 40 takers (`xyz:MU` already carried 103 under
full coverage against 1,095 on BTC), so `tape_census.rare_bar` reads rarity as
≤10% of his busiest market's takers.

**Co-firing (`src/cofire.py`).** The same feed carries his own fills, so the one
timing reading a copier cannot fake — who opens his bursts WITH him, to the second —
is now measured continuously rather than at decision resolution over 21 days where he
makes too few decisions to test. Chance is corrected per wallet from its own order
rate on that coin and side during his bursts. The first version judged lead/follow on
the nearest of his orders and called a copier 1.5 s behind a tie: inside a burst his
clips are 1.75 s apart, so 1.5 s behind one is 0.25 s ahead of the next. Lead, tie
and follow are now judged once per burst on the wallet's earliest order against his
first; a hit needs ≥10 events over ≥3 bursts, lift ≥5 and ≥25% of bursts opened
before or with him. Hits are `tape_cofire` registry candidates and context, never a
vote, until the lift's base rate is measured. He made no order in the dry run's
window, so the first live reading is still to come.

**Measured and rejected the same day:** account abstraction mode (his two main
accounts run `unifiedAccount`; so do 59% of 240 takers of his markets), HYPE staking
as a vote (10% of the same stake). Both his and the population's readings are in
CLAUDE.md. **The detectors now rotate through the tape population** (6 a run into
agents, sub-accounts and dormancy; `roster.tape_rotation`) and the digest carries a
Discovery line and the tape's coverage. **When a public source can answer the
question the sample was built to approximate, measure it before improving the
sample.**

---

**The casebook's top lead read by hand (2026-10-14): `0x793a3e8a…` is two-way with
`0x160f6ef9…`.** The case rests on one item — it paid his private deposit address
`0x734c9213…` $3.5M on 2025-09-20, the address his cluster paid $2M — and ranks at the
prior. Read on Ethereum (Blockscout, 161 transactions, 372 token transfers, no label), it
moves money BOTH WAYS with `0x160f6ef9…`, the wallet that sent the target $100.56M and
is two-way $180M with him: 641.5 ETH and 550 ETH in (2024-07/08), 617 ETH out (2025-05),
1,651 ezETH in on **2025-09-20 — the day it paid the deposit address** (a 0.15 ETH test
went first), $500K + $400K + $655K USDT in (2025-09 to 11), 1,768 stETH out (2026-02),
$106K USDC and 50 wstETH out (2026). It uses Aave (variableDebtEthUSDT), holds stETH,
and bet on bimarket.io binary markets. The address-poisoning forgeries aimed at it mimic
exactly `0x160f6ef9…` and `0x734c9213…`, which only happens to an address that really
pays those. Neither it nor `0x160f6ef9…` has a Hyperliquid account (`userRole` missing),
so neither is the deliverable; but together they are the person's wider wallet family,
and an HL account funded by either would be his. **Operator's call, not the code's:** if
`0x160f6ef9…` is judged his, adding it to `config.known_self_wallets` makes `0x793a3e8a…`
a two-way counterparty of the cluster (transfer vote + deposit-address linkage →
PROBABLE) and extends the perimeter and provenance to both. Nothing was promoted.

*Verified live (tape run 38621523778, 19:11 UTC):* source `sqd`, 48,306 fills, 12,396
taker orders, 2,085 takers over 1,189 s in one request, cursor persisted. First
consequence, and a measurement rather than a fault: with the whole population of his
markets in the sketch the tape census read **212 judgeable, 24 comparable, Wilson ceiling
16.3%** (the sampled tape had read 7 and 0), and `rho_p99` 1.0. `merge_census` takes the
larger of the two ceilings by design, so the execution-program vote gate (≤5%) is now
CLOSED until a path to a smaller measured ceiling exists — the leaderboard's 2.85% was
the smaller population's figure, and the takers of his markets are the population the
detector actually draws from. An exact-clip match on rare coins still reaches HIGH as
a census-rare match; nothing votes on structure alone while rank structure is this common.


## 2026-10-14 — co-firing over his whole history; his book on the phone; the decision queue

**Why.** After eight months the set beyond config is empty, and the vectors that
can find a wallet funded across a custody gap are behavioural. The co-firing
detector (built that morning) had seen none of his bursts; the project held 296
of them locally and SQD serves every fill around each, keyless. The owner
copy-trades by hand and the watch discarded his book every run. Two decisions
(`0x160f6ef9…`, `0xb83de012…`) had waited weeks unseen.

**Built** (branch `feat/cofire-history-positions-decisions`):

- `fills_feed.header_at` / `BlockIndex.block_at`: a block for a timestamp by
  interpolation search on header-only reads (~0.1 s each; the dataset starts at
  block 750,000,000 = 2025-10-02 16:24:56 UTC). **Measured:** the portal's
  529 "overloaded" is answered per request SHAPE — the same block refused at span
  400 and served at span 10 in the same second — so a refused header read tries
  four other shapes before waiting the retry-after, and `stream` halves a refused
  range before waiting and widens again once served. 28 of 48 cold reads were
  refused on the first probe and every lookup still converged; a dense index
  answers in <1 s.
- `src/cofire_history.py` + `scripts/census_cofire_history.py`: sessions (60 s
  gap across all coins), ±15 min padded windows per session sliced at 60 min,
  `cofire.fold_window` with the target alone as "him", known wallets as
  controls, base rate with deciles, resumable by session key, bounded per run
  (tape.yml folds 4 sessions a run; the full history ran locally in ~2.5 h).
- `src/positions_watch.py` + `check_watchlist.notify_positions`: books, diff,
  one notice, aggregate; baseline on first read; `data/watchlist/positions.json`.
- `src/decisions.py`, `send_digest.write_decisions`, `casebook.py rule`.
- Tripwires page: three cards (Needs your ruling, His book now, Co-firing over
  his history); digest lines for the queue and the history census.

**Measured.** All 294 sessions read (3 refused by the portal with 503s and a
read timeout on the first pass, read on the second): all 92,833 of his taker orders folded; **1,127 strangers with ≥10 events, 0 clear the bar**; lift
deciles p10 0.76 / p50 1.19 / p90 1.83 / p99 5.76; lead-share p90 0.25, p99
1.0. **His known wallets `0x1419e75…` and `0xf078969e…` never appeared on his
tape in any session.** So the method is NOT validated on him (he has never
worked two of his known wallets together) and the venue-wide answer is that
nobody opens his bursts with him beyond chance. Recorded as a bound on the
vector's reach: a second account of his, if any, is not worked in the same
seconds, and the live detector's bar is rare (<1 in 1,127).

**Rulings taken without the operator** (each recorded with its cost): position
notices at default priority (may sound; `POSITION_NOTICES=0` silences); the
decision queue's bar at p_now ≥0.3% and 30-day watch questions (a longer queue
is ignored); the casebook model's `cofire` LR is NOT changed (rule 4 — a bump
needs a hit to calibrate against, and there is none).

**Not built:** his own fills 2025-10 → 2026-02 by user filter (~2,000 requests at
the measured 222K blocks per user-filtered request); PnL-series correlation off
leaderboard snapshots (no series is kept).

## 2026-10-15 — history moved out of CLAUDE.md (prompt audit)

Moved verbatim; CLAUDE.md now keeps only the current rule each passage taught.
Line numbers below are CLAUDE.md's before the move.

### The "collected but not wired" section (every item since wired or removed) (CLAUDE.md lines 325-374)

## Vectors collected but NOT wired into detection — pursue these

- ~~`data/agents/`~~ — **wired 2026-09-10** (`d1a0de06b`), and this bullet went
  on claiming otherwise until 2026-09-12 while the table above already listed
  the vector as working. `agent_links.py` + `scripts/check_agents.py` run in
  `trace.yml`, `roster.py` reads the result as `VECTOR_AGENT` — the one vector
  that CONFIRMs alone — and the close watch asks `extraAgents` per wallet.
  The live answer is a real and useful **no**: 120 wallets, 49 agents seen,
  **0 shared, 0 naming-family hits, 0 linked to the target**. His frontend
  agent `0x98cf3fee…` and the watched wallet's named bot agent `0x1e8695b7…`
  each resolve by `userRole` to their own owner and to nobody else. Worth
  keeping written down: the strongest vector in the project has been asked and
  does not connect `0xdd53c529…` to him, which is evidence to weigh against the
  amount/timing match rather than a gap still to be filled.
  **Re-measured 2026-09-12 and the same numbers now mean something different.**
  That reading was taken over a candidate set that did not CONTAIN
  `0xdd53c529…` — it sorted 166th and the cap was 120, so `0x1e8695b7…` was
  never in the index and the "no" was an absent read wearing the shape of an
  answer. With the set fixed it is 120 wallets and 49 agents again, still 0
  shared and 0 linked, and now it is an answer. `naming_families` is `{}`
  correctly: `0xfc667adb…` runs 33 agents named `chip_oe02b…chip_oe33b`, but a
  template used by ONE account is a habit with nothing to travel between, and
  the vector looks for a scheme crossing accounts.
- ~~`data/orders/`~~ — **wired 2026-09-10** as the `order_profile` dimension.
  54,866 records were being collected and never read. It discriminates hard:
  the target is 94.6% `Ioc` limit slices with **0% cancels and 0% client order
  ids**, while all three correlation leads are ~100% cancels and **100% client
  order ids** (bots). Now IN the backtest too, split by the same calendar days as
  the fills (verified disjoint: 0 shared oids, 0 shared days), with strangers
  given the same dimension so the target cannot score on one nobody else could
  earn.
  **Corrected 2026-09-29: not "manual TWAP".** His limit sits EXACTLY 5.0% through
  the book on 99.4% of orders — the hyperliquid-python-sdk `market_open` default
  (`DEFAULT_SLIPPAGE = 0.05`) — fired at one round base size per coin, ~1.7s
  apart, in runs of tens to thousands, closing with `market_open` too. It is a
  SCRIPT. That is a stronger fingerprint than `order_profile` captures, and it is
  now its own vector (`execution_program`, below); the ~8% `FrontendMarket` orders
  are his web-UI clicks.
- ~~`data/twitter/`~~ — **removed 2026-09-10**. It was three empty directories
  with no collector and no reference anywhere: scaffolding for an intention
  never built, not data going unused. X's API is paid and scraping is fragile
  and ToS-questionable, so it is not being built. The free equivalent of the
  same idea — a human-chosen label that travels between accounts — is agent
  NAMING SCHEMES, now in `agent_links.naming_families`.
- ~~`data/vaults/`, `data/referral/`, `data/subaccounts/`~~ — **wired
  2026-09-16** as the HL account surface (see `docs/incident-log.md`). They were asked about the
  target alone, and for him all three are empty, so the scanner's overlap checks
  returned early for every wallet — and `_check_referral_link` read
  `referrerAddress`/`referredUsers`, keys the endpoint never sends, so it could
  not have found a link anyway.

### A flat wallet is unknown, not dissimilar (2026-09-12) (CLAUDE.md lines 434-449)

- **A flat wallet is unknown, not dissimilar (fixed 2026-09-12).** Looking for
  the above found rule 6 inside the scorer: `compare_leverage` returned **0.0**
  when either side held no open positions, and leverage is computed FROM open
  positions. Measured on the live scan, **69 of 174 candidates (40%)** carried
  exactly 0.0 — median score 0.1531 against 0.2980 for the 105 with a real
  reading — while every sibling dimension already renormalised (`hold_duration`
  119 None; `timing_profile`, `loss_handling`, `order_profile` 174 None each).
  It now returns `None`. Recomputed on those 69: median **+0.0433**, max
  **+0.0719**, three then clear 0.55 and the top one goes 0.5247 → **0.5966**.
  **Why this is a fix and not tuning:** a newly migrated wallet is
  disproportionately likely to be FLAT at the moment it is scanned — just
  deposited, no book open yet, or just closed out — so the artefact ran
  precisely against the population this project hunts. It barely touches the
  backtest (−0.0085 → −0.0082, still rank 2, still FAILING) because the
  backtest's strangers are drawn from the scan's top scorers, who mostly hold
  books. No weight and no threshold was changed.

### Rule 4: the backtest run table and how the target entered his own lineup (2026-09-10 to 09-16) (CLAUDE.md lines 540-603)

   **Read the margin from the file, not from here, and read it as a property of
   the LINEUP.** Measured across three consecutive runs with the scorer
   unchanged and his own windows identical (older 2026-05-25→08-04, recent
   2026-08-05→09-06):

   | run | self | best stranger | margin | top stranger | rank |
   |---|---|---|---|---|---|
   | 2026-09-10 09:51 | 0.5864 | 0.5503 | +0.0361 | `0x5b5d5120…` | 1 |
   | 2026-09-10 09:58 | 0.5864 | 0.5495 | +0.0369 | `0x5b5d5120…` | 1 |
   | 2026-09-11 02:11 | 0.5880 | 0.5783 | **+0.0097** | `0x97cc9bb5…` | 1 |
   | 2026-09-12 00:06 | 0.5880 | 0.5965 | **−0.0085** | `0xe2ad3768…` | **2** |
   | 2026-09-13 → 09-16 | 0.588-0.6593 | ~0.698 | negative | **the TARGET** | 2-3 |
   | 2026-09-16 (fixed) | 0.6593 | 0.5924 | **+0.0669** | `0xc435249d…` | **1** |

   His own score moved +0.0016 then stopped moving entirely. The margin fell by
   two thirds and then **went negative** because a closer-matching stranger
   turned up in the lineup each time — a different wallet on every run. So a
   shrinking margin is not evidence the scorer got worse at recognising him, and
   a single run's number is a snapshot of who happened to be drawn that day,
   never a trend. That is exactly why chasing it with weights would be fitting
   to the draw.

   **It PASSES as of 2026-09-16, and it was the lineup all along — the target
   was in it.** For four days the "closer-matching stranger" beating him was
   **himself**, at ~0.698 against a windowed self-match of 0.588-0.6593. The
   reading above that a shrinking margin says nothing about the scorer was
   right, and understated: on 09-13 the margin stopped being a measurement at
   all. Removing that one row — changing no weight and no threshold, which
   rule 4 forbids — gives **self 0.6593, rank 1 of 20, margin +0.0669** against
   the required +0.05. `passed: true` for the first time.

   How he got in: `scan_priority_targets` had no target exclusion while the
   leaderboard sweep one screen below it did. Six sources feed that priority
   set and any can name him; what actually did was **three fund-flow findings
   whose source and destination are both him, worth $0.00004 each**. The cost
   was three deep, and none of it looked like a bug:

   - `backtest.py` scores every row of `data/scans/latest.json` as a stranger,
     so the validator ranked him behind himself and reported FAILING;
   - `roster.behavioural_is_trustworthy()` reads that verdict, so **a whole
     vector stopped casting a vote** while nothing said so;
   - `risk.py` takes the top candidate's score, so he paid the **full 22 of 22
     points for trading like himself** — a third of the 64.7 ELEVATED standing
     on 09-16, and the `CRITICAL: Migration Risk 75/100` that fired on 09-15.

   Three guards, because the contamination is durable at a different stage in
   each: the priority set (where he gets in), `persist_candidate` (whose
   per-wallet file outlives the scan that wrote it — `latest.json` is re-globbed
   and sorted on a `best_score` that only ratchets, so one contaminated scan
   pins him at the top for ever), and the backtest's stranger loop (the
   instrument that validates the scorer must not be fooled by a file it did not
   write). The stored `0x45d26f28….json` — 27 entries, every one 1.0 — was
   deleted and the rollup rebuilt.

   **A validator drawing its lineup from a shared file must be told who it is
   looking for.** Nothing here was a scoring error; the scorer was being asked
   to tell the target apart from the target. And the asymmetry was visible in
   two adjacent loops for four days — **when one loop is guarded, ask what
   guards the other**, the same rule `extraAgents` and `webData2` already cost.

   Expect 7 wallets to move WATCH → POSSIBLE when the behavioural vector starts
   voting again (one vector each, confidence 0.0). None reaches PROBABLE, so
   none enters the close watch. Read the file, never this table, for the
   current number.

### The local dispatcher: install, eviction, battery and visible-window history (2026-09-12 to 09-17) (CLAUDE.md lines 1011-1085)

- **A local dispatcher now drives the crons (2026-09-12).**
  `scripts/dispatch_workflows.ps1` runs from Windows Task Scheduler on the
  operator's machine every 5 minutes and dispatches `watch.yml` (10 min),
  `collect.yml` (15 min) and `trace.yml` (30 min) whenever the newest run is
  complete and older than the interval — never while one is queued or
  running, and a cron-started run counts, so the two schedulers do not
  double up. Measured at install: watch.yml's scheduled runs were 119-145
  minutes apart, and collect.yml's last run was **240 minutes** old against
  its 15-minute cron. Only while the machine is on; GitHub's crons remain
  the fallback. Log at `%LOCALAPPDATA%\Ezekiel\dispatch.log`; remove with
  `schtasks /Delete /F /TN "Ezekiel workflow dispatcher"`. The repo is public,
  so the minutes are free.
  **It must not queue behind a busy group, and now does not.** A dispatched
  collect at 04:26 sat pending behind trace in `data-commit`; collect's own
  cron fired at 04:35 and EVICTED it (run 34673027518, "cancelled") — a group
  holds only one pending run. Nothing was lost, since the evicting run does the
  same work, but the dispatch bought nothing. The script now checks every
  workflow in the group first and skips instead. Splitting the group would be
  the better fix and is deliberately NOT done: it needs a proven
  single-writer map, and a wrong one is the lost-update bug this repo has
  already paid for once.
  **Nor may it send two runs into one group in the same tick (fixed
  2026-09-17).** The busy check ran once, before any dispatch, so when collect,
  trace and scan were all due it sent all three within four seconds (04:10:54
  to 04:10:58): collect started, trace queued, and scan's arrival evicted
  trace (run 35180941359, "cancelled" — a red mark in the Actions tab for work
  that was never lost). Both schedulers now dispatch at most ONE workflow per
  group per tick, the most overdue as a multiple of its interval; the rest go
  on a later tick. `-DryRun` logs the decisions without dispatching. Measured
  after the fix: 44 runs from 04:20 to 07:10, none cancelled or failed.
  **`schtasks /Create` silently kills it on a laptop — install with `-Install`
  (2026-09-12).** Registered with the documented `schtasks` line, the task
  carried `DisallowStartIfOnBatteries` and `StopIfGoingOnBatteries`, both TRUE
  by default. The machine went to battery and the dispatcher **stopped dead
  after two runs**: measured at 06:05 UTC the log held six lines — 04:06 and
  04:39 — against the ~36 lines an hour it writes when alive, and `watch.yml`
  had last run 65 minutes earlier against its 10-minute cadence. So the
  mitigation for GitHub's 198-minute blind spot spent its first two hours
  dead, in exactly the way it was built to prevent, and nothing said so.
  `schtasks /Query` was no help: it reported `Status: Ready`, `Last Run Time:
  30/11/1999` and `Last Result: 267011`. The power state is what tells you —
  `Get-CimInstance Win32_Battery`, `BatteryStatus=1` is discharging.
  The registration is now a `-Install` switch on the script itself rather than
  a comment, because settings that keep it alive belong in version control
  next to the thing they keep alive: `-AllowStartIfOnBatteries`
  `-DontStopIfGoingOnBatteries` (the defaults that killed it),
  `-StartWhenAvailable` (run on wake instead of skipping every occurrence
  missed while asleep) and `-ExecutionTimeLimit 10m` (with `IgnoreNew`, a hung
  `gh` would otherwise hold the only permitted instance for the 72-hour
  default — the same silent death by another route). Verified on battery at
  36%: `LastTaskResult 0`, next run 3 minutes out, and it immediately
  dispatched a `watch.yml` that was 111 minutes stale.
  **A tripwire that can die quietly is worth what a dead tripwire is worth.**
  **It also ran in a VISIBLE window until 2026-09-16.** The task runs as the
  logged-on user ("Interactive only"), so Windows gave `powershell.exe` a
  console: every five minutes a terminal opened over whatever the operator was
  doing, showed nothing (the script logs to a file) and vanished. Reported as
  "windows terminal keeps popping up randomly then closing". The action is now
  `wscript.exe //nologo scripts\dispatch_hidden.vbs`, which has no console of
  its own and starts PowerShell hidden from the first instant —
  `-WindowStyle Hidden` alone does not fix it, because PowerShell applies that
  only after the console already exists, which IS the flash.
  Two things that look like simpler fixes and are not. Making the task "run
  whether the user is logged on or not" removes the window completely, but
  without a stored password that is an **S4U logon, whose token is denied
  NETWORK access** — and calling the GitHub API with the user's `gh`
  credentials is the script's entire job, so it would trade a visible
  annoyance for a dispatcher that fails silently. And the launcher waits on
  PowerShell (`Run(cmd, 0, True)`) rather than firing and forgetting: with
  `False` the task would report finished immediately while the work continued,
  defeating both `-ExecutionTimeLimit` (a hung `gh` no longer killed at ten
  minutes) and `-MultipleInstances IgnoreNew` — the two settings `-Install`
  exists for. **A cosmetic fix that reintroduces the silent death is not a
  fix.**
  Check the log's newest line, never the task's `Status`.

## 2026-10-15 — every L1 action venue-wide: his world's action history and the treasury-session census

**Why.** Eight months in, the set beyond config is empty and every vector that
needs a connection between his wallets has answered a measured no. What was
never read: the complete list of what he SET UP (agents, builders, referral
codes, Circle recipients — the explorer shows 300 actions and rolls a payload
out within a day) and WHEN he does treasury work venue-wide.

**Found.** SQD's keyless portal serves `hyperliquid-replica-cmds`: every L1
action with `user`, payload, `nonce`, `vaultAddress`, ok/err `status`, from
block 868,700,000 (2026-01-21 16:40 UTC) to a head ~10 days behind the chain.
Filters `user`, `actionType`, `vaultAddress`, `status` (a single string — a
list is refused "invalid type: sequence"); `/timestamps/{s}/block` maps a time
to a block. Measured: a user-filtered request answers ~2,300 blocks whatever
the range or the number of users (~0.6 s); ~40% of requests are refused 529 at
any concurrency and the SAME shape is served seconds later, so narrowing buys
nothing; six workers re-asking at once drew 429 "Too Many Requests"; total
throughput is ~1 served request/s per client however many workers — a full
user-filtered sweep of the dataset is ~30 hours, so the history backfill runs
newest-first in bounded CI increments (~4.8M blocks/day against 1.2M/day of
chain) rather than at once. An `actionType` read is data-bound (~2,900 blocks
of a dozen rare kinds in 0.9 s); `noop` is 97% of the rare-kind stream.
~400-1,200 accounts carry a treasury-kind action in any 20-30 minute window.

**Built** (branch `feat/replica-actions`, spec
`docs/superpowers/specs/2026-10-15-replica-actions-design.md`):
`src/replica_cmds.py` (strict client, consecutive-refusal bound, explorer-shaped
rows), `src/replica_sweep.py` + `scripts/sweep_replica_actions.py` (trace.yml:
his world's actions into `data/actions/<wallet>/`, report in
`data/replica/latest.json`, outside destinations registered as candidates, the
one page: an agent of his that `userRole` now resolves to another account),
`src/treasury_sessions.py` + `scripts/census_treasury_sessions.py` (tape.yml:
63 sessions of his since 2026-01-21 from stored actions + ledger deposits,
venue-wide reads with ±7-day controls, known wallets as positive controls, hit
bar s ≥ 4, lift ≥ 5, p ≤ 1e-4; `data/replica/treasury_census.json`). Digest
lines and two Tripwires cards. `hl_actions.own_actions` now carries `nonce`
so the explorer and replica views of one action dedupe.

**Rulings without the operator:** session gap and pad 10 min; bot bar 20
actions a window; the sweep pages no foreign destination (the collector does,
live); MAX_P tightened from 1e-3 to 1e-4 once the first windows showed
hundreds of accounts each.

**Measured on the first live run (2026-10-15):** the three config wallets'
stored history holds 23 distinct agents ever approved (treasury 18, target 3,
`0xf078969e…` 2 — one named `BasedApp`, beside a builder approval of
`0x1924b856…` at 0.001%); `userRole` on all 23: 22 `missing` (expired or
pruned), 1 `agent` → the target (his current frontend agent). **0 reused by
another account.** The explorer store had each action stored on up to eleven
day files (`append_records` dedupes only within a day); `utils.record_key` now
keys any `_key` record across files.

**First census reading (2026-10-15, 16 of 63 sessions, 30 controls, local
55-minute run):** 5,000 accounts kept, 1,054 present in two or more of his
sessions, every top row a service-shaped account present in nearly every
window and every control (lift ≈ 1). **His known wallets appeared in none of
the 16 sessions** — the positive controls have not yet validated the vector.
Three accounts cleared the run's bar (then 1e-3) on `approveAgent` alone, in
4-5 sessions and no control: `0x341a1fbd…` ($4, 1,958 fills, agents `tw`,
`BasedApp`, `rabby-mobile`), `0x46e7a32f…` ($0.04, last fill 2026-08-27,
1,224 `xyz:SILVER` fills) and `0x5f30e9a6…` ($0, `BasedApp`, `Liminal`).
Retail-sized frontend logins coinciding with his sessions by chance at n=16;
registered as candidates (the detectors read them, no vote), not leads. The
bar is 1e-4 from the next run and the census is checkpointed per session.

## 2026-10-15 (later) — the venue's taker population and a census of trading clients

**Why.** Asked whether pattern recognition can find his other wallets: not as
it stood. The style scorer has been voteless since 2026-09-26 (`passed: null`,
0 of 20 controls ever accumulated) with features thousands share; the tape
census reads `ratio_p99 = 1.0` on the takers of his markets — his exact clip
table on majors is everyone's round numbers — so the execution signature lives
only in his rare markets and in his TOOLING, which was tested on ~25 candidates
a run. Reach, not resolution.

**Measured.** A venue-wide fills sample (`fills: [{}]`) is 7.7 MB for five
minutes in ONE request: 31,482 fills, 1,261 takers, 383 coins (79 `xyz:`, 8
`para:`, 7 `io:`, 1 `mkts:`, 27 `@` spot pairs, dozens of `#<n>` HIP-4 outcome
contracts — `outcomeMeta` lists 308 outcomes over 31 questions: NFL games, BTC
and ETH dailies, `company:Anthropic`, `perp:xyz:XYZ100`). 0 of 1,261 takers ran
a program-shaped burst in five minutes. `historicalOrders` names a wallet's
client in one read: the target is 1,806 `Limit/Ioc` without client id + 194
`FrontendMarket` over 21 days; **the treasury is 74 `FrontendMarket` + 2 `Gtc`
and `0xf078969e…` 2 `FrontendMarket` with a `0xba5ed1…` client id (BasedApp) —
his known wallets are operated by hand on the web UI, not by his script.** A
tooling census therefore cannot find a wallet of his run that way; it can find
one run with his script on any coin, and it measures the class's base rate.

**Built** (branch `feat/venue-client-census`, spec
`docs/superpowers/specs/2026-10-15-venue-population-and-client-census-design.md`):
`src/venue_sample.py` + `scripts/sample_venue.py` (tape.yml, 3 min of every
fill a run → `data/tape/venue_population.json`, 20,000 takers: outcome traders,
program-shaped takers venue-wide, HIP-3 dex use; outcome traders in ≥2 of his
treasury sessions → registry `outcome_treasury`, program-shaped → `venue_program`);
`src/client_census.py` + `scripts/census_client_fingerprint.py` (tape.yml, ~40
`historicalOrders` reads a run under `ReadBudget`, 14-day re-read; profiles in
`data/client_census/profiles.json`; `his_class` = Ioc-no-cloid ≥0.8 with a
scripted run → registry `client_census`; base rate with Wilson ceiling; known
wallets' classes and the target's split-half as controls). The execution-program
detector's registry sources accept all three. Digest line, Tripwires card.

## 2026-10-15 (evening) — his X accounts, watched for the owner

**Ask (operator):** monitor @GCRClassic and @GiganticRebirth constantly; alert on
any and all changes; hidden in the app until something fires. Spec:
`docs/superpowers/specs/2026-10-15-x-profile-watch-design.md`.

**Measured.** `api.fxtwitter.com/<handle>` and `api.vxtwitter.com/<handle>` answer
keyless. Both accounts are **protected** — post text is unreadable and no follower
account is built to get round that — but the profile and its counters are public:
GCRClassic 746 tweets / 364 likes / 85 media / following 0 / ~392.2K followers;
GiganticRebirth 714 / 586 / 132 / 472 / ~254.5K. A post moves `tweets`, a like
`likes`, a follow `following`, so the counters carry nearly everything he does.
Neither mirror resolves a numeric id (fx `/i/user/<id>` 404s), so accounts are
pinned by id and a handle that stops resolving is reported with `x.com/i/user/<id>`.
fx's timeline (`/2/profile/<h>/statuses?count=20`) reads a public account (200, 20
results) and answers 500/empty for his — read only if one goes public. Syndication
answered 429.

**The trap: fx answers a spurious `404 User not found` for a live account on about
one read in four** (5 of 20 interleaved reads; vx 0 of 20). The first design treated
either mirror's 404 as "account gone" and would have paged a deletion several times
a day. Now fx is retried 3x before vx, "gone" needs BOTH mirrors to say not-found,
and it is announced only after 2 consecutive definite readings; an unreadable run
between them neither breaks nor extends the streak. Followers alone move with other
people (392,214 → 392,279 between two reads minutes apart), so they notify only on
≥1% or ≥2,000 since the last follower notice (operator's choice).

**Rule it re-teaches:** a mirror's "not found" is a read result, not a fact — ask how
often it lies before it is allowed to alert (rule 5, applied to someone else's API).


## 2026-10-27 — every scheduled run failing: four outages, one of them eight days old

**Ask (operator):** "the runs are failing, fix permanently." Measured from the
Actions history before touching anything; each cause below was replayed against
production data before its fix was trusted.

**What the Actions tab showed.** Watch Wallets: failure on 10 of the last 14
runs. Daily Analysis: `cancelled` every ~32 minutes since at least 05:06 UTC.
Collection Heartbeat: `failure` (data 811 minutes stale). Trace Fund Flows:
not one run had finished since **2026-10-18 21:31 UTC** — eight days with no
roster, casebook, accounting, perimeter, provenance or graph refresh — every
run `cancelled` after exactly 55 minutes or `failure` at 25-32 with "The runner
has received a shutdown signal". Scan: `failure` at the discovery checkpoint
since 2026-10-21.

**1. The keeper loop (analyze → data-commit starvation → stale data).**
analyze.yml's job ceiling was 30 minutes while its steps summed to ~30
(2026-10-24, the last real success: census 898s, reprice 323s, correlate 274s,
the rest ~5 min). From 2026-10-25 every run hit the ceiling and concluded
`cancelled`. `keep_schedule.did_no_work` read ANY cancelled run as "never ran"
(it was written for an evicted run, 2026-09-30), so the keeper re-dispatched
analyze the moment `data-commit` was free — it held the group 30 of every 32
minutes, and collect ("due, but group data-commit is busy — not queueing"),
trace and scan starved behind it. The heartbeat's 811-minute reading was the
alarm working. Fix: a cancelled run that RAN ≥ `EVICTION_SECONDS` (180s, from
`run_started_at`/`updated_at`) counts as an attempt, exactly as a failure
does; an eviction is cancelled within seconds. analyze's ceiling is 55 with
step caps on reprice (12) and correlate (10) so a slow step fails alone.

**2. Trace: the runner died of memory, and the log could not say so.** The
graph step reads every stored substrate record into an edge — 3,416,600 on
2026-10-18, 5,199,848 by 2026-10-26 (the frontier walk adds 20-60 MB of
records a day) — and then the first `records_for` of the run (lookup 1, or
substrate linkage, whichever came first; both death sites were observed)
filled `src/chain/collect._FILE_CACHE`. Its 268 MB ceiling counted FILE bytes
while holding PARSED objects: a sealed day is gzipped (measured 8.5x) and
parses at 3.7x its text (2,074 B per record on the largest Arbitrum shard), so
the ceiling admitted ~8 GB of heap on top of the edges. Reproduced locally on
the production substrate: the process's committed memory passed **11.3 GB**
before it was stopped. Fixes: the cache is charged per record it holds
(`_PARSED_BYTES_PER_RECORD` 2,100; ceiling 768 MiB of parsed objects); edge
strings are interned (`transfer_graph._shared`: 1,047 → 756 B per edge, 5.44 →
3.93 GB at 5.2M edges, measured on 60K real records); a frontier lookup reads
only the files this run's sweeps wrote (`files_touched_since`) instead of
re-parsing the whole substrate per lookup (60-90s each, which was why the 150s
walk managed two or three lookups a run against a 213,759-wallet frontier);
each phase now prints peak RSS. The graph step's cap is 20 (its phases need
~14 at this size), the correlator's 8 (it timed out at 4 on every run; the
cluster's rows are now read in one walk), and the job ceiling 60 — a job
ceiling cancels the commit and loses every reading, a step cap loses one step.

**3. Scan: the checkpoint outgrew its artifact budget on 2026-10-21.** The
last checkpoint that uploaded was 50.31 MB against a 48 MiB (50.33 MB) budget;
every snapshot since was refused after eight trim rounds, because what the
byte-trimmer may touch (fills outside active backfills, generic observations)
was <10% of the bytes: 171,710 of 193,041 fills sat under 14 backfills open
since September, and `authority_actions` held **88,678 rows (50 MB)** of
`agent_snapshot` — `check_agents.py` writes one per wallet per trace run and
nothing ever folded them, while retention keeps authority rows 700 days.
`authority_history._snapshot_changes` reads them as a series, so a snapshot
identical to its predecessor for that account (same agents, expiries,
completeness) adds no approval, revocation or state. `discovery_state.
collapse_agent_snapshots` drops exactly those, in `compact()` before every
snapshot; replayed on the real checkpoint: 87,010 of 88,678 rows collapse and
the compressed checkpoint is **35.1 MB** against the 50.3 MB budget. The
derived authority changes are asserted equal before and after.

**4. Watch: an 8-minute cap against 90-110 seconds a wallet.** From the runner
one Hyperliquid `info` call takes ~6.8s (1.1s from a home line, same calls
measured the same minute), so the twelve reads behind one account value took
88s and each watched wallet 90-110s; and `records_for` was called eight times
a run (three watched wallets plus five of his), each a whole re-parse of a
substrate that had outgrown its cache, which is why the step died AFTER the
last wallet had printed. Now the independent reads of a wallet go out side by
side (`HL_PARALLEL` 4; the venue limits by weight per minute, not
concurrency), the sweeps run first and the substrate is walked once for every
wallet (`records_by_wallet`), and the cap is 15 with the job at 39.

**Rules these re-teach.** A `cancelled` conclusion has two meanings and only
duration tells them apart. A cache ceiling must count what the cache HOLDS,
not what it read — a compressed file's size says nothing about its heap. And
"the runner has received a shutdown signal" with no error line is memory: the
phase line now carries peak RSS so the next one is read, not guessed.

**Live after the merge (same day).** The keeper's first tick dispatched collect
instead of analyze (loop broken); watch ran in 4.0 and 4.3 minutes (was failing
past 8); heartbeat read "data is 23 min old"; trace **finished and committed at
52 minutes**, its first completion since 2026-10-18: correlator 113s (had timed
out at 240), graph 863s with 5,199,862 edges, lookups every ~20-25s instead of
two or three a run. The phase lines paid for themselves at once: frontier
expansion peaked at 5,589 MB, **substrate linkage at 15,039 MB** — one bad day
from the runner's 16 GB. `records_by_wallet` over every swept wallet held most
of the substrate as per-wallet record lists to extract each wallet's
destinations. `linkage.outbound_destinations_by_wallet` now keeps only the
destination SETS in one walk, `high_fanin_addresses` remembers at most
`threshold` senders per destination, and the trace job ceiling is 75 (2,986s
of steps measured against a 60 that cancels the commit).

## 2026-11-13 — sixteen days of trace readings lost at the push; a muted execution vote; a digest that said "feeds fresh"

**1. Trace computed everything and committed nothing, 2026-10-28 to 11-13.**
`data/transfer_graph/latest.json` reached 100.39 MiB and
`scripts/check_repo_size.py` refused the push — the WHOLE push, so the roster,
casebook, dormancy, provenance, the execution program and accounting were
computed on every run (50-60 minutes each) and discarded. The 2026-09-12 fix
had capped stored EDGES at 200 a node and left every node's `edge_ids` whole
"as a fact": 53.9 MB of ids for 299 nodes whose edges were not in the file,
which no reader can resolve (the dashboard maps ids through the stored edges
and drops the rest). Two changes: a node's stored `edge_ids` name only stored
edges (`edge_ids_total` and `totals.edge_count` keep the true numbers; replayed
on the production file: 103 to 19 MiB), and the guard has `--hold-back` (all
nine committing workflows): an oversized file is restored to its committed
version, a HIGH alert goes out once a day per file, and every other file
commits. One file's size is that file's failure.
Side effects of the same outage, both ended by the fix: dormancy cooldown
cursors were never committed, so the same handoffs paged CRITICAL several
times a day; and nine "Detector Feed Stale" HIGHs paged daily for sixteen days
without the one line that named the cause.

**2. The execution-program vote could not be cast on any match.**
`merge_census` read both p99 distributions from the leaderboard census alone
(16 comparable controls of 1,289 read — not ready) and the comparability
ceiling from the tape (73%: most takers of his markets carry a clip table on
two of his coins), so both the measured and the bounded path were shut. The
tape census had meanwhile measured what the gate was waiting for. Replayed on
the live sketches: 279 clip-comparable takers of his markets, 119 on three or
more of his coins, **none matching more than two of his clips** (ratio p99
0.5); his rank structure over four coins is NOT rare there (rho p99 1.0, three
hits at rho 1.0), so that path honestly stays shut. Each p99 now comes from the
harshest population that has at least 20 measured controls. No bar moved. No
stored match changes verdict (none exceeds 0.5).

**3. What the gate can find, measured on him (chronological holdouts).**
Reference = everything before a cut, probe = his next 30 days: the clip table
clears the gate in **6 of 15** windows. His sizes are inputs he retypes each
campaign (@107 40/20/100/150/100 by month, HYPE 500/40/20, BRENTOIL 60/1000/50).
*Month-aligned clip tables were prototyped and rejected:* 5 of 15 (migration)
and 4 of 8 (concurrent, odd-vs-even days) against 6 and 5 for the cumulative
table — sizes change inside a month and thin months hold under three coins.
What holds is the loop's timing: the pause between consecutive same-coin,
same-side taker orders had p25 1.58-1.68 s and median 1.65-2.01 s in each of
eight months from 2026-04 (Feb-Mar ran a faster loop, p25 0.4-0.6 s — one
script change in nine months). `execution_program.cadence` records it;
`cadence_match` compares a candidate with his newest 120 days. Holdout: 6 of
14 overall, 6 of 6 once the reference post-dates the April change; with the
clip table the union is 10 of 15. Base rate (`scripts/census_cadence.py`): of
129 wallets in his client class, 106 measurable, **2 in his band** (ceiling
6.6%) — so it is EVIDENCE and casts no vote (rule 4). A wallet paced like him
on none of his coins now stays in the report (`cadence_only`) instead of being
dropped as `insufficient_data`.
Both in-band wallets were put to Hyperliquid's whole surface and are not him:
`0x4c4fb430…` ($7.8K, open since 2025-07, referred by CCXT, agent "my bot",
$500-$1,000 deposits) and `0x29667237…` (io:/para: equities, dexes he has never
used). **Trap met again (rule 12):** `0x4c4fb430…` looked born on 2026-11-06,
the day he went silent; that was the oldest of its newest 2,000 fills.

**4. An activity-complement screen cannot be validated.** The idea: a second
account worked on the days this one is silent. His known other wallets are not
traders — `0xf078969e…` has 2 fills ever and the treasury 37 on one day — so
there is no labelled second TRADING wallet and no positive control. Not built.

**5. The digest said "feeds fresh" for sixteen mornings.** It looked only for
BLIND feeds. It now reads `feed_health.assess` over every feed and leads with
one `STALE:` line (oldest first) above the target line.

**Rules these re-teach.** A guard that protects one file must fail one file.
A fact kept "whole" in a file is only a fact if a reader can resolve it. And a
detector is not measured until it has been asked to find HIM in his own later
history — the clip table's 6 of 15 had never been run.

## 2026-11-13 (later) — the venue asked, day by day, who ran his script

**The question the detector could not ask.** The execution-program detector
reads a few dozen candidates a run and the tape sketch keeps sizes but no
timing. SQD serves every fill on his coins for any past day (measured: one hour
of all 43 clip coins = 111,054 fills, 30 MB, 2.6 s; BTC and ZEC are 40% of
that), so `src/program_screen.py` folds a whole day's taker orders per wallet
into sizes per coin and loop pauses and judges EVERY wallet on two things:
its constant size on a coin is one he has used there (dominant size of any
EARLIER calendar month of his), on three or more coins; and its loop is paced
like his. Everything is built from his fills before the day judged.

**Control (2026-08-21..23, two days he placed 57,506 fills).** 67,044 wallets
on his markets, 1,632 judgeable, 32 paced like him, 2 with three or more of his
sizes, and **one with both: his own wallet, 18 of 18 clips, ranked first.**
The 13 cadence-only wallets above $1M of notional were each put to Hyperliquid:
three sub-accounts of one firm (`0x68bd85dc…`), `0xb83de012…` ($167M, agent
"IMS", 186 deposits — the $177M referrer of `0x5b5d5120…`; a firm, and its
loop is p25 1.477 s), and small referral-code accounts. **The venue holds a
separate cluster pacing at p25 1.48-1.50 s** (eight wallets in that window);
his is 1.55-1.68, and with his current reference (1.61) the band excludes it.
A first trial used a reference of only his prior 60 days: 4 coins, and it did
not see him at all on a day he traded other coins — hence every size he EVER
used, per coin.

**His current silence (2026-11-07..13).** 97,493 wallets, 2,026 judgeable, 25
paced like him, **0 with both.** The largest cadence-only wallet,
`0x303729b5…` ($157.6M of taker notional in six days, p25 1.612 s / median
1.705 s against his 1.617 / 1.745, no constant size on any of his coins), is a
sub-account of `0x6355f7cf…`, whose agents are named `NLTMM-TKA06` and `Key_1`
to `Key_24+` — a desk, $10.5B of volume. Not him. So while he has been silent
since 2026-11-06, nobody on his markets is running his script.

**Wired.** `scripts/screen_program_history.py` (tape.yml, one unread day a
run, ~2 GB and a few minutes): his silent days first, newest first, then his
active days as the control, whose found/measurable count is the screen's
recall, reported in the digest. A hit (both, not his wallet) becomes a
`program_screen` registry candidate the detector reads, and pages HIGH once a
week. A day that cannot be read whole is left unread and retried. Only counts
and hits are stored (`data/tape/program_screen.json`).

**What it cannot see.** A second account he trades by hand, or with other
sizes on other coins. His known wallets trade by hand (2026-10-15), so this is
a net for the script, not for him.

**After the merge (same day).** The size guard read "no file within 20 MiB of
the limit" and trace committed again (run 43372272803, 54 minutes, every step
green). Two more faults showed on the way, both older than this outage:

- *The bridge-destinations step* now takes 113-174 s against a 3-minute cap
  written when it took 34 s, and was cut at 3:02 (run 43356385437). Cap 8.
- *A rename/delete conflict `-X theirs` cannot settle* (run 43365752896): the
  trace run and a concurrent watch each pruned the same expired
  `data/alerts/runs/<id>.json` and wrote a shard of their own; git read
  "deleted here, a similar file added there" as a rename, all five retries met
  the same tree conflict, and the hour's reading was dropped. Reproduced in a
  scratch remote, where `-X no-renames` settles it with both shards and the
  pushing run's files kept. All nine workflows carry it and
  `tests/test_workflow_rebase.py` pins it.

## 2026-11-13 (evening) — the scan checkpoint over its budget again, on a table nothing bounded

With trace committing again, each run delivered ~19,000 Circle deposits it had
been unable to hand over for sixteen days (4 MB observation shards), and the
scan failed five runs in eight at "compressed discovery checkpoint exceeds
artifact budget". The checkpoint had been living at 49.6-50.0 MB against
50.33 for weeks, with seven of the byte-trimmer's eight rounds already spent.

Measured on the last checkpoint that uploaded (run 43363416440): the rows
compress to ~31 MB and the other ~18 MB is index and page overhead. `fills`
14.9 MB (145,874 of 179,253 rows held by 13 open backfills, untrimmable by
design), and **`deposit_seeds` 8.5 MB plus an index over the same
incompressible addresses — about a third of the artifact.** It held 264,669
wallets, 706 of them ever checked: the scanner reads 5 a run, never-checked
and newest first, among wallets seen in the last 30 days, while the feed adds
~4,400 a day. Nothing removed a row and no trimmer could touch the table.

`discovery_state.prune_deposit_seeds` (in `compact()`): a never-checked seed
last seen over 30 days ago is dropped (the queue cannot select it), and of the
rest the newest 60,000 are kept — the order the queue reads them in. A checked
seed is always kept (its re-check clock is state). Replayed on the production
checkpoint: 264,669 -> 60,706 seeds and **49.63 -> 36.37 MB**, no fill
trimmed; the next five wallets the scanner would read are unchanged.

**Left open, on purpose.** Eight backfills opened 2026-09-07/08 have sat at a
cursor of 09-23..29 with ~12,000 fills each ever since; they hold 10 MB of the
artifact and the 90-day fill retention reaches their start on 2026-12-06. Why
they stopped advancing is not diagnosed here. And 5 seeds a run against 4,400
arrivals a day means the Circle-depositor seed queue reads about 1 wallet in
90: it is a sample, not a sweep — large deposits reach the correlator and
provenance by their own route (`cctp_feed`, `run_provenance.py`).

**Rule.** A table inside a byte-budgeted artifact needs a bound of its own, or
it is the one that fills the budget: the 2026-10-06 trimmer and the 2026-10-27
snapshot collapse each bounded what was large THAT day.

## 2026-11-13 (night) — the stalled backfills, and the graph's edges cut by 40%

**The eight backfills were abandoned, not stuck.** Each was last attempted on
2026-09-28/29 — the scanner stopped choosing those wallets — and its cursor sat
at 09-23..29 for six weeks. A paused backfill is resumed only by a read whose
window contains its cursor; the scanner reads 21 days (42 for a thin history),
so none could ever move again. Worse, `compact()` protected paused backfills
**oldest attempt first**, so the eight dead ones held 97,915 of the 100,000
protected fill rows while the five the scanner was working that day held none.
Now `expire_backfills` drops a continuation whose cursor is older than 42 days
(its fills stay as ordinary cache), and protection goes most-recently-attempted
first. Replayed on the production checkpoint: 8 expired, the 5 live ones
protected (51,960 rows), no fill lost, 36.57 MB.
(They were all HFT accounts: 12,000 fills covered two hours. The venue serves a
wallet's newest 10,000 fills, so for such a wallet a 21-day backfill can never
complete — each read lands on the newest available fills.)

**Graph memory.** The trace runner's graph step held 6.23M edges and peaked at
6.8 GB of 16 (2026-11-13), growing ~1M edges every few weeks. Two causes, both
in the edge dicts:
- CPython sizes a dict's table by key count, and at the eleventh key it goes
  from 272 to 464 bytes (3.12). Every substrate edge carried eleven, one of
  them `timestamp` — `ts` rendered as ISO text. It is no longer held: derived by
  `edge_time` where text is needed (stored edges, hop records, alert bodies).
  Hyperliquid deposit/withdraw edges also dropped `ledger_type` (it repeated
  `src`; nothing read it). `MAX_EDGE_KEYS` = 10, pinned for every constructor by
  `tests/test_graph_memory.py`.
- `dedupe_edges` copied EVERY edge (`dict(e)`) while the caller's list was
  alive. It is copy-on-write now: only an edge a duplicate changes is copied.
Measured on 295,516 production substrate records, scaled to 6.23M edges:
**edges held 3.98 -> 2.37 GB; peak while deduping 6.92 -> 3.01 GB.**

**Rule.** A per-record container has a size cliff: count keys, don't guess. And
a sort order on a protection budget means "who gets it": oldest-first protected
the abandoned.

**Verified live, and one more bound (same night).** The first trace run on the
merged code (43483407734) succeeded with the graph step's peak RSS at
**5,089 MB, down from 6,768**, on 6.28M edges (6.23M before). The first scan
(43491134024) expired the 8 backfills and capped the seeds, but uploaded a
46.9 MB checkpoint: Circle-deposit observations had grown from 22K to 70,006
rows as trace shipped ~19,000 a run. Nothing reads those rows after ingestion
(they seed `deposit_seeds`, which keeps its own times), so they are now bounded
to the newest `CCTP_OBSERVATION_ROWS` = 5,000. By rows, because `observed_at_ms`
is the import time — a 3-day bound replayed on that checkpoint dropped nothing.
Replayed: 46.99 -> 36.93 MB, all 60,710 seeds kept.

## 2026-11-14 — the dormancy handoff measured against chance: it means something only with capital

**The measurement the vector never had.** A handoff is "first active within 3
days of the start of one of his long silences". Over 397 random venue takers
(`data/tape/venue_population.json`, one `portfolio` each), 299 were born inside
his history and **27 of them (9.0%) scored as a handoff by chance** — the 9% the
casebook had assumed. Every one of those pages CRITICAL: the detector was
calling 1 new wallet in 11 "something about HIM", down to accounts holding $0.
What chance does not produce is a handoff with capital: of the same 299,
2 had ever held $100K and **0 had ever held $1M** (Wilson ceiling 1.3%); among
all 397, 10.8% had held $100K and 2.5% $1M.

**Changes.**
- `dormancy.capital` reads current and peak value from the `portfolio` answer
  the detector already has; `handoff_severity` makes the page follow it:
  CRITICAL from $1M, HIGH from $100K, INFO (recorded, not routed) below, HIGH
  when the value could not be read. The cooldown is keyed per severity so a
  wallet first seen empty pages when it fills. Both callers (dormancy, tape
  newcomers).
- `dormancy.operator_birth`: a sub-account is judged on its MASTER's birth.
  Two of the four best-funded handoff leads were sub-accounts of firms that
  long predate the silence (`0xeaa5ed54…` under `0x0b8aa35c…`, order gaps of
  0.07 s; `0xa6727cd1…` under `0x399965e1…`, 0.6 s). Strict: an unreadable
  role or master defers the wallet.
- Casebook model `2026-11-14.1`: a `capital` family, derived from each case's
  own probe at scoring time (never stored, never a headline). In the
  casebook's own population — 310 suspects on Hyperliquid — 23.5% have held $1M
  and 56% never held $100K; of his three known wallets two held $1M and
  `0xf078969e…` peaked at $75,676. With a count of three that is a ratio of
  about 2 for and 1.6 against, so the band is narrow (+0.3 / -0.2 central).
  Replayed on the 947 cases: funded handoffs rise (`0xeaa5ed54…` 6th to 3rd),
  empty ones fall ($2,006: 5th to 11th; $107: 7th to 22nd).

**The four that rose were each put to Hyperliquid: measured no.** Besides the
two sub-accounts: `0x36715f64…` (since 2023, 1,991 internal transfers out — a
payout distributor) and `0xf07fc9df…` (a `spotGenesis` deployer; its "transfer
with the target" was an airdrop of its own token). None runs his script.

**Not changed.** The roster still grants POSSIBLE on a handoff of any size
(tier semantics are not touched to tidy a list). The phone's Leads tab will
keep showing small handoffs; the casebook's rank is the order to read them in.

**Rule.** A vector's alarm is sized by its measured chance rate, and a vector
that fires on 9% of strangers needs the second fact that strangers lack before
it may say CRITICAL.

## 2026-11-15 — three steps that only passed on a good day

On 2026-11-14, 8 of the last 40 trace runs and 14 of 30 watch runs failed
(issues #321, #324). Three causes, none of them new code; each a step whose
normal duration had crept up to its cap.

**1. The trace engine starved the runner** (runs 43550464309, 43646085965,
43568142054: "the hosted runner lost communication with the server", the
engine step in progress 45 minutes past its 8-minute cap). Its substrate index
asked `records_by_wallet` for every swept wallet (1,188) and trimmed busy ones
AFTERWARDS, so every full list existed first — the 2026-10-27 linkage shape.
A starved runner cannot enforce a step timeout, and the run's readings were
lost. `collect.records_by_wallet_capped` applies the cap inside the walk: a
wallet past `max_wallet_records` keeps only records touching his cluster and
goes on counting its true total (the engine judges busyness on it). No full
list is ever built. `tests/test_engine_index_memory.py`.

**2. Withdrawal pairing walked the substrate four times** (runs 43616109726,
43639117059: timed out at 4 minutes). `records_for` for the target and again
for each wallet of his: 3.5 of the 4 minutes on a GOOD run, with nothing to
resolve on Etherscan. Now one `records_by_wallet` over the cluster.

**3. The sentinel step gave each of four sweeps its own 45 s** plus up to 30 s
for a read in flight: 4.5 of 5 minutes on a good run, over it whenever
Etherscan answered slowly (read timeouts). One budget now covers all sweeps
(`SWEEP_BUDGET_SECONDS` = 90), least recently swept first with `swept_at`
stamped, so a slow day defers a sentinel to the next run (~11 minutes) instead
of failing the run. Raising the cap was not the fix: watch's step caps already
summed to 40 against a 39-minute job ceiling.

**Two faults in the first cut, caught in review before it was pushed.** (a)
The capped reader stopped deduping a busy wallet's rows once past the cap —
including the rows it KEEPS, which are the flows the engine sums as his money
through that wallet, so a record stored twice would have doubled one (rule
10). The id set now holds the kept rows' ids only, which stays small. (b) The
rotation's cursor did not survive the run: `select_sentinels` rebuilds every
configured and candidate entry from scratch and carried only `since`, so
`swept_at` was dropped, every run swept in address order, and a slow day
would have deferred the SAME sentinel every time — a rotation without a
persisted cursor is a fixed order. It now carries `swept_at` like `since`.
Each has a test that fails without its fix.

**Verified live, and one more bound (run 43686991974, the first watch on the
merged code).** The sentinel step passed in 230 s through two Etherscan read
timeouts and deferred `0x8570c2ae…` to the next run, as designed. Its
timestamps showed the remaining exposure: ~60 s of substrate walk before the
sweeps and 54 s after, so a run that also spent the live-reading budget on a
new candidate (45 s + a read in flight) would stack ~60 + 75 + 120 + 55 s past
the 300 s cap. A fixed 90 s sweep budget was still one budget per PHASE. The
sweeps now must END 160 s into the step (`SWEEP_DEADLINE_SECONDS`;
`sweep_budget(elapsed)`): a normal run keeps its 90 s, and slow work before
the sweeps shortens them instead of failing the run.

**Rule.** A step whose GOOD runs use 85% of its cap is already failing; it
just has not had a bad day yet. Read the successful runs' durations, not only
the failures.

## 2026-12-08 — trace failing for two weeks: a walk that swept services, and three blind readers

Issue #366 ("trace workflow failing") opened 2026-11-25 and collected 48
comments. From 12-03 every trace run that did work failed. The only runs
marked green were cron runs that the gate skipped. Every failure sampled
(four, 12-03 to 12-08) was the same step, **Rebuild transfer graph**, at its
20-minute cap. Issue #439
("data collection is stale") opened the same morning for a different reason.
Five causes, each measured.

**1. The walk swept services, and the substrate tripled.** The graph step's
own log, run by run:

| run (date) | edges loaded | expansion | linkage | peak RSS |
|---|---|---|---|---|
| 44943728335 (11-21) | 11.23M | 246 s | 276 s | 8,672 MB |
| 46545035430 (12-01) | 14.85M | 296 s | 465 s | 10,953 MB |
| 48013582995 (12-08) | 16.69M | 403 s | 520 s | 13,052 MB |

On 12-08 the substrate held 17.84M records, against 6.23M on 2026-11-13.
8.86M of them were held only because a definitive service had been swept:
measured busy or carrying bytecode, and touching nothing of his.
6.28M of those came from one bot, `0xf70da978…`. On 11-21 and 12-01 it was
itself a frontier lookup ("lookup 3/40 … depth 2").

Measured-busy addresses and cached contracts joined the walk's services only
AFTER the walk had run, so the walk swept them and the refresh slice re-swept
them. The frontier was also rebuilt from every child of every explored wallet,
services included: 6,774,851 queued entries were ranked on 12-08 to keep
2,000.

Fixes:
- `transfer_graph.walk_services` (known ∪ busy on record ∪ cached contracts,
  minus his cluster) is handed to the walk.
- `_ledger_children` skips a service parent.
- The refresh slice skips every definitive service, including one with no
  edge left.
- `scripts/prune_substrate.py` (`src/chain/prune.py`, `prune.yml`, daily,
  `data-commit` group) removes what was already stored. A record goes only if
  every swept side is a definitive service, no side is his (config, watched,
  sentinels, perimeter, roster leads), and no other side is anchored by a
  record kept on its own merits. The anchoring is what keeps deposit
  inference whole: a forward into a hot wallet is kept when the deposit
  address appears anywhere else.
- Only sealed `.jsonl.gz` days are rewritten. One unreadable file stops the
  whole prune before anything is written. The manifest
  (`data/state/substrate_prune.json`) names the commit the records can be
  recovered from.
- Dry run on production: 8,858,107 of 17,840,558 records (50%) pruned;
  3,128,949 service records kept for an anchored side.
- Review before shipping (2026-12-09) found two holes in the protected set.
  `watch_wallets` entries are `{"address", "why"}` dicts, and a string-only
  filter protected none of them, `0xdd53c529…` included. Casebook suspects
  were not protected at all. Both are protected now, and an unreadable
  protection file stops the prune instead of being skipped: the wallets it
  names would otherwise lose their protection (rule 5).
- The first CI dry run (run 48246498589, 2026-12-09) read 18,074,821 records
  in 310 s and would have pruned only 1,861,826. Protecting EVERY casebook
  case had protected the 143 the casebook itself excludes (135 services, 8
  forgeries; none with evidence, a ruling or a known flag), and
  `0xf70da978…`, the bot behind 6.28M records, is one of them. Excluded
  cases are no longer protected. A protection rule needs its own dry run:
  too wide is as silent as too narrow, it only fails the other way.

**2. The linkage phase walked the substrate four times.** It read the target's
rows twice (profile, destination chains), every sender of every destination
(fan-in), and every scored wallet's destinations. `linkage.substrate_pass`
answers all four in one walk. A test with the real profile and chain helpers
asserts each file is read once and `records_for` never.

**3. A step timeout did not reach Python.** Run 48058202999's graph step was
cancelled at 12:58:51, yet `data/transfer_graph/latest.json` on main is
stamped 13:03:55. The `python` that was a child of the step's shell went on
working beside the steps after it, holding the runner's memory. Every capped
single-command step now runs `exec python`, and a test fails on any
`timeout-minutes` step whose run is a bare `python`.

**4. Smaller costs.** These are found by reading the step, not by failure:
- `build_graph` scanned every edge for every node, O(N×E). It now reads each
  node's edges from the adjacency it had already built, and counts a
  self-loop once.
- A wallet whose sweeps always end partial has no `last_successful_read`, so
  any edge at all pulled it due on every run and its hour-long backoff never
  held. New activity is now measured against the last attempt.

**5. Three readers went blind and nothing said so.**
- *Blockscout* answers 403 (Cloudflare, to every user agent) on the arbitrum,
  base and polygon hosts; eth and optimism answer 200.
  - Activity readings on those chains fall back to batched public RPC (`eth_getCode` + nonce). A nonce cannot measure a contract's use, so an RPC reading of a contract below the busy bar is unmeasured, never quiet. A re-read never lowers a count (`merge_readings`).
  - A gated host's transfer read is refused like a plan (`ReaderRefused`, `READER_GATE_MARKER`), settled once per run, and not retried as degraded. Base transfer reads are therefore an unsupported gap until another reader exists.
  - The graph now records `activity_readings` (asked, measured, lookups, failed). Feed health calls it blind when half of ≥10 lookups fail.
- *HyperEVM.* Etherscan dropped chainid 999 from its free plan on 2026-12-01.
  With a key set the RPC was never asked, so Circle flows was blind for a week
  behind a `computed_at` that kept moving. SQD's keyless portal is now the
  first source; a source that reads nothing hands over to the next (commit
  b2b661924a).
  - The forwarder-burn resolver read the system ledger forward from 36 h ago
    for 8 pages and called it complete. That covered 36 h → 22 h ago and never
    reached the burns it judged.
  - All 9 stored "unattributed withdrawal paid his address" findings were his
    own sends: false HIGHs.
  - A burn now pairs only with a same-amount send within [−5 s, +2 s]. 1,514
    genuine pairs were measured within ±1 s.
- *The keeper* (#439). Two dispatches stayed queued with no jobs for 17 hours
  and refused cancel, force-cancel and delete. As the newest runs they read as
  a busy group for ever, so nothing was dispatched. A run older than 30
  minutes that never started and lists no jobs is now passed over (commit
  ef0c0d29c3).
- *Bridge destinations* (2026-12-09). Calldata was read only from Blockscout.
  Arbitrum's host refuses, Monad has none, and an index hole answers 404, so
  his 15 newest Circle burns ($59M+, 2026-09-23 to 11-13: 6 on Arbitrum, 9 on
  Monad) were `unreadable` on every run. Feed health did not watch the file,
  so nothing paged.
  - A transaction Blockscout cannot serve is now read from its receipt and
    calldata over public RPC (`bridges.fetch_rpc_transaction`). Both halves
    are required; a rate limit is paced and retried.
  - TokenMessenger's `DepositForBurn` (v1 `0x2fa9ca89…`, v2 `0x0c8c1cbd…`)
    names the domain, the mint recipient and the hook. A hooked burn is read
    as the extension, judged on its account and never on its forwarder.
  - Backtested on the 79 burns Blockscout had decoded: 79 identical. Read
    live, all 15 land on his own wallets (5 into his HL account through the
    extension, 10 to `0xf078969e…` on Arbitrum and Ethereum). That is a
    measured no, not an assumed one.
  - Feed health now calls the feed blind when half of ≥5 reads fail. The step
    read the substrate once per wallet (5m17s of its 8-minute cap) and now
    reads it once in all.

**Rules.**
- A walk must be told what NOT to sweep before it runs. A classification
  applied afterwards costs the sweep it was meant to prevent, every run, and
  the store grows from it.
- A reader that refuses is not a reader with nothing to report. Count the
  refusals where feed health can see them.
- A step cap reaches Python only if Python is the step's process.
- A reader of last resort is not a reader. When one host is the only way a
  vector reads, its refusal blinds the vector; give it a second source.

## 2026-12-09 — after the trace fix: what else was quietly not working

The trace fix (#455, #457) was verified live on 2026-12-09.
- **First run on the new code (07:00):** graph step 17m01s, peak RSS
  12,045 MB, linkage 176 s, 0 of 30 activity readings failed, 458 of 458
  bridge transfers decoded.
- **The prune (run 48257926816):** removed 8,639,389 of 18,091,332 records
  from 358 sealed files. The manifest names `af30e446c5` for recovery.
- **The run after the prune (08:39):** 8.48M edges, graph step 10m18s, peak
  RSS 5,593 MB, linkage 98 s, the whole run 44.5 minutes. The roster's
  CONFIRMED, POSSIBLE and INFRASTRUCTURE sets were identical before and
  after the prune, and the bridge step still found all 458 of his bridge
  transfers.

Checking every workflow afterwards found three more problems.

**Tape did no work for 14 hours.** Tape run 48138248000 started its work
job at 2026-12-08 19:07 on runner "GitHub Actions 1000041922", and GitHub
never ended it. It stayed `in_progress` against a 40-minute ceiling. Cancel
answered "Cannot cancel a workflow run that is completed"; force-cancel
answered "not in progress" (409).
- The keeper's ghost rule covers runs that never started and list no jobs.
  This one had started, so `plan()` treated the tape group as busy and
  dropped tape without a log line. The two cron runs' gates stepped aside
  for it.
- `keep_schedule.is_lost` now passes over a run whose running job began
  more than its workflow's job ceiling + 30 min ago. The ceiling is read
  from the workflow file, so every keeper and gate sparse checkout now
  includes `.github/workflows`. Runs younger than that are never asked.

**The heartbeat never closed its issue.** #439 stayed open after collection
recovered, and the heartbeat files a new one only when none is open. It now
closes through `scripts/pipeline_status.py` like every other workflow (#458).

**The Tests workflow was cancelled with every test passing.** Run
48263143645 passed 3,321 tests in 552 s and hit the job's 10-minute ceiling;
2 of the last 40 runs on main ended that way. The ceiling is now 20 (#458).

**Rules.**
- A run that started can still be dead. Judge it against the ceiling GitHub
  would have enforced, not on its status.
- A skip that logs nothing is an outage nobody can see.


## 2026-12-09 (later) — the relay template, his Solana wallet decoded, three rulings, a hedge measured

The day's flow trace (`reports/Recent HYPE and USDC flow trace.md`, kept local) found no
new Hyperliquid wallet of his. It did find six places where the repo was blind
or wrong without saying so. They were fixed the same day, along with the three
rulings it called for.

**His "Solana wallet" was a token account.**
- `2xm4bb8K…`, the CCTP recipient of his $22.75M, is a USDC token account:
  `getAccountInfo` answers spl-token. The wallet that owns it is
  `3ZhLGSCb…`: 748 transactions since 2024-01-01, or 762 counting the token
  account's.
- The watch held only the token account and paged HIGH on any new signature
  without reading it. It could not say what had happened, and it never saw
  the wallet's own moves.
- Both are now followed, and every new transaction is decoded
  (`solana_flows.py`).
  - A Circle receipt names its payer on any chain.
  - A Circle burn names its destination.
  - A direct transfer names a person only when the key is on the ed25519
    curve: program-derived addresses are pools and vaults.

**The v1 MessageTransmitter quoted from memory was wrong.** Read off his own
20 v1 transactions, the program on chain ends in `TKaecd`; the one from
memory ends in `YBi8M` (rule 3).

**Circle flows could not see who paid him on Solana.** P160F paid his Solana
wallet $2.1M by Circle from Ethereum on 2025-01-19. `circle_flows` reads
HyperEVM's MessageTransmitter, so a Circle transfer between two other chains
never reaches it, and the old Solana watch decoded nothing. Solana's
`receive_message` carries the source `messageSender`, and is read now.

**A deposit through the CCTP extension was credited to the extension.**
- `circle_flows` takes the extension contract for the sender of every
  deposit made through it. So the six P160F → target → Hyperliquid relays
  ($20.4M, Aug-Sep, each under 80 s) never read as a pattern, and his own
  wallet depositing straight into an outside account would have raised
  nothing.
- `relay_watch.py` now reads every Arbitrum deposit: extension, Bridge2, and
  direct burns to domain 19. Each depositor is joined to his payments in the
  preceding 24 h.
- Positive control: 6 of 6 relays read CRITICAL.
- Negative controls, 0 findings each:
  - 3 days: 20,829 deposits, $261.8M.
  - 35 days: 284,428 deposits, $5.33B.

**Three of five "payments" were $0 forgeries.** In six days, 3 of the 5 USDC
transfers logged from his Arbitrum wallets moved $0: address poisoning, with
his address as the sender. A relay join on them would page on a poisoner's
deposit. Payments under $1 are dropped (`MIN_PAYMENT_USD`).

**A ruling did not put a wallet under watch.**
- The close watch drew from `watch_wallets` and the roster's
  CONFIRMED/PROBABLE. A wallet written into `known_self_wallets` by a ruling
  was watched per wallet by nothing, P160F included, though $41.9M of his
  November withdrawals had gone to it.
- Every `known_self_wallets` wallet is now watched, and `MAX_WATCHED` rose
  from 6 to 8.
- A newly settled wallet's payee history is a baseline (`l1_seeded`), so
  years of payees are not announced as new.

**"0% hedged" on balances that were never read.** The connected view's
first build ran without balance reads and said 0% of his short was covered
($0.00). Read live, the figure is 56%.
- With no hedge rows the coverage is now `None`, and the page says the
  balances were not read in this build.
- A failed balance read marks the coin `unknown`, never `unhedged`.

**A spam fee payer was read as custody.** Counting fee payers over
`getSignaturesForAddress(8dQH1VxZ…)` found `2sj6yUtd…` paying for 40 of its
389 transactions, and the wallet was written up as custody-shaped. In those
40 it neither signs nor moves a token. It signs its own 23 and pays every
fee. Caught before commit. Signatures for a wallet also omit transfers into
its token accounts: his three USDC payments to it are not among its 389.

**Rules.**
- A Solana address is either a wallet or a token account. Ask
  `getAccountInfo` before following one, and follow the owner, who is the
  one that signs.
- A transfer log is not a payment until it moved value. Every join keyed on
  "his payments" drops $0.
- A ruling must reach every detector it is meant to arm. Check each consumer
  of `known_self_wallets`, not only the perimeter.
- Count a role (signer, fee payer) only on transactions in which the address
  acted.
- A figure that was not read is shown as not read, never as 0. This is rule
  6, and it applies to a view too.
- A new format for a file the old code still writes needs a seed that the old
  code never touches. A run of the old code in flight at the merge writes
  last, so the Solana watch falls back to `data/solana/backfill.json` when its
  reading lacks the decoded state.

## 2026-12-11 — the hedge match, and his wallets on Base read again

Two vectors built on the 12-09 flow trace's leftovers: a search for wallets
holding his size on the other side of his book, and the Base blind spot.

**The hedge match (`src/hedge_match.py`, `scripts/check_hedge_match.py`, trace.yml).**
- He sizes hedges to his shorts: 195,500 LINK short against 195,499.95 LINK in
  `0xf078969e…`. Spot at the size of a short his wallets leave open (his BTC
  short is unhedged), or a perp short squaring spot he holds beyond his shorts,
  is therefore a fingerprint, and one a stranger matches only by chance.
- Pools: Hyperliquid spot holders (Hypurrscan, keyless), the perp books of
  leaderboard accounts ≥$1M, Ethereum token holders (Blockscout, sorted by
  balance). His own hedge wallets are positive controls in every run; a run
  that cannot find them is blind, not clean.
- First live runs: 26/26 pools, controls 3/3, 24 s warm and 221 s cold. Two
  matches, neither rare: `0x469e9a7f…` short exactly 5,000 ETH against his
  4,998.38 excess (chance 0.38: a round number), and a 400.53 WBTC holder that
  is not on Hyperliquid.
- Four faults the dry runs found before anything shipped:
  - A reading 0.0 hours old read as never made (`(age or 1e9) < limit`).
  - The Ethereum walks spent the whole budget, so perps were read 0 times. HL
    pools are now read first, and a token that serves only a control is walked
    to 0.9x his size, not 0.5x.
  - LINK's walk met an HTTP 500 on page 2, kept one page, was marked read, and
    overwrote a complete 17-page walk. A walk now keeps its last complete
    result beside a resumable pending one.
  - Hypurrscan answers `{}` for UDOGE; it is out of the token list.
- Casebook model `2026-12-11.1`: `hedge_match` is family `position` (behaviour),
  scored from the match's measured chance. Evidence only, never a vote.

**The zero address was listed as a wallet tied to him.** The deposit sentinels
counted mints into `0x236f…777c` (DAI and USDC.e minted from `0x0`, $22M, 2023)
as an outside sender, and the Connected view listed `0x000…000` from that.
Both now drop what `not_wallets` says no one holds the key to.

**His Base wallets (`src/base_watch.py`, `scripts/check_base.py`).** Etherscan's
free plan never served Base, Blockscout's Base host answers 403 (2026-12-08),
and the substrate's Base records stop at block 52,023,206 (2026-10-01). SQD's
`base-mainnet` portal reads it. Measured 2026-12-11:
- The tip answers in 1-4 s with no refusals: the last hour (18,001 blocks) in
  one request.
- Archive reads: ~70% of requests answer 529 with `retry-after: 10`, at every
  query shape (transfers, transactions or both) and every range. A retry half
  a second later succeeds about half the time. The overload is momentary, so
  the walk waits 1 s five times before backing off, and never narrows.
- One response covers about 15 minutes of chain whatever range is asked:
  ~400 blocks in September (2 s blocks), ~4,500 after Base's upgrade (0.2 s).
  The backlog since 2026-09-24 is therefore ~7,500 responses; a 300 s run read
  70,452 September blocks (39 hours of chain), so ~48 tape runs. **Corrected
  the same evening:** on GitHub's runners a run gets about half that — ~73
  successful responses, ~0.8 days of chain (five production runs, 26,733-58,541
  blocks each, 121-173 overloads) — so the backlog is ~100 tape runs, about
  1.5 days at tape's ~21-minute cadence. A number measured from this PC does
  not size the runner.
- His Base activity is sparse: 2 records in those 39 hours.
- The hedge match's first production run (trace, 2026-12-11 22:09) read 25 of
  26 pools: walking four Ethereum holder lists from scratch spent the shared
  read budget before UNI, so P160F's UNI control was unread (2 of 2 read were
  found). A finished walk is skipped for 6 h and served for 24 h, so the next
  run's budget should reach UNI (not yet observed when this was written); the
  walks alternate rather than starve.

How it is built, and why:
- **Two writers, two directories.** The tip runs in watch.yml (the fast
  tripwire must not wait on an archive) and writes `data/base/`; the history
  runs in tape.yml and writes `data/base_history/`. The tip records the block
  it took each wallet from; the history reads each wallet up to it.
- **Judged on timestamps.** `relay_watch.judge` measured its 24-hour look-back
  in Arbitrum blocks. Base's block time changed tenfold inside the backlog, so
  the judge takes an axis, and Base passes `ts`.
- **Which payees' burns to read is derived, never carried.** A walk reads the
  burns of every address he paid in the last day, from BOTH record stores, so
  a payment the history finds is followed by the tip's next run. A segment
  that ends inside a payee's day re-reads its burns over the next 25 hours.
- **An old payee is never announced as new.** History arriving into the close
  watch's new-payee check would read every November payee as never seen.
  Base rows feed contacts and the seen set at once, and the new-payee check
  only from the tip, for a wallet whose Base history is complete.
- No Base relay control exists: his six relays ran on Arbitrum. The judge is
  the Arbitrum one (positive 6/6, negative 0 of 284,428 deposits), reading
  only the burns of addresses he paid.

**Rules this taught:**
- **A read rate is set by what a response carries, not by the range asked.**
  Asking SQD for 17M blocks or 200K returns the same ~15 minutes of chain.
- **A `retry-after` is the server's guess, not a measurement.** Measure what a
  retry gets before obeying it: obeying it here would have made the backlog
  ten times slower for nothing.
- **A fake service that ignores the request's filter hides double reads.** The
  first fake portal returned every log whatever the selector asked for; it
  showed a burn the real portal would not have sent, and hid that the same
  burn could be read twice. The fake now honours range and selectors, and
  burns are deduplicated by (tx, log index).
- **When the clock under a window changes, measure the window in time.**

## 2026-12-11 — twelve addresses Blockscout would not describe held the graph's activity readings

**What was seen.** Feed health had marked the transfer graph blind since 18:28
UTC (it pages HIGH after 6 h): "12 of 22 whole-chain activity readings failed".
Over the eight graph runs before it, 7-14 readings failed every run, and the
number matched `VALUE_READINGS_PER_RUN` (12): the graph gives the addresses that
move the most value with the cluster one reading each, chosen from those not
yet measured, and the same unmeasurable ones were chosen again every run.

**Why.** eth.blockscout.com answers 500 to `/api/v2/addresses/<a>` for some
addresses on every request (four of four, three addresses tested:
`0xe24ba275…`, `0x493f461a…`, `0x5f46d540…` — all three turn out to be
contracts), while `/counters` for the same address answers 200 with the full
counts. `fetch_activity` refused the reading whole when the address page
failed. `0x493f461a…` carries 31,641 transactions and 181,707 token transfers:
a service the walk could not recognise. Separately, `bsc` (an enabled chain) and
HyperEVM had no reader at all, so every address on them was unmeasured, and a
chain with no reader still spent a lookup and counted as a failure — a
permanent coverage gap reported as an outage. A pre-existing slip hid one more:
the no-Blockscout branch never forwarded `post`/`timeout` to the RPC reader.

**Fix.** When the address page fails and the counters answer, the reading is
Blockscout's counts plus `eth_getCode` over the chain's public RPC
(`CODE_RPC`: publicnode for ethereum and optimism); if the bytecode cannot be
read the address stays unmeasured, because a contract read as an EOA becomes a
quiet "person" (rule 9). The reading is not thinner — the counts stand; only
the contract flag comes from elsewhere — so the 2026-12-08 rule that a
transient Blockscout failure is never replaced by a nonce-only reading still
holds (a 503 fails the counters too, and the RPC is never asked). BSC
(`bsc-rpc.publicnode.com`) and HyperEVM (`rpc.hyperliquid.xyz/evm`) are read
over RPC like Monad. A chain nothing can read is skipped without a lookup or a
failure. The cache keeps the first 20 failed keys, the graph records 12 as
`failed_sample`, and feed health's message names three, so the next diagnosis
does not need the 9-million-edge graph rebuilt on a laptop.

**Verified live.** All three addresses now read (2-4 s each); a BSC hot
wallet reads 58.9M transactions over RPC, HyperEVM's HYPE system address
1.1M.

**Also seen, not changed.** The L1 walk expands 2-7 wallets a run against a
40-lookup budget, optimism/polygon/monad are degraded in every run (they come
last in the sweep order and are retried from their cursors on refresh, the
2026-09-29 design), and in two lookups of the 22:37 run every chain read
nothing. That could not be diagnosed without the Etherscan key, because
`partial_failures` named only the chains; each entry now carries `errors`
(what every unread chain answered, 160 characters), so the next run's file
says whether it was a rate limit, a spent budget or an outage.

**Rules.**
- **One refused endpoint is not a refused reading.** When a reader makes two
  calls, ask which facts each supplies, and whether another source supplies
  the one that failed.
- **A cap on "not yet measured" must ask what happens to what can never be
  measured.** It is chosen again every run and holds its slot for ever.
- **A chain with no reader is a coverage gap, not a failed read.**
- **Before writing error text to a committed file, ask what the text can
  carry.** `requests` puts the whole URL in an HTTPError, and the Etherscan key
  rides in the query string. `utils.redact_secrets` now scrubs it where
  `etherscan_get` makes the text (every keyed request goes through it), and the
  walk's `errors` scrub again. Checked before shipping: no committed `data/`
  file held `apikey=`. Actions logs mask secrets; the repo does not.

## 2026-12-12 — two CRITICAL handoff pages that never became cases

**What was seen.** On 2026-12-11 the phone was paged CRITICAL twice for a
wallet born inside a silence of his: `0x10c239a4…` at 14:28 (born 2026-11-27,
trading `xyz:XYZ100`, score 0.48) and `0xf7772737…` at 22:45 (born 2026-03-04,
`xyz:SILVER`, score 0.23, $4.97M on Hyperliquid, $134M traded in 30 days).
Neither was among the casebook's 1,040 cases, so neither reached the digest's
top suspects or the phone's candidate list. Both sat in the roster at WATCH
with no evidence. (The trace run's own handoff alerts that day were
cooldown-skipped repeats; these two came from the tape.)

**Why.** The tape judges newcomers on his rare markets with the dormancy
detector's rule (`collect_tape.judge_newcomers`), alerts through its alert, and
registers the wallet in the candidate registry as `tape_handoff`. The roster
took `dormancy_handoff` evidence only from `data/dormancy/latest.json`, and from
the registry kept only `funding_route` and `authority_history` observations. The
dormancy detector reads a bounded candidate set (40 requested, 30 read) that
these wallets were not in, so the finding existed only in the page and the
registry.

**Fix.** The roster reads positive `tape_handoff` observations from the registry
every run and records the strongest as `dormancy_handoff` evidence with
`source: tape`; when the detector also has a reading, the stronger score wins.
A stale detector reading (dropped from the roster) no longer hides the tape's
record: a birth inside his silence is a permanent fact, and the registry is a
permanent container. It stays evidence (successor family), never a vote; the
casebook admits it (checked with `classify_row` on the live wallet's row).

**Rule.** **An alert is not a record.** Every path that pages must also leave
the finding where the ranked list is built from; ask, for each alert, which file
the casebook would read it from.

## 2026-12-12 — his UNI control one page a run, and progress read as blindness

**UNI.** The hedge match's Ethereum walk for UNI (positive control: P160F's
131,000-UNI hedge) advanced one page a run from 2026-12-11 22:19 (3, 7, 8 pages)
and was still unread a day after the matcher shipped. eth.blockscout answers 500
at random on deep holder pages: the page that completes the walk (it ends at
105,013 UNI, under the 117,900 floor) answered 2 of 5 direct probes, with 500s
in 0.2-6.8 s. `walk_evm_holders` gave a page three tries (sleeps 2/4/6 s), which
at that rate loses about one run in five on a single page and most runs over
LINK's ~20. Now five tries (sleeps 2-10 s), and a retry is skipped once the read
deadline has passed, so the walk never carries the step past its 6-minute cap
(timeouts nest). Since #466 feed health reports a control pool left unread for 6 h
(`1 of 3 control pool(s) unread`); before, the half-the-pools rule never would.

**Base history.** At 00:56 the history run read 43,812 blocks (through day
09-28 -> 10-06), then met "sqd overloaded 16 times in a row; cursor held" and
reported `read_ok: false`; feed health marked Base history blind at 01:08 and
would have paged HIGH after 6 h of runs like it, while the backlog advanced on
every one. Feed health now calls a backlog reader blind only when the run read
nothing (`blocks_read` 0 and not complete), whatever its error says: a fixed
failure at one block still reads nothing on the next run.

**Rule.** **For a backlog, progress is health.** Judge a resumable reader on what
it advanced, never on how its last request ended.

## 2026-12-12 — his action history sat in February, ten months behind

**What was seen.** The digest read "Action history: ... feed 7228h behind,
history 0 segments in". `data/replica/state.json` held `swept_to` 889,307,888
(2026-02-10) against a dataset head of 1,254,259,560: 365M blocks unread. Each
trace run made 25 requests (17 of them 529s), read 0 rows and moved the cursor
~20,000 blocks, about 25 minutes of chain. Nothing called it blind: every run
read *something*.

**Why.** Three things, each measured.
1. `incremental` broke out of its loop whenever a chunk came back short, and a
   chunk comes back short whenever it spends its own 25-request bound, which
   exists only so the time budget is checked between chunks. So a run made at
   most 25 of its 200 requests.
2. Every 529 honoured `retry-after: 10`: 17 refusals were 170 s asleep in a
   150 s sweep. On this portal a retry after a second succeeds about half the
   time (measured on Base, 2026-12-11).
3. It read oldest first. A filtered request is served ~2,300 blocks, so the
   backlog is ~159,000 requests at about one served a second: even fixed, the
   sweep would read the recent actions - the ones a migration would show - last.

**Fix.** `stream` waits a second on the first five consecutive 529s and says
why it stopped (`bound` or `overloaded`); `incremental` goes on to the next
chunk after a `bound` stop while its budget lasts. A **tip** follows the dataset
head on its own cursor (`tip_from`/`tip_to`, starting an hour back, up to 60% of
the run's requests and time), and the backfill reads on from `swept_to` with the
rest, never crossing into the tip; when the backfill reaches it the cursors
merge. The report gives the feed's lag from the tip and `history_through` for
the backfill, and the digest says "history read through <day>".

**Measured live** (stubbed store, nothing written): one run read 56,706 tip
blocks and 30,805 backfill blocks (old loop ~20,000), 44 of 125 requests served,
233 s against the 150 s budget (it is checked between chunks; the step cap is
9 minutes). The chain grows ~42,000 blocks between trace runs, so the tip keeps
up. The backfill alone still needs months: completing it needs a long dedicated
run (`--backfill`), an operator decision on Actions minutes.

**Rule.** **A backlog read oldest-first never reaches the part that matters.**
When a history is behind, read the recent end first on its own cursor and let
the past fill behind it.

## 2026-12-12 — reading the ten-month gap in parallel

**What was left.** After the tip (above), 364,933,003 blocks lay between the
history cursor (2026-02-10) and the tip: his world's non-trading actions from
February to December, including every agent he approved. The old `--backfill`
mode had never been run, and could not have been run safely. It wrote
`data/replica/state.json`, the trace sweep's own file, from a job lasting hours.
Under `-X theirs` one writer's cursor would take the other's away. Its rows went
into the same day file the trace writes, so a rebase could drop them while the
cursor said they were read.

**Measured (2026-12-12).** One stream is served ~1,050 blocks a second however
it is paced: at 1 s between requests a served response covers ~3,200 blocks, at
0.5 s ~1,570. Four streams from one address read 2,340-2,875 blocks/s. The gap
is therefore about two days for one runner and hours for several, each its own
client, at no cost on a public repository.

**Built.** `replica-backfill.yml`:
- `plan` deals the unread gap (less ranges already read) to shards in 1M-block
  segments, round-robin, so every shard reads from the old end and a run cut
  short leaves a prefix.
- `read` runs one runner per shard. Each segment is read in 25-request chunks,
  and the result file is rewritten after every chunk, so a step killed mid-segment
  keeps what it read. Overloads pause and resume; three refusals in a row leave
  the segment for the next run.
- `merge` stores the rows in `<day>-backfill.json` and the ranges in
  `data/replica/backfill.json`. Both are files only it writes.
- The trace's incremental sweep absorbs a range that starts at or before its
  cursor and never jumps a hole. When the gap closes, the history cursor meets the
  tip and the two become one.

`dataset.backfill_complete` was a flag only the unrun mode set; it is now read
off the cursors (one cursor within the hour of the head). The digest gives the
blocks left. Dry run against the portal (scratch store): 4 streams, 212,136
blocks in 74 s, ranges recorded per chunk, merge and absorb as designed.

**Rule.** **Two writers of one cursor is a lost update, however rarely they
overlap.** A long job beside a frequent one gets files of its own, and the
frequent job folds them in.


## 2026-12-12 — the GCR tripwire was half blind, could not page, and GCR was on Hyperliquid all along

**Found.** `data/gcr_wallets/latest.json` listed every watched address as
"bridge history unreadable" on every run since about 2026-10-06:
`arbitrum.blockscout.com` answers 403 behind Cloudflare, so the bridge half had
not read anything for two months, and the file kept a fresh `computed_at`. No
feed-health entry covered it. Its alert subject, `"GCR Ethereum address in range
of the target"`, carried no severity token, so `_severity_of` read it as
unclassifiable: a hit would have reached no channel and been recorded as a
delivery failure. Its Hyperliquid reads went through `hl_post`, which answers a
failed read with `[]`, so a failed read looked clean.

**And the label file's premise was wrong.** It said no GCR-side address had
ever touched Hyperliquid. That held for the 2021-2022 cluster, not for GCR.
Reading who else paid GCR's exchange deposit addresses found the rest. Each
address's whole Ethereum and Arbitrum token history was read through Tenderly's
public gateway; arb1 refuses ranges above 30,000 blocks, and the other public
RPCs limit ranges or need a token.
- **Kraken deposit `0x7502aafc…`** took the 363 ETH consolidation on
  2025-01-19. Through 2025-11 it was also paid by `0x54d796f9…`, `0xffbd3e51…`
  and `0x317fc9cc…` (Hyperliquid accounts, peaks $29.5M, $51.4M and $4.4M).
  Two of them sent 1,111/2,222 tests first.
- **Binance deposit `0x7cb9857c…`**, also paid by `0x3216c586…` ("GCR: Address
  1"), leads to `0x51396d7f…` (HL since 2023) and `0x37cbd9eb…`.
- **An HL-native link:** `0x37cbd9eb…` and `0xffbd3e51…` approved frontend
  agents two minutes apart on 2026-08-17.

Measured separation from the target is in the labels (`hyperliquid_operation`):
- no transfer between 23 GCR-side and 13 target-world wallets;
- 285 shared counterparties, none of them quiet and real;
- disjoint deposit addresses;
- no shared agent among GCR's 40;
- different test-amount habits (repdigits against round numbers, in 4,439
  sends).

**Two traps hit on the way.**
- **A busy wallet's test pattern can be its sweep's.** `0x0c170aa3…` forwarded
  every amount `0x37cbd9eb…` sent it, tests included, to `0x156fdf14…`. It
  looked like GCR's habit twice. `0x156fdf14…` has 5,518 payees whose
  amounts are round numbers less a fixed 0.021 fee: an exchange's HyperCore
  withdrawals. `0x0c170aa3…` is GCR's deposit address there.
- **Last activity must include signed L1 actions.** GCR's accounts approved
  frontend agents on 2026-08-17, 08-30, 09-09 and 09-19, and `0x54d796f9…`
  tried two UBTC sends on 2026-11-15. All of these came months after their last
  fill or ledger row. A baseline from fills and ledger alone would have paged
  six accounts on the first run.

**Built.**
- **Strict reads:** `userRole` first; "missing" costs one request. Paced by
  request weight; known accounts are read first under an internal deadline.
- **Waking from a baseline:** the label carries a floor, the reading only
  moves forward, and the explorer counts.
- **Bridge2 deposits:** read from the provenance pool; stale over 48 h means
  unknown.
- **Deposit-address sharers:** Etherscan tokens and native ETH, kept in ETH,
  never in guessed dollars. HyperCore deposit addresses are read from their
  ledger. Busy senders are never accounts. The first reading is a baseline, and
  the seen set is cumulative.
- **Sharers in the target's graph** count as graph hits.
- **The graph** now covers the whole config cluster.
- **`alerts.alert_gcr`:** CRITICAL for flow with the target's world, HIGH for
  GCR moving on Hyperliquid, each hit paged once.
- **Feed health** `GCR tripwire` (72 h; blind on half the HL reads, the pool,
  or half the deposit addresses).
- **One `gcr_question`** in the decision queue.

Dry run against live Hyperliquid: 26 addresses read, 0 false wakes, 0 graph
hits in 1,241 counterparties of the target's world, 180 s.

**Rule.** **A tripwire that never fires must still prove it can see.** Give
it a blind check and a severity token on day one. Otherwise "quiet" and "dead"
look the same for months.

## 2026-12-12 — the close watch read withdrawals through a 300-action window

**Found by the backfill.** The first parallel replica backfill
(`replica-backfill.yml` run 48931010234) read 89% of the 365M-block gap.
It took 8 shards × 4 workers and 5.5 h, at ~2,090 blocks/s a shard. Of
411,190 requests, 266,299 answered 529, and none errored. It added 80 rows of
his world's actions, and the re-dispatch (run 48960985882, 80 min, 53,241
requests) read the rest: the gap is closed, 94 rows in all. Among them were
**19 Circle withdrawals by `0xdd53c529…`, $81M from 2026-10-31 to 12-09**
(15 in the first run, 4 in the second), all to `0x012042c3…`. The Arbitrum
mints agree to the cent: $80,999,996.20 is $81M less 19 Circle fees of $0.20.
The close watch, which
reads `0xdd53c529…` every run, had reported `withdrawal_destinations: []`
throughout: its value fell from ~$51M to ~$9M with no withdrawal on record.

**Cause.** The watch built the field from the explorer's last 300 actions,
rebuilt whole every run. A wallet trading hard rolls a withdrawal out of that
window within hours. So the field could miss any withdrawal, and the contact
check that reads it could miss a withdrawal to his world. Circle flows and
boundary attribution cover that contact independently; this was the watch's
own promise. A destination that rolled out and back in was also announced
again.

**Fix (#474).**
- `watchlist.stored_withdrawal_destinations` reads every stored action in
  `data/actions/<wallet>/` (explorer rows and replica rows, one shape).
- `fold_destinations` keeps the set cumulative.
- History the store already held when the watch first reads it is adopted
  silently, once (`destinations_history`), as a first reading is.
- Stored destinations join the contact check.
- Dry run on production's readings: 0 changes on the transition, 0 on the
  run after.

**Where the $81M went.** `0x012042c3…` is quiet: 217 Ethereum transactions,
nonce 34 on Arbitrum, and no Hyperliquid account. It forwarded all $81M of
Circle mints to `0x1714400f…`, which has 2,850 USDC senders and 6,156
transactions. That wallet sent $113M, $43M and $26M on to three addresses:
an exchange or OTC collector. Neither address has a counterparty in his config
world or perimeter on Ethereum or Arbitrum. The trail ends at a custody gap and
neither links `0xdd53c529…` to him nor clears it. Zero-value transfers from
`0x1714…8c2b` look-alikes are address poisoning.

**Also measured that day.**
- **An agent of "his world" resolving elsewhere was a false alarm.** Every
  stored action directory holds 70 agents in all, leads included. Asked of
  Hyperliquid, exactly one resolves to an account outside his world:
  `0x178923ee…`. `0xddea9827…`, a casebook suspect whose actions the sweep
  covers, approved it for itself.
- **GCR timing tells nothing either way.** Compared: his world's 374
  non-trading actions against GCR's accounts' 142 over their overlap, within
  30 minutes. That gave 2 coincidences, against a chance mean of 2.9 (200
  circular shifts; 0 in 35% of shifts). It neither links GCR to the target
  nor separates them.
- **The re-dispatch's rows include new frontend agents**, approved on
  2026-12-04 by the target (`0x9f781ab5…`) and the treasury (`0xc3cf516f…`).
  Each resolves to the account that approved it: logins, not reuse.
- **Deposit-address sharers that Blockscout reads as zero** are measured by
  their nonce (#473). On that change's first production run, 14 of 27
  sharers had read "unmeasured"; re-measured live, 12 were quiet with no HL
  account and 2 were busy, including the $35M sender.

**Rule.** **A field built from a rolling window is a reading of the window,
not of the wallet.** When a complete store of the same facts exists, read it
too, and keep what was seen.

## 2026-12-12 — the decision queue hid the questions it was built to show

**Found reading production after #472.** `data/decisions/latest.json` counted
6 suspects, 1 GCR question and 1 watch question, but its five-item `pending`
list held five suspects at 0.3-0.7%. The digest line names the first three. So
neither the GCR question (#472) nor the `0xdd53c529…` watch question (open 92
days) reached the digest or the Tripwires card. The ranking put every suspect
first and cut after. "+N more" counted the cut list, so it said 2 where 5
waited.

**Fix.** One decision of each kind leads: the strongest suspect, the GCR
question, the oldest watch question. The other suspects follow, then the
other watch questions. "+N more" counts the whole queue. On production's
data, the line now names the top suspect, GCR's 7 HL accounts and
`0xdd53c529…` watched 92 days, then "+5 more".

**Rule.** **A queue cut by rank must not let one kind of entry crowd out
another.** Several kinds share the seats here, so give each kind one first.

## 2026-12-12 — the operator ruled the target GCR, and his new wallets arrived with a past

**What happened.** The operator ruled that the target is GCR and delegated
the other open questions. GCR's six Hyperliquid accounts were found through
GCR's exchange deposit addresses (previous entry). They went into
`known_self_wallets`, with a note on each saying that no on-chain link to the
target was measured. The measurements behind that note:

| Check | Result |
|---|---|
| Full HL ledgers of the six | 0 counterparties in his world |
| Target's inflows ≥$500K, 2025-08..2026-04 (36) | 0 match a GCR exit by amount and time |
| Shared session timing | at chance (2 observed v 2.9) |

The other delegated questions:

| Wallet | Ruling | Evidence |
|---|---|---|
| `0x2bb7d1c7…` | him | Two vectors. Two-way with P160F ($15M USDC and 508 ETH in; 1,300 ETH and LSTs out) and with `0x41ba52ee…`; paid his private deposit address `0xd6dea930…` $41.5M |
| `0xa05800f6…` | him | Two vectors. Paid P160F 1,500 ETH and `0x793a3e8a…` $2M; paid the shared Binance deposit address `0x373d7f33…` $2.09M and 1,290 ETH. Funded from `0x21a31ee1…` and a 1inch DAI swap |
| `0xb0055fb5…` | unsure | One vector: paid `0xd6dea930…` $7.45M. Nothing else in its 41 counterparties |
| `0x2171b50b…`, `0xc8b52786…`, `0xcd98da85…` | unsure | Dormancy alone: born one day into a 13-day silence, which 9% of new wallets are by chance. One is a maker bot (1,992 of 2,000 orders GTC); one is liquidated 19 times |
| `0xdd53c529…` | unsure | Watch question. Exchange-funded at both ends; the $81M went into a custody gap. Still watched, so a contact with his world still pages |

Neither wallet ruled him has a Hyperliquid account. `0x2bb7d1c7…` sent $15M
in April 2026 through a quiet nonce-2 EOA to a contract with no HL account.

**What would have gone wrong.** A wallet newly known to be his arrives with
its whole history, and two detectors would have read that history as news:

- **The collector's action step.** For a wallet with nothing stored, every
  action in the 300-action explorer window would have been fresh.
- **Boundary attribution.** For a wallet with no nonce on record, every
  Bridge2 withdrawal would have been fresh (`retro` only on the cursor's
  first run). Both route through `alert_foreign_destination`, which is
  CRITICAL whatever the row's severity says.

**The fix.**

- A ruling records its time (`casebook_rulings[address].at`), and
  `utils.joined_his_set` reads it.
- `hl_actions.news` and `attribution.mark_baseline` record anything dated
  before that time and never page it.
- The collector also treats a wallet its previous summary never read as a
  first reading. The read-before mark is sticky (`ever_read`), so one failed
  read cannot turn the next window into a baseline.
- An empty store is NOT a first reading. P160F is read every run and stores
  nothing, and its first action must page.

**What the first run should do, measured before going live.**

- **Agents.** All 40 agents of the six resolve inside the cluster; none
  resolves outside, so the replica's agent-reuse check stays quiet.
- **Outside destinations.** The six's only destinations outside the cluster
  are `0x0c170aa3…` (GCR's HyperCore deposit address, now a perimeter
  deposit address) and HYPE's system address.
- **Bridge2 payouts.** All 30 Bridge2 payouts into GCR's addresses were each
  account withdrawing to itself, so attribution's history read raises
  nothing.
- **Explicit links.** None: no `userRole` link, sub-account, staking link or
  vault equity.
- **Close watch.** It now reads fourteen wallets (~11-13 min), so the
  step's cap went 15 → 25 and the job's ceiling 58 → 65.

**The GCR tripwire in ruled mode** (`ruled_his`, derived from config):

- A graph hit is the cluster itself and is recorded only.
- A known account acting is the close watch's to report.
- A GCR address not yet known appearing on Hyperliquid, a Bridge2 deposit by
  one, or a new quiet sharer with an HL account pages CRITICAL.
- The perimeter adds GCR's confirmed and linked wallets as `identity` and
  GCR's exchange deposit addresses as `deposit`.

**Replica history for wallets that join late.** The sweep keeps one global
cursor. A wallet that joins his world after the cursor has passed gets only
the tip and its explorer window, which the collector stores on first read.
Coverage for the six:

- **Explorer window holds the whole history:** four of the six.
- **`0x51396d7f…`:** its window is full but reaches back to 2023.
- **`0xffbd3e51…`:** its full window stops at 2026-02-01, so its 2026-01-21..02-01
  was read with a one-user `read_shard` (result below).

**A mistake caught by the check.** The first `unsure` ruling for `0xdd53c529…`
went to an address typed from memory with the wrong suffix. Rebuilding the
decision queue from production data showed the watch question still open.
The bad entry was removed, the right address was ruled, and every ruled
address was traced back to the label file, the casebook or `watch_wallets`.

**Rule.** **A wallet newly known to be his arrives with a past: give every
detector that judges news a first-reading rule, and never take an empty
store for one.** And **never type an address from memory into ground truth.**
Copy it from the store it came from, then rebuild what reads it.

## 2026-12-13: replica history is read per user, not per block

**What was wrong.** The replica sweep keeps one block cursor and calls the
history complete when it reaches the head. Each block range, though, was read
only for the users named in that request, and the world's user list grows:
a ruling, a perimeter member, a roster CONFIRMED. A wallet joining after the
cursor passed got its tip and its explorer window, never January to its join
day. The six GCR accounts were covered by hand on 2026-12-12; the rule was
not. And the "complete" history was not complete for anyone named after the
early incremental sweep: it read 2026-01-21 to early February oldest-first
during October and November with whoever the world held then, and nothing
recorded who.

**Fix.**

- `state.json` keeps `history_users`, the users read from the dataset's start
  to the cursor. Any other world user opens a catch-up over [start, the
  furthest block read], for those users only, one at a time.
- The trace reads the catch-up with what its budget leaves.
  `--plan-shards` plans it when the history gap is closed. Shards carry
  `mode`/`users`, and the merge keeps catch-up ranges apart in
  `backfill.json` `catchup`. A cursor absorbs them only when they were read
  for at least its users.
- After its push, the trace dispatches `replica-backfill.yml` itself when
  ≥5M blocks are unread. It never dispatches into a running backfill, and at
  most once in 6 h. Dispatching before the push would plan from a main
  without the catch-up and read nothing.
- No seed. A request costs the blocks it scans, not the users it names, so
  the first catch-up takes all 45 world users over 387M blocks at the price of
  one.
- **The close watch.** Since #474 it reads withdrawal destinations from
  `data/actions/`, so a June withdrawal arriving in December would have paged
  as new. Each reading now keeps `history_since`, the moment the watch first
  held the wallet's history. A reading stored before it existed holds the
  history as of its own time. A destination whose earliest stored action
  predates `history_since` is adopted silently. One dated after it still
  pages, and the replica tip, about 2.5 h behind, stays news.

**Rule.** **A cursor says how far you read, not for whom.** When the set a
read is filtered by can grow, record who was read, and derive the unread
from the set, never from the cursor.

## 2026-12-16: a ruled wallet's past was silenced but never searched

**What happened.** GCR's six accounts were ruled his on 2026-12-12. Every
forward-reading detector (relay watch, boundary attribution, the collector's
actions) correctly treated their past as a baseline and paged nothing. None
searched it. On 2026-02-05 `0xffbd3e51…` paid `0x091159a8…` $6,998,999 on
Arbitrum and it was deposited to Hyperliquid a minute later: the relay
template, which would have paged CRITICAL had it happened after the ruling.
`0x091159a8…` ($2.06B volume, trading until 2026-12-08) sat in the roster
at WATCH with no vectors for four days while the watch followed six accounts
whose last fill was in 2025 or February 2026.

**Found by hand** by reading `0xffbd3e51…`'s Bridge2 withdrawals
(`FinalizedWithdrawal`, topic1 = account, Tenderly's public gateway now caps
ranges at 68,000 blocks) and its Arbitrum USDC transfers, then putting each
payee to Hyperliquid. Ruled his under the operator's delegation (notes in
`config.casebook_rulings`).

**Rule.** **A wallet newly known to be his arrives with a past: silence it
for paging, but SEARCH it for leads.** Baseline means "not news", never "not
read". Every forward detector that would have found a wallet had the event
happened after the ruling owes the past one replay, recorded and registered,
not paged. And a ruled account that has stopped trading is a migration
question, not a settled one: ask where its trading went.


## 2026-12-16: two runs appended to one substrate file, and the rebase kept one

**What happened.** The close watch (`watch-data`) and every `data-commit`
workflow append to the same `data/transfers/<chain>/<day>.json`. When two
runs push the same day file, the push step rebases with `-X theirs`, which
takes the replayed run's file WHOLE. The other run's appended records vanish.
The cursor lines in `data/state/transfer_cursors.json` merge cleanly, so the
history reads as swept while it is gone.

**Measured.** The watch swept `0xffbd3e51…` on 2026-12-12 at 23:53 (commit
`4580aea4`): 383 Arbitrum records, among them the 1,000 test and the
$6,998,999.01 payment to `0x091159a8…`. The trace's commit `395355e2`, built
on an older base, rebased over it: 50,094 rows, 0 of `0xffbd3e51…`'s. Its
cursor survived at block 473,945,730, so nothing would ever read them again.
The trace engine loads cluster history only from the substrate, so the relay
that would have named `0x091159a8…` four days early was never in front of it.
A sample of optimism and monad, 12-13..15: 9 loss events; 18 ids still
missing, the rest re-stored by later sweeps.

**Reproduced** with two clones and a bare remote
(`scratchpad/race.py`, kept out of the repo): shared file, 550 of 933
records kept; one file per writer, 933 of 933.

**Fixed.**
- **One writer per substrate file.** `collect.append_transfer_records` writes
  to `<day>.<writer>.json` when `SUBSTRATE_WRITER` names one (watch.yml sets
  `watch`), reads every writer's file for dedupe, and the loaders read every
  file of the day. data-commit keeps `<day>.json`.
- **A file is rewritten only by its owner while it can still be appended
  to.** `collect.rewritable`: compaction, repricing and quarantine leave
  another writer's file alone until two hours after its day ends.
- **Recovery.** `backfill_transfers.py --reset` re-reads a wallet's full
  history and keeps only ids NOT already stored for that wallet
  (`held_ids_touching`). Before, it took the id set of the whole substrate.
  Run as `substrate-backfill.yml full_reset=true` once this lands.
- `tests/test_substrate_writers.py` pins it, and a guard test refuses any
  workflow outside `data-commit` that runs a sweeper without
  `SUBSTRATE_WRITER`.

**Rule.** **`-X theirs` settles a conflict, not a lost update.** It was
learned for the alert health file (2026-09-12) and is true of every file two
groups append to. Give each writer its own file. Two files are never in
conflict, and a reader that unions them loses nothing.

## 2026-12-16: a stablecoin ticker with no registry row was priced at par

**What happened.** `assets.value_usd` refuses a forgery only where the
registry names the real contract for (chain, ticker). For every other pair it
priced any `STABLES` ticker at par. Arbitrum's Tether reports `USD₮0`, so no
row covered plain `USDT` there. Any token calling itself `USDT` was a dollar.

**Measured** on the local substrate:
- **Arbitrum `USDT`:** 22,865 records from 387 contracts, $4.39
  quadrillion. They include 296 records sent to `0x7502d934…051d` by
  `0xffbd3e51…`: copies of a GCR deposit from 40 contracts, among them a
  1,111 test and $5,827,017.40, both address poisoning.
- **Ethereum DAI:** 67 contracts, $211B.
- **"United States Doge Service"** (ticker USDS): $2.72B.
- **Another Ethereum `USDe`:** $391M, from a contract with 0 holders.

The figures feed his accounting, node totals, the frontier's chase priority
and the amounts the correlator matches on.

**Fixed.**
- **A judging caller prices a stablecoin ticker only through a contract that
  vouches for it** (`assets._ticker_unvouched`): a registry row for the pair,
  `par_contracts`, or `canonical_symbol`. Anything else is `unpriced`. It is
  kept as an edge and never marked spam, because the registry cannot say it
  is a forgery.
- **Nineteen registry rows**, each verified on-chain over public RPC (symbol,
  name, decimals, supply) and, on Ethereum, against Blockscout's holder count
  and exchange rate. These are the genuine contracts for every pair his
  wallets moved by ticker alone (509 records, $1.55B): USDe, sUSDe, DAI, USDS,
  FDUSD, FRAX, TUSD and LUSD on Ethereum, Ethena's OFT on Arbitrum, Base and
  Monad, bridged USDC.e on Arbitrum and Polygon, and Tether on Optimism and
  Monad.
  - Base `0x6ff492ec…` "USDe (wrapped)" is registered beside the OFT. Seven
    times `0xf078969e…` redeemed it 1:1 for OFT USDe inside one transaction.
  - **Arbitrum `USDT` has no row, on purpose.** `0x413f1661…` (882M supply,
    4 KB of code) could not be judged, and a row would quarantine it.
- **The daily quarantine pass also takes stored ticker-only par away**
  (`devalue_unvouched`, the rule asked of `value_usd` itself).
- **Local dry run:** 40,650 records unpriced ($4.39 quadrillion). Against the
  new rows, 2,408 forgeries quarantined ($3.22B).

**Rule.** **A rule enforced only where the registry has a row is not
enforced.** `is_impostor` was silent wherever the registry was silent, and
pricing then trusted the ticker. Ask what the fallback does for the pair
nobody catalogued: for a dollar value, it must be "unpriced".

## 2026-12-16: GCR handed his live account over, and the watch could not have seen it

**What happened.** `0x091159a8…` was ruled his on 2026-12-16, eight days
after its last fill. Asking where its trading went found **`0x64b766b0…`**,
which was ruled his the same day under the operator's delegation. The
handover ran over three weeks:
- **2026-09-19.** `0x64b766b0…` was born by Circle: a 9,999.8 test, then
  $3.74M and $5.03M. That was the morning `0x091159a8…` withdrew $5.03M by
  Circle.
- **2026-11-25.** It made its first fill, while `0x091159a8…` tapered
  ($60M a day on 11-21, then small).
- **BTC/ETH pair trades.** `0x091159a8…` did its last dollar-neutral pair
  (two opposite TWAPs typed about 12 s apart) on 12-03. `0x64b766b0…` did
  its first on 12-04.
- **2026-12-05 21:47:55** (tx `0x510cc97b…`). `0x091159a8…`'s resting bid
  for exactly 54,346.82 xyz:JPY (~$8.75M, Close Short) was taken by
  `0x64b766b0…` (Open Short). It was its first ever JPY trade, and it
  opened EUR two days before `0x091159a8…` closed its EUR.
- **12-05 23:36.** `0x091159a8…` cashed out by Circle to its own Arbitrum
  address: 9,000 to `0xf25aca99…`, then 15,000 and $1,172,067.55 to
  `0x796b6b24…`. Both are one-transaction deposit addresses that forwarded
  within two minutes to exchange hot wallet `0xf96d9b5f…`. Look-alikes of
  both addresses (`0xf25a…f03e`, `0x796b…1a9a`) were address-poisoned
  within minutes.
- **12-09 23:36.** `0x64b766b0…` received a Circle deposit of
  $1,196,066.36, $1.19 under the cash-out.

**Why nothing caught it.**
- The trade is a self-cross on a thin HIP-3 market. Nothing reads fills
  between two accounts: the self-cross idea was measured-no for the target
  in September and never built.
- The cash-out was silenced, because it predated the ruling.
- The amount match crossed an exchange. The correlator pairs only exits of
  ACCOUNTS it already watches, and `0x091159a8…` was not watched until
  12-16.

**Measured.**
- Venue-wide twapOrder census, 12-09..10 (SQD replica, 36,934 orders): 7
  of 868 TWAP users placed opposite BTC/ETH TWAPs within 60 s.
- One of the other six, `0x0c684f33…`, shares the TWAP style only: no
  contact with his world and round margin amounts. It stays out.
- `0x574bafce…`, which sent `0x64b766b0…` $28M of UBTC, is Unit's BTC
  distributor, not a person.

**Rule.** **When a wallet of his stops, ask which account took its open
positions.** A migration on Hyperliquid can move the book through the
order book: the old account's closing order filled by the new account's
opening one. A fill shared between a known wallet and a stranger, on the
stranger's first trade in that market, is a protocol fact, not a style
match.

**Built the same day: the position-handover detector** (`src/handover.py`,
`scripts/check_handover.py`, tape.yml).
- **Measured first.** Counterparties of 90 single fills ≥$1M on the two
  accounts were named from SQD by trade id; 73 were found.
- **The shape is rare but not unique.** Most counterparties were a few
  market makers, and 6 were flat before the trade. 2 had the full shape
  (he closes, they open from flat at his size, in the same trade): the JPY
  trade into `0x64b766b0…`, and a $1.58M EUR close into `0xe03ba8a8…` the
  same evening. `0xe03ba8a8…` is a $300K FX trader with no other link.
- **So it pages HIGH and registers a candidate,** and another vector must
  agree.
- **Live dry run:** all 16 wallets of his read, 2,245 fills, 2 large closes
  named.
- **Positive control, live:** with `0x091159a8…`'s cursor at 12-05 21:00,
  the run found the EUR handover (registered, baseline, since it predates
  the ruling). The JPY trade read `internal`, as `0x64b766b0…` is now his.
- **The casebook reads it.** The roster copies `data/handover/latest.json`
  findings into `evidence.position_handover`, and the casebook model gains
  the kind `position_handover`: family `handover`, category `successor`
  (beside dormancy, so the two never sum), band (0.7, 1.3, 1.8),
  `estimated` from the 1-in-72 stranger rate. It is standing, because a
  trade cannot un-happen. Model `casebook-model/2026-12-16.1`; no other
  band moved.

## 2026-12-16: every handoff was judged on a weekly sampling date, not a birth

**What was wrong.** The dormancy handoff ("first active within 3 days of
the start of one of his long silences") read a wallet's birth from
`portfolio`'s first non-zero all-time point (`hl_identity.parse_birth`).
Three callers used it: the dormancy detector, `operator_birth` (a
sub-account's master) and the tape's newcomer path.
- **The all-time series is sampled about once a week**, on dates every
  account shares. Its first point lands after the real birth by:
  - a median of 3.6 days and a p90 of 6.5, measured against the first
    ledger row;
  - up to a week for 419 of 440 handoff readings;
  - more than 30 days for 10 accounts that were funded, emptied and funded
    again.
- **The births piled onto those dates.** The 440 readings' `portfolio`
  births fell on 22 dates, mostly 06-17 (75), 06-03 (72), 09-09 (69) and
  11-11 (43). Their ledger births fell on 74.
- **The window let the grid decide.** Against a 3-day window, a sampling
  date that fell inside one of his silences made every account born in the
  week before it read as "born in his silence". A real handoff sampled after
  its window was dropped. The 2026-11-14 chance rate (27 of 299) was
  measured on the same births.

**Found** by re-reading `0x0c684f33…`, which shares the exact first `allTime`
point (2025-09-17 22:24) with GCR's `0x317fc9cc…`. Its ledger starts
2025-09-11.

**Measured on every stored handoff reading** (8 from the detector, 432 from
the tape registry), each re-judged on its first ledger row:
- **Overall:** 294 had scored; 188 of them do not on the real birth, and
  78 that had not now do.
- **CRITICAL readings:** 18 had scored, and only 7 still do.
  - The five the detector paged CRITICAL are all artefacts: `0xf29c6bc1…`,
    `0x696d1265…`, `0x251f933e…`, `0x9df286bc…` and `0x345e9d43…`.
  - `0x3b2d7db2…` (HIGH) strengthens, 0.24 → 0.71.
- **HIGH readings:** 46 had scored, and 30 still do.

**Fixed.**
- `hl_identity.ledger_birth` / `read_birth` take the birth from the
  account's own ledger, oldest first. The birth is the first row it signed,
  a deposit or own-account move, or an inbound transfer of at least $1;
  `spotGenesis` and dust don't count.
- **Strict.** An unreadable ledger defers the wallet; it is never judged on
  the sampled point.
- **All three callers use it**, and every reading now carries
  `birth_source: "ledger"`.
- **The roster ignores any handoff without that mark**, from the detector
  or the registry, and the detector does not carry one forward.
- **The casebook voids old items** (`cases.void_grid_birth`, reversible):
  every `dormancy_handoff` item whose facts lack the mark is invalidated,
  peak included. A ledger-judged reading lifts the void.

**Rule.** **A sampled series' first point is not the time of an event.**
Ask how often a series is sampled before reading a time off it, and
whether its sampling dates are shared. A shared grid turns a window test
into a test of where the grid fell.

**The chance rate, re-measured on ledger births.**
- **Sample:** 400 venue takers (`data/tape/venue_population.json`, seed
  20261216).
- **Ledger births:** 313 were born inside his history. 28 of them (8.9%,
  Wilson ceiling 12.6%) land in one of his silences by chance, and none had
  ever held $1M (ceiling 1.2%).
- **The same wallets on `portfolio` births:** 19 of 311 (6.1%).
- **What changed:** the grid moved WHICH wallets scored, not how many. The
  2026-11-14 policy (page by capital: CRITICAL from $1M) stands, now on
  correct births.

## 2026-12-16: GCR's BTC book moved into a second account by mirrored TWAPs

**Found** by the gap correlator and the roster on the evening of the ruling
on `0x64b766b0…`. Once that wallet's Arbitrum L1 was swept as his, its
$4,499,999.80 payment to `0x5d2822d7…` read as an exit. It re-appeared
0 h later as that account's $4,499,999.60 Circle deposit (confidence 0.85).
That made the account POSSIBLE on `correlation` and `transfer`, which are
one family.

**The second vector came from the replica feed (`twapOrder`, venue-wide).**
On 12-05, `0x64b766b0` sold and `0x5d2822d7` bought BTC by native TWAP,
15 minutes each and never randomised:

| his order | its order | gap | size (his / its, BTC) |
|---|---|---|---|
| 14:50:29 | 14:50:16 | 13 s, it led | 673.4708 / 675.28368 |
| 15:06:58 | 15:07:09 | 11 s, he led | 467.22203 / 467.44262 |
| 15:36:41 | 15:36:56 | 15 s, he led | 223.79796 / 223.88815 |

- **Measured on the venue for that afternoon** (14:00-16:00, SQD
  `hyperliquid-replica-cmds`, `twapOrder`, 0 incomplete segments):
  - 1,895 TWAPs by 162 accounts, 107 of them BTC by 57 accounts.
  - Only six were at least 100 BTC, and all six are this pair.
  - No other account placed a BTC TWAP within 5% of his size, on the other
    side, within 60 s.
- **Session.** `0x5d2822d7`'s `approveAgent` nonce is 14:33:47.7.
  `0x64b766b0`'s first `sendToEvmWithData` ($4M to itself) is 14:34:55.6.
  The approval landed at 14:39:41, a minute after the first deposit.
- **Money.** His three withdrawals ($4M, $6M, $4.5M) equal its three
  deposits ($299,999.80, $9,699,999.40, $4,499,999.60) plus Circle's $0.20
  each, $14.5M in all. Its ledger holds nothing else.
- **Not independent, and not used as evidence.** Order co-timing over its
  life is at chance: 1 of its 8 orders lands within 60 s of his, p = 0.09.
  Hedge size doesn't match either: his set is net short 672 BTC against its
  1,479.6.

**Ruled his** under the operator's delegation, on three vectors:
- money: the relay;
- execution: the mirrored TWAPs, which a copier can't produce (the lead
  alternates and the side is opposite);
- session: the interleaved signatures.

**Blind spot found.** `handover.py` names the counterparty of a large
closing fill by trade id. TWAP slices run on each account's own 30 s clock
and rarely meet in one trade, so a mirrored-TWAP handover is invisible to
it. That kind of handover needs a detector of its own.

**Built the same day: the mirrored-TWAP detector** (`src/twap_mirror.py`,
`scripts/check_twap_mirror.py`, tape.yml).
- **How it reads:** every `twapOrder` on the venue since a block cursor,
  paired against his TWAPs.
- **What counts as a mirror:** an opposite TWAP on the same coin and
  duration, within 2% of his size, within 60 s.
- **Why those bounds:** measured on 14 days of venue BTC/ETH TWAPs
  (2026-11-18..12-01).
  - At 2%: 0 of 900 stranger TWAPs ≥$100K had a mirror by another account
    (Wilson ceiling 0.43%).
  - At 5%: one did, a stranger's round 100-BTC buy 28 s from one leg of
    `0x091159a8`'s own BTC/ETH pair. Its duration differed (5 vs 10 min),
    which is why a mirror must also share the duration.
- **Positive control, live:** with the cursor rewound to 12-05 14:00, two
  hours of chain (100,800 blocks, 1,864 TWAPs, 141 requests, 52 refused and
  retried) took 60 s. It found exactly the three pairs, all internal.
- **First production reading** (three hours, no state): 92 s, 2,805 TWAPs.
  So a run reads at most two hours of chain, inside a 4-minute step.
- **Wiring:**
  - Casebook kind `twap_mirror`, family `handover`. Band (0.8, 1.5, 2.3),
    `estimated`; it never sums with `position_handover`. Model
    `casebook-model/2026-12-16.2`.
  - Roster evidence `twap_mirror` (never a vote).
  - HIGH page `alert_twap_mirror` from $1M, or when unpriced.
  - Feed `TWAP mirror`: blind on 30 minutes of chain with no TWAP, or 6 h
    behind the replica head.
  - tape.yml's job ceiling 51 → 55; step caps now sum to 49.

**And over 27 days of the venue** (2026-11-18..12-14, the replica's
`twapOrder`: 13,523 BTC/ETH TWAPs by 1,398 accounts):
- **Every mirror touching his set was between his own accounts.**
  `0x091159a8` → `0x64b766b0` on 11-21 (SELL 78.98717 / 78.95667, 14 s) and
  11-24 (BUY 259.03272 / 258.99376, 22 s), then `0x64b766b0` →
  `0x5d2822d7` three times on 12-05. Mirroring is a routine way he moves size
  between accounts, and a fourth line on the `0x64b766b0` ruling. No stranger
  mirrored him: the detector has five positive controls and no false
  positive.
- **The TWAP-pair habit is rare enough to screen for.** A pair is one account
  placing opposite BTC and ETH TWAPs, dollar legs within 20% and each at
  least $100K, within 60 s.
  - 10 accounts did it at all: his two trading accounts on 5 and 3 days, and
    8 strangers once (0.57%).
  - Only 2 strangers did it on two days: `0x0c684f33`, already read (style
    only), and one with 390-minute legs.
  - `check_twap_mirror.py` already reads every venue TWAP, so it now screens
    for the habit too (`twap_mirror.pairs`). A stranger's pair is a
    `twap_pair` registry candidate and casebook evidence (family `tooling`,
    band (0.5, 1.2, 1.8), model `2026-12-16.3`). It is never paged and never
    a vote.
  - **Live control:** with the cursor rewound to 11-27 02:20, 25 minutes
    found `0x091159a8`'s pair (17.5 s) and no stranger pair. The round
    100-BTC buyer 28 s from it was correctly not a mirror.

## 2026-12-17: funding provenance asked Etherscan for HyperEVM for sixteen days

**What.** Etherscan dropped HyperEVM (chain 999) from its free plan on
2026-12-01, and Circle flows moved to SQD on 12-08. Provenance kept asking
Etherscan for its two HyperEVM reads, because CI has a key and the code chose
the source by whether a key existed:
- the Circle-route payer: `hyperevm_call`, through Etherscan's RPC proxy;
- a HyperEVM address's funders: `inbound_transfers`, through `tokentx`/`txlist`.

**Every refusal was recorded as transient**, so each account was retried every
run and never resolved. In the newest six hours of records (2026-12-17 00:43),
31 of the 32 accounts resolved were cut short:
- 43 `tokentx: Free API access is not supported for this chain`;
- 28 `eth_blockNumber` refusals;
- 36 `HyperEVM lookup budget spent`.

Over two weeks, 85 of 179 records were affected. The feed was never quite
blind, because 26 of 27 is not "all", so it read as degraded rather than dead.
Feed health caught it on 12-16 18:53.

**Fix.** Both reads are keyless:
- **Logs from SQD's portal** (`hyperevm.sqd_call`, `sqd_read`). A range read in
  part raises: a 204 means the portal is not there yet, and no progress or a
  spent budget is an error.
- **Blocks and receipts from the public RPC.** The public RPC's limit is on
  `getLogs` (~1 a minute), which SQD now serves.
- **A HyperEVM address's funders, nearest first** (6 h, 3 days, 14 days,
  stopping at the first window that holds a funder `aggregate` keeps). Thirty
  days would be ~48 requests (~40 s), over the 30 s per-read cap, so it could
  never finish and would retry for ever; 14 days is ~24.

**Measured 2026-12-17:**
- A credit's log window: 0.4 s.
- A block lookup: 4 RPC calls, 1.4 s.
- A filtered scan: 55,000-137,000 blocks per request; 3-7 of every 12
  requests answer 529.

**Live replay** of the 12 accounts that had failed on HyperEVM:
- No Etherscan refusal and no "budget spent" remain.
- 4 resolved to `unrelated` through their HyperEVM and Circle sources.
- 3 reads were cut by 529 storms and retry next run.
- The rest stop at Arbitrum, read locally without the key, which production
  has.

Rule (already in CLAUDE.md, broken again): **a plan refusal is not a rate
limit.** And when one detector moves off a refused source, ask which other
detectors read that source.

**And the same morning, Unit (05:00 UTC).** The first run on the window fix
(#489) no longer retried `0x0ddf9bae…`. But it resolved 0 of 30 accounts,
every one failing with `UnitReadError: 403 Forbidden` from
`api.hyperunit.xyz`.
- **The 403 is Unit's, not ours.** Its API answers Cloudflare's "Attention
  Required" page to every client, a home connection included, and on every
  endpoint. Attribution's last good Unit read was 04:54.
- **Two faults made one refusal cost the whole run:**
  - Provenance asked Unit about any account whose ledger held a token
    starting with "U". That includes USDC, so it asked about nearly every
    account, although only "U" + an asset (UBTC, UETH, USOL, UZEC) can
    ever match a Unit operation.
  - A failed Unit read threw the whole account away.
- **Now:**
  - Unit is read only for a real Unit token (`provenance.unit_token`; never
    a USD stable).
  - A refusal costs only that account's Unit credits. They are recorded as
    unknown (transient, retried), never as an HL send from Unit's hot
    wallet, which would have made the bridge look like a funder.
  - Attribution already skipped a member whose Unit read failed and kept
    it due.

**Then throughput.** With both fixes in, the 07:46 run resolved 3 of 3
accounts and none failed, but 3 accounts filled the 200 s budget.
- **Where the time went:** `0xad8bf903` (6 HyperEVM credits, 45 sources) took
  81 s, 79 of them in 12 HyperEVM reads:
  - SQD: 88 requests, 33 of them 529s, each followed by a 1 s wait;
  - the public RPC: 48 block lookups, since a new caller was built for every
    read, so nothing was reused;
  - the six credits into one address read six overlapping windows.
- **Now:**
  - The 529 retry waits 0.5 s (measured: a half-second retry succeeds about
    half the time).
  - One HyperEVM caller per run caches block times and the head (30 s).
  - Each address keeps the spans read in full this run, so a later credit
    reads only what earlier reads did not. Only a span read in full is kept,
    and rows are filtered to each request's own window.
- **Measured live:** `0xad8bf903` 81 → 48 s (RPC calls 48 → 22).
  `0xaeae3319` 45 s. Half the SQD requests still answer 529: that is the
  portal's load shedding, not ours.

## 2026-12-18 — Rechecking the evidence for two rotations

See the [dated replay and receipt links](wallet-intelligence-upgrade.md#reproducible-evidence).
The Dec 5 opposing BTC instructions lasted 15, 15 and **10** minutes. The buyer
led once and the seller led twice. The first two pairs suffice to retrieve this
episode from the observed venue population. The sender entered the current
configuration on Dec 16. Treating it as an anchor on Dec 5 leaks future
information. Reconcile earlier notes on the receiver with the current
configuration before attributing it.

Four Arbitrum payments totalled 14,499,999.404288 USDC. Reusing the earlier
payments at each extension deposit inflated the previous cumulative amount to
24,799,999.007546. The revised allocation covers 14,499,999.40 once. Six
bridge charges of 0.20 explain the gap between gross exits and final credits.
The ledger also reports 1.005594 in sender fees. Do not count those twice.

The Feb 5 Bridge2 relay included a 1,000 USDC transfer and a second payment
of 6,998,999.009999. The subsequent deposit required one additional micro-USDC
from the receiving wallet. A claim that the entire deposit came from the
observed payout would overstate the evidence.

Casebook model `casebook-model/2026-12-18.1` records the new evidence for
review at zero weight. A funding path, its matching totals, and its related
orders are dependent observations. Keep existing scoring weights and human
rulings unchanged until there is independent validation.

## 2026-12-22 · Historical wallet retrieval and payment verification

The Dec 9 snapshot at `4452a881c84f` supplied three initial wallets. Nine
material direct contacts included two of thirteen later enrollments. Repeated
payments through two of those contacts surfaced `2bb7d1c7`. Including native
ETH from the same snapshot also surfaced `793a3e8a`. Only the dollar-token
explanation for the latter needed the later USDS label. All four were already
in the roster or trace registry. Both proposals had a stale activity measurement.
We checked five direct ETH transfers and 11 token calls. All 11 had real
nonzero Ethereum log positions despite the old `:0` suffix. The current
collector preserves distinct unindexed payloads and reports ambiguity.

The deposited-funds search alone recovered zero of the thirteen from the
earlier anchor set. Only seven of its 169 exits had the following hour
inside both observed deposit spans. A separate replay found the Dec 5
pair through opposing orders and then reconstructed its split funding.
The isolated roster kept the receiver on WATCH, with zero ownership votes.
No casebook weights, operator decisions or production state changed in
these tests. See the [replays, limits and commands](wallet-intelligence-upgrade.md).

## 2026-12-23 · Reverse tracing and review of historical labels

The Dec 9 origin cache associated 91 accounts with sources that arrived
after their deposits. The old watch report also showed a clean result
with 11 unreadable checks. Resolver v5 checks event order, source identity
and read gaps. Unapproved labels remain visible with zero casebook weight.
Failed notices are checked again against the current evidence.

The [joint replay](reverse-discovery.md) retrieved seven later operator
additions across 29 addresses. Five of six unlinked proposals had verifiable
payments. Only the February pair later had both endpoints enrolled. No
operator decisions, live feeds or alert destinations changed in the replay.
