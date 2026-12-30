<script>
	import Addr from '$lib/Addr.svelte';
	import { explorerTx, formatUSD, shortAddr } from '$lib/api.js';
	import { bridgeTimeline, fundingReview, fundingTimeline } from '$lib/funding.js';

	export let doc;
	const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 6 });
	const units = (n) => Number.isFinite(n) ? number.format(n) : '—';
	const utc = (s) => s > 0 && Number.isFinite(new Date(s * 1000).getTime())
		? new Date(s * 1000).toISOString().slice(0, 19).replace('T', ' ') : '—';
	const list = (values) => Array.isArray(values) ? values : [];
	$: state = fundingReview(doc);
	$: coverage = doc?.coverage || {};
	$: overlap = coverage.deposit_overlap;
	$: history = coverage.bridge_history;
	$: groups = [
		{ label: 'Review', items: state.review },
		{ label: 'Historical bridge payments', items: state.bridges, bridge: true },
		{ label: 'Competing explanations', items: state.ambiguous },
		{ label: 'Unlinked pairs', items: state.unlinked, research: true },
		{ label: 'Unlinked payments', items: state.relays, relay: true, bridge: true },
		{ label: 'Previous findings awaiting new evidence', items: state.retained, retained: true }
	];
</script>

<section class="card funding">
	<h2>Funding review <span class="badge {state.status === 'fresh' ? 'badge-green' : 'badge-yellow'}">{state.status}</span></h2>
	{#if state.status === 'missing' || state.status === 'invalid'}
		<p>Funding coverage is unavailable. Check the trace job and its latest report.</p>
	{:else}
		<p class="text-muted">
			{coverage.indexed ?? '—'} of {coverage.configured ?? '—'} anchor ledgers current ·
			{units(coverage.recipients)} depositors · TWAP feed {state.mirror} ·
			{coverage.research_pending ?? 0} peer ledgers queued
		</p>
		<p class="text-muted">Report from {utc(Date.parse(doc.computed_at) / 1000)} UTC. Funding evidence carries no ownership vote.</p>
		{#if overlap?.exits > 0}
			<details>
				<summary>Both deposit feeds span the next hour for {units(overlap.full_hour)} of {units(overlap.exits)} recorded exits</summary>
				<p>These dates reflect the first and last observed credits. Gaps may remain between them.</p>
				{#each Object.entries(overlap.routes ?? {}) as [route, span]}
					<p>{route === 'cctp' ? 'Circle' : 'Bridge2'} · {units(span.events)} credits
						{#if span.first_s && span.last_s} · {utc(span.first_s)} to {utc(span.last_s)} UTC{/if}</p>
				{/each}
			</details>
		{/if}
		{#if history}
			<p class="text-muted">
				Bridge history · {history.complete} of {history.eligible} windows complete ·
				{history.unresolved} unresolved · {history.unavailable} failed · {history.pending} waiting
			</p>
		{/if}
		{#if coverage.venue_relays?.status === 'missing'}
			<p class="text-muted">Reverse payment search needs both the deposit archive and venue history.</p>
		{/if}
		{#if state.issues.length}
			<details>
				<summary>{state.issues.length} coverage warnings</summary>
				<ul>{#each state.issues as issue}<li>{issue}</li>{/each}</ul>
			</details>
		{/if}
		{#if !groups.some((g) => g.items.length)}
			<p>No matches in the available records.</p>
		{/if}
		{#each groups as group}
			{#if group.items.length}
				<h3>{group.label} <span class="text-muted">{group.items.length}</span></h3>
				{#if group.research}
					<p>Two opposing order pairs changed size near a deposit. Neither account has an established link to the trader.</p>
				{:else if group.relay}
					<p>Both addresses appeared on the venue leaderboard. The deposit archive suggests several payments
						before a credit. Even a verified payment can be settlement between independent traders.
						Neither account has an established link to the target.</p>
					{#if coverage.venue_relays?.contested}
						<p class="text-muted">{coverage.venue_relays.contested} other credits withheld because several payers fit.</p>
					{/if}
				{:else if group.retained}
					<p>Missing or conflicting evidence prevented a repeat match. These findings are excluded from current funding reviews.</p>
				{/if}
				{#each group.items as item}
					{@const row = group.relay ? item.path : group.research ? item.funding : item}
					{@const proof = row?.settlement}
					{@const a = group.relay ? item.payer : group.research ? item.peer : item.anchor}
					<details class="entry" class:relay={group.relay}>
						<summary>
							<span class="mono">{shortAddr(a)} {row ? '→' : '·'} {shortAddr(item.wallet)}</span>
							<strong>{formatUSD(row?.deposit_usd ?? item.credit_usd ?? row?.deposit?.amount)}</strong>
							{#if row?.historical}<span class="badge badge-grey">Before anchor enrollment</span>{/if}
							<span class="badge {proof?.status === 'matched' && !group.retained ? 'badge-blue' : 'badge-grey'}">
								{#if group.retained}Unconfirmed since {utc(row.retained_since)} UTC
								{:else if group.relay}{item.label}
								{:else if group.bridge}Ledger credit · {row.credit_status}
								{:else if proof?.recheck_pending}Awaiting route recheck
								{:else if proof?.status === 'matched' && proof.recheck_after}Initial match · recheck scheduled
								{:else if proof?.status === 'matched'}Payments and bridges matched
								{:else if proof?.status === 'partial'}Partial route
								{:else if proof?.status === 'unavailable'}Route check unavailable
								{:else if row}Amount and timing only
								{:else}Orders and deposit only{/if}
							</span>
						</summary>
						<p>{group.relay ? 'Payer under review' : group.research ? 'Peer' : 'Anchor'} <Addr address={a} /> · Recipient <Addr address={item.wallet} /></p>
						{#if group.relay}
							<p>{item.payment_count} reported transfers · {item.via === 'circle' ? 'Circle' : 'Bridge2'} credit {utc(item.credit_ts)} UTC</p>
							<p class="text-muted">Inputs available by {utc(item.available_ts)} UTC.
								{#if item.legacy}The original archive has aggregate amounts only.{/if}
								{#if item.partial}The source history was partial.{/if}
								{#if item.checked_at}Route checked {utc(item.checked_at)} UTC.{/if}
								{#if item.retry_after}Retry due {utc(item.retry_after)} UTC.{/if}
							</p>
							{#if !row}
								<a href={explorerTx(item.credit_ref, item.via === 'bridge2' ? 'arbitrum' : 'hyperliquid')} target="_blank" rel="noopener noreferrer">Credit record</a>
								<code>{item.credit_ref}</code>
							{/if}
						{/if}
						{#if group.research}
							<p>Asset {item.asset} · Buyer <Addr address={item.buyer} /> · Orders through {utc(item.end_ms / 1000)} UTC</p>
							{#each list(item.orders) as order}
								<p>{utc(order.times_ms?.[0] / 1000)} UTC · {order.minutes} min · {list(order.sizes).map(units).join(' and ')} units</p>
							{/each}
							{#each list(item.order_refs) as ref}<code>{ref}</code>{/each}
						{/if}
						{#if group.bridge && row}
							<p>Observed payments total {units(row.paid_usd)} USDC.
								Up to {units(row.ordered_capacity_usd)} USDC of the deposit could come from this withdrawal.</p>
							<p>Deposit beyond the available payments · {units(row.payment_shortfall_usd)} USDC.</p>
							<p class="text-muted">Balances may have other sources.
								{#if row.deposit.via === 'cctp'}
									Circle credit requires a unique send from the forwarder to this account at the net amount within five seconds.
								{:else}
									Bridge2 credit requires the same transaction hash and amount.
								{/if}
							</p>
							{#each [row.withdrawal, row.deposit].filter((leg) => leg.protocol_message_id) as leg}
								<code>Circle message {leg.protocol_message_id}</code>
							{/each}
						{:else if row}
							<p>First matching credit {utc(row.first_match_ts)} UTC
								{#if row.first_seen_ts} · First recorded {utc(row.first_seen_ts)} UTC{/if}
							</p>
							<p>{units(row.exit_usd)} USDC out · {units(row.deposit_usd)} in · {units(row.residual_usd)} difference</p>
							<p>{row.other_amount_recipients ?? '—'} other recipients had similar totals over the search period.</p>
							{#each [...list(row.competing_wallets), ...list(row.competing_anchors)] as alternative}
								<p>Another explanation uses <Addr address={alternative} /></p>
							{/each}
							{#each list(row.corroboration) as signal}
								<p>{signal.kind === 'twap_mirror' ? 'Opposing TWAP orders' : 'Position handover'} · {signal.ref}</p>
							{/each}
							{#if proof?.log_issues?.arbitrum || proof?.log_issues?.hyperevm}
								<p class="warning">Incomplete or conflicting logs. The available balance cannot be reconstructed.</p>
							{/if}
							{#if proof?.recheck_after}
								<p>Recheck due {utc(proof.retry_after || proof.recheck_after)} UTC. Earlier observations may change.</p>
							{/if}
							{#if proof?.ordered_capacity_usd != null && !proof.recheck_pending && !group.retained}
								<p>{units(proof.ordered_capacity_usd)} USDC of the deposits could be covered by earlier bridge mints and payments.
									Bridge fees total {units(proof.fees_usd)} USDC on matched legs.
									{#if proof.other_payment_usd > 0}Another {units(proof.other_payment_usd)} USDC of payments required an existing or separate balance.{/if}
								</p>
							{/if}
							{#if proof?.error || proof?.provider_error || proof?.last_error}
								<p class="warning">{proof.error || proof.provider_error || proof.last_error}</p>
							{/if}
							<p class="text-muted">{proof?.limitation || 'A common amount or an intermediary could explain the timing. The route remains unresolved.'}</p>
						{/if}
						{#if row}
							<ol aria-label="Funding events in UTC">
								{#each (group.bridge ? bridgeTimeline(row) : fundingTimeline(row)) as event}
									{@const url = !group.bridge && !event.ref.includes(':') && explorerTx(event.ref, 'hyperliquid')}
									<li>
										<span class="mono">{utc(event.ts)} UTC</span>
										<strong>{event.label} · {units(event.amount)} USDC</strong>
										{#if url}<a href={url} target="_blank" rel="noopener noreferrer">Ledger</a>{/if}
										{#each event.links as link}
											<a href={link.href} target="_blank" rel="noopener noreferrer">{link.label}</a>
										{/each}
										{#if event.fee != null} · {units(event.fee)} USDC bridge fee{/if}
										<code>{event.ref}</code>
									</li>
								{/each}
							</ol>
						{/if}
					</details>
				{/each}
			{/if}
		{/each}
	{/if}
</section>

<style>
	.funding { overflow-wrap: anywhere; }
	h3 { margin: 1rem 0 .35rem; font-size: 1rem; }
	p, ol, ul { font-size: .89rem; margin: .35rem 0; }
	summary { cursor: pointer; padding: .55rem 0; }
	summary > * { margin-right: .5rem; }
	.entry { border-top: 1px solid var(--border); }
	.entry[open] { padding-bottom: .5rem; }
	ol { list-style: none; padding-left: .85rem; border-left: 2px solid var(--border-strong); }
	li { padding: .35rem 0; }
	li strong, li a { margin-left: .45rem; }
	code { display: block; color: var(--text-secondary); font-size: .78rem; margin: .1rem 0; }
	.warning { color: var(--accent-yellow); }
</style>
