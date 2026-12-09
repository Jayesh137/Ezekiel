<script>
	// Every wallet tied to him, on any chain, with its evidence and a link for
	// every address, plus how his Hyperliquid book is hedged by his own spot.
	// Read-only over data/connected/latest.json; every rule is in $lib/connected.js.
	import { onMount } from 'svelte';
	import { base } from '$app/paths';
	import { fetchConnected } from '$lib/api.js';
	import Avatar from '$lib/ui/Avatar.svelte';
	import Segmented from '$lib/ui/Segmented.svelte';
	import {
		connectedView, statusCounts, hedgeRows, hedgeSummary, unavailableInputs, explorerLinks,
		sourceLinks, hlLine, flowLines, readingLines, STATUS_LABEL, STATUS_BADGE, STATUS_HELP,
		FILTERS, READING
	} from '$lib/connected.js';

	let doc = null;
	let loading = true;
	let query = '';
	let status = 'all';
	let copied = null;

	onMount(async () => {
		doc = await fetchConnected();
		loading = false;
	});

	function copy(address) {
		if (!navigator.clipboard) return;
		navigator.clipboard.writeText(address).then(() => {
			copied = address;
			setTimeout(() => {
				if (copied === address) copied = null;
			}, 1500);
		});
	}

	$: sections = connectedView(doc, { query, status });
	$: counts = statusCounts(doc);
	$: filters = FILTERS.map((f) => ({ ...f, count: doc ? counts[f.value] ?? 0 : null }));
	$: hedges = hedgeRows(doc);
	$: summary = hedgeSummary(doc);
	$: missing = unavailableInputs(doc);
	$: built = doc?.computed_at ? doc.computed_at.slice(0, 16).replace('T', ' ') + ' UTC' : null;
</script>

<svelte:head><title>Connected · Ezekiel</title></svelte:head>

<h1>Connected wallets</h1>
<p class="lede">
	Every wallet the hunt has tied to him, on any chain: his Hyperliquid accounts, his wallets on
	other chains, the venues he trades off Hyperliquid, his deposit addresses, the suspects, the
	wallets one family of evidence links to him, the history and what was ruled out. Each row
	carries its evidence, where it came from, and a link for every explorer. A status is a reading
	of evidence; only config and your rulings are ground truth.
</p>

