# Ezekiel — the mission

**Identify every HYPERLIQUID wallet this trader operates — the ones he runs today
and any he moves to — so the owner can copy-trade all of him, not one address.**
(Mission widened 2026-10-12, on the operator's instruction; it had read "catch him
the moment he moves to a new one".)

Target: `0x45d26f28196d226497130c4bac709d808fed4029` (Hyperliquid, possibly GCR).
The owner copy-trades him manually. Two ways that fails, and this project exists
to prevent both:

- **A wallet he already runs beside this one is unknown.** He splits activity
  across accounts (his own FTX screenshots show "positions on all subaccounts"
  aggregated, img007); a quarter of him is what a single perp account shows
  (img337). Every wallet of his the owner does not know about is money the owner
  is not following today.
- **He migrates undetected.** The owner is then following a dead wallet. A
  migration is the urgent special case of the first failure: a new wallet of his
  appearing.

He almost certainly has other wallets already. Assume so, and hunt accordingly.
**The deliverable is the complete, current set of his Hyperliquid wallets, each
with the evidence that says it is his**, kept current as it changes — the roster
(tiers), the casebook (ranked suspects), the close watch (what each known wallet
is doing now) and the daily digest (the set, every morning).

Everything else in this repo — the graph, the scanner, the correlator, the
accounting — exists only to serve that. When a design choice is unclear, pick the
one that makes an unknown wallet of his less likely to stay unknown, and an
undetected migration less likely.

## What counts as a result

**A Hyperliquid address. Nothing else is the deliverable.**

The owner copy-trades on Hyperliquid. A wallet he cannot follow there is worth
nothing to him, however interesting it is otherwise. So:

- The output of every vector is ultimately **an address that trades on
  Hyperliquid**. If a lead cannot be converted into one, it has not paid off yet.
- Other chains are **instruments, not targets**. Ethereum, Arbitrum, Base and the
  rest matter exactly insofar as they carry flow that lands on a Hyperliquid
  address — a bridge deposit, a shared CEX deposit address, a funder. Trace them
  freely, but the question at the end of every trace is always "and which
  Hyperliquid account does this reach?"
- **Always close the loop by asking Hyperliquid directly.** Any EVM address is a
  Hyperliquid address too. Before calling a trail dead, put the candidate to the
  HL API — and ask its whole surface, not just perp state: an account can exist
  spot-only, in a vault, under a subaccount, or holding only an authorised agent.
  `scripts/check_gcr_wallets.py` does this correctly; copy its shape.
- **Prefer the HL-native vectors when they apply.** `ledger_analyzer.py`,
  `agent_links.py`, `dormancy.py`, `subaccounts` and `vaults` see movement that
  never touches L1 at all, so an L1-only search is blind to the most likely kind
  of migration: one that happens entirely inside Hyperliquid.
- A worked example of this rule biting: the GCR Ethereum cluster below is
  confirmed, traced across four chains, and **reaches no Hyperliquid account**.
  Real work, correctly done, and it did not move the mission. Good research on
  the wrong chain still leaves the owner following an incomplete set of his
  wallets.
- **A wallet of his that is idle still counts.** The set the owner follows is
  every wallet he operates, so a CONFIRMED wallet that has gone quiet stays in
  the set (the close watch reports when it wakes); only a demotion of its
  evidence removes it, never silence.

Two things are worth chasing off-Hyperliquid anyway, and only these: evidence
that identifies the person (which then tells you where to look on HL), and flow
that ends at a bridge or a deposit address (which can be joined to an HL account
later). Everything else is a detour.

---

## The standing instruction

Use **everything**: tracing, scanning, pattern recognition, behavioural
fingerprinting, on-chain clustering, off-chain signals, and anything you can
invent. Do not wait to be asked to look somewhere new. If a vector might reveal
another wallet, pursue it, measure whether it works, and either wire it in or
write down why it does not.

**Two independent vectors agreeing is the strongest evidence available**, because
the ways they can be fooled do not overlap: an amount coincidence does not also
fake a shared deposit address, and a shared deposit address does not also fake a
trading style. Never promote a wallet on one vector alone.

---

## Vectors that work today

| Vector | Where | Notes |
|---|---|---|
| Observed transfer | `transfer_graph.py` | On-chain and HL-native movement |
| Linkage | `linkage.py` | Shared funder, shared CEX deposit address, first-gas funding. **Address reuse is the strongest single signal** — a CEX deposit address belongs to one account |
| Amount correlation | `correlator.py`, `src/boundary/gaps.py` | Exit re-appears as a same-size deposit across a CEX gap. **Two candidate pools**: Bridge2 deposits (the complete feed `run_provenance.py` owns, Etherscan only as fallback) and Circle's forwarder feed (keyless). **Since 2026-10-06 exits are custody-gap only** (into an exchange deposit address or a busy wallet, to a person, out of HL to an address outside his world) — DeFi he still holds, bridges to himself and nonce-paired withdrawals are not exits — **and a match must obey route physics**: an exchange exit pairs only with an account whose traced funding crossed an exchange; an unread route keeps the match as `route_unknown` |
| Circle withdrawals | `hl_actions.py`, `withdrawals.py`, `scripts/check_withdrawals.py` | `sendToEvmWithData` names a recipient on ANY CCTP chain; the ledger shows only a send to `0x2000…0000`. Each is paired with the mint at a cluster address; a foreign recipient alerts CRITICAL with the chain, one nobody can name alerts HIGH |
| Circle deposits | `cctp_feed.py`, `correlator.py --pools cctp` | USDC's forwarder `0x6b9e7731…` sends every CCTP deposit to its recipient, so its ledger is a complete keyless feed of every Circle deposit into every account. Incremental, paced, persisted; Circle depositors also join the scan priority set |
| New dex | `collector.new_dexes` (collector step) | A book on a HIP-3 dex he has never traded — a migration INSIDE Hyperliquid, with no L1 trace, no transfer and no new address. He uses only `xyz` of the ten the venue lists. CRITICAL, and the set was collected every run from 2026-09-11 with nothing diffing it until 2026-09-12 |
| Referral | `referral.py` (collector step) | He has no code today. Creating one, referring an account through it, or being referred alerts HIGH with the addresses — a referred account is one he chose to link to himself |
| Behavioural | `scanner.py`, `fingerprint.py` | Trading style. **Currently unvalidated, so it casts no vote** — the backtest is inconclusive until its fixed held-out cohort accumulates (rule 4); read `thresholds.policy` in `data/scans/latest.json` |
| Execution program | `execution_program.py`, `scripts/check_execution_program.py`, `scripts/census_execution_program.py` | His SDK slicer, recognised by his CLIP TABLE — the exact base size he fires per coin (ZEC 1, SILVER 20, NEAR 250, BTC 0.1) through `market_open` (5% IOC, ~1.7s, no client id). A behaviour vote (`execution_program`), so it corroborates and never reaches PROBABLE without a financial/protocol vector (rule 9), and casts NO vote until the census has MEASURED the match rare — `data/execution_program/census.json`, `ratio_p99` (rule 4). Match + independent vector → CRITICAL; census-rare match alone → HIGH; a match on a KNOWN wallet of his (`config.known_self_wallets`) is capped at HIGH — he trading from a known wallet is worth knowing, not a new identification. Measured 2026-09-28: 0 of 248 large accounts carry the full signature. **The vote gate has a third, measured path since 2026-10-12:** the census could not reach 20 COMPARABLE controls (2 of 252 reads carried a clip table on two of his coins), so a strong match (ratio ≥0.75 over ≥3 clips, or rho ≥0.9 over ≥4 coins) votes when the Wilson 95% ceiling on P(comparable) is ≤5% (live 2.85%; LR ≥20; `bounded_rare`, `rarity_path`); `merge_census` takes the LARGER ceiling of the leaderboard and tape censuses. **Since 2026-11-13 each p99 is read from the harshest census with ≥20 measured controls** (the tape: 279 clip-comparable takers of his markets, none matching more than 2 of his clips, so ratio >0.5 over ≥3 clips votes; his rank structure is NOT rare there — rho p99 1.0 — so that path stays shut). **Measured on him: the clip table clears the gate in 6 of 15 chronological 30-day holdouts** — he retypes sizes every campaign — so `cadence` (pause between same-coin same-side taker orders; his p25 1.58-1.68 s for eight months) is recorded on every comparison as EVIDENCE (`cadence_match`, `cadence_only` rows, `scripts/census_cadence.py`: 2 of 106 of his client class, ceiling 6.6%, no vote). **Scale-invariant too:** `notional_structure_rho` (Spearman rank correlation of per-coin clip notionals) survives him RESCALING every clip — a uniform rescale keeps rank order (rho 1.0), and his structure is stable across drift (recent-window rho ~0.9 vs exact-size ~0.5); `is_discriminating` clears on EITHER a census-rare `ratio_p99` (exact) OR `rho_p99` (structure) |
| HL-native | `ledger_analyzer.py` | Two-way flow entirely inside Hyperliquid, invisible to L1 |
| Shared agent | `agent_links.py` | An agent is authorised BY the account — two accounts sharing one are the same operator. Strong enough to CONFIRM alone |
| HL account surface | `hl_surface.py`, `scripts/check_hl_surface.py` | `subAccounts`, `referral`, `userVaultEquities` for every detector candidate. A sub-account on either side of a cluster wallet CONFIRMs alone; a master and its sub-accounts are ONE operator in the roster; a quiet referral (≤10 accounts on the code) with the cluster is one vote (`referral`) |
| Dormancy handoff | `dormancy.py` | One wallet goes quiet, another is born. The only vector needing NO connection between them. **Re-measured 2026-12-16 on ledger births: 8.9% of new wallets (28 of 313) are a handoff by chance; 0 of 313 so while having ever held $1M.** Births come from the ledger (`hl_identity.read_birth`), never `portfolio`'s weekly-sampled point, which lagged a median 3.6 days and made 188 of 294 stored handoffs artefacts; the tape re-judges the old ones (`rejudge_grid_births`). So the page follows capital (`handoff_severity`: CRITICAL ≥$1M, HIGH ≥$100K, recorded below), and a sub-account is judged on its master's birth (`operator_birth`) |
| HyperEVM watch | `scripts/check_hyperevm.py`, `scripts/probe_hyperevm_index.py` | Nonce tripwire, plus a survey. Chain 999 left Etherscan's free plan on 2026-12-01; SQD's keyless portal reads its logs |
| Identity | `hl_identity.py`, `scripts/check_identity.py` | `userRole` (agent → owner, sub-account → master), `webData2` (frontend agent), `stakingLink`, delegations, `portfolio` birth. An explicit link CONFIRMs alone |
| Own actions | `hl_actions.py` (collector step) | The explorer's last 300 L1 actions: `withdraw3` destinations, agent approvals, vault transfers, sub-accounts, and multi-sig (`convertToMultiSigUser` names every signer, `multiSig` names the account signed for; each outside address is its own finding). A foreign destination alerts |
| Bridge destinations | `chain/bridges.py`, `scripts/check_bridge_destinations.py` | CCTP/Socket calldata names the destination chain and recipient; Hyperliquid's CCTP extension names the HL account. A non-cluster recipient alerts. Blockscout first; a transaction it cannot serve (Arbitrum refuses, Monad has no host) is read from its receipt over public RPC (`DepositForBurn` v1/v2: 79 of 79 identical to Blockscout's decode, 2026-12-09) |
| Withdrawal pairing | `withdrawals.py`, `scripts/check_withdrawals.py` | Each HL withdrawal paired with the bridge payout at his own address; an unpaired one is resolved and alerted |
| Newborn accounts | `newborn.py`, `scripts/check_newborn.py` | Birth from the leaderboard's window volumes, no per-wallet calls; the youngest large accounts become priority scans |
| Solana | `solana_watch.py`, `solana_flows.py`, `scripts/check_solana.py` (watch.yml, its one writer since 2026-12-09) | His Solana wallet `3ZhLGSCb…` (the signer) and its USDC **token account** `2xm4bb8K…` (the CCTP recipient; it was taken for the wallet until 2026-12-09), plus lead `8dQH1VxZ…`. Each is followed by signature, and every new transaction is decoded. The watch names the Circle payer on any chain (`MessageReceived`), each burn's destination, and new payees and payers (≥$1K or ≥5 SOL). An outside Circle payer is CRITICAL when Hyperliquid shows it in use. A transaction still unreadable after 3 runs alerts. A reading without the decoded state starts from the committed seed `data/solana/backfill.json` (written only by `--backfill`). Decoded history: in, $25.75M from the target and $2.1M from P160F; out, $11.97M to the target and $999,999 to P160F |
| Relay template | `relay_watch.py`, `scripts/check_relays.py` (watch.yml) | Every Hyperliquid deposit made on Arbitrum is joined to payments from his wallets in the preceding 24 h. That covers the CCTP extension (its hook names the credited account), Bridge2 and direct CCTP burns to HyperCore. His money relayed into a deposit for an account OUTSIDE his set is CRITICAL when strong (it funded ≥50% of the deposit within an hour and the hook was read), else HIGH. His own wallet depositing for an outside account alerts too. The template is measured: P160F → target → extension, 6 relays under 80 s each, Aug-Sep 2026; all 6 read CRITICAL as a positive control. Negative control: 35 days, 284,428 deposits, $5.33B, 0 findings. Payments under $1 are dropped: 3 of the 5 "payments" from his wallets in six days were $0 address-poisoning transfers |
| Base watch | `base_watch.py`, `scripts/check_base.py` (`--mode tip` in watch.yml, `--mode history` in tape.yml) | **His wallets on Base, read again since 2026-12-11** (Etherscan's free plan never served Base, Blockscout's Base host answers 403, and the substrate's Base files stop in early October). SQD's keyless `base-mainnet` portal, filtered server-side to his wallets (config + perimeter ≥0.6): every transfer and native payment, in the substrate's record shape and ids, and the relay template on Base (his USDC to an address, then that address's Circle burn to HyperCore within a day; `DepositForBurn` indexes its depositor, so only burns of addresses he paid are read). Judged by the Arbitrum relay judge on timestamps (Base's block time fell from 2 s to 0.2 s inside the backlog), alerted through its alert, with the chain named. The tip (one writer: `data/base/`) starts an hour back and records the block it took each wallet from; the history (one writer: `data/base_history/`) reads each wallet from 2026-09-24 up to that block, then re-reads the burns of any payee whose day crosses it. The close watch reads both stores for contacts and the seen set at once, but puts Base payees to the new-payee check only from the tip and only for a wallet whose Base history is complete (`l1_base_covered`), so an old payee is never announced. Measured 2026-12-11: the tip reads in 1-4 s; ~70% of archive requests answer 529 with `retry-after: 10`, yet a retry half a second later succeeds about half the time, so the walk waits 1 s five times before backing off and never narrows; one response covers ~15 minutes of chain in either era (~400 blocks of 2 s, ~4,500 of 0.2 s), so the backlog is ~7,500 responses; in production a tape run gets ~73 of them (~0.8 days of chain), so ~100 tape runs, about 1.5 days (measured over the first five, 2026-12-11). No Base relay control exists (his six relays ran on Arbitrum) |
| Hedge match | `hedge_match.py`, `scripts/check_hedge_match.py` (trace.yml) | **Who holds his size on the other side of his book.** He sizes hedges to his shorts (195,500 LINK short against 195,499.95 LINK in `0xf078969e…`), so a wallet holding spot at the size of a short his own wallets leave open (his unhedged BTC short), or a perp short squaring spot he holds beyond his shorts, is a fingerprint. Pools: HL spot holders (Hypurrscan, 11 tokens), HL perp positions of leaderboard accounts ≥$1M (120 a run, pinned casebook suspects first), Ethereum token holders (Blockscout, walked to near his size, resumable). **Positive controls in every run:** his own hedge wallets must be found at his size (F078 LINK, F078 AAVE, P160F UNI; feed health calls the match blind when they are not). A match's chance is measured on the round-number neighbourhood of its size; a rare one (≤5%) on Hyperliquid alerts HIGH once and joins the registry, ≤25% is roster/casebook evidence (`hedge_match`, family `position`, model `2026-12-11.1`), never a vote. Live 2026-12-11: 26/26 pools, controls 3/3; `0x469e9a7f…` short exactly 5,000 ETH against his 4,998 excess (chance 0.38, a round number) and a 400.53 WBTC holder off HL; no rare Hyperliquid match. Spec `docs/superpowers/specs/2026-12-11-hedge-match-design.md` |
| Co-movement | `comovement.py`, `scripts/check_comovement.py` | Who moves first. A copier follows; a second hand leads or ties. Evidence, and the one behavioural reading a copy-trader cannot fake |
| Global activity | `chain/activity.py` | Whole-chain transaction counts from Blockscout decide what is infrastructure; fan degree inside the substrate cannot overrule a quiet EOA |
| Close watch | `watchlist.py`, `scripts/check_watchlist.py`, `.github/workflows/watch.yml` | `config.watch_wallets`, **every `known_self_wallets` wallet** (since 2026-12-09: a ruling used to leave a wallet unwatched) **plus roster CONFIRMED/PROBABLE wallets** in at least 2 slots (capped at `MAX_WATCHED` = 8; a newly settled wallet's payee history is a baseline, `l1_seeded`), read every run (independent reads of a wallet side by side, `HL_PARALLEL`; the substrate walked once for every wallet) — value, agents, sub-accounts, withdrawal destinations (cumulative, from the explorer window AND every stored action in `data/actions/<wallet>/` since 2026-12-12: the window holds 300 actions and missed $81M of `0xdd53c529…`'s; history already stored is adopted silently once), HyperEVM nonce, its size **relative to the target's own account**, and a bounded L1 sweep. A CONTACT with his world alerts **only for a wallet still in question** — a settled one records it without buzzing; a CHANGE is reported once, on the transition |
| Deposit-address sentinels | `deposit_sentinels.py`, `scripts/check_deposit_sentinels.py` (watch.yml) | His private exchange deposit addresses read from **their own** side: conduit/inferred deposit addresses the config cluster paid ≥$1K, measured quiet (rule 9), sticky in their own file. A new outside sender measured quiet alerts **CRITICAL** (unmeasured HIGH, busy recorded); first sight of a sentinel is a baseline. Quiet senders carry `linkage` in the roster from this file. Live at build: sentinels `0x8570c2ae…` and `0x499662e0…`; outside senders `0xda0932d2…` (2024) and `0xf078969e…` |
| New payee of his | `watchlist.outbound_payments`/`novel_payments`, `check_watchlist.check_new_payees` | A settled watched wallet (CONFIRMED or config) paying an address **no cluster wallet has ever transacted with**: native value at any amount (gas funds a fresh wallet), tokens ≥$100, never spam. Contract/busy is seen silently, unmeasured is held for the next run, a quiet EOA alerts HIGH — CRITICAL if Hyperliquid already shows the address in use. The target's own L1 is the tracer's; this covers the treasury and `0xf078969e…`, which had nothing. Seeded from history (615 addresses) so nothing old is announced |
| Circle flows, both ends | `circle_flows.py`, `scripts/check_circle_flows.py` (watch.yml) | Circle's MessageTransmitterV2 events on HyperEVM name BOTH ends of every Circle transfer into and out of Hyperliquid: `MessageReceived` carries the source domain, the source `messageSender` (EVM or Solana bytes32) and the credited account in `cctp-forward` hook data; `MessageSent` carries the withdrawing account, destination domain and recipient. Chain-agnostic and it cannot roll out of an explorer window. CRITICAL when a wallet of his funds an account outside the cluster, when an outside account pays one of his addresses (incl. private deposit addresses and his Solana wallet), or when his account withdraws to an outside address; such accounts carry `transfer` in the roster. Sources in order (since 2026-12-08): SQD's keyless portal (`portal.sqd.dev/datasets/hyperliquid-mainnet`), Etherscan V2 (chainid 999, off the free plan since 2026-12-01), the public RPC (≈1 getLogs/min); a source that reads nothing hands over to the next; a cursor that never skips an unread range. A forwarder burn pairs with a same-amount send within [−5 s, +2 s] (all 9 stored "unattributed" findings before that were his own sends). First sample: 56 deposits in 1,000 blocks, from Arbitrum, Solana, Polygon, Base, Ethereum and Monad |
| Blind feeds | `feed_health.blind`, `scripts/check_feed_health.py` | A detector can write `computed_at` on time while every read fails or its parser no longer understands an endpoint. Per feed, a reading that is fresh but blind (half its reads failed, 0 agents or 0 sub-accounts across ≥20 wallets, 0 Circle transfers in ≥3,000 blocks, an empty roster/scan/candidate pool) is reported HIGH once it has lasted `BLIND_HOURS` = 6; the start time is kept per group in `data/feed_health/<group>.json` (one writer each). The dashboard's Tripwires page shows it as `blind` |
| Trace engine | `src/trace/`, `scripts/run_trace_engine.py` (trace.yml) | Follows HIS money (haircut share from the config cluster, both downstream and upstream) through units of (address, source): HL ledgers (incremental, strict reads — the treasury's and `0xf078969e…`'s had never been walked), whole-chain classification BEFORE any sweep, L1 sweeps of quiet wallets. Finds deposit addresses on both sides (HyperCore: whole amount forwarded within 10 min to one hub; L1: judged deposit by deposit), co-funders of single-purpose payees (≤100 txs, ≤4 senders), quiet funders of his, and HL accounts his money reaches through quiet hops. Links vote `linkage` from `data/trace/latest.json`; reach is evidence only. Sharded state under `data/trace/`. First production dry run (2026-10-04): `0x4aecac3b…` (HyperCore deposit address, hub `0x1f6093d3…`) found from config alone; `0x68797748…` among 7 funders. Spec: `docs/superpowers/specs/2026-10-04-trace-engine-design.md` |
| Boundary attribution | `src/boundary/attribution.py`, `scripts/check_boundary.py` (watch.yml) | Bridge2's `FinalizedWithdrawal` names the account that withdrew and the destination, globally and keyless (Blockscout getLogs, cursor); plus each core account's whole Bridge2 history (topic1), Unit per member, core HL sends, retro payouts and Circle mints into members. An outside account paying his wallet or deposit address is **CRITICAL** (HIGH when retro or unvalued); his account paying an outside address reuses `alert_foreign_destination`. Circle's forwarder-burned withdrawals are attributed through the USDC system address's ledger (`circle_flows.resolve_withdrawer`) — the forwarder is the message sender, so without it every Circle withdrawal into his world looked like an outsider (a latent false CRITICAL) |
| Funding provenance | `src/boundary/provenance.py`, `scripts/run_provenance.py` (trace.yml) | Large new money into any account (fresh Bridge2 deposits ≥$100K, the Circle pool, newborns, roster leads, dormancy handoffs, `route_unknown` matches) traced back ≤2 hops through its own HL ledger to its first boundary — Bridge2 depositor, Circle source, Unit, HyperEVM, an HL send — and joined against the perimeter. Hop-1 core/identity → CRITICAL with a `transfer` vote; any other member of weight ≥0.6 → HIGH, evidence only; his exchange family → `same_exchange` evidence. Owns the complete Bridge2 deposit pool (`data/provenance/bridge_deposits.json`, 30 days, ≥$10K). **HyperEVM is read from SQD (since 2026-12-17):** a Circle payer's log window from the portal, blocks and receipts from the public RPC, and a HyperEVM address's funders nearest first (6 h, 3 days, 14 days; it stops at the first window holding a funder). Until then provenance still asked Etherscan, which dropped chain 999 on 2026-12-01, and recorded each refusal as transient: 31 of 32 accounts in six hours were cut short. **Unit is read only for a real Unit token** (`provenance.unit_token`: UBTC/UETH/USOL, never a USD stable), and a refused Unit read costs only those credits (unknown, retried), never the account: Unit's API answers 403 to every client since 2026-12-17, and with USDC matching "U" it emptied a whole run (0 of 30) |
| Perimeter | `src/boundary/perimeter.py`, `scripts/build_perimeter.py` (trace.yml) | His world as ONE lookup table of measured roles and weights — core 1.0 (config), deposit 1.0 (sentinels + engine deposit addresses), identity 1.0 (Solana), sink/funder 0.6 (measured quiet only), associate 0.3 (≥$1M both ways, never alerts) — each put to HL (perp, spot, portfolio; strict). **Never built from a roster tier**: the roster calls his deposit addresses INFRASTRUCTURE, and reading that as "service" dropped all four (dry run, 2026-10-06). Exchange families (the hot wallets behind each deposit address) feed provenance |
| Re-scoring roster leads | `scanner.roster_rescore_targets` | Priority source 7: up to 25 roster leads (operator list pinned) and 10 stale unvetoed scores ≥0.65 re-scored every scan, so behaviour can corroborate what dormancy, linkage or a sentinel found. Not corroboration by itself |
| Casebook | `src/casebook/`, `scripts/update_casebook.py` (trace.yml), `scripts/casebook.py`, `scripts/backfill_casebook.py` | Every wallet ever suspected, kept forever in `data/casebook/` (a case file each, a dated event log), seeded from all 592 roster versions. Evidence that lapses is marked, never deleted: current / standing (protocol fact) / lapsed / refuted (a detector re-checked) / historical / invalidated. Ranked by Bayesian log-odds over a 1:1,000 prior from a declared LR table (`latest.json` -> `model`; only the study's tooling LR is measured): bands now / central (rank key) / ceiling; a family never sums, a second family in a category counts half, evidence against subtracts. Re-reads due suspects on HL (`portfolio`) and alerts a suspect waking (CRITICAL in his unusual silence); pins its best 8 HL suspects into every per-wallet detector. Casts no vote, changes no tier. `python scripts/casebook.py top`; dashboard Casebook page; the phone's Candidates list |
| Tape census | `src/tape_census.py`, `scripts/collect_tape.py` (tape.yml) | Every ~150 s tape window (several hundred takers on his 43 markets; his `xyz:` markets carry 7-19 each) is folded into a bounded per-wallet SKETCH of sizes per coin (`data/tape/sketches.json`, 3,000 wallets, comparable ones evicted last). Read three ways: a second execution census on the takers of his markets (`data/tape/census.json`, the reference class the detector draws from); a venue-wide screen for his clip table or its rank structure (hits → `tape_census` candidates, which the detector reads through a reserved registry slice; no vote from the tape); and NEWCOMERS in size (≥$25K) on a rare market (≤40 sketch takers), whose REAL birth is read from `portfolio` (≤8 a window) and judged against his silences — closed gaps and the one open now — alerting through the dormancy detector's own handoff alert and registered as `tape_handoff`, which the roster reads every run as `dormancy_handoff` evidence (`source: tape`; the stronger of it and the detector's reading wins) so the case reaches the casebook. First seen means first seen in the sketch's memory; the judgement is on the real birth |
| Script screen | `src/program_screen.py`, `scripts/screen_program_history.py` (tape.yml) | **Every wallet on his markets, one past day a run, judged on his SIZES and his CADENCE together** (SQD, ~2 GB a day without BTC/ZEC; reference built only from his fills before the day). His silent days first, then his active days as the control. Measured 2026-11-13: on two heavy days of his, of 67,044 wallets only HIS showed both (18 of 18 clips); over his current silence (11-07..13) 0 of 97,493. Cadence alone is common enough to mean nothing by itself (25-32 wallets a window, incl. a desk at $157M a week) and a separate 1.48-1.50 s cluster exists. Hit → `program_screen` registry candidate + HIGH; recall on his own days in the digest. Blind to a hand-traded account |
| Fill feed | `src/fills_feed.py`, `scripts/collect_tape.py` (tape.yml) | **Every fill on his markets, by user, keyless, uncapped** (measured 2026-10-14): SQD's public portal `portal.sqd.dev/datasets/hyperliquid-fills` streams Hyperliquid fills as JSON lines, filtered server-side by coin or user, real-time, back to block 750M (~Oct 2025). 20 min of his 43 markets = 63,318 fills, 2,718 takers, 15.6 MB in ONE request in 1 s. The tape reads every fill since its block cursor (`data/state/sqd_fills_block`, never past an unread range, ≤60 min a run, overload 529s waited on then reported incomplete) and folds the taker orders (`crossed` fills grouped by hash) into the same sketches/census/newcomer path; the 150 s websocket window is the fallback. Strict: a failed read raises, never an empty page. Rare markets are now read relative to his busiest one (`tape_census.rare_bar`) |
| Position handover | `src/handover.py`, `scripts/check_handover.py` (tape.yml) | **A wallet of his closes a position and a stranger opens it from flat, at his size, in the same trade.** That is how GCR moved his book from `0x091159a8…` to `0x64b766b0…` on 2026-12-05 ($8.75M of xyz:JPY). Every fill of the target and `known_self_wallets` ≥$1M that closes is read since a per-wallet cursor. Its counterparty is named from SQD's fills by trade id (`tid`), and that side's `startPosition` and `dir` are read back from Hyperliquid. Measured on his history: of 73 named counterparties of his ≥$1M fills, most were a few market makers (one took 18) and 2 had the full shape: one his next account (three vectors), one a small FX trader. HIGH, never CRITICAL: a `position_handover` candidate for the casebook, never a vote. A wallet's first reading, and any fill before its ruling, is registered but never paged. A counterparty in his set is `internal`. An unnamed trade is retried 3 times, the window widened once |
| Mirrored TWAP | `src/twap_mirror.py`, `scripts/check_twap_mirror.py` (tape.yml) | **The handover done by native TWAP.** Every `twapOrder` on the venue since a block cursor (SQD replica, `actionType` filter; ~900 an hour, two hours read in ~60 s) is paired against each TWAP of his. A mirror is an opposite TWAP on the same coin, of the same duration, within 2% of his size, placed within 60 s. That is how GCR moved his BTC book from `0x64b766b0…` into `0x5d2822d7…` on 2026-12-05: three pairs, 11-15 s apart, sizes within 0.3%, the lead alternating. `handover.py` cannot see it, because the slices never meet in one trade. **Measured:** over 14 days of venue BTC/ETH TWAPs, 0 of 900 stranger TWAPs ≥$100K had such a mirror (ceiling 0.43%). At 5% one did, a round 100-BTC buy of a different duration. A stranger's mirror ≥$100K is a `twap_mirror` candidate (casebook family `handover`, never a vote). It pages HIGH from $1M, or when unpriced. A pair of his own wallets is the positive control (the 12-05 replay finds all three). The first reading, and a TWAP placed before its wallet's ruling, are never paged. The cursor never passes an unread segment. Feed `TWAP mirror` is blind when 30 minutes of chain hold no TWAP. **Over 27 days** (11-18..12-14, 13,523 BTC/ETH TWAPs, 1,398 accounts) every mirror touching his set was between his own accounts: `0x091159a8`/`0x64b766b0` on 11-21 and 11-24, `0x64b766b0`/`0x5d2822d7` three times on 12-05. **The same step screens his TWAP-pair habit** (`pairs`): one account placing opposite BTC and ETH TWAPs, dollar legs within 20% and ≥$100K, within 60 s. His trading accounts did it on 5 and 3 of those days, strangers 8 of 1,395 once and 2 on two days. A stranger's pair is a `twap_pair` candidate (casebook family `tooling`, beside the execution program, never summed), never paged and never a vote |
| Co-firing | `src/cofire.py`, `scripts/collect_tape.py` (tape.yml) | **Who opens his bursts WITH him, to the second.** Every taker order on the same coin and side within ±5 s of one of his is an event; chance is corrected for by the wallet's own order rate on that coin and side during his bursts (`expected`); lead/tie/follow is judged ONCE PER BURST on the wallet's earliest order against his first (inside a burst his 1.75 s cadence makes a copier 1.5 s behind one clip 0.25 s "ahead" of the next). A hit needs ≥10 events over ≥3 bursts, lift ≥5 over chance, and ≥25% of bursts opened before or with him — a wallet that only follows is a copier, however tight. Hits → `tape_cofire` registry candidates; state in `data/tape/cofire.json` (2,000 wallets). Evidence, not a vote, until the lift's base rate is measured |
| Co-firing over his history | `src/cofire_history.py`, `scripts/census_cofire_history.py` (tape.yml) | **The same co-firing read over EVERY session he has traded since 2026-02-05**, not the live windows alone: his stored taker orders clustered by a 60 s gap across all coins (294 sessions), each read ±15 min from SQD by coin (a block for a time found by interpolation search on header-only reads, cached in `data/state/sqd_block_index.json`; a refused request is narrowed before it is waited on) and folded with `cofire.fold_window` with the target ALONE as "him", so his known wallets are **positive controls**. **Measured 2026-10-14 over all 294 sessions (every one of his 92,833 taker orders): 0 of 1,127 strangers with ≥10 events clear the bar** (lift p50 1.19, p99 5.8; lead-share p90 0.25), and **his known wallets never once appeared on his tape** — so whatever other wallet he runs is not worked in the same seconds as this one, and the live detector's bar is rare (<1 in 1,127). Resumable by session key; `data/tape/cofire_history.json`; hits would register as `tape_cofire` candidates |
| Position notices | `src/positions_watch.py`, `check_watchlist.notify_positions` (watch.yml) | **What his book did since the last run, pushed to the phone** — opened / closed / flipped / resized ≥25% on the target, `known_self_wallets` and roster CONFIRMED wallets, across every dex, as ONE notice per run through `send_notice` at default priority (never `send_alert`: not a detection, touches no severity gate or delivery health). First reading is a baseline; an unreadable wallet keeps its stored book. `data/watchlist/positions.json` holds the books and his aggregate book (the FTX "all subaccounts" view); the dashboard's Tripwires page shows it. `POSITION_NOTICES=0` disables |
| Decision queue | `src/decisions.py`, `scripts/send_digest.py` (every watch run), `scripts/casebook.py rule` | **Questions only the operator can settle, made visible and one command from settled**: casebook cases ≥0.3% unruled (a suspect not on HL can only be joined to him by a ruling), and `watch_wallets` questions open ≥30 days. `data/decisions/latest.json`, a "Needs your ruling" digest line and Tripwires card. `rule <address> him|not_him|unsure --note` writes `config.casebook_rulings` (and `known_self_wallets` on `him`) — ground truth stays in config, never in a tier |
| Action history (replica) | `replica_cmds.py`, `replica_sweep.py`, `scripts/sweep_replica_actions.py` (trace.yml) | **Every L1 action venue-wide, keyless**: SQD's `hyperliquid-replica-cmds` (since 2026-01-21, head ~2.5 h behind the chain on 2026-12-12, ~10 days in October) filtered by `user`/`actionType`. His world's complete non-trading history — agents ever approved, Circle recipients, builders, referral codes, failed attempts — into `data/actions/<wallet>/`; outside destinations become registry candidates; the one page is an agent of his that `userRole` now resolves to another account (CRITICAL, `agent_reused`). ~1 served request/s per client at any concurrency, so the history fills in bounded increments (`data/replica/state.json`). **A tip follows the dataset head on its own cursor** (`tip_from`/`tip_to`, an hour back, up to 60% of a run) and the backfill reads on from `swept_to` with the rest; they merge when they meet. Before 2026-12-12 the sweep read oldest first, one chunk a run, and sat in February ten months behind: 529s are retried after 1 s five times before `retry-after` is honoured. Its first production run caught the tip up to the head in 47 requests (read `dataset.tip_to_ts` for the feed's age, `history_through` for the backfill). **The gap between the two cursors is read in parallel by `replica-backfill.yml`** (dispatch; re-dispatch reads what a run left): segments dealt round-robin to shards on separate runners, each its own portal client (one stream ~1,050 blocks/s however paced, four ~2,340-2,875); rows go to `data/actions/<wallet>/<day>-backfill.json` and ranges read to `data/replica/backfill.json`, the merge's only files, and the trace's cursor absorbs a range next to it, never across a hole. `dataset.backfill_complete` is read off the cursors. First dispatch (2026-12-12, 8 shards × 4 workers, 5.5 h): 89% of a 365M-block gap, ~2,090 blocks/s a shard, 411,190 requests of which 65% answered 529, 0 errors; the re-dispatch read the rest in 80 min (53,241 requests), so the gap is closed: 94 rows of his world in all. **Coverage is per user since 2026-12-13:** a range read is read only for the users named, so `state.json` keeps `history_users` (read from the dataset's start) and any other world user opens a CATCH-UP over [start, furthest block read] for those users only; the trace reads it with what its budget leaves, plans it into the parallel backfill once the gap is closed, and dispatches `replica-backfill.yml` itself after its push when ≥5M blocks are unread (never into a running one, at most once in 6 h). The first catch-up takes the whole world (45 users, 387M blocks): the early oldest-first sweep named whoever the world held in Oct-Nov, and a request costs the blocks it scans, not the users it names. The close watch adopts silently a withdrawal destination whose earliest stored action predates `history_since` (when it first held the wallet's history), so late history is never paged |
| Treasury sessions | `treasury_sessions.py`, `scripts/census_treasury_sessions.py` (tape.yml) | Who does treasury work when he does: his non-trading sessions (10-min gap) read venue-wide over padded windows against ±7-day controls; a user counts once per session and only for actions not touching him; known wallets are positive controls. Hit s ≥ 4, lift ≥ 5, p ≤ 1e-4 → registry candidate, no vote (rule 4). `data/replica/treasury_census.json` |
| Venue population | `venue_sample.py`, `scripts/sample_venue.py` (tape.yml) | Three minutes of EVERY fill on the venue a run (7.7 MB per five minutes, one request): the active taker set (20,000 kept), HIP-4 outcome-contract traders (`#<n>` coins; the instrument his history favours and his main account never touched), program-shaped takers on ANY coin at ANY clip, HIP-3 dex use. Outcome traders in ≥2 of his treasury sessions → registry `outcome_treasury`; program-shaped → `venue_program`. `data/tape/venue_population.json` |
| Client census | `client_census.py`, `scripts/census_client_fingerprint.py` (tape.yml) | One `historicalOrders` read per venue taker (14-day re-read, `ReadBudget`): the CLIENT a wallet trades through — his script's class is Ioc without client id ≥0.8 with scripted runs; also web UI, cloid bots, makers. Measures the class's base rate over the whole population (Wilson ceiling) and hands his-class wallets to the execution-program detector (`client_census`). **His known wallets trade by hand on the web UI (measured 2026-10-15)** — the control that bounds what any tooling census can find |
| His X accounts | `x_watch.py`, `scripts/check_x_profiles.py` (watch.yml) | **Owner awareness, not a wallet vector: no vote, no tier, no severity gate, no delivery health.** @GCRClassic and @GiganticRebirth pinned by numeric id (`config.x_accounts`), read keylessly from `api.fxtwitter.com` (vx fallback) every watch run: name, bio, location, website, avatar, banner, protected, verification, and the counters that show what he does while private — tweets (posted/deleted), likes, media, following; followers only on a move ≥1% or ≥2,000. Both are **protected** (2026-10-15), so post text is unreadable; if one goes public its timeline (`/2/profile/<h>/statuses?count=20`) is read and each new post reported. ONE `send_notice` at high priority, tap opens the profile; `X_NOTICES=0` withholds. **fx answers a spurious `404 User not found` on ~1 read in 4** (5/20; vx 0/20): fx is retried 3x, and "gone" needs BOTH mirrors on 2 consecutive runs. Hidden card on Tripwires for 7 days after a change; `data/x_watch/latest.json` |

Unified in `roster.py` (tiers on how many vectors agree) and `accounting.py`
(what fraction of outflow is actually explained).

**The full dated record of every finding and fix below — with the measurements,
replays and retractions — is in `docs/incident-log.md`.** It was moved out of
this file verbatim on 2026-09-28 to stay under the context-file size limit.
Read the relevant entry there before changing any mechanism named below, and
**append new incident write-ups there, not here**; this file keeps only the
standing state and the rule each incident taught.

## Where the hunt stands (read the roster, never this list, for a tier)

- **The ranked suspects live in the casebook** (`data/casebook/latest.json`, `python scripts/casebook.py top`, the dashboard's Casebook page, the phone's Candidates list), never in this list. At its backfill (2026-10-08): 831 cases from 592 roster versions; his known wallets rank 3rd on evidence alone; the four September leads rest on history plus a current style veto (below the prior; ceiling up to ~35%); the strongest current HL suspects were the `0xb2f7374b…`/`0xd4758770…`/`0x4196dc4a…` sub-account family ($22.5M; its "birth inside a 10-day silence of his" was the 06-17 `portfolio` sampling date, and its ledger birth, 06-12, is outside it: an artefact, 2026-12-16) and `0x3b2d7db2…` (on its ledger birth a stronger handoff, 0.24 → 0.71). Rule on a case with `config.casebook_rulings`.
- **Where his money goes (decoded 2026-09-10, not inferred):** $66.5M "to
  infrastructure" at the CCTP extension was him depositing into his own HL
  account through Circle; $22.75M went to a Solana wallet of his (`2xm4bb8K…`);
  $10M by CCTP and $320M through Socket went to himself on other chains;
  $152.6M sits in Aave on Arbitrum; he also uses Pendle, Morpho, Paraswap. **He
  does DeFi.** His genuine shared exchange deposit address is `0x8570c2ae…` (an
  EOA forwarding 100% to Binance).
- **Config cluster:** the target, the treasury, and **`0xf078969e…`** (in
  `known_self_wallets` since 2026-09-17: two-way with him at $135M/$148M, pays
  the same private Binance deposit address, runs his Circle round trips).
  **Since 2026-12-09** the set also includes three wallets ruled his (the
  operator delegated the rulings; notes in `config.casebook_rulings`):
  - **P160F `0x160f6ef9…`**: six two-key relays into his HL account in under
    80 s; two-way with his Solana wallet; $131M/$107M with the target.
  - **`0x793a3e8a…`**: gassed and funded his Aster wallet `0x734c9213…`.
  - **`0x41ba52ee…`**: two-way with the target.

  The last two share P160F's Binance deposit address `0x373d7f33…`. None of
  the three has a Hyperliquid account. Evidence: the rulings' notes, and the
  local (uncommitted) `reports/Recent HYPE and USDC flow trace.md`.
  **Since 2026-12-12** it also holds GCR's six Hyperliquid accounts (the
  operator ruled the target GCR; see the GCR section) and two more wallets of
  P160F's circle on two vectors each, `0x2bb7d1c7…` and `0xa05800f6…` (no HL
  account): 13 known wallets, the close watch's step cap 25 minutes. GCR's
  `0x091159a8…`, `0x64b766b0…` and `0x5d2822d7…` followed on 2026-12-16 (16).
