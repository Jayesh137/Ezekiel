<script>
	// One of his accounts on the phone's list. Read-only: every explorer
	// link carries the full address, and Copy hands it to the page's copy helper.
	import { createEventDispatcher } from 'svelte';
	import Avatar from '$lib/ui/Avatar.svelte';
	import {
		explorerLinks, sourceLinks, hlLine, flowLines, readingLines, shortAddress,
		STATUS_LABEL, STATUS_BADGE
	} from '$lib/connected.js';

	export let r;
	export let doc = null;

	const dispatch = createEventDispatcher();
	$: links = explorerLinks(r.address, r.chains);
	// Hyperliquid is where he is followed: Hypurrscan stays on the card, every
	// other explorer sits with the evidence.
	$: hypurrscan = links.find((l) => l.label === 'Hypurrscan') || null;
	$: others = links.filter((l) => l !== hypurrscan);
	$: primary = hypurrscan || links[0] || null;
	$: sources = sourceLinks(r);
	$: flows = flowLines(r, doc);
	$: readings = readingLines(r);
	$: more = (r.evidence?.length || 0) + readings.length + flows.length + sources.length + others.length;
</script>

<article class="post" class:target={r.target}>
	<header>
		<Avatar address={r.address} size={40} />
		<div class="who">
			<span class="name">{r.label}</span>
			{#if primary}
				<a class="address mono" href={primary.url} target="_blank" rel="noopener noreferrer">{shortAddress(r.address)}</a>
			{:else}
				<span class="address mono">{shortAddress(r.address)}</span>
			{/if}
		</div>
		<span class="badge {STATUS_BADGE[r.status] || 'badge-grey'}">{STATUS_LABEL[r.status] || r.status}</span>
	</header>
	{#if r.headline}<p class="why">{r.headline}</p>{/if}
	<p class="hl">{hlLine(r)}</p>
	{#if more}
		<details>
			<summary>Evidence and links</summary>
			{#if r.evidence?.length}
				<ul>{#each r.evidence as e}<li>{e}</li>{/each}</ul>
			{/if}
			{#if readings.length}
				<ul class="muted">{#each readings as l}<li>{l}</li>{/each}</ul>
			{/if}
			{#if flows.length}
				<ul class="flows">
					{#each flows as f}<li class="dir-{f.dir}">{f.text}{#if f.meta}<span>{f.meta}</span>{/if}</li>{/each}
				</ul>
			{/if}
			{#if sources.length}
				<p class="sources">
					{#each sources as s, i}{i ? ' · ' : ''}<a href={s.url} target="_blank" rel="noopener noreferrer">{s.label}</a>{/each}
				</p>
			{/if}
			{#if others.length}
				<p class="sources">
					{#each others as l, i}{i ? ' · ' : ''}<a href={l.url} target="_blank" rel="noopener noreferrer">{l.label}</a>{/each}
				</p>
			{/if}
		</details>
	{/if}
	<footer>
		<div class="links">
			{#if hypurrscan}<a href={hypurrscan.url} target="_blank" rel="noopener noreferrer">Hypurrscan</a>{/if}
		</div>
		<button class="btn small" on:click={() => dispatch('copy', r.address)}>Copy</button>
	</footer>
</article>

<style>
	.post {
		border: 1px solid var(--border);
		border-radius: var(--radius-lg);
		background: var(--bg-secondary);
		padding: 14px;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.post.target { border-color: var(--accent); }
	header { display: flex; align-items: center; gap: 12px; }
	.who { display: flex; flex-direction: column; min-width: 0; flex: 1; }
	.name { font-weight: 700; color: var(--text-primary); overflow-wrap: anywhere; }
	.address { font-size: 0.78rem; color: var(--text-muted); text-decoration: none; }
	.why { margin: 0; font-size: 0.88rem; line-height: 1.45; color: var(--text-secondary); }
	.hl { margin: 0; font-size: 0.8rem; color: var(--accent-cyan); }
	details summary { cursor: pointer; font-size: 0.82rem; color: var(--text-secondary); padding: 6px 0; }
	ul { margin: 4px 0; padding-left: 18px; font-size: 0.82rem; line-height: 1.5; color: var(--text-secondary); }
	ul.muted { color: var(--text-muted); }
	.flows li span { display: block; font-size: 0.72rem; color: var(--text-muted); }
	.flows .dir-in { color: var(--accent-green); }
	.flows .dir-out { color: var(--accent-yellow); }
	.sources { margin: 4px 0 0; font-size: 0.76rem; color: var(--text-muted); }
	footer { display: flex; align-items: flex-end; justify-content: space-between; gap: 8px; }
	.links { display: flex; flex-wrap: wrap; gap: 6px; }
	.links a {
		font-size: 0.74rem; padding: 4px 9px; border-radius: 999px; border: 1px solid var(--border);
		color: var(--text-secondary); text-decoration: none; min-height: 28px; display: inline-flex; align-items: center;
	}
	.btn {
		flex: none; min-height: 36px; padding: 0 12px; border-radius: var(--radius-md); border: 1px solid var(--border);
		background: transparent; color: var(--text-primary); font: inherit; font-size: 0.8rem; cursor: pointer;
	}
</style>