{#if loading}
	<p class="text-muted">Loading…</p>
{:else if !doc}
	<p class="text-muted">
		<strong>Connected view unavailable.</strong> <code>data/connected/latest.json</code> could not be
		read. It is written by <code>scripts/build_connected.py</code> (trace.yml, after the casebook).
		That is not the same as having nothing connected.
	</p>
{:else}
	{#if missing.length}
		<p class="warn" role="alert">
			Built without: {missing.join(', ')}. Rows those files would add or update may be missing.
		</p>
	{/if}

	<section class="card hedge" aria-labelledby="hedge-title">
		<h2 id="hedge-title">How his book is hedged</h2>
		{#if summary}<p class="summary">{summary}</p>{/if}
		<p class="caveat">
			A short his own wallets cover with spot is a hedge, not a bet: copying it alone takes a
			directional position he does not hold. {doc.hedge_note || ''}
		</p>
		{#if hedges.length}
			<div class="table-wrap">
				<table>
					<thead>
						<tr><th>Coin</th><th class="num">His perp short</th><th class="num">His spot</th>
							<th class="num">Covered</th><th>Reading</th><th>Net</th><th>Where the spot sits</th></tr>
					</thead>
					<tbody>
						{#each hedges as h (h.coin)}
							<tr>
								<td><strong>{h.coin}</strong></td>
								<td class="num">{h.short}<span class="sub">{h.shortUsd}</span></td>
								<td class="num">{h.spot}</td>
								<td class="num">{h.coverage}{#if h.incomplete}<span class="sub">at least</span>{/if}</td>
								<td><span class="badge badge-{h.reading.tone}" title={h.reading.help}>{h.reading.label}</span></td>
								<td class="net">{h.net}</td>
								<td class="where">
									{#each h.where as w}<div>{w}</div>{/each}
									{#if h.unread}<div class="sub">{h.unread} read(s) failed</div>{/if}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{:else}
			<p class="text-muted">No hedge reading in this build (balances were not read).</p>
		{/if}
		<p class="legend">
			{#each Object.values(READING) as r}
				<span><span class="badge badge-{r.tone}">{r.label}</span> {r.help}</span>
			{/each}
		</p>
	</section>

	<div class="filters">
		<Segmented options={filters} bind:value={status} label="Filter by status" />
		<input type="search" placeholder="Search address, label or evidence" bind:value={query}
			aria-label="Search address, label or evidence" />
	</div>

	{#each sections as g (g.id)}
		<section class="group" aria-labelledby="group-{g.id}">
			<header class="group-head">
				<h2 id="group-{g.id}">{g.title} <span class="count">{g.rows.length}</span></h2>
				{#if g.blurb}<p>{g.blurb}</p>{/if}
			</header>
			<div class="grid">
				{#each g.rows as r (r.address)}
					{@const links = explorerLinks(r.address, r.chains)}
					{@const sources = sourceLinks(r)}
					{@const flows = flowLines(r, doc)}
					{@const readings = readingLines(r)}
					<article class="wallet" class:target={r.target}>
						<header>
							<Avatar address={r.address} size={36} />
							<div class="who">
								<div class="name">
									<strong>{r.label}</strong>
									<span class="badge {STATUS_BADGE[r.status] || 'badge-grey'}" title={STATUS_HELP[r.status]}>
										{STATUS_LABEL[r.status] || r.status}
									</span>
								</div>
								<div class="addr">
									<code>{r.address}</code>
									<button type="button" class="copy" on:click={() => copy(r.address)}
										aria-label="Copy {r.address}">{copied === r.address ? 'Copied' : 'Copy'}</button>
								</div>
							</div>
						</header>
						{#if r.headline}<p class="headline">{r.headline}</p>{/if}
						<p class="hl">{hlLine(r)}</p>
						{#if r.chains?.length}
							<div class="chips">{#each r.chains as c}<span class="chip">{c}</span>{/each}</div>
						{/if}
						{#if r.evidence?.length}
							<ul class="evidence">{#each r.evidence as e}<li>{e}</li>{/each}</ul>
						{/if}
						{#if readings.length}
							<ul class="readings">{#each readings as l}<li>{l}</li>{/each}</ul>
						{/if}
						{#if flows.length}
							<details class="flows">
								<summary>Money movements ({flows.length})</summary>
								<ul>
									{#each flows as f}
										<li class="dir-{f.dir}">{f.text}{#if f.meta}<span class="sub">{f.meta}</span>{/if}</li>
									{/each}
								</ul>
							</details>
						{/if}
						{#if r.sentinel?.outside_senders?.length}
							<p class="readings">Outside senders: {#each r.sentinel.outside_senders as s, i}{i ? ', ' : ''}<code>{s}</code>{/each}</p>
						{/if}
						<footer>
							<div class="links">
								{#each links as l}<a href={l.url} target="_blank" rel="noopener noreferrer">{l.label}</a>{/each}
								{#if r.casebook && /^0x/.test(r.address)}
									<a href="{base}/casebook?q={r.address}">Case file</a>
								{/if}
							</div>
							{#if sources.length}
								<div class="sources">
									Sources:
									{#each sources as s, i}{i ? ' · ' : ''}<a href={s.url} target="_blank" rel="noopener noreferrer">{s.label}</a>{/each}
								</div>
							{/if}
							{#if r.basis?.length}<div class="basis">Listed because: {r.basis.join(' · ')}</div>{/if}
						</footer>
					</article>
				{/each}
			</div>
		</section>
	{:else}
		<p class="text-muted">No wallet matches.</p>
	{/each}

	<p class="text-muted foot">
		Built {built || '—'} from {Object.keys(doc.inputs || {}).length} inputs.
		{doc.counts?.wallets ?? 0} wallets, {doc.counts?.on_hl ?? 0} on Hyperliquid,
		{doc.counts?.solana ?? 0} on Solana. A transfer is not ownership: investigate before you
		attribute anything.
	</p>
{/if}

<style>
	.lede { max-width: 62rem; }
	.warn {
		padding: 0.6rem 0.8rem; border-radius: var(--radius-sm); background: var(--tint-yellow);
		color: var(--accent-yellow); font-size: 0.85rem;
	}
	.card {
		border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--bg-card);
		box-shadow: var(--shadow-card); padding: 1rem 1.1rem; margin: 1rem 0 1.25rem;
	}
	.hedge h2 { margin: 0 0 0.35rem; font-size: 1.05rem; }
	.summary { margin: 0 0 0.35rem; font-weight: 600; }
	.caveat { margin: 0 0 0.75rem; font-size: 0.8rem; color: var(--text-muted); max-width: 60rem; }
	.table-wrap { overflow-x: auto; }
	table { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
	th, td { text-align: left; padding: 0.45rem 0.6rem; border-bottom: 1px solid var(--border); vertical-align: top; }
	th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
	.sub { display: block; font-size: 0.72rem; color: var(--text-muted); }
	.net { white-space: nowrap; }
	.where { font-size: 0.8rem; color: var(--text-secondary); }
	.legend { display: flex; flex-wrap: wrap; gap: 0.35rem 1rem; margin: 0.75rem 0 0; font-size: 0.74rem; color: var(--text-muted); }
	.filters { display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; margin: 1rem 0; }
	.filters input[type='search'] {
		min-width: 16rem; flex: 1; max-width: 26rem; padding: 0.45rem 0.7rem; border-radius: var(--radius-sm);
		border: 1px solid var(--border); background: var(--bg-secondary); color: var(--text-primary);
	}
	.group { margin: 1.5rem 0; }
	.group-head h2 { margin: 0; font-size: 1.05rem; }
	.group-head p { margin: 0.2rem 0 0.75rem; font-size: 0.82rem; color: var(--text-muted); }
	.count {
		font-size: 0.75rem; font-weight: 600; padding: 0.05rem 0.45rem; border-radius: 999px;
		background: var(--tint-grey); color: var(--accent-grey); vertical-align: middle;
	}
	.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 30rem), 1fr)); gap: 0.85rem; }
	.wallet {
		border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--bg-card);
		box-shadow: var(--shadow-card); padding: 0.85rem 0.95rem; display: flex; flex-direction: column;
		gap: 0.5rem; min-width: 0;
	}
	.wallet.target { border-color: var(--accent); }
	.wallet header { display: flex; gap: 0.7rem; align-items: center; min-width: 0; }
	.who { min-width: 0; flex: 1; }
	.name { display: flex; gap: 0.5rem; align-items: center; flex-wrap: wrap; }
	.addr { display: flex; gap: 0.4rem; align-items: center; min-width: 0; }
	.addr code { font-size: 0.74rem; color: var(--text-secondary); overflow-wrap: anywhere; }
	.copy {
		flex: none; font: inherit; font-size: 0.7rem; padding: 0.1rem 0.45rem; border-radius: var(--radius-xs);
		border: 1px solid var(--border); background: transparent; color: var(--text-secondary); cursor: pointer;
	}
	.copy:hover { color: var(--text-primary); }
	.headline { margin: 0; font-size: 0.88rem; line-height: 1.45; }
	.hl { margin: 0; font-size: 0.8rem; color: var(--accent-cyan); }
	.chips { display: flex; flex-wrap: wrap; gap: 0.3rem; }
	.chip {
		font-size: 0.7rem; padding: 0.05rem 0.45rem; border-radius: 999px; border: 1px solid var(--border);
		color: var(--text-muted);
	}
	.evidence, .readings { margin: 0; padding-left: 1.1rem; font-size: 0.8rem; line-height: 1.5; color: var(--text-secondary); }
	.readings { color: var(--text-muted); }
	p.readings { padding-left: 0; overflow-wrap: anywhere; }
	.flows summary { cursor: pointer; font-size: 0.8rem; color: var(--text-secondary); }
	.flows ul { margin: 0.35rem 0 0; padding-left: 1.1rem; font-size: 0.78rem; line-height: 1.5; }
	.flows .dir-in { color: var(--accent-green); }
	.flows .dir-out { color: var(--accent-yellow); }
	footer { display: flex; flex-direction: column; gap: 0.3rem; margin-top: auto; }
	.links { display: flex; flex-wrap: wrap; gap: 0.25rem 0.75rem; font-size: 0.78rem; }
	.sources, .basis { font-size: 0.72rem; color: var(--text-muted); }
	.foot { margin-top: 2rem; font-size: 0.8rem; }
</style>
