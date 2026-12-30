<script>
	import { onMount } from 'svelte';
	import { fetchRoster, formatUSD, formatTime } from '$lib/api.js';
	import Addr from '$lib/Addr.svelte';
	import { rosterTierLabel } from '$lib/discovery.js';
	// One label table for every page: each vector is a different way of being
	// right, so the label says what was observed rather than repeating a score.
	import { VECTOR_LABEL, styleRechecks } from '$lib/review.js';

	let roster = null;
	let loading = true;
	let showInfrastructure = false;
	let expanded = null;
	$: rechecks = styleRechecks(roster?.behaviour_review);

	onMount(async () => {
		roster = await fetchRoster();
		loading = false;
	});

	// Infrastructure is the bulk of the list and none of it is a candidate, so it
	// collapses behind a toggle rather than burying the wallets that matter.
	$: rows = (roster?.wallets || []).filter(
		(w) => showInfrastructure || w.tier !== 'INFRASTRUCTURE'
	);

	const TIER_LABEL = {
		CONFIRMED: 'Configured seeds / legacy inferences',
		PROBABLE: 'Priority leads',
		POSSIBLE: 'Possible leads',
		WATCH: 'Watch',
		INFRASTRUCTURE: 'Exchange / bridge / service'
	};

	const TIER_BADGE = {
		CONFIRMED: 'badge-red',
		PROBABLE: 'badge-yellow',
		POSSIBLE: 'badge-cyan',
		WATCH: 'badge-grey',
		INFRASTRUCTURE: 'badge-grey'
	};


	function toggle(wallet) {
		expanded = expanded === wallet ? null : wallet;
	}
</script>

<svelte:head><title>Roster · Ezekiel</title></svelte:head>

<h1>Wallet roster</h1>
<p class="lede">
	Observations from every detector, grouped by their underlying evidence.
	Several detectors can describe the same event. A priority lead needs support
	from different evidence groups, and shared causes can still explain a match.
</p>

