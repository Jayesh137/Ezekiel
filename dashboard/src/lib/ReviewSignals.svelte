<script>
	import { base } from '$app/paths';
	import { reviewSignals } from './review.js';
	import Addr from './Addr.svelte';

	export let reports;
	export let now;
	export let compact = false;
	$: view = reviewSignals(reports, now);
</script>

<aside aria-label="Evidence checks">
	{#if view.affected.length}
		<p class="warning">Limited coverage in {view.affected.join(', ')}. <a href="{base}/tripwires">Check feeds</a></p>
	{/if}
	{#if !view.healthKnown}
		<p class="warning">Some feed health readings are unavailable.</p>
	{/if}
	{#if view.total === null}
		<p>{view.age.minutes > 720 ? 'The last role queue is over 12 hours old.' : 'Role queue unavailable.'}</p>
	{:else if view.total > 0}
		<details open={!compact}>
			<summary>Wallets flagged for role checks · {view.total}</summary>
			<p>Ranked {new Date(reports.queue.ranked_at).toLocaleString()}. These signals can also arise from independent traders or payments.</p>
			{#each view.rows as row}
				<div class="row">
					<Addr address={row.wallet} />
					<span>{row.reason}</span>
					<small>{row.role}</small>
				</div>
			{/each}
			{#if view.total > view.rows.length}<p>Showing the first {view.rows.length}.</p>{/if}
		</details>
	{:else}
		<p>No role checks flagged in the latest review.</p>
	{/if}
	{#if compact}<a href="{base}/discovery">Open investigations →</a>{/if}
</aside>

<style>
	aside { display: grid; gap: .5rem; color: var(--text-secondary); font-size: .84rem; line-height: 1.5; }
	p { margin: 0; }
	.warning { color: var(--accent-yellow); }
	a { color: inherit; text-decoration: underline; text-underline-offset: .2em; }
	summary { cursor: pointer; color: var(--text-primary); font-weight: 600; padding: .4rem 0; }
	.row { display: flex; align-items: center; flex-wrap: wrap; gap: .25rem .85rem; padding: .6rem 0; border-bottom: 1px solid var(--border); }
	small { color: var(--text-muted); margin-left: auto; font-size: .8rem; }
</style>
