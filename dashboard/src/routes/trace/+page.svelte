<script>
	// Hyperliquid's edge, from both sides (src/boundary, spec
	// docs/superpowers/specs/2026-10-06-boundary-trace-design.md): who paid one of
	// his addresses, and where every large new account's money came from.
	import { onMount } from 'svelte';
	import { fetchTrace, traceFindings, perimeterRows, provenanceRows, formatUSD, shortAddr } from '$lib/api.js';
	import Addr from '$lib/Addr.svelte';
	import Funding from './Funding.svelte';
	import { counterpartyReview, examplePaths, transferLink } from '$lib/funding.js';

	let data = null;
	let loading = true;

	onMount(async () => {
		data = await fetchTrace();
		loading = false;
	});

	const checks = {
		direct: 'All direct payments', disputed: 'Payment disputed', unsupported: 'Check unavailable',
		pending: 'Receipts pending', unavailable: 'Read failed'
	};
	const SEV_BADGE = { CRITICAL: 'badge-red', HIGH: 'badge-yellow' };
	const VERDICT_BADGE = {
		touches_his_world: 'badge-red', same_exchange: 'badge-yellow',
		exchange: 'badge-grey', unresolved: 'badge-grey', unrelated: 'badge-grey'
	};

	$: findings = data ? traceFindings(data.boundary, data.provenance).slice(0, 60) : [];
	$: alerting = findings.filter((f) => f.alerted).length;
	$: provenanceCounts = data?.provenance?.counts;
	$: members = data ? perimeterRows(data.perimeter) : [];
	$: recent = data ? provenanceRows(data.provenance).slice(0, 40) : [];
	$: stops = (data?.engine?.boundaries || []).slice(0, 20);
	$: paths = examplePaths(data?.engine);
	$: review = counterpartyReview(data?.engine?.counterparty_review);
	$: verdicts = Object.entries(data?.provenance?.counts?.verdicts || {});
	$: roles = Object.entries(data?.perimeter?.counts || {});

	function when(ts) {
		return ts ? new Date(ts * 1000).toLocaleString('en-GB', { hour12: false }) : '—';
	}

	function iso(s) {
		const t = Date.parse(s);
		return Number.isNaN(t) ? '—' : new Date(t).toLocaleString('en-GB', { hour12: false });
	}
</script>

<svelte:head><title>Trace · Ezekiel</title></svelte:head>

<h1>Trace</h1>
<p class="lede">
	Explore observed payments, possible funding paths and where coverage ends.
	A payment between wallets does not establish shared ownership.
</p>