- **His book is about half hedged (measured 2026-12-09, live on the dashboard's
  Connected page).** Spot in his own wallets covers 56% of his $92.1M perp
  short notional:
  - LINK, AAVE and UNI are hedged to within 1%.
  - He holds more ENA, ETH and HYPE in spot (sENA, wstETH/cbETH, staked HYPE)
    than he is short, so he is net long all three.
  - BTC is unhedged.

  Copying his HYPE or ETH short alone takes the opposite of his net exposure.
  Off Hyperliquid he also trades on Aster (`0x734c9213…` is a key-held
  wallet, not an exchange deposit address), on Variational Omni (his own
  pool `0x6fe3a1f8…`), on Lighter and on Ethereal.
- **Capital leaving HL in size is routine treasury management, not by itself a
  migration.** The $31.8M to Monad (Circle domain 15) is idle HL capital parked
  in Aave on Monad and returned to his own HL account. Follow an outflow to
  where it lands. The "$30M to `0x2000…0000`" was Circle withdrawals
  (`sendToEvmWithData`) minted at his own Arbitrum address.
- **Walking his money forward is exhausted (measured 2026-10-06).** All 412
  L1 counterparties of the three config wallets (≥$50K) were put to HL: 16
  exist there; that reading said none trades, but it judged trading on perp
  state — `0x84abc08c0e…` ($1M straight from the target, 2026-09-10) trades
  $80M a month there as a client-ID maker bot (2026-10-07,
  `docs/incident-log.md`), and `0x160f6ef9…` ($180M two-way) is not a
  Hyperliquid account at all (`userRole` missing).
  The 72 newborn ≥$1M HL accounts were funded mostly by Circle (35), an
  account→account send (16), Unit (9), HyperEVM (6) and Bridge2 (6) — so
  another account of his sits behind a custody gap or has no flow link. That
  is why tracing now watches HL's edge from both sides (attribution and
  provenance, above) instead of walking forward. Spec:
  `docs/superpowers/specs/2026-10-06-boundary-trace-design.md`.
