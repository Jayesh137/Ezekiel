<script>
	// The phone app: one list of the wallets that matter, each with why.
	//   1. His Hyperliquid accounts: the ones to follow (data/connected/latest.json).
	//   2. Candidates: wallets that may be his, most likely first (the casebook).
	// Read-only. Everything else (the close watch, linked wallets on other chains,
	// case files, tripwires) lives on the desktop dashboard. A failed read says so
	// in its own list and never reads as "none" (rule 5).
	import { onMount } from 'svelte';
	import { base } from '$app/paths';
	import { fetchCasebook, fetchConnected, fetchReviewSignals } from '$lib/api.js';
	import ReviewSignals from '$lib/ReviewSignals.svelte';
	import { rankedFeed, isNew, readSeen, writeSeen } from '$lib/casebook.js';
	import { hisAccounts } from '$lib/connected.js';
	import { freshness } from '$lib/review.js';
	import { toast } from '$lib/ui/toast.js';
	import Toast from '$lib/ui/Toast.svelte';
	import Skeleton from '$lib/ui/Skeleton.svelte';
	import CasePost from './CasePost.svelte';
	import LinkedPost from './LinkedPost.svelte';

	let casebook = null;
	let connected = null;
	let loaded = false;
	let loading = false;
	let signals = null;
	let lastAttempt = 0;
	let retained = [];
	let seen = null;
	let now = Date.now();

	function storage() {
		try {
			return window.localStorage;
		} catch {
			return null;
		}
	}

	async function load() {
		if (loading) return;
		loading = true;
		lastAttempt = Date.now();
		const [cb, cn, status] = await Promise.all([fetchCasebook(), fetchConnected(), fetchReviewSignals()]);
		signals = status;
		now = Date.now();
		retained = [!cb && casebook && 'candidates', !cn && connected && 'accounts'].filter(Boolean);
		// A failed refresh keeps what is on screen rather than blanking it.
		if (cb) casebook = cb;
		if (cn) connected = cn;
		if (cb && !seenRecorded) {
			// Dots mark what changed since the last visit; frozen for this visit
			// so they do not vanish under your finger.
			seen = readSeen(storage());
			writeSeen(storage(), cb.computed_at);
			seenRecorded = true;
		}
		loaded = true;
		loading = false;
	}

	let seenRecorded = false;
	onMount(() => {
		function tick() {
			if (document.hidden) return;
			now = Date.now();
			if (now - lastAttempt >= 10 * 60_000) load();
		}
		load();
		const timer = setInterval(tick, 60_000);
		document.addEventListener('visibilitychange', tick);
		return () => {
			clearInterval(timer);
			document.removeEventListener('visibilitychange', tick);
		};
	});

	function copy(addr) {
		if (!navigator.clipboard) {
			toast("Couldn't copy on this device");
			return;
		}
		navigator.clipboard.writeText(addr).then(
			() => toast('Address copied'),
			() => toast("Couldn't copy on this device")
		);
	}

	function age(f) {
		if (f.level === 'unknown') return 'age unknown';
		if (f.minutes < 1) return 'just now';
		if (f.minutes < 60) return `${f.minutes}m ago`;
		if (f.minutes < 48 * 60) return `${Math.floor(f.minutes / 60)}h ago`;
		return `${Math.floor(f.minutes / 1440)}d ago`;
	}

	$: his = connected ? hisAccounts(connected) : [];
	// The ten most likely: the rest are on the dashboard's Casebook page.
	$: candidates = casebook ? rankedFeed(casebook, 10) : [];
	$: more = casebook ? Math.max(0, rankedFeed(casebook, 1e6).length - candidates.length) : 0;
	$: fresh = freshness(casebook?.computed_at, now);
	$: accountAge = freshness(connected?.computed_at, now);
</script>

<svelte:head>
	<title>Ezekiel</title>
</svelte:head>