{#if loading}
	<p class="text-muted">Loading…</p>
{:else if !roster}
	<p class="text-muted">No roster yet. It is built by <code>src/roster.py</code> on the trace job.</p>
{:else}
	<div class="tiers">
		{#each Object.entries(roster.tier_counts || {}) as [tier, count]}
			<span class="badge {TIER_BADGE[tier] || 'badge-grey'}">
				{TIER_LABEL[tier] || tier}: {count}
			</span>
		{/each}
	</div>

	{#if roster.behavioural_counts_as_a_vector === false}
		<p class="caveat">
			The behavioural scorer lacks a validated threshold. Trading style carries no vote here.
		</p>
	{/if}

	{#if rechecks.length}
		<section class="card rechecks">
			<h2>Trading style rechecks</h2>
			<p>Each rank compares selected scans with the same measured fields over {roster.behaviour_review.window_days} days.
				Shared markets or automated strategies can explain a match. These ranks only guide the next check.</p>
			{#each rechecks as lead}
				<details>
					<summary>
						<span class="mono">{lead.wallet.slice(0, 10)}…</span>
						<strong>Rank {lead.rank} of {lead.peers + 1}</strong>
						<span class="text-muted">Last read {lead.last_read_status}</span>
					</summary>
					<p><Addr address={lead.wallet} /> · Score before bonuses {lead.score_without_bonus.toFixed(4)} · {formatTime(lead.scored_at)}</p>
					<p class="text-muted">Measured fields · {lead.measured.map((field) => field.replaceAll('_', ' ')).join(', ')}</p>
					<p>Recheck by {formatTime(lead.expires_at)}. {#if lead.last_read_status !== 'ok'}The latest read did not establish a new score.{/if}</p>
				</details>
			{/each}
		</section>
	{:else if roster.behaviour_review?.status === 'controls_unavailable'}
		<p class="text-muted">Trading style review paused because the control list is unavailable.</p>
	{:else if roster.behaviour_review?.status === 'insufficient_peers'}
		<p class="text-muted">Too few comparable order histories for a trading style review.</p>
	{/if}

	<label class="toggle">
		<input type="checkbox" bind:checked={showInfrastructure} />
		Show infrastructure ({(roster.tier_counts || {}).INFRASTRUCTURE || 0})
	</label>

	<div class="table-wrap">
	<table>
		<thead>
			<tr>
				<th>Wallet</th>
				<th>Tier</th>
				<th class="num">Groups</th>
				<th class="num" title="Transfer graph heuristic, not a probability of ownership. Missing means unscored.">Graph score</th>
				<th class="num" title="Best detector score; useful for review order, not comparable probabilities.">Priority score</th>
				<th>Supported by</th>
			</tr>
		</thead>
		<tbody>
			{#each rows as w (w.wallet)}
				<tr class="row" on:click={() => toggle(w.wallet)}>
					<td><Addr address={w.wallet} stopPropagation /></td>
					<td><span class="badge {TIER_BADGE[w.tier] || 'badge-grey'}">{rosterTierLabel(w)}</span></td>
					<td class="num">{w.vector_count}</td>
					<!-- Rule 6 in the UI: `confidence` is produced by the transfer graph
					     alone, so a wallet reached by correlation, dormancy or an explicit
					     link has no reading here. Rendering that as 0% prices a missing
					     value as a measured zero, and put a 0.9974 correlation lead on
					     screen showing "0%" at rank 2. -->
					<td class="num">{w.confidence != null ? w.confidence.toFixed(2) : '—'}</td>
					<td class="num">{w.rank_strength != null ? w.rank_strength.toFixed(2) : '—'}</td>
					<td class="vectors">
						{#each w.vectors as v}<span class="chip">{VECTOR_LABEL[v] || v}</span>{/each}
						{#if !w.vectors.length}<span class="text-muted">—</span>{/if}
					</td>
				</tr>
				{#if expanded === w.wallet}
					<tr class="detail">
						<td colspan="6">
							{#if w.known_self}
								<p><strong>Known wallet of the target</strong> (from config, operator ground truth).</p>
							{/if}
							{#if w.evidence?.service_reason}
								<p class="text-muted">Excluded as infrastructure: {w.evidence.service_reason}</p>
							{/if}
							{#if w.reasons?.length}
								<ul>{#each w.reasons as r}<li>{r}</li>{/each}</ul>
							{/if}
							{#if w.evidence?.totals?.received_from_target_usd !== undefined}
								<p>
									Received from target: {formatUSD(w.evidence.totals.received_from_target_usd)} ·
									Sent to target: {formatUSD(w.evidence.totals.sent_to_target_usd)} ·
									Transfers: {w.evidence.totals.edge_count ?? 0}
								</p>
							{/if}
							{#if w.evidence?.correlation_confidence}
								<p>
									Amount similarity score {w.evidence.correlation_confidence.toFixed(3)},
									gap {w.evidence.correlation_gap_hours}h,
									competing deposits {w.evidence.competing_deposits ?? '?'}
								</p>
							{/if}
							{#if w.evidence?.correlation_context?.length}
								<p>Similar deposit and exit amounts. Review only, with no ownership vote.</p>
							{/if}
							{#if w.evidence?.behavioural_score}
								<p>
									Behavioural similarity {(w.evidence.behavioural_score * 100).toFixed(0)}%
									{#if w.evidence.style_vetoes?.length}
										— <strong>style veto:</strong> {w.evidence.style_vetoes.join('; ')}
									{/if}
								</p>
							{/if}
							{#if w.evidence?.hyperevm_nonce !== undefined && w.evidence?.hyperevm_nonce !== null}
								<p class="text-muted">
									HyperEVM transactions sent: {w.evidence.hyperevm_nonce}
								</p>
							{/if}
							<p class="caveat">
								Only operator-enrolled wallets are trusted. Other tiers guide investigation.
							</p>
						</td>
					</tr>
				{/if}
			{/each}
		</tbody>
	</table>
	</div>

	<p class="text-muted">
		{roster.wallet_count} wallet(s) · built {formatTime(roster.computed_at)}
	</p>
{/if}

<style>
	.lede { max-width: 60rem; }
	.table-wrap { overflow-x: auto; max-width: 100%; }
	.rechecks { overflow-wrap: anywhere; }
	.rechecks p { max-width: 70ch; font-size: .9rem; margin: .35rem 0; }
	.rechecks details { border-top: 1px solid var(--border); }
	.rechecks summary { cursor: pointer; padding: .5rem 0; }
	.rechecks summary > * { display: inline-block; margin-right: .75rem; }
	.tiers { display: flex; gap: 0.5rem; flex-wrap: wrap; margin: 1rem 0; }
	.toggle { display: block; margin: 0.75rem 0; font-size: 0.9rem; }
	table { width: 100%; border-collapse: collapse; }
	th, td { text-align: left; padding: 0.4rem 0.6rem; border-bottom: 1px solid var(--border); }
	th.num, td.num { text-align: right; }
	.row { cursor: pointer; }
	.row:hover { background: rgba(255,255,255,0.03); }
	.vectors { display: flex; gap: 0.3rem; flex-wrap: wrap; }
	.chip {
		font-size: 0.75rem; padding: 0.1rem 0.4rem; border-radius: 0.25rem;
		background: rgba(255,255,255,0.06); white-space: nowrap;
	}
	.detail td { background: rgba(255,255,255,0.02); }
	.detail ul { margin: 0.3rem 0 0.5rem 1.1rem; }
	.caveat { font-size: 0.85rem; opacity: 0.75; }
</style>