{#if loading}
	<p class="text-muted">Loading…</p>
{:else}
	<Funding doc={data.rotations} />

	{#if review.disabled}
		<section class="card">
			<h2>Recurring counterparties</h2>
			<p class="text-muted">This search was disabled. Check the token registry before interpreting the report.</p>
		</section>
	{:else if data.engine?.counterparty_review}
		{@const coverage = data.engine.counterparty_review.coverage}
		<section class="card counterparties">
			<h2>Recurring counterparties <span class="badge badge-grey">Review only</span></h2>
			<p class="text-muted">
				{coverage?.payments ?? 0} qualifying payments · {coverage?.reciprocal_peers ?? 0} recurring counterparties ·
				{review.rows.length} of {(coverage?.candidates ?? review.rows.length) + (coverage?.inquiries ?? 0)} shown · {iso(data.engine.computed_at)}
			</p>
			{#if review.invalid || data.engine.errors?.length}
				<p class="badge badge-yellow">Incomplete report · some evidence could be missing</p>
			{/if}
			{#if review.rows.length}
				<p>These wallets share payment relationships. A broker, lender or treasury could serve several customers. The source of the funds and ownership of each wallet remain open questions.</p>
			{/if}
			{#each review.rows as row}
				<details>
					<summary>
						<span class="mono">{shortAddr(row.wallet)}</span> · {row.label} · {row.chain}
						<span class="badge {row.check === 'disputed' ? 'badge-red' : 'badge-grey'}">{checks[row.check]}</span>
						{#if row.inquiry}<span class="badge badge-grey">Inquiry</span>{/if}
						{#if row.conflicts.length}<span class="badge badge-red">High activity · follow-up blocked</span>
						{:else if row.unmeasured.length}<span class="badge badge-yellow">Activity unknown</span>
						{:else if row.needs_refresh.length}<span class="badge badge-yellow">Stale activity</span>{/if}
					</summary>
					<div class="parties">
						<span>Candidate <Addr address={row.wallet} /></span>
						{#if row.peers.length}<span>{row.peers.length === 1 ? 'Counterparty' : 'Counterparties'}
							{#each row.peers as peer, i}{i ? ', ' : ''}<Addr address={peer} />{/each}
						</span>{/if}
						<span>{row.anchors.length === 1 ? 'Tracked wallet' : 'Tracked wallets'}
							{#each row.anchors as anchor, i}{i ? ', ' : ''}<Addr address={anchor} />{/each}
						</span>
					</div>
					{#if row.reasons.length > 1}
						<ul>
							{#each row.reasons as reason}
								<li>{when(reason.ts)} · {reason.label}</li>
							{/each}
						</ul>
					{/if}
					<p class="text-muted">The earliest supporting pattern was complete at {when(row.first_match_ts)} (local time).
						Data may have arrived later.
						{#if row.conflicts.length}
							{#each row.conflicts as conflict}
								{@const link = transferLink(row.chain, conflict.tx_hash)}
								<Addr address={conflict.address} /> already had a sender nonce of {conflict.sender_nonce.toLocaleString('en-GB')}.
								{#if link}<a href={link.href} target="_blank" rel="noopener noreferrer">Check transaction</a>{/if}
							{/each}
						{:else if row.needs_refresh.length}Refresh activity for {#each row.needs_refresh as w, i}{i ? ', ' : ''}<Addr address={w} />{/each} before follow-up.{/if}
					</p>
					<ol>
						{#each row.evidence as e}
							<li>
								{when(e.ts)} · <Addr address={e.src} /> → <Addr address={e.dst} />
								· {e.amount.toLocaleString('en-GB', { maximumFractionDigits: 12 })} {e.asset}
								{#if e.link}<a href={e.link.href} target="_blank" rel="noopener noreferrer">{e.link.label}</a>{/if}
								{#if e.receipt?.status === 'direct' && e.receipt.kind === 'native'}
									· Direct ETH transfer · transaction {e.receipt.transaction_index}
								{:else if e.receipt?.status === 'direct'}
									· Direct call · log {e.receipt.log_index}
								{:else if e.receipt}
									· {e.receipt.reason || checks[e.receipt.status] || 'Unchecked'}
								{/if}
								<div class="mono text-muted">{e.tx_hash}</div>
							</li>
						{/each}
					</ol>
				</details>
			{:else}
				{#if !review.invalid}<p class="text-muted">No qualifying leads in the available records.</p>{/if}
			{/each}
		</section>
	{/if}

	{#if data.engine?.forwarding_review?.length}
		<section class="card paths sweeps">
			<h2>Repeated forwarding on HyperCore</h2>
			<p class="text-muted">Matched token quantities passed to a single destination. A broker, exchange or personal relay could explain this pattern. Tracing stops here. These rows carry no vote.</p>
			{#each data.engine.forwarding_review as f}
				<details>
					<summary>
						<Addr address={f.address} /> · {f.matched} pairs · {formatUSD(f.matched_usd)} received
						{#if f.partial} · last read incomplete{/if}
					</summary>
					<p>Forwarded to <Addr address={f.destination} /> · {f.unmatched_usd} USDC unmatched · checked {iso(f.read_at)}</p>
					{#if f.matched > f.examples.length}
						<p class="text-muted">Showing the latest {f.examples.length} pairs.</p>
					{/if}
					<ol>
						{#each f.examples as pair}
							{@const paid = transferLink('hyperliquid', pair.payment)}
							{@const swept = transferLink('hyperliquid', pair.forward)}
							<li>
								<div>{pair.quantity} {pair.asset} from <Addr address={pair.sender} /></div>
								{when(pair.received_ms / 1000)} · {((pair.forwarded_ms - pair.received_ms) / 1000).toFixed(1)}s to forward
								<div>
									{#if paid}<a href={paid.href} target="_blank" rel="noopener noreferrer">Payment</a>{/if}
									{#if swept} · <a href={swept.href} target="_blank" rel="noopener noreferrer">Onward transfer</a>{/if}
								</div>
							</li>
						{/each}
					</ol>
					{#each f.unmatched_refs as hash}
						{@const proof = transferLink('hyperliquid', hash)}
						{#if proof}<a href={proof.href} target="_blank" rel="noopener noreferrer">Unmatched receipt · {hash.slice(0, 12)}…</a>{/if}
					{/each}
				</details>
			{/each}
		</section>
	{/if}

	{#if data.engine?.flow_model}
		<section class="card paths">
			<h2>Estimated transfer paths</h2>
			<p class="text-muted">
				Each amount is the estimated value along one path, shown in payment order.
				Paths may overlap. Missing transfers or existing balances can change the estimate.
			</p>
			<p class="text-muted">{data.engine.flow_coverage?.unmeasured_stops ?? '—'} unclassified stops · {data.engine.errors?.length ?? 0} reported read errors</p>
			{#each paths as path}
				<details>
					<summary>{path.direction} · {formatUSD(path.amount)} · {path.hops.length} {path.hops.length === 1 ? 'transfer' : 'transfers'}</summary>
					<ol>
						{#each path.hops as hop}
							{@const link = transferLink(hop.chain, hop.tx_hash)}
							<li>
								{when(hop.ts ?? (hop.time_ms / 1000))}
								<Addr address={hop.src} /> → <Addr address={hop.dst} />
								· {hop.asset || 'Asset unknown'} · {formatUSD(hop.amount_usd)}
								{#if link}<a href={link.href} target="_blank" rel="noopener noreferrer">{link.label}</a>
								{:else}{hop.chain}{/if}
								<div class="mono text-muted">{hop.id || hop.tx_hash}</div>
							</li>
						{/each}
					</ol>
				</details>
			{:else}
				<p>No qualifying paths in this report.</p>
			{/each}
		</section>
	{/if}

	<section class="card">
		<h2>Feeds</h2>
		<table>
			<tbody>
				<tr>
					<td>Bridge2 withdrawals read to block</td>
					<td class="mono">{data.boundary?.withdrawal_cursor ?? '—'}</td>
					<td>{data.boundary ? data.boundary.read_error || 'ok' : 'missing'}</td>
					<td>{iso(data.boundary?.computed_at)}</td>
				</tr>
				<tr>
					<td>Bridge2 deposits read to block</td>
					<td class="mono">{data.provenance?.deposit_cursor ?? '—'}</td>
					<td>{data.provenance ? data.provenance.read_error || 'ok' : 'missing'}</td>
					<td>{iso(data.provenance?.computed_at)}</td>
				</tr>
				<tr>
					<td>Accounts traced back</td>
					<td>{provenanceCounts?.current ?? provenanceCounts?.accounts_cached ?? '—'}</td>
					<td colspan="2">{verdicts.map(([k, v]) => `${k.replaceAll('_', ' ')} ${v}`).join(' · ') || '—'}</td>
				</tr>
				{#if provenanceCounts?.current != null}
					<tr>
						<td>Funding coverage</td>
						<td>{provenanceCounts.partial ?? 0} partial</td>
						<td colspan="2">{provenanceCounts.legacy_pending ?? 0} older results excluded · {provenanceCounts.context_only ?? 0} contacts kept for context</td>
					</tr>
				{/if}
				<tr>
					<td>His world</td>
					<td>{members.length} addresses</td>
					<td colspan="2">{roles.map(([k, v]) => `${k} ${v}`).join(' · ') || '—'}</td>
				</tr>
			</tbody>
		</table>
	</section>

	<section class="card provenance">
		<h2>
			Findings
			{#if alerting}
				<span class="badge badge-red">{alerting} alerted</span>
			{:else}
				<span class="badge badge-grey">No delivery recorded for these findings</span>
			{/if}
		</h2>
		{#if findings.length}
			<table>
				<thead>
					<tr><th>When</th><th>Severity</th><th>What</th><th>Account</th><th>His side</th><th>Amount</th><th>Route</th></tr>
				</thead>
				<tbody>
					{#each findings as f}
						<tr>
							<td data-label="When">{when(f.ts)}{#if f.retro} <span class="text-muted">(history)</span>{/if}</td>
							<td data-label="Severity">
								{#if f.severity}<span class="badge {SEV_BADGE[f.severity]}">{f.severity}</span>
								{:else}<span class="text-muted">recorded</span>{/if}
							</td>
							<td data-label="Evidence">
								{f.label}{#if f.hop} · hop {f.hop}{/if}
								{#if f.partial}<span class="text-muted"> · partial coverage</span>{/if}
								{#if f.alerted}<span class="text-muted"> · alerted</span>{/if}
								{#if f.entryRef || f.sourceRefs?.length}
									<details>
										<summary>Evidence</summary>
										{#if f.sourceRefs?.length}
											<div>{f.sourceChain || 'Source'} · {when(f.sourceTs)}</div>
											{#each f.sourceRefs as ref}
												{@const link = transferLink(f.refChain, ref)}
												<div class="mono">
													{#if link}<a href={link.href} target="_blank" rel="noopener noreferrer">{link.label} · {ref}</a>
													{:else}{ref}{/if}
												</div>
											{/each}
										{/if}
										{#if f.entryRef}
											{@const credit = transferLink('hyperliquid', f.entryRef)}
											<div>Hyperliquid credit</div>
											<div class="mono">
												{#if credit}<a href={credit.href} target="_blank" rel="noopener noreferrer">{f.entryRef}</a>
												{:else}{f.entryRef}{/if}
											</div>
										{/if}
									</details>
								{/if}
							</td>
							<td data-label="Account"><Addr address={f.account} /></td>
							<td data-label="Source"><Addr address={f.other} /> <span class="text-muted">{f.role || ''}</span></td>
							<td data-label="Amount">
								{#if f.sourceUsd != null}
									<div>{formatUSD(f.sourceUsd)} observed</div>
									<div class="text-muted">{f.usd == null ? 'Unpriced credit' : formatUSD(f.usd) + ' credit'}</div>
								{:else}{f.usd == null ? 'unpriced' : formatUSD(f.usd)}{/if}
							</td>
							<td data-label="Route">{f.route || '—'}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		{:else}
			<p class="text-muted">No boundary or provenance findings in the available reports.</p>
		{/if}
	</section>

	<section class="card histories">
		<h2>Recent funding histories</h2>
		<p class="text-muted">Shared services, gas and other contextual contacts carry no ownership vote.</p>
		{#if recent.length}
			<table>
				<thead>
					<tr><th>Account</th><th>Verdict</th><th>Why traced</th><th>Routes</th><th>Entered</th><th>First sources</th></tr>
				</thead>
				<tbody>
					{#each recent as r}
						<tr>
							<td data-label="Account"><Addr address={r.account} /></td>
							<td data-label="Finding"><span class="badge {VERDICT_BADGE[r.verdict] || 'badge-grey'}">{r.verdictLabel}</span>
								{#if r.partial}<div class="text-muted">Partial coverage</div>{/if}
							</td>
							<td data-label="Why traced">{r.reason || '—'}</td>
							<td data-label="Routes">{r.routes.join(', ') || '—'}</td>
							<td data-label="Entered">{formatUSD(r.usd)}</td>
							<td data-label="Contacts">
								{#each r.hop1 as s}
									<div><Addr address={s.address} /> <span class="text-muted">{s.class}{s.role ? ' · ' + s.role : ''}{s.context_only ? ' · context only' : ''}</span></div>
								{/each}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		{:else}
			<p class="text-muted">No account traced back yet.</p>
		{/if}
	</section>

	<section class="card">
		<h2>His world</h2>
		<table>
			<thead><tr><th>Address</th><th>Role</th><th>Why</th><th>On Hyperliquid</th></tr></thead>
			<tbody>
				{#each members as m}
					<tr>
						<td><Addr address={m.address} /></td>
						<td>{m.role}</td>
						<td>{m.why}</td>
						<td>{m.active == null ? 'not read' : m.active ? 'active' : 'no'}</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</section>

	<section class="card">
		<h2>Where tracing stops</h2>
		<p class="text-muted">Funds reached these addresses. Shared services can handle payments for many customers, and later destinations remain unknown.</p>
		<table>
			<thead><tr><th>Address</th><th>Class</th><th>Estimated inflow</th></tr></thead>
			<tbody>
				{#each stops as s}
					<tr><td><Addr address={s.address} /></td><td>{s.class}</td><td>{formatUSD(s.in_usd)}</td></tr>
				{/each}
			</tbody>
		</table>
	</section>

	<section class="card">
		<h2>Historical checks · 6 October 2026</h2>
		<ul>
			<li>The original three-wallet search found 16 Hyperliquid accounts among 412 large counterparties. Checking only perpetual margin missed trading activity.</li>
			<li>The 146 Bridge2 payouts to the target and four to the treasury matched their own withdrawals.</li>
			<li>The Unit check found no operations for the addresses checked at the time. Later enrollments need a separate review.</li>
		</ul>
	</section>
{/if}

<style>
	.card { min-width: 0; overflow-x: auto; }
	@media (max-width: 760px) {
		:is(.provenance, .histories) :is(table, tbody, tr, td) { display: block; min-width: 0; }
		:is(.provenance, .histories) thead {
			position: absolute;
			clip-path: inset(50%);
			width: 1px;
			height: 1px;
			overflow: hidden;
		}
		:is(.provenance, .histories) td {
			border: 0;
			padding: .28rem 0 .28rem 5.5rem;
			position: relative;
			overflow-wrap: anywhere;
		}
		:is(.provenance, .histories) td::before {
			content: attr(data-label);
			position: absolute; left: 0; top: .39rem;
			font-size: .7rem; letter-spacing: .04em;
			text-transform: uppercase; color: var(--text-muted);
		}
		:is(.provenance, .histories) tr + tr { margin-top: 1rem; padding-top: 1rem; border-top: 1px solid var(--border); }
	}
	.provenance summary { cursor: pointer; }
	.provenance details { margin-top: .35rem; max-width: 26rem; }
	.provenance .mono { white-space: normal; overflow-wrap: anywhere; font-size: .8rem; margin: .2rem 0; }
	.paths, .counterparties { overflow-wrap: anywhere; font-size: .89rem; }
	.paths summary, .counterparties summary { cursor: pointer; padding: .45rem 0; }
	.paths li, .counterparties li { margin: .55rem 0; }
	.paths .mono, .counterparties .mono { font-size: .8rem; }
	.counterparties details + details { border-top: 1px solid var(--border); }
	.counterparties .badge { margin: .2rem .25rem; }
	.parties { display: flex; flex-wrap: wrap; gap: .15rem 1rem; margin: .4rem 0; }
</style>