<div class="app">
	<header class="top">
		<span class="brand">Ezekiel</span>
		{#if casebook}<span class="fresh lvl-{fresh.level}">Cases · {age(fresh)}</span>{/if}
		<span class="spacer"></span>
		<button class="icon" class:spin={loading} on:click={load} aria-label="Refresh" disabled={loading}>⟳</button>
	</header>

	{#if !loaded}
		<div class="stack" aria-busy="true" aria-label="Loading">
			<Skeleton height="120px" radius="var(--radius-lg)" />
			<Skeleton height="120px" radius="var(--radius-lg)" />
			<Skeleton height="120px" radius="var(--radius-lg)" />
		</div>
	{:else}
		{#if retained.length}
			<p class="warn" role="alert">Refresh failed for {retained.join(' and ')}. Showing the previous reading.</p>
		{/if}
		{#if casebook && ['unknown', 'stale'].includes(fresh.level)}
			<p class="warn" role="alert">Candidate data may be outdated.</p>
		{/if}
		<ReviewSignals reports={signals} {now} compact />

		<section>
			<h2>Tracked accounts {#if connected}<span>{his.length}</span>{/if}</h2>
			{#if connected}
				<p class="note" class:warn={accountAge.level !== 'ok'}>Hyperliquid accounts · {age(accountAge)}{['stale','unknown'].includes(accountAge.level) ? ' · May be outdated' : ''}</p>
			{/if}
			{#if !connected}
				<p class="warn">Couldn't load tracked accounts. Try refreshing.</p>
			{:else}
				<div class="stack">
					{#each his as r (r.address)}
						<LinkedPost {r} doc={connected} on:copy={(e) => copy(e.detail)} />
					{:else}
						<p class="note">None listed.</p>
					{/each}
				</div>
			{/if}
		</section>

		<section>
			<h2>Candidates {#if casebook}<span>{candidates.length}</span>{/if}</h2>
			<p class="note">Wallets on Hyperliquid that may be his, most likely first. A ranking, not proof.</p>
			{#if !casebook}
				<p class="warn">Couldn't load the candidates. That is not the same as none.</p>
			{:else}
				<div class="stack">
					{#each candidates as c, i (c.address)}
						<CasePost {c} n={i + 1} fresh={isNew(c, seen)} on:copy={(e) => copy(e.detail)} />
					{:else}
						<p class="note">No candidate on Hyperliquid right now.</p>
					{/each}
				</div>
				{#if more}<p class="note">{more} less likely ones are on the dashboard's <a href="{base}/casebook">Casebook</a>.</p>{/if}
			{/if}
		</section>

		<p class="foot">
			Read-only. A transfer or a resemblance is not ownership. Case files, linked wallets and
			the close watch are on the <a href="{base}/">dashboard</a>.
		</p>
	{/if}
</div>

<Toast />

<style>
	.app {
		max-width: 560px;
		margin: 0 auto;
		padding: 0 16px calc(48px + env(safe-area-inset-bottom, 0px));
		display: flex;
		flex-direction: column;
		gap: 20px;
	}
	.top {
		position: sticky;
		top: 0;
		z-index: 10;
		margin: 0 -16px;
		padding: calc(10px + env(safe-area-inset-top, 0px)) 16px 10px;
		background: color-mix(in srgb, var(--bg-primary) 84%, transparent);
		backdrop-filter: blur(16px);
		-webkit-backdrop-filter: blur(16px);
		border-bottom: 1px solid var(--border);
		display: flex;
		align-items: center;
		gap: 10px;
	}
	.brand {
		font-weight: 800;
		font-size: 1.3rem;
		letter-spacing: -0.02em;
	}
	.spacer { flex: 1; }
	.fresh { font-size: 0.76rem; }
	.lvl-ok { color: var(--text-secondary); }
	.lvl-warn,
	.lvl-unknown { color: var(--accent-yellow); }
	.lvl-stale { color: var(--accent-red); }
	.icon {
		min-width: 44px;
		min-height: 44px;
		border-radius: 50%;
		border: 1px solid var(--border);
		background: transparent;
		color: var(--text-primary);
		font-size: 1.15rem;
		cursor: pointer;
		transition: transform var(--dur-fast) var(--ease-out);
	}
	.icon:active { transform: scale(0.94); }
	.icon:disabled { color: var(--text-muted); }
	.icon.spin { animation: spin 0.9s linear infinite; }
	@keyframes spin { to { transform: rotate(360deg); } }
	section {
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	h2 {
		margin: 0;
		font-size: 1.05rem;
		display: flex;
		align-items: center;
		gap: 8px;
	}
	h2 span {
		font-size: 0.72rem;
		padding: 1px 8px;
		border-radius: 999px;
		background: var(--tint-grey);
		color: var(--accent-grey);
	}
	.note {
		margin: -4px 0 0;
		font-size: 0.8rem;
		line-height: 1.5;
		color: var(--text-muted);
	}
	.stack {
		display: flex;
		flex-direction: column;
		gap: 12px;
	}
	.warn {
		margin: 0;
		font-size: 0.84rem;
		line-height: 1.45;
		color: var(--accent-yellow);
	}
	.foot {
		margin: 4px 0 0;
		text-align: center;
		font-size: 0.74rem;
		line-height: 1.5;
		color: var(--text-muted);
	}
	.foot a,
	.note a { color: var(--text-secondary); }
</style>