- **Nothing outside the config cluster is PROBABLE** (2026-09-16, after all
  seven post-backtest PROBABLEs proved false), and every HL-native vector asked
  of the 13 HL-present leads on 2026-09-22 — agents, agent-name families,
  sub-accounts, referrals — returned a **measured no**. That is a finding.
- **`0xdd53c529…`** — born 2026-08-17 inside a six-day silence of his, $999 →
  ~$51M. POSSIBLE on dormancy (0.4286) alone; its old
  amount-correlation match fell out of the window. Its named agent
  `agent-2026-08-17` (`0x1e8695b7…`, re-approved twice since) is bot-shaped and
  resolves only to it — no shared agent with him. **It withdrew $81M through
  Circle from 2026-10-31 to 12-09** (19 sends, read by the replica backfill;
  the close watch's explorer window never saw one), all to `0x012042c3…`, a
  quiet Arbitrum EOA with no HL account that forwarded every dollar to
  `0x1714400f…`, a collector with 2,850 USDC senders: a custody gap. No hop
  touches his world. Worth ~$9M now. Do not re-promote it by hand.
- **`0x5b5d5120…`** — $230M, correlation lapsed, POSSIBLE. It and two others
  were referred on the day of birth by a same-day account; its referrer
  **`0xb83de012…` (~$177M)** is almost certainly the same operator and is
  unwatched — the operator's call. Their shared "funder" `0xf92402bb…` is an
  **exchange hot wallet (2.28M txs)**, so that population links to him through
  nothing. `0x12e16e3d…` is retracted to WATCH.
- **`0xda0932d2…`** is the only outsider ever to pay his private deposit
  address (`$249,993.84`, 2024-07-31, a one-day wallet with a $6 HL account
  that never traded) — now watched by `deposit_sentinels.py`.
  `0x9430801e…` is an exchange gas feeder: settled no.
- **His frontend agent is now `0x6f4e393f…`** (was `0x98cf3fee…`); new agents
  of his alert (named CRITICAL, frontend HIGH).
- **Co-firing has been asked over his whole history and answers no (2026-10-14).**
  all 294 sessions, 1,127 strangers with enough events, 0 hits; his own
  known wallets never appear on his tape. If he runs a second Hyperliquid
  account it is not worked in the same seconds as this one, so the live
  co-firing detector is a tripwire for a habit he has not shown, not the net
  that finds him; the custody-gap vectors (execution program, dormancy,
  provenance) keep that job.
- **The operator ruled the target GCR (2026-12-12), so GCR's Hyperliquid
  accounts are his wallets.** Six accounts reached through GCR's exchange
  deposit addresses (`0xffbd3e51…` peak $51.4M, `0x54d796f9…`, `0x37cbd9eb…`,
  `0x317fc9cc…`, `0x51396d7f…`, `0x3216c586…`), last active 2026-08..11, are
  in `known_self_wallets`: the close watch, position notices and the phone's
  list follow them. Nothing measured joins them to the target; the ruling is
  an identity judgement, recorded in each note. The GCR section has the rest.
- **GCR's six ruled accounts are all dead, and his live one was found through
  their past (2026-12-16).** Last fills: `0x54d796f9…` 2025-09-18,
  `0x317fc9cc…` 2025-11-23, `0xffbd3e51…` ($5.86B volume) 2026-02-07, the
  rest May 2025. They rotate: `0x317fc9cc…` was born the day before
  `0x54d796f9…` stopped. Walking `0xffbd3e51…`'s exits found
  **`0x091159a8…`** (peak $20.5M, $2.06B volume, last fill 2026-12-08), ruled
  his: on 2026-02-05 `0xffbd3e51…` paid it a 1,000 test then $6,998,999,
  deposited one minute later (the relay template); the same morning it sent
  $18,498,997 into deposit address `0x80f417ee…` and an exchange paid
  `0xffbd3e51…` $18,000,000 17 minutes later; it was born 30 minutes before
  `0x317fc9cc…`; its margin amounts end in 111. `0xffbd3e51…` tests with
  1,000 and 9,000, the target's habit, not GCR's repdigits. Its other two
  payees (`0xe5ccc9d8…` $19.59M on 01-01, `0xd6e8a24a…` $20M on 02-05) are
  one-transaction EOAs with no HL account: deposit addresses, unread.
- **GCR moved again in December 2026: his live account is `0x64b766b0…`**
  (ruled 2026-12-16; peak $55M, $2.1B volume). Three independent vectors:
  - **Handover trade.** 12-05 21:47:55: `0x091159a8…`'s resting bid
    (Close Short) for exactly 54,346.82 xyz:JPY (~$8.75M) was taken by
    `0x64b766b0…` (Open Short), its first ever JPY trade.
  - **Custody gap to the dollar.** `0x091159a8…` cashed out $1,196,067.55
    into the exchange behind hot wallet `0xf96d9b5f…` on 12-05. That
    exchange also paid `0xffbd3e51…` $70M. `0x64b766b0…` received a Circle
    deposit of $1,196,066.36 on 12-09.
  - **Habit.** Both trade dollar-neutral BTC/ETH TWAP pairs typed about
    12 s apart. Venue-wide that is 7 of 868 TWAP users (12-09..10). The new
    account also topped up margin by 44,111.

  **His rotation is a handover with overlap.** The new account is funded
  months early, starts trading while the old one tapers, takes its open
  positions through the book, then receives its cash through an exchange.
  The self-cross that was measured-no for the target (2026-09-17) is how
  GCR hands over.
- **The same day, GCR split his BTC book into a second live account,
  `0x5d2822d7…`** (ruled 2026-12-16; ~1,480 BTC long, $15-25M). The roster
  had found it that evening on two money votes (one family).
  - **Money.** On 12-05, between 14:35 and 15:04, `0x64b766b0…` withdrew
    $4M, $6M and $4.5M by Circle to its own Arbitrum address. It paid this
    account $300K, $9.7M and $4,499,999.80, and each was deposited within
    minutes.
  - **Execution: three mirrored BTC TWAPs**, each 15 minutes. `0x64b766b0`
    sold 673.47, 467.22 and 223.80 BTC; this account bought 675.28, 467.44
    and 223.89, typed 11-15 s apart, with the lead alternating.
  - **Measured on the venue (two hours):** 107 BTC TWAPs by 57 accounts.
    The six of at least 100 BTC were all these two, paired with each other.
  - **Session.** Its `approveAgent` was signed 68 s before his first
    withdrawal.

  The position-handover detector cannot see this: TWAP slices never cross
  each other in one trade. **Mirrored TWAPs are a second way he hands a
  position over, and a habitual one:** `0x091159a8` and `0x64b766b0` had
  already mirrored BTC TWAPs on 11-21 and 11-24. Over 27 days of the venue,
  no stranger mirrored any TWAP of his.
- **Decisions waiting on the operator are listed, not buried.** Read
  `data/decisions/latest.json` or the digest's "Needs your ruling" line; rule
  with `python scripts/casebook.py rule`. On 2026-10-14 the queue held
  `0x793a3e8a…`, `0xda0932d2…`, `0x160f6ef9…`, `0x41ba52ee…` and the
  `0xdd53c529…` watch question; three of those were ruled his on 2026-12-09.
  On 2026-12-12 the operator ruled GCR's accounts his and delegated the rest:
  two suspects ruled his on two vectors, four `unsure` with notes (one vector,
  or dormancy alone), and `0xdd53c529…` `unsure` and still watched. The queue
  read empty after.
- **Every scheduled workflow was failing on 2026-10-27, and trace had not
  finished since 2026-10-18** (eight days of no roster/casebook/accounting).
  Four causes, each measured and replayed: the keeper re-dispatching a
  job-ceiling-cancelled analyze run every 30 min (holding `data-commit`,
  starving collect/trace/scan); the graph step killing the runner on memory
  (substrate cache charging file bytes for parsed objects: 268 MB of gzipped
  files ≈ 8 GB of heap, on top of 5.2M edges); the scan checkpoint over its
  artifact budget on 88,678 never-folded agent snapshots; the watch's 8-minute
  cap against ~7s per Hyperliquid call on the runner. `docs/incident-log.md`
  2026-10-27 has the numbers.
- **Trace committed nothing from 2026-10-28 to 2026-11-13** (graph file over
  100 MiB; the size guard refused the whole push). Fixed: stored `edge_ids`
  name only stored edges, and the guard holds back the one file
  (`check_repo_size.py --hold-back`). Every roster/casebook figure dated inside
  that window does not exist. `docs/incident-log.md` 2026-11-13.
- **Trace failed at the graph step from 2026-11-25 to 2026-12-08** (#366): the
  walk swept services (busy addresses and contracts joined its services only
  after it ran), the substrate reached 17.84M records (8.86M service-only,
  6.28M from one bot) and the step outgrew its 20-minute cap at 13 GB. The
  walk is now told its services first, linkage walks the substrate once,
  `prune.yml` removes service-only records (anchored, sealed days only,
  manifest in `data/state/substrate_prune.json`), and capped steps `exec`
  python. `docs/incident-log.md` 2026-12-08.
- **Open:** recovering unpriced records lost across the frontier is an
  API-budget decision for the operator (target re-sweeps, never wholesale);
  `data/transfers/` grows 20-60 MB a day from the walk and the graph holds
  every record as an edge (6.23M on 2026-11-13). Edges are kept at ≤10 keys
  (`MAX_EDGE_KEYS`: CPython's dict jumps 272 → 464 B at the eleventh) and
  dedupe is copy-on-write: held 3.98 → 2.37 GB, peak 6.92 → 3.01 GB at that
  size. The next step, when growth needs it, is a load that skips records
  between two services.

## Design rules each incident taught

Each one cost a real finding or a real outage. The story is in the incident log.

- **When a cap trims a collection, ask what the sort order MEANS** — for a queue
  it is priority, for a ledger age, for a node budget value moved; never the
  address or the file order. Broken four times (`expanded_ledger`, frontier
  queue, `evidence_strength` ranking, `build_graph` node budget).
- **A collection that can only shrink dies silently — derive it from the facts
  instead of persisting it.** The frontier queue was the only way a depth-2+
  wallet entered the walk, its parents sat in the ledger for ever, and once it
  drained (≈2026-09-18) depth-2+ discovery was dead for a month while every run
  read `ok`: replayed over the full edge set, 68,336 wallets were pending.
  `expand_frontier` now rebuilds the frontier from the edges every run
  (`_ledger_children`); the persisted queue is a cache. **And ask what RECORDS a
  step that skips:** services suppressed from the refresh slice were never
  marked checked, so the same ten held the slice on every run and 2,232 overdue
  wallets were re-swept 0 times (2026-10-13, `docs/incident-log.md`).
- **A cap on a ranking of evidence-already-found starves the wallets with no
  evidence yet** — the population this project hunts. `detector_candidates`
  pins `config.watch_wallets`/`known_self_wallets` and ranks HL-known wallets
  first; since 2026-10-14 the agents, sub-account and dormancy detectors also
  take a rotating slice of 6 takers of his markets from the tape sketch
  (`roster.tape_rotation`, cursor `data/state/tape_pins_cursor`), the population
  no roster ranking reaches. `evidence_strength` orders a queue; it is **not a confidence** and is
  never stored or thresholded.
- **When one call in a pair is guarded, ask what guards the other**
  (`extraAgents`/`webData2`, the collector's `webData2`, the backtest's two
  loops, funder beside destination). **When a rule is enforced in one branch,
  check the branch beside it.**
- **`utils.hl_post` never raises**: exhausted retries answer `[]` if the
  request type contains "user", else `{}` — identical to "none". Use
  `cctp_feed.strict_post` or check the answer's shape
  (`agent_links.webdata_is_unreadable`). **When adding a field to a watch, ask
  which OTHER endpoint answers for it** (named agents live in `extraAgents`).
- **First readings:** an absent previous record is a BASELINE for a fact about
  the past (an agent approval) and counts as BELOW THE BAND for a live state
  (size ratio) — and ask whether the whole RECORD can be new, not just a field.
- **A wallet newly known to be his arrives with a past.** Each detector that
  judges its actions as news needs a first-reading rule. An empty store is not
  one, because P160F is read every run and stores nothing. Read the ruling's
  time (`utils.joined_his_set`) or the detector's own record of a past read
  (GCR's six accounts, 2026-12-12).
- **The severity token is the routing key.** Only `ESCALATING_SEVERITIES`
  (CRITICAL/HIGH) route; an invented word reaches no channel and marks health
  false. Ask `_severity_of`, not "did an alert fire". CRITICAL is about HIM;
  our own capability or an inference is HIGH.
- **A contact settles a question, so a settled wallet has nothing to report**;
  a wallet is not its own contact; `WORLD_TIERS` is CONFIRMED/PROBABLE only.
- **Two vectors that can fail together are one vector.** A finding reachable
  only through another detector's output (linkage via graph nodes) lapses with
  it. Ask what file a vector would be read from if every other detector were
  off. A permanent fact belongs in a permanent container.
- **Never fit a tier to the story** — no hand promotion. Demotions are recorded
  (`peak_tier`, `tier_dropped_from`), never alerted.
- **Votes need their own evidence bar:** `transfer` needs an observed transfer
  with the target that moved at least $1 MEASURED (dust and unpriced edges stay
  edges for discovery, never votes: two ETH-dust leads were POSSIBLE on 2026-10-09),
  or a config wallet with `self_flow_usd` ≥ $1K (reach is `graph_reach_only`;
  the row carries `self_flow_usd`, so read it there, not off the target totals); behaviour votes only from the current
  `scoring_schema`; a shared funder votes only once MEASURED quiet; busy or
  contract addresses are services at tiering — **except an address HL knows as
  a trader**. **Replay a filter against production data before trusting it.**
- **A validator drawing its lineup from a shared file must be told who it is
  looking for** — the target was his own best stranger for four days.
- **Ground truth is config only, never a roster tier** (spam immunity, cluster
  membership, `settled`); immunity is one-sided.
- **Timeouts nest, and the ORDER is the invariant:** `LOOKUP_SECONDS` (45s) <
  walk budget < step `timeout-minutes`; requests carry `timeout=(10, 30)`. An
  internal budget cannot interrupt a call in flight; a step timeout is
  survivable and a job timeout is not. **Time a phase because it can be slow,
  not because it can block.**
- **A plan refusal is not a rate limit.** `unsupported_sources` (short-circuit
  per run via `plan_refused`, never persisted, always reported) vs
  `degraded_sources` (retried). Merging them once killed discovery for two days.
- **Derive a unit's budget from its plan, and count partial success as
  progress.** A per-lookup budget of `chains × 3` ignored each chain's probe and
  completeness calls; adding two Blockscout chains starved BSC and Monad on
  every wallet, one degraded chain deferred the whole wallet, and discovery was
  dark 15 of 17 days behind a daily alarm (2026-10-04). Keep what was read;
  retry only the rest.
- **Read the substrate once for many wallets** (`collect.records_by_wallet`);
  raising a cache ceiling only buys one step against a growing store.
- **The repo has a size budget — GitHub refuses any blob over 100 MiB** after
  the run's work is done. **A guard that protects one file must fail one file**
  (`--hold-back`): refusing the whole push cost sixteen days of every reading. Graph edges are trimmed to 200/node at SAVE (counts
  never trimmed; truncation declared); sealed substrate days roll to
  `.jsonl.gz` in place (a day with both reads the `.json`); a day's substrate
  shards at 40 MiB with day-wide dedupe; the spam ledger keeps the 2,000
  loudest with persisted running totals. **Ask who reads the large part before
  shrinking it; ask what an aggregate sums OVER before capping it; when
  changing a storage format, grep for readers that do not name the store**
  (`load_all_records`).
- **Price by contract, never by ticker.** Par attaches to a registry row with
  `"par": true`; `normalise_symbol` folds only measured homoglyphs (`₮`);
  `confusable_fold` is for DETECTING forged symbols, by equality never
  containment. `unpriced` records are kept (decided on `value_basis`),
  `impostor_token` quarantined; an unpriced edge enters the graph only if its
  sender was swept; `edge_passes_dust` treats unknown as not-dust. A classifier
  that destroys its input needs the evidence bar of an alert. **A stablecoin
  ticker no registry row vouches for on its chain is `unpriced`, never par**
  (`assets._ticker_unvouched`, 2026-12-16): `is_impostor` is silent where the
  registry is, and ticker par there booked $4.39 quadrillion of Arbitrum
  "USDT". A pair of his without a row loses its dollars, so register it.
- **One writer per substrate file (2026-12-16).** `-X theirs` keeps the
  pushing run's day file whole, so when watch and trace both appended to
  `<day>.json`, one run's records vanished while its cursor survived. That is
  how `0xffbd3e51…`'s payment to `0x091159a8…` was lost. A workflow outside
  `data-commit` that sweeps sets `SUBSTRATE_WRITER` and writes
  `<day>.<writer>.json`. Readers union every writer's file. Only the owner
  rewrites a file still open (`collect.rewritable`).
- **Workflow steps are independent:** detectors carry `!cancelled() &&
  steps.deps.conclusion == 'success'`, commit steps `if: always()`, never
  `continue-on-error`. Safe only because `save_latest` is atomic. Reprice stays
  gated on quarantine — **ask whether a step loses FRESHNESS or CORRECTNESS
  when its predecessor fails.** Run `python -m ruff check src/ tests/ scripts/`
  before pushing.
- **A number measured under one access pattern does not size another**, and
  check a commit landed with `merge-base --is-ancestor`, not a log window.
- **A cache ceiling counts what the cache HOLDS, never what it read.**
  `_load_cached` charged `st_size` for a gzipped day (8.5x) whose records
  parse at 3.7x their text, so a 268 MB ceiling was ~8 GB of heap and the
  first `records_for` of every trace run killed the runner for eight days
  (2026-10-19 to 10-27) with no error line — "the runner has received a
  shutdown signal" is memory. Charge per record; print peak RSS per phase.
- **`cancelled` means two things, and only duration tells them apart.** An
  eviction from a concurrency group is cancelled within seconds; a run
  cancelled at its JOB ceiling did minutes of work. The keeper read both as
  "never ran" and re-dispatched a 30-minute analyze every 30 minutes for two
  days (`keep_schedule.EVICTION_SECONDS`). And a job ceiling must stay above
  the sum of its steps — it cancels the commit and loses every reading, where
  a step cap loses one step.
- **A paused backfill outlives its usefulness when its cursor leaves every read
  window** (`expire_backfills`, 42 days), and a protection budget goes to the
  most recently ATTEMPTED: oldest-first handed 97,915 of 100,000 protected rows
  to eight backfills the scanner had abandoned six weeks earlier.
- **A table inside a byte-budgeted artifact needs a bound of its own.** The scan
  checkpoint's `deposit_seeds` (264,669 wallets, 706 ever read, a third of the
  48 MiB artifact) was touched by no retention and no trimmer, and the scan
  failed once trace delivered deposits again (2026-11-13). Bound a queue by the
  order it is READ in (`prune_deposit_seeds`: newest 60,000, checked rows kept).
- **A per-run snapshot that nothing folds is unbounded growth** (one agent
  snapshot per wallet per trace run, 88,678 rows in 20 days, exempt from
  every trim). Store a series by its CHANGES: identical consecutive readings
  carry nothing `index_authority` can derive, and are collapsed.
- **A detector's latest.json is a reading, not a memory.** Each is rewritten whole and the roster is rebuilt from scratch, so a lapsed lead becomes indistinguishable from strangers: on 2026-10-08 the four best September leads sat at WATCH with no vectors and no reasons. What must survive a lapse goes in the casebook, which records whether a detector refuted it or only stopped looking. Backfilled history counts only in the ceiling (early votes were retracted). **A backfill inherits every fault its history held:** every 2026-09-10 roster predates that day's pricing fixes, so money, linkage and correlation evidence only they reported no longer counts (`cases.void_pre_fix`; it had shown a $1.03B MAX quantity as a transfer).
- **An address with no key is never a suspect** (`src/not_wallets.py`): token contracts, precompiles and HyperCore system addresses held detector slots (USDC on Base was #12 of 40). `0x2222…2222` is HYPE's system address and `0x5555…5555` WHYPE: never use them as test wallets. **Nor is a forgery of his declared wallets that moved no real money with him** (`spam.lookalike_of`: same first and last four hex characters; one that moved ≥ $1K stays a lead — it might be his own vanity wallet): the look-alike rule anchored only on the swept batch's volume, so a daily sweep holding spoofed fake-USDC transfers to `0xf078170f…f19e` and nothing with `0xf078969e…f19e` stored them as clean, and the forgery reached POSSIBLE and casebook #3 (2026-10-08). His declared wallets now anchor the rule at collection for records that carry nothing (a price that could not be fetched proves nothing), the roster grades such forgeries INFRASTRUCTURE, and the casebook excludes them every run.
- **A step whose GOOD runs use most of its cap is already failing** — read the
  successful runs' durations, not only the failures. Bound by one budget
  shared across a loop, never one per item (sentinel sweeps, 2026-11-15), and
  cap a per-wallet read INSIDE the walk, never after (`records_by_wallet_capped`).
- **A sampled series' first point is not the time of an event (2026-12-16).**
  `portfolio`'s all-time series is sampled weekly on dates every account
  shares, so its first point lags birth by a median 3.6 days. Against a 3-day
  window that judged the grid, not the wallet: 188 of 294 stored handoff
  readings were artefacts. Births come from the ledger (`hl_identity.read_birth`).
- **An alarm is sized by the vector's measured chance rate.** The handoff fired
  CRITICAL on 1 new wallet in 11; it needed the fact strangers lack (capital)
  before it could say CRITICAL. Measure a detector on strangers as well as on him.
- **A detector is unmeasured until it has been asked to find HIM in his own
  later history** (chronological holdout, reference before the cut). The clip
  table's 6 of 15 had never been run; neither had a census merge that could
  not open on any match.
- **A reference that cannot produce a statistic is unmeasured, never a
  non-match.** The candidate study counted strangers with no rhythm as
  non-matches; 73 of 74 ran no slicer, so T2 measured only "runs a slicer" and
  would have read FOR for a client-id bot (2026-10-07). A test calibrates only
  on references that produce its statistic, as T1 already did for undecidable
  styles; `scripts/check_phase2_ready.py` gates Phase 2 on his own months reading
  FOR and no such bot reading FOR.

## Collected data, now read by detection

Every store that was once collected and never read is now read. `data/agents/`
feeds `agent_links.py` (the Shared agent vector); asked of 120 wallets and 49
agents it answers a measured no: 0 shared, 0 naming-family hits, 0 linked to the
target. `data/orders/` feeds the `order_profile` dimension: his orders are ~95%
`Ioc` with 0% cancels and 0% client order ids, and the script behind them is the
Execution program vector. `data/vaults/`, `data/referral/` and
`data/subaccounts/` feed the HL account surface. `data/twitter/` was removed: X's API is paid and scraping is fragile, and agent
naming schemes (`agent_links.naming_families`) carry the same idea for free. His
X accounts are now watched for the owner through keyless mirrors instead
(`src/x_watch.py`, 2026-10-15) — awareness, never a vote.

## Vectors worth inventing

Think about these. Several were measured and rejected on evidence rather than left
as open ideas — that record is worth as much as a built vector, because it stops
the next session rebuilding them:

- **Naming schemes beyond agents** — vault names and referral codes are also
  human-chosen. `naming_families` handles agents; the same idea applies there.
- ~~Dormancy handoff~~ — **built 2026-09-10** (`src/dormancy.py`,
  `scripts/check_dormancy.py`). Calibrated on HIS rhythm: median gap 2d, p90 5d,
  longest ever 21d, so a fixed "dormant after a week" rule would cry wolf. Two
  alerts: an unusual/unprecedented silence, and a wallet whose FIRST activity
  lands inside one. Live: silent 4d (normal), 7 anomalous gaps in his history,
  no handoffs among 13 candidates.
- ~~Portfolio correlation~~ — **built 2026-09-10** (`src/portfolio_overlap.py`).
  Rarity-weighted via `calibration.market_frequency`, so the majors count for
  nothing: BTC is held by 37% of wallets, HYPE 36%, and even FARTCOIN clears the
  common threshold. **Recorded as EVIDENCE, never a tiering vector** — a
  copy-trader holds the same basket in the same direction at the same time by
  definition, and this project exists because its owner does exactly that. Live:
  only 4 of 34 candidates hold an open book; best score 0.079.
- ~~Amount signatures~~ — **measured 2026-09-10 and rejected.** His genuine
  outbound amounts are overwhelmingly ROUND: `1,000,000` appears 285 times,
  `999,999` 57 times. Round millions are what every whale sends, so they
  identify nobody. The distinctive-looking `8999999.00021` that motivated this
  idea occurs genuinely only twice — three further occurrences were counterfeit
  tokens, now quarantined. Cheap to revisit if his habits change, but there is
  no signature here today.
- **Approval fingerprints — rejected 2026-09-10 on a premise that turned out
  to be false, and REOPENED 2026-09-11.** The rejection said "he does no
  DeFi". Decoding his bridge calldata and labelling his destinations showed
  otherwise: $152.6M into the Aave aArbUSDC aToken across 67 transfers, plus
  Paraswap, Pendle, Morpho and Socket. The protocols he approves, and the
  order he approved them in, are a fingerprint he does emit. Nobody has built
  it yet.
- **Gas and fee habits** — priority-fee setting is a per-human default.
- **Counterparty-set overlap** — Jaccard over the full counterparty set, not just
  deposit addresses.
- ~~**Cross vs isolated margin preference**~~ — **measured 2026-09-12 and
  rejected.** It looked like a clean per-human default, and the data for it was
  already being collected and thrown away (`compute_leverage_profile` stores
  `type` per coin; `compare_leverage` reads only the mean). It is not
  discriminating: of the top-40 leaderboard accounts only **8 hold an open book
  at all, and 7 of those 8 are all-cross**. A dimension that scores ~1.0 for
  nearly everyone adds no separation and dilutes the ones that do. The target
  is mixed (51 cross + 1 isolated on perp, 3 isolated + 1 cross on `xyz`) and so
  was 1 of the 8 — n is far too small to call that rare. Revisit only with a
  population measured in hundreds.
- ~~**Liquidation-distance habits**~~ — **measured 2026-09-16 and rejected, on
  the same grounds.** Of the 120 largest leaderboard accounts (>$5M), **95 hold
  no perp book** on the main dex, so only 23 carry a liquidation distance at
  all. His closest position sits 65–98% from liquidation across 98 snapshots,
  and **57% of that population also sits ≥65%** — the middle of the pack. His
  median distance (~300x) is top-22%, but on n=23 and dominated by shorts,
  whose liquidation price sits far above a falling market by construction. A
  dimension nearly everyone scores alike dilutes the ones that separate. It
  stays useful exactly where it already is: `gcr_hypothesis`'s
  `liquidation_distance`, the one check that can DISconfirm.
- **Rare-market co-presence** — already partly used via `xyz:` markets; extend to
  any market with few participants.
- ~~**Month-aligned clip tables**~~ and ~~**activity complement**~~ —
  **measured 2026-11-13 and rejected.** Aligning his clip table by month does
  not beat the cumulative table on his own holdouts (5 v 6 of 15; 4 v 5 of 8).
  "Trades on the days he is silent" has no positive control: his known other
  wallets have 2 and 37 fills ever — they are treasury accounts, not traders.
- ~~**The explorer websocket as a venue-wide program screen**~~ — **measured
  2026-10-13 and rejected** (`scripts/probe_explorer_stream.py`, two 40-60 s
  windows). `wss://rpc.hyperliquid.xyz/ws` `explorerTxs` streams every L1
  transaction with its signing user at only ~15 tx/s and ~7 KB/s — cheap enough
  for an always-on host to hold open for ever — but it is **not the order flow**:
  82 BTC orders from 31 users against 138 BTC trades from 99 takers in the same
  40 s, and 97% of the orders it does carry are post-only (`Alo`). His program is
  taker IOC, so a screen built on it would miss him by construction. The tape
  (`trades`, which names both users) stays the venue-wide behavioural net. What
  the stream IS good for — `approveAgent`, `usdSend`, `spotSend`,
  `createSubAccount`, `sendToEvmWithData` venue-wide, with the user — needs an
  always-on host to be complete (a 150 s window in 20 min sees 12% of one-off
  events) and its completeness for those actions is unmeasured. Re-measure before
  building on it; the probe is the tool.
- **Measured 2026-10-14 and rejected:** *account abstraction mode.* His two
  main accounts both run the opt-in `unifiedAccount` mode (`userAbstraction`)
  while `0xf078969e…` and `0xdd53c529…` run `default` — but of 240 takers of
  his markets 142 (59%) run `unifiedAccount` (63 disabled, 28 default, 7
  portfolioMargin). Common, so no vote. *HYPE staking:* he stakes on both main
  accounts (104K and 505K HYPE); 24 of the same 240 (10%) stake at all — weak,
  recorded, not a vote (`delegations` are already read for explicit links).
  *Approved builders:* none on his main accounts; `0xf078969e…` approved
  `0x1924b856…`. *Native TWAP:* he has used it (XPL, 2025-09-25); fills carry
  `twapId`. *Borrow/lend:* nothing on any of his accounts. Unused info
  endpoints still worth knowing: `approvedBuilders`, `userAbstraction`,
  `userTwapSliceFills`, `delegatorSummary`, `borrowLendUserState`,
  `vaultDetails` (a vault's followers). Rate limits: 1,200 weight/min/IP,
  `userRole` costs 60, most others 20, `clearinghouseState` 2.
- ~~**Client clock offset (machine fingerprint)**~~ — **measured 2026-12-16
  and rejected as a vector.** Every signed action's `nonce` is the signing
  client's clock (ms), so block time minus nonce is that machine's skew plus
  its route (replica feed, keyless). His SDK slicer is tight: 1,284 `Ioc`
  orders of 2026-11-25 at 493-676 ms (median 593). But of 149 strangers firing
  `Ioc` in the same 28 s of venue (162,256 orders), 29 (19.5%) have a median in
  his band and 25 are as tight: the offset is ordinary network distance to
  Hyperliquid. One in five is a weak likelihood that overlaps cadence. What it
  does show: user-signed actions carry the HUMAN's confirmation delay (target
  6-20 s, treasury 10-22 s; `0xf078969e…`'s 245 spotSends 0.35 s, a script;
  the `0xd4758770…` family 60-150 s, a different signer). **And he trades his
  main account by hand too:** 2026-12-04's 83 orders were `FrontendMarket`
  (the web UI), not the slicer's `Ioc`, so a hand-traded session is invisible
  to the program screen by construction.
- **Measured 2026-09-17 and rejected — do not rebuild without new evidence:**
  - *Testnet.* The target and the treasury exist on testnet, but every row is
    inbound: `spotGenesis` airdrops and token deployers sending the same tokens
    to both within minutes. No trade, no send, no agent. He never signed there.
  - *Unit (BTC/ETH/SOL bridge), ENS names, Hypurrscan aliases, multi-sig
    signers:* empty for the target, the treasury and `0xf078969e…`. Multi-sig
    stays a tripwire (see the 2026-09-17 fixes in `docs/incident-log.md`).
  - *Self-cross (a position handed between his accounts through the book).*
    No fill of the target's 163,633 shares a trade id with the treasury's whole
    fill history, `0xf078969e…`, or the newest 2,000 fills of 25 roster wallets.
    The endpoints that name BOTH sides of a trade (`recentTrades`, the trades
    websocket) cover only the last few trades, so going further needs a stream.
  - *Block co-occurrence.* One of his blocks held 441 transactions, 52 from a
    single market maker: co-occurrence finds bots present in every block.
  - *A "fading activity" alert on the target.* His weekly notional runs from $0
    to 20x its $2.7M median, and 6 of 31 weeks fall below a quarter of it. It
    would fire on normal weeks; `dormancy.py`, calibrated on his gaps, is the
    right instrument.
  - *Copier classification from co-movement.* All 12 candidates are
    `untestable`: he made 2 decisions inside the 21-day window. There is
    nothing to classify until he trades more.
  - *Transaction legs (every transfer inside his transactions, and their
    signers) — measured 2026-10-04.* 117 contract-facing transactions read in
    full (80 of `0xf078969e…`'s 1,468 on Ethereum, 37 of the target's 572 on
    Arbitrum): every third-party recipient and every foreign signer was a solver,
    market maker or relayer (`0x37305b1c…` 1.47M transfers, 21 legs;
    `0x7ddb0773…` 218K txs). Three "quiet" recipients each appeared once with
    1K–5K transfers. Not built; the engine's spec moves it out of phase 2.
    **Trap found doing it: Blockscout counters can read 0 for a busy address**
    (`0x153e996e…`, a Circle relayer). A zero for an address seen SENDING is now
    unmeasured, in the engine and in `deposit_sentinels.classify(sender=True)`
    — where it would otherwise have paged a false CRITICAL.
  - *Relay/Across/deBridge/LI.FI decoding.* 4 of the cluster's 4,978 records
    touch one (a $500K LI.FI swap in 2024 and three inbound Across fills, all
    on `0xf078969e…`). He bridges through Circle and Socket, both decoded.

---

## Hard-won rules — violating these has already cost real findings

1. **Empty is not blind.** A wallet showing "no outbound" usually just has not
   been swept. `records_for` on an unswept wallet returns only rows where it
   touched something already swept. Check `swept_wallets()` before concluding a
   trail ended. This produced a false $509M narrative.
2. **A token is its contract, not its ticker.** Anyone can deploy "USDC".
   Pricing by symbol booked **$3.07B of counterfeit value as real** — more than
   half of every dollar figure in the system. Registry:
   `data/labels/token_contracts.json`. Only add contracts verified on-chain or
   against an explorer; a wrong entry quarantines real money.
3. **Verify "well-known" addresses.** Twice the commonly cited address was a
   different token — Polygon's cited USDT is `USDT0`; Optimism has **two**
   legitimate contracts both reporting `USDC`.
4. **Never tune the thing that validates you.** Treat any behavioural score as
   unvalidated until `profile/backtest.json` has `passed: true`. Close a gap by
   adding independent signal (as order-submission habits, windowed to avoid
   leakage, once did), never by reweighting or relaxing the required **+0.05**
   margin: that would fit the one measurement that proves the scorer works.
   **Read the margin from the file, never from here, and read it as a property
   of the LINEUP:** each run draws different strangers, so one run's margin is a
   snapshot of that draw, never a trend, and chasing it with weights fits the
   draw. The validator must be told who it is looking for: from 2026-09-13 to
   09-16 the target himself was its best "stranger" (run table and story in
   `docs/incident-log.md`).

   **Unvalidated since 2026-09-26, by design rather than by failure.**
   Scoring schema `2026-09-26.2` stopped drawing strangers from the scan's top
   scorers (a selected lineup) and scores a **fixed, score-blind held-out
   cohort** frozen before the trial window, needing at least 20 independent
   controls (`docs/discovery-operations.md`). Until that cohort has built up
   the report reads `passed: null` ("only 0 independent strangers; need 20"),
   the 2026-09-16 pass is **refused as a carry-forward** because it was measured
   under schema `2026-08-05.1`, and thresholds run as `OBSERVING`, so the
   behavioural vector casts no vote. Read the control count from the file. Do
   not shortcut this by seeding the cohort from scored wallets: that is the
   selected lineup the change exists to remove.
5. **A failed read must never serialise as a clean result.** Distinguish
   "we could not tell" from "there is nothing there", everywhere.
6. **Never price a missing value as `0.0`** — zero is invisible to every
   threshold. Use `None`. A flat wallet's leverage is unknown, not 0.0: a
   freshly migrated wallet is often flat when it is scanned.
7. **Reach beats tidiness.** Do not classify a wallet as infrastructure to clean
   up a report if it costs graph depth. Conduit detection is deliberately a
   single pass for this reason.
8. **A transfer is not ownership.** Surface leads; never assert identity.
9. **A shared destination is evidence only once the whole chain says it is
   quiet.** Fan-in inside the substrate counts only wallets we swept, so
   SocketGateway (2.19M transactions) looked like a five-sender private
   deposit address and the treasury was "confirmed" on shared routers.
   `chain/activity.py` measures the real count; unmeasured means excluded.
10. **Stored records are read deduplicated.** The ledger was on disk three
    times and fills 13.5% duplicated, so every HL-native total was triple and
    every exit reached the correlator three times. `load_all_records` dedupes
    by `record_key`; funding is keyed on (time, coin) because its hash is
    always zero.
11. **A token quantity is never a dollar value.** 1.03 billion MAX with
    `usdcValue "0.0"` was booked as $1.03B. Only USDC's own quantity may
    stand in for its value.
12. **`userFillsByTime` returns the OLDEST 2,000 fills after its start;
    `userFills` the newest.** A busy wallet's "first fill" is last week.
    Birth comes from `portfolio`; recent behaviour from `userFills`.

---

## The GCR hypothesis — use it, but never circularly

`research/` holds public GCR material: a 149-tweet archive
(`GCR_tweet_archive.docx`, text in `gcr_archive.txt`) and 119 pages of annotated
trade reviews (`Trade Reviews.pdf`, 406 images extracted to
`trade_review_images/`, catalogued in `trade_review_index.json`). Structured in
`research/gcr_reference.json`; tested by `src/gcr_hypothesis.py`.

**The operator ruled on 2026-12-12 that the target is GCR** (55-75% before
the ruling). GCR's own wallets are therefore his, and the profile below still
must not be used circularly:

- The profile must be able to move that estimate DOWN. A test that can only
  confirm is worthless. `check_*` returns CONTRADICTS as readily as CONSISTENT.
- **Never reason "the target is GCR, GCR does X, so a wallet doing X is the
  target."** That is circular and manufactures leads. The profile is an
  INDEPENDENT reference — a wallet may match GCR's style with no link to the
  target at all, which is exactly the case that matters if he migrates somewhere
  flow cannot reach.
- Unmeasurable traits return UNTESTABLE, never "consistent". Counting absent
  evidence as agreement is how a profile confirms itself.
- The writing is 2021-2023; the Hyperliquid account is funded on 2024-02-29,
  first holds value on 2024-03-06 (`portfolio`'s first non-zero point, which
  is what `hl_identity.parse_birth` reads), first trades perps in 2024-05, and
  this project's collection starts 2026-02-20. Only enduring style crosses
  that gap, and people change.

**Read the sources before trusting the summaries — his words describe him worse
than his blotters do.** Two review passes, two checks overturned:

- "Never short small caps" is contradicted by his own posts fading listing pumps
  on IOTX/TRU/CLV/MNGO/AXS, and by blotters holding RLC, GRT, EGLD, BAKE, SRM,
  GTC, BAND and PEOPLE shorts. That tweet is ONLY in the PDF images.
- `hedged_book` scored a book with no longs as CONTRADICTS, built on his Dec 2021
  "delta neutral" writing. His blotters are 8-of-9, 7-of-7 and 6-of-7 short —
  img097's single long is circled "long?" by the compiler because it stood out.
  Replaced by `broad_short_basket`.
- `net_short_bias` scored a LONG book as CONTRADICTS. **img007 is an all-long FTX
  book** (+$2.19M), and he wrote "never short in a bull market" and "back to
  degen longing". Direction is regime, not identity — it can no longer disconfirm.

**The disconfirming check is now `liquidation_distance`**, because how he carries
risk survives the regime while direction does not. He claimed "nearly impossible
to liquidate me" (img013) on 1x-5x cross blotters, and carried one 8,346,280 CHZ
short from -$470k to +$2.1M (img012 → img017). Thresholds come from HIS leverage,
never from the target's numbers. `CAN_DISCONFIRM` plus three tests guard the fact
that something can still return CONTRADICTS; never let the last one go.

**img007 also shows "Show positions on all subaccounts" enabled** — he split
activity across subaccounts and viewed them aggregated. Off-chain, but it is the
documented habit this project exists to catch on-chain.

**Finding blotters: look, do not filter.** They are the highest-value images and
pixel heuristics fail — 1 row to 9, light (Binance) and dark (FTX). A filter
tuned on three light blotters missed img335 entirely. Use
`scripts/contact_sheets.py` (Pillow, lazily imported, not a CI dependency) and
read the grids; then open only the tables at full size.

**The check was reading only part of his book.** `clearinghouseState` does not
include the HIP-3 `xyz:` deployments, so the wallet scored 52-of-52 short while
it also held **long SP500 and XYZ100 against short MU and SKHX** — two
memory-chip competitors, an equity sector pair trade, and two-sided. The runner
now merges every dex, and reports a dex it cannot read rather than skipping it.
For the CLUSTER that means every dex the venue lists (`scanner.live_hip3_dexes`,
ten on 2026-09-11: xyz, flx, vntl, hyna, km, abcd, cash, para, mkts, io), not
just the configured `hip3_dexes` — a book opened on another is what a migration
inside Hyperliquid would look like, and he uses only `xyz` today ($6.76M, four
positions). Candidates keep the configured list, because eleven calls per wallet
across a five-hundred-wallet sweep is not free.

Including the HIP-3 book moved `liquidation_distance` from CONSISTENT to
UNTESTABLE, which is the honest reading: the crypto book is all cross and 100%+
from liquidation, but `xyz:XYZ100` sits **22%** away and `xyz:SP500` 40%, both
LONG indices on **isolated** 4x. GCR ran cross throughout.

**All 406 images triaged; 217 carry notes; 19 blotters, 1 order table, 1 BetFair
slip, 1 leaderboard.** `scripts/contact_sheets.py` tiles them into grids — that
is what works, because blotters run 1 row to 22, light Binance and dark FTX, and
a pixel filter tuned on three light blotters missed a dark one entirely. Set
`reviewed`/`content`/`notes` in `trade_review_index.json`;
`scripts/extract_trade_reviews.py` preserves them.

**Two things make every blotter a partial view.** He blurred market names and
sizes himself before posting, "to save you from copytrading" (img320/img321),
and the PDF's compiler whited out more. More importantly img337: **"75% of net
profit made on spot, other exchanges, ieos/idos, defi, nft, on chain"** — the
perp account is about a quarter of him. Any read of a single Hyperliquid perp
account inherits that limit.

**He treats visibility as a cost** — "going disable my account being visible on
this; visibility is -ev" (img337), positions blurred, repeated "do not copytrade
me". HL's leaderboard is computed from public state and has no opt-out, so he
could not hide there as he did on FTX — but a fresh wallet is small and outside
any top-N for a long time anyway. `scanner.py` draws candidates from the
leaderboard, so it finds a new wallet **late or never**. Flow, linkage and
dormancy are what find one early; never let the behavioural vector become the
primary net.

**Naming family.** His identities are @GiganticRebirth, @GCRClassic (display
name **"Ezekiel X"** — what this project is named after), @MingXMecca,
@rebirthdao, `trueshiba` (Discord, 2020, self-disclosed in img034), and the FTX
alias `Gigantic-Cassocked-Rebirth`. The recurring token is **Rebirth**. Searched
`data/agents`, `data/vaults`, `data/referral`, `data/subaccounts` for
`rebirth|gigantic|gcr|ezekiel|ming|mecca|trueshiba|kabosu|goblin|stonehenge` on
2026-09-10: **zero hits**. Cheap — re-run it whenever new agent or vault names
are collected.

**`data/agents/` has a baseline, and it is not empty.** `extraAgents` lists only
NAMED extra agents and returns `[]` for him; `webData2` shows the frontend agent
that actually signs his orders (now `0x6f4e393f…`; before it `0x98cf3fee…`,
approved 2026-08-31, `signatureChainId 0xa4b1`), and `userRole` on it answers
agent → owner = him.
The collector and `check_agents.py` read both. A new agent address is a new
address he controls; the treasury has approved eighteen of them since 2024-11.

**The most specific claim in the whole corpus is not a style trait.** He selects
shorts on **tokenomics — low float with large scheduled unlocks** — run as an
operation out of a Discord channel called `#the-big-short`, "getting precision
information on distributions" (img242, img239, img281, img303, img324). Recorded
as `shorts_high_emission_tokens` and **not implemented**: it needs a float and
unlock-schedule source this project does not have. If one is ever added, it beats
every behavioural dimension here.

**The NFT lead was pursued, and it produced a confirmed GCR address.**
`0x246eA68F4516F2d09DE8754708255D567477Ec21`. Four things GCR said publicly in
img163 all land on it: it won Zora token 3372 (Sad Doge / Kabosu) on 2021-06-23
settling a **15.6558675 ETH** June bid, sold it on **2021-08-27** to
`0x7d01dd0c...`, was paid exactly **2,000,000 USDC** in that same transaction,
and that buyer is the under-bidder who lost the June auction — matching the
public account that @TwoDollaHotDoge lost then acquired it. No single fact would
be enough; four are. Funded on 2021-06-11 with 676.8 ETH straight out of Binance.

Following the money: **$21.6M (84% of its outflow) went to
`0xd7d8f266c637948846bd2fdc4d906f6ba112de39`** — 75 transactions, $66.6M through
it — and on into Binance and MEXC deposit addresses. **Correction:** that address
was described here as a treasury "active until 2024-12-21". It is neither. Its
entire $66.6M moved in a **two-week window, 2021-07-28 to 2021-08-10** — a
conduit, not a treasury — and the Dec 2024 date is a single inbound WOWLABS
airdrop. Its last deliberate act is seven 0.01 ETH NFT mints in Feb 2023. The
dust-is-not-activity rule was applied to the L2s and should have been applied to
this mainnet timestamp at the same time.

**The trail forward ends on 2025-01-19, at an exchange.** Two cluster wallets
consolidated into one deposit address inside eighty minutes: `0x398d2824...` sent
**197.0000 ETH** (after unwrapping WETH), then `0xc70a4ddd...` sent **166.20
ETH**, both to `0x7502aafc...`, which forwarded each within two minutes to a hot
wallet with 6,024,489 transactions. **363.2 ETH, roughly $1.2M, into one exchange
account** — thirteen months before the target appears. A closing-out pattern, and
*not* evidence of a migration: money entering an exchange cannot be followed.

That shared deposit address is itself the find. A CEX deposit address belongs to
one account, so `0xc70a4ddd...` — funded from the same two Binance hot wallets as
the confirmed wallet, and a Blur NFT trader — is the **same exchange account** as
`0x398d2824...`. It is linked to a *lead*, not to the confirmed wallet, so do not
call it GCR's.

**GCR trades on Hyperliquid in his own accounts, and none of it connects to
the target (2026-12-12).** The 2021-2022 cluster never touched Hyperliquid, but
GCR's exchange deposit addresses lead to accounts that did. `0x398d2824...`
took $1.0M from the confirmed wallet and registered **ezekielx.eth** itself
(2022-03-26). It and `0xc70a4ddd...` consolidated 363 ETH into Kraken deposit
`0x7502aafc...` (2025-01-19). Seven more wallets paid that address through
2025-11. Three are HL accounts: `0xffbd3e51...` (peak $51.4M, $5.86B volume),
`0x54d796f9...` and `0x317fc9cc...`; two sent 1,111/2,222 test amounts first.
Through a second Binance deposit address (`0x7cb9857c...`, also paid by
`0x3216c586...`, Etherscan's "GCR: Address 1") come `0x51396d7f...` (since
2023) and `0x37cbd9eb...`, which approved a frontend agent two minutes before
`0xffbd3e51...` did on 2026-08-17. `0x0c170aa3...` is GCR's exchange deposit
address on HyperCore; its hub `0x156fdf14...` (5,518 payees, fee-deducted
withdrawals) is the exchange, not him.

**And it stays separate from the target, measured** (`data/labels/gcr_addresses.json`,
`hyperliquid_operation`):
- **Transfers:** none between 23 GCR-side wallets and 13 of the target's world
  over their whole Ethereum and Arbitrum token history. Native ETH was not read
  this way.
- **Shared counterparties:** 285. All are contracts, busy EOAs, or 11 quiet spam
  senders.
- **Deposit addresses:** disjoint.
- **Agents:** none of GCR's 40 agents appears in `data/agents`/`data/actions`.
- **Referrals:** wallet-app codes, or none.
- **Habit:** GCR sends repdigit tests (111, 1,111, 2,222). The target's world
  never did once in 4,439 sends; it tests with 1,000/5,000/10,000.

**One of the six is corroborated by public research, independently
(2026-12-16).** Spotonchain/Merkle (Dec 2024) attributed a "0x37c…" wallet to
GCR: 3.16M USDC at the HYPE TGE, then HYPE, HFUN, PURR, JEFF, CATBAL, FUN.
Read on Hyperliquid: `0x37cbd9eb…` was funded 2024-11-29 (TGE day; a 998.82
test, then $999K, $1.06M, $500K) and bought HYPE $3.04M, HFUN $491K, PURR
$192K, JEFF $132K, CATBAL $95K, FUN $11K, the post's list. The project
reached it through a Binance deposit address, which is a different route.

That lowered, without settling, the odds that the target is GCR, and **the
operator ruled that he is (2026-12-12)**: GCR's six HL accounts are in
`known_self_wallets`. Also measured before the ruling: their HL ledgers have no
counterparty in his world, the target's 36 inflows ≥$500K (2025-08..2026-04)
pair with no GCR exit by amount and time, and shared session timing is at
chance (2 observed v 2.9). The ruling put three things in motion:
- **The tripwire runs in ruled mode** (`gcr_wallets.ruled_his`, derived from
  config). A graph hit is the cluster itself and is recorded only; a known
  account acting is the close watch's to report. A GCR address not yet known
  appearing on HL, a Bridge2 deposit by one, or a new quiet sharer with an HL
  account pages **CRITICAL** as a new wallet of his.
- **The perimeter adds GCR's world** (`gcr_wallets.perimeter_rows`): GCR's
  wallets as `identity`, GCR's exchange deposit addresses as `deposit`
  (`0x0c170aa3…` `hl_native`). Provenance and attribution now flag a new
  account funded from them or paying them. Leads stay out.
- **A wallet ruled his arrives with a past, and its past is a baseline**
  (`utils.joined_his_set`, the ruling's `at`). The collector's action step
  and attribution's per-account withdrawal history would have paged every
  old withdrawal of the six as CRITICAL. Each now records anything dated
  before the ruling and never pages it.

**The 2021-2022 cluster is not on Hyperliquid, checked properly.** Ten addresses (the nine cluster
members plus the NFT buyer) against twelve endpoints each — perp state, spot,
vault equities, subaccounts, agents, open and historical orders, fills, funding,
ledger, fee volume, referral. **120 calls, 0 unreadable, 0 with real use.**
Subaccounts and agents are empty everywhere, which closes two ways a GCR address
could have traded while looking idle. The one address returning anything holds
inbound-only airdrop spam.

Two measurement traps found doing it, both of which flagged *every* address on
the first pass: `userFees` always returns a 16-entry `dailyUserVlm` array whose
`exchange` field is the **whole venue's** volume (only `userCross`/`userAdd` are
the user's), and a fill with dir `Spot Dust Conversion` is the venue sweeping
dust, not a trade. Both are now handled in `check_gcr_wallets.py`.

**He never bridged.** Surveyed 2026-09-10 across Arbitrum, Optimism and Base:
the treasury `0xd7d8f266...` has **no Arbitrum history at all**, and no cluster
address has ever touched the Hyperliquid bridge on any chain. Every read
succeeded, so that is a real no.

**Watch out — the cluster looks alive in 2026 and is not.** The survey first
showed the confirmed GCR wallet dated 2026-08-14 on Optimism and the treasury
2026-08-16, contemporaneous with the target. It is all **airdrop dust**: no
cluster address has signed a single transaction on any L2. What arrived was TWT
minted from the zero address, a token whose symbol is literally `1`, and a
phishing token named `www.resemion.top ✅ claim`. The mainnet dormancy stands —
Dec 2022 and Dec 2024. **Do not feed these dates to `dormancy.py` as activity.**
One address also received tokens with the symbol **`GCR`** on Base; anyone can
deploy that, and someone did. A token is its contract, not its ticker.

Blockscout's public API reads base/optimism/arbitrum with no key, which is how
all of this was done — those chains are unreadable *through Etherscan's free
tier*, not unreadable.

So it is wired as a **tripwire**, not a finding: `src/gcr_wallets.py` +
`scripts/check_gcr_wallets.py`, daily in analyze.yml (feed `GCR tripwire`). It
watches four things:
- **The target's world (CRITICAL):** a GCR address or a quiet sharer among the
  counterparties of the config cluster.
- **Hyperliquid, read strictly:** a known GCR account acting after its
  baseline (a fill, its own ledger row, or a signed L1 action from the
  explorer; GCR's frontend logins show only there), or any other watched
  address appearing.
- **Bridge2 deposits:** read from the provenance pool, because a deposit
  credits whatever ACCOUNT it names.
- **Sharers:** new quiet senders to GCR's deposit addresses that hold an HL
  account. Etherscan reads tokens and native ETH; the first reading is a
  baseline.

The last three page HIGH, each once (CRITICAL in ruled mode, above). **Two of its halves were dead
until 2026-12-12.** The Blockscout bridge read answered 403 from 2026-10-06.
The alert subject carried no severity token, so a hit would never have
routed. Watch out for two traps the tests pin: matching on shared exchange
infrastructure, and reading inbound airdrop spam as activity (`0x398d2824...`
looks live and is not).

Live: net-short bias CONSISTENT (54/56), liquidation distance UNTESTABLE (closest
22%, the isolated `xyz:XYZ100` index long), broad short basket CONSISTENT (54
markets), small-cap shorts UNTESTABLE, round numbers CONSISTENT but weak. Nothing
contradicts — but only one check can, so read `falsifiability`, not the tally.

His method, in his own words (img388): *"the key was to focus on pair trading,
and to stay delta neutral to net short on the general market, while being able to
pick the winners."* The target is net short 54 of 56 with a two-sided equity pair
book — long SP500 and XYZ100 against short MU and SKHX, two memory-chip
competitors. A real structural rhyme, and still only evidence.

The corpus spans FOUR platforms: Twitter, Discord (`#alpha-discussions`,
`#the-big-short`), Telegram, and a BetFair slip — he traded political prediction
markets full time for years before crypto (img185, img186), and was still trading
Supreme Court and French-election markets in 2022.

## Not detection

`profile_builder.py` ingests research documents into `trader_profile.json`, which
nothing in `src/`, `scripts/` or the dashboard reads. It is a human-facing
artifact, not part of any vector — do not wire it into scoring on the assumption
that it is.

## Operating facts

- **Every connected wallet is on one page (2026-12-09).** `src/connected.py`
  and `scripts/build_connected.py` (trace.yml, after the casebook; the only
  writer of `data/connected/`) feed the dashboard's Connected page and the
  phone's list of his accounts. They list every wallet tied to him on any chain, with
  its evidence, its sources and a link for every explorer. The rows merge
  config, `research/connected_findings.json` (curated and sourced: add
  findings there) and the stores. The hedge table above the list reads live
  balances: an unread balance is shown as unread, never as 0. It is a view: no
  vote, no tier, no alert.
- **One quiet digest a day (2026-10-12).** `scripts/send_digest.py` (watch.yml, first run at or after 07:00 UTC, day remembered in `data/state/digest_sent_day.txt`) sends `src/digest.py`'s one-screen summary at LOW priority through `alerts.send_notice`: his last fill and silence against his own p90, hunt tiers beyond his known wallets, the casebook's top suspects, the execution gate and both ceilings, the tape's sketch count, feeds blind, alert health, data age and what paged in the last 24 h. It bypasses the severity gate on purpose, never buzzes and records nothing in delivery health; `data/digest/latest.json` holds the text. Silence from the phone now means a quiet day, not a dead system.
- **His book reaches the phone (2026-10-14).** Every watch run diffs the
  positions of the target, his known wallets and roster CONFIRMED wallets
  against the stored books and sends one notice (`send_notice`, default
  priority) naming what opened, closed, flipped or resized ≥25%; the Tripwires
  page shows the aggregate book. It is the owner's working signal and bypasses
  the severity gate on purpose, like the digest; it records nothing in
  delivery health.
- **Alerts arrive as GitHub Issues and ntfy, not email.** Brevo SMTP has never
  once delivered (account unactivated). `_github_issue_fallback` in
  `alerts.py`. `send_alert` also delivers through Telegram
  (`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`) and ntfy (`NTFY_TOPIC`) when
  those secrets exist.
- **Only CRITICAL and HIGH are routed anywhere.** Both the instant channels
  and the GitHub fallback gate on `ESCALATING_SEVERITIES`, because the first
  trace run after ntfy went live pushed 24 "Operational Counterparty" notices
  at 3-11% confidence to a phone in one minute, which is how an operator
  learns to swipe the channel away. INFO is still written to disk, still on
  the dashboard and still counted; it just does not buzz. `NTFY_INCLUDE_INFO=1`
  opts back in. **Do not read "an alert fired" as "the operator was told"** —
  ask `_severity_of`.
- **Delivery health is judged on the alerts that were MEANT to arrive, and
  three fields in `data/alerts/latest.json` mean three different things.**
  `healthy`/`consecutive_failures`/`undelivered` count only health-bearing
  alerts (CRITICAL, HIGH, and anything whose severity cannot be parsed — an
  alert we cannot classify is never assumed harmless); `suppressed` counts
  what policy withheld. Before this split, every INFO recorded a delivery
  FAILURE, so on 2026-09-11 the file read `healthy: false` with six failures
  and the dashboard said ALERTING IS DOWN while all three CRITICALs still in
  the record — including the watched wallet touching his world — had arrived
  on ntfy in seconds. A flag pinned false by our own policy cannot report an
  outage, because there is no state left for a real one to change. The stored
  record was reclassified and replayed when this landed.
- **A withheld alert is disposed of, not pending — `_send_with_cooldown`
  returns True for it.** The rule that a failed send consumes no cooldown and
  stays queued is right for a FAILURE and a livelock for an alert policy
  routes nowhere: no cursor was written, `fire_alerts` recorded it
  undelivered, and `select_alerts` re-selects an undelivered wallet
  unconditionally, ahead of every confidence gate. One INFO notice came round
  seven times in five hours, each pass evicting a real row from the 20-entry
  delivery record. Fixing only the cursor leaves it re-alerting every 48h
  forever; both halves go together. A genuine failure keeps every bit of its
  retryability. `fire_alerts` returns `(delivered, undelivered, withheld)` and
  counts withheld apart from delivered, because "never say sent for a send
  that did not happen" applies here too.
- **A stalled frontier now alerts, because the last one did not.** Discovery is
  the only vector that reaches an address nobody has seen; every other vector
  starts from something already known. When it died for two days the graph kept
  rebuilding from known edges and nothing looked different, so the failure
  presented as an absence of discoveries — indistinguishable from there being
  nothing to discover. `alert_discovery_stalled` fires **HIGH** (not CRITICAL:
  CRITICAL means something about HIM, this is a capability of OURS) when no run
  has expanded a wallet in `transfer_graph.STALL_HOURS` = 12h, cooled down to
  once a day. Replayed against the real outage it would have fired at
  **2026-09-10 06:56 UTC** instead of nobody noticing until the 11th.
  **Liveness is keyed on wallets expanded, never on status** — `ok` requires the
  frontier to fully drain, which a graph with more work than budget never does,
  so the healthy steady state is `partial` and a status-keyed check would report
  a permanent stall on a perfectly healthy walk. `last_successful` is kept only
  for the dashboard's "last complete pass" line.
- **Blockscout reads ethereum and optimism with no key; arbitrum, base and polygon
  answer 403 to every client (Cloudflare, measured 2026-12-08); his Base wallets
  are read through SQD instead (`check_base.py`, 2026-12-11).** Activity
  readings there fall back to batched public RPC (a contract's nonce never
  reads quiet), transfer reads there are refused like a plan
  (`ReaderRefused`), and feed health calls the graph blind when half its
  activity readings fail (naming them, `failed_sample`). **Even where it
  answers, eth.blockscout refuses some addresses' own page (500 on every
  request, contracts among them, 2026-12-11)**: their counters still answer,
  so the reading is those counts plus the bytecode over public RPC
  (`CODE_RPC`), never a guessed flag. BSC and HyperEVM, which had no reader,
  are read over RPC; a chain nothing can read spends no lookup and is no
  failure. Where Blockscout answers, it gives
  address counters and labels (`chain/activity.py`), decoded transaction
  inputs (`chain/bridges.py`). The Hyperliquid explorer
  (`rpc.hyperliquid.xyz/explorer`, `userDetails`) returns the last 300
  actions with payloads and cannot be paged. `vaultSummaries` answered `[]`;
  vault leadership comes from `webData2.leadingVaults`.
- **A conflicted data push used to throw the run's reading away.** Every
  committing workflow retried a failed push with `git pull --rebase`, which
  cannot settle a content conflict: the bare form left the tree mid-rebase so
  each later retry failed for the wrong reason, and the `|| git rebase --abort`
  form met the same deterministic conflict again. The run then opened a failure
  issue having lost what it read (measured: run 34630235534, 2026-09-11, three
  `data/*/latest.json` files). All seven now rebase with **`-X theirs`** — in a
  rebase that means the commit being replayed, i.e. this run's newer reading —
  which keeps our files and leaves untouched every file only the other side
  changed. **And `-X no-renames` (2026-11-13):** two runs pruning the same
  expired alert shard read as a rename, and a rename/delete conflict is one
  `-X theirs` cannot settle — an hour's trace reading was dropped to it. Verified both ways against a simulated race before it was pushed.
- **A STEP timeout is survivable; a JOB timeout is not (2026-09-12).** Run
  34673026019 died on trace.yml's 15-minute job ceiling with
  `transfer_graph.py` stuck at **699s having printed nothing at all** — so it
  was inside an external call, not working. A cancelled job skips every
  remaining step, **including `if: always()` ones**, so the finished
  Circle-pool read, the withdrawal pairing, the frontier, the roster and the
  accounting were all discarded. A STEP timeout instead fails only that step
  and the run carries on. So every step making unbounded external calls now
  carries `timeout-minutes` at roughly 3x its observed duration (measured over
  the last eight successful runs: totals **347-534s**, graph **64-202s**), the
  job ceiling is a 20-minute backstop rather than the primary limit, and every
  committing workflow's push step is `if: always()`. Partial data beats none:
  each writer rewrites its own file whole, so a file not updated this run keeps
  the previous value. `failure()` still opens the failure issue.
  **An internal `time_budget_seconds` cannot cover this** — it is checked
  BETWEEN calls and cannot interrupt one that never returns.
- **A cron in this repo is a wish, not a schedule.** `trace.yml` asks for
  every 30 minutes; measured over its last 73 scheduled runs (2026-09-01 to
  2026-09-11) GitHub actually started it a **median of 198 minutes apart,
  never under 99, up to 337**. Scheduled events on free shared runners are
  best-effort and get dropped under load, and this repo had seven workflows
  competing for them. That is a five-hour blind spot in the one thing the
  project exists to catch. Two mitigations are in: `watch.yml` is a small,
  fast, single-purpose job (a small job is dropped less often), and
  **`workflow_dispatch` is not best-effort** — anything outside GitHub that
  can make one API call drives a run immediately. Do not quote the cron
  interval as the cadence; quote the measurement.
- **The Google Apps Script relay is built but was not installed (checked
  2026-09-28); the Schedule Keeper below dispatches without it.**
  The operator has no always-on machine, so real-time websocket streaming is
  SCRAPPED. `scripts/apps_script/ezekiel_relay.gs` runs free on Google's
  servers every 5 minutes: it dispatches the workflows exactly as the PC
  dispatcher does (never into a queued run or the busy `data-commit` group,
  and never two into one group in the same tick),
  and it is a fast tripwire — the explorer for the config wallets, an urgent
  ntfy within ~5 minutes of a non-trading action reaching outside the cluster
  or handing out control, heightening the watch to 5 minutes for 6 hours after
  one. Routine his-own round trips, staking delegation and shared venues (HLP)
  are not alerted: measured over his history, ~1 alert a month. A multi-sig
  conversion or a multi-sig action names its outside signer or account. Tested under
  Node with Google's globals mocked (`relay.test.mjs`, in CI) and dry-run live
  against GitHub and the explorer, which found two real bugs: the seen-set held
  orders and evicted a real withdrawal (re-alert), and a 60-entry cap was below
  the treasury's 72 non-trading actions. Setup: `scripts/apps_script/SETUP.md`.
- **The Schedule Keeper drives the crons from GitHub itself (2026-09-28).**
  Two heartbeat failures on 2026-09-28 (475-minute-old data) were the alarm
  working: collect ran at 06:58 and next at 15:17 because NOTHING dispatched a
  run from 03:45 to 20:50 — the PC dispatcher below was asleep and the Apps
  Script relay was never installed. `keeper.yml` + `scripts/keep_schedule.py`
  run the same rules (intervals pinned equal to the PS1 so they never double
  up) as a job that ticks for an hour and then **dispatches itself** in an
  `always()` step; an hourly cron restarts a broken chain.
  **Do not make it event-driven.** The first version woke on `workflow_run`
  and died after one link: a run STARTED by `GITHUB_TOKEN` raises no
  `workflow_run` on completion (measured: watch dispatched 21:13, finished,
  nothing followed). `workflow_dispatch` is the one event `GITHUB_TOKEN` may
  trigger, which is why the chain is keeper → keeper. The same fact means the
  heartbeat's `workflow_run` trigger does not fire after keeper-dispatched
  runs; its own cron and the collector's inline freshness check cover it.
  `cancel-in-progress` stays **false** or the successor cancels its creator.
  Verified live: one keeper run dispatched collect 21:34, watch 21:36 and trace
  21:41 (after collect left `data-commit`) with no PC involved.
  **A run GitHub never started (a ghost) or started and lost is not busy**
  (2026-12-08: a tape run sat `in_progress` 14 hours past a 40-minute
  ceiling, refused cancel and force-cancel, and silenced tape): a run whose
  running job began more than its workflow's job ceiling + 30 min ago is
  passed over, the ceiling read from the workflow file (`job_ceiling_minutes`).
- **A local dispatcher drives the crons while the operator's PC is on.**
  `scripts/dispatch_workflows.ps1` (Windows Task Scheduler, every 5 minutes)
  dispatches `watch.yml` (10 min), `collect.yml` (15 min) and `trace.yml`
  (30 min) when the newest run is complete and older than its interval; a
  cron-started run counts. It skips a workflow whose concurrency group is busy
  (a group holds one pending run, and a second arrival evicts it) and sends at
  most one workflow per group per tick, the most overdue first. `-DryRun` logs
  the decisions without dispatching. Splitting `data-commit` is deliberately not
  done without a proven single-writer map. Install only with the script's
  `-Install` switch: a plain `schtasks` registration stops on battery, and
  `-Install` sets the battery, wake, 10-minute time-limit and `IgnoreNew`
  settings that keep it alive. It runs hidden through `wscript.exe //nologo
  scripts\dispatch_hidden.vbs`, which waits on PowerShell so the time limit
  still applies; "run whether logged on or not" is an S4U logon with no network
  access, so `gh` would fail silently. Log at `%LOCALAPPDATA%\Ezekiel\dispatch.log`;
  check its newest line, never the task's `Status`. Remove with
  `schtasks /Delete /F /TN "Ezekiel workflow dispatcher"`.
- **`watch.yml` has its OWN concurrency group, and `check_watchlist.py` /
  `check_hyperevm.py` have exactly ONE writer (2026-09-12).** They used to run
  in `trace.yml` as well, while both workflows shared the `data-commit` group.
  A group holds only one PENDING run, so the watch queued behind the long trace
  job and a dispatch was dropped when the next arrived — measured on run
  34658275747, cancelled after 90 seconds. A swallowed dispatch on the fastest
  tripwire in the project is the stalled-frontier failure again: an absence
  that looks like nothing happening. The group was really protecting two jobs
  writing the same files, so that is fixed at the source instead — the two
  steps were removed from `trace.yml`, which bought no freshness anyway
  (watch.yml runs every ~11 minutes against trace's measured median of 198).
  **Do not re-add them.** A second writer here is not a duplicate but a
  lost-update bug: `watchlist.changes()` diffs against the STORED previous
  reading, so a record discarded by a concurrent write can skip the very
  transition the watch exists to report. The remaining shared file is
  `data/alerts/latest.json`, which every workflow appends to and which the
  push step's `-X theirs` rebase settles.
- **Delivery health is SHARDED per run, and `latest.json` is only a cache
  (2026-09-12).** `_record_delivery` was a read-modify-write on one shared
  file, safe only while the shared concurrency group meant no two committing
  workflows overlapped. Giving `watch.yml` its own group ended that, and
  `-X theirs` takes the pushing run's file WHOLE — so two runs computing
  counters from the same base would erase one another: run A records a failed
  CRITICAL (`healthy: false`), run B records a suppressed INFO from the same
  base (`healthy: true`), B pushes second and A's failure is gone. That is the
  outage this file exists to make visible, so the rebase settling the CONFLICT
  was never the same thing as settling the LOST UPDATE.
  Now each run appends to `data/alerts/runs/<run id>.json` — two runs can never
  collide on distinct filenames — and `derive_health` recomputes
  `latest.json` from every shard on each write. Every field is a pure function
  of the events, which is the property that matters: **a rollup discarded by a
  rebase costs nothing, because the shards it was built from all survive and
  the next write rebuilds it.** Verified against the real production file in a
  sandbox: all four counters came out identical (`healthy: true`, 0, 0,
  `suppressed: 8`) and the field shape is unchanged, so the dashboard and the
  69 existing alert tests needed no edit. Two things to know: `suppressed` now
  counts the 30-day retention window rather than all time (the shards are the
  only record and they are pruned, bounded also at 400 files), and migration is
  automatic and once-only — keyed on no shards existing yet, NOT on
  `legacy.json` being absent, because `latest.json` is derived after the first
  shard write and re-migrating it would fold every event in twice.
- **The owner reviews wallets on an iPhone app (2026-09-22; one page since
  2026-12-11).** `https://jayesh137.github.io/Ezekiel/review` is a read-only
  PWA inside the dashboard (Add to Home Screen), described in
  `dashboard/ARCHITECTURE.md`. **It is a list of wallets and why, and stays
  that way (the owner's call):** his Hyperliquid accounts (the `his_hl` group
  of `data/connected/latest.json`, from config), then the ten most likely
  candidates (`data/casebook/latest.json`), each with its reason. Every
  address links to its Hypurrscan wallet page through `addressUrl()`. A new
  vector reaches the phone only as a candidate and its reason, never as its
  own card; the close watch, tripwires, hedges, Base and X stay on the
  desktop dashboard. **Renaming a casebook or connected field it reads (§8 of
  that file) breaks the phone silently**, so check that list before changing
  either writer. Nothing on the phone feeds the pipeline.
- **`NTFY_TOPIC` is configured and delivering.** Verified 2026-09-11: a
  collector run's silence and account-drop alerts arrived on the topic within
  seconds while email failed as usual, as did every CRITICAL that day.
  Telegram is still unset.
- Free tiers only. Etherscan free does not serve account endpoints for
  **base, bsc, optimism** — those chains are unreadable, not empty. They say so
  in the response ("Free API access is not supported for this chain"), and that
  is a **permanent coverage gap, not a failed read**. The two are now separate
  buckets everywhere: `unsupported_sources` (never retried, always reported) and
  `degraded_sources` (blindness we re-read out of). **Merging them cost two days
  of discovery**: `expand_frontier` deferred every frontier wallet over three
  chains no retry can reach, so from 2026-09-09 18:56 to 2026-09-11 every run
  reported `failed` with 0 wallets explored and 0 new edges, throwing away the
  arbitrum, ethereum and polygon reads it had just completed. `0xf078969e…` sat
  at the head of that queue the whole time. One rule decides which bucket —
  `chain.collect.unreadability` — because the per-wallet sweep and the run
  summary both record it and must never disagree.
  **If the Etherscan plan is ever upgraded**, clear `expanded_ledger` in
  `data/transfer_graph/latest.json`: wallets marked explored were explored on
  the chains we could read at the time, and nothing re-walks them by itself.
- **HyperEVM WAS readable through the Etherscan key, at `chainid=999`, until
  Etherscan dropped it from the free plan on 2026-12-01; SQD's portal reads
  it now (Circle flows and funding provenance, above).** Measured 2026-09-11: `status: "1"`, real rows. What is unreconstructable is
  the PUBLIC RPC, which caps `eth_getLogs` at 1000 blocks against ~1s blocks.
  The surveyed answer for the cluster is **nothing**: the target has 8 ERC-20
  transfers there, all inbound airdrop spam, 0 native and 0 internal
  transactions, and has never sent anything; the treasury has 3, the same
  shape. No USDC at either address — which was correct, and was read as a
  mystery for two days because the sends to `0x2000…0000` were assumed to be
  HyperEVM transfers. They were Circle withdrawals to Arbitrum (see below).
- **The $30,000,000 to `0x2000…0000` is RESOLVED (2026-09-12), and the
  premise behind two days of searching was wrong.** A spot `send` to the USDC
  system address is not a transfer to HyperEVM. It is the ledger's only trace
  of **`sendToEvmWithData`** — Hyperliquid's native Circle/CCTP withdrawal —
  whose explorer payload carries `destinationRecipient` and a
  `destinationChainId` that is a **Circle domain** (3 = Arbitrum, 6 = Base,
  5 = Solana, 19 = HyperEVM), not an EVM chain id. All six sends minted at
  **his own Arbitrum address within the same minute**, from the zero address,
  for the amount less Circle's $0.20; the substrate held every mint the whole
  time and nothing joined the two sides. Read it as a lesson about the
  vocabulary: `0x2000…0000` is the *system* address, and what the system does
  with the money depends on the action, which only the explorer shows.
  What the route means for the mission is worse than a lost $30M: the action
  can name **any recipient on ~14 chains**, `withdraw3` pairing never saw it,
  `hl_actions` stored it with `destination: None`, and the explorer's
  300-action window rolls a payload out within a day (295 orders on
  2026-09-06 alone). Built the same day: the parser and CRITICAL alert, the
  mint pairing with a HIGH alert for one nobody can name, the watch counting
  it as a withdrawal destination, and unpaired Circle withdrawals as
  correlator exits. The HyperEVM nonce tripwire stays — as a tripwire on the
  one chain he can reach without L1, not as the answer to this question.
- **The inbound half of the same route was the correlator's blind spot.** A
  Circle deposit into Hyperliquid never touches the Arbitrum bridge: it is
  minted on HyperEVM to USDC's linked contract `0x6b9e7731…` and forwarded on
  HyperCore by that contract's own account, so it arrives as a spot `send`
  FROM the forwarder — the exact shape of his own 18 deposits ($66.46M).
  The forwarder's `userNonFundingLedgerUpdates` is therefore a complete feed
  of every Circle deposit into every account (measured: ~4,400 sends a day,
  2,000-row pages, ascending, `endTime` honoured, `[]` past the present, and
  rate-limited by page weight — hence paced and incremental). A fresh wallet
  funded from a CEX on Ethereum or Base and deposited through Circle enters
  the candidate pool through `cctp_feed.py` and nowhere else. **Never read
  this feed through `utils.hl_post`**: it returns `[]` on failure, and to a
  cursor walker an empty page means "reached the present".
- Tests must stay network-free and must never write to real `data/`.
- Verify before claiming: run it, read the output, report what it actually says.
