// src/lib/review.js
// Small pure helpers shared by the phone app and the dashboard: the address
// avatar, a reading's age, and the plain-English vector names.
//
// Plain ES module with no SvelteKit aliases, so node --test can import it.

// Every vector src/roster.py defines. Each label says what was OBSERVED rather
// than repeating a score.
export const VECTOR_LABEL = {
	transfer: 'Observed transfer',
	linkage: 'Shared funder / deposit address',
	correlation: 'Amount and timing match',
	behavioural: 'Trades like the target',
	hl_native: 'Two-way flow inside Hyperliquid',
	shared_agent: 'Shares an agent',
	explicit_link: 'Explicit link (sub-account / role)',
	dormancy_handoff: 'Activity near an observed pause',
	referral: 'Referral link',
	execution_program: 'Runs his trading program'
};

/** Deterministic gradient identicon: FNV-1a over the lowercased address. */
export function avatar(address) {
	let h = 0x811c9dc5;
	for (const ch of String(address || '').toLowerCase()) {
		h ^= ch.charCodeAt(0);
		h = Math.imul(h, 0x01000193) >>> 0;
	}
	const a = h % 360;
	// The second hue sits 90-210° away, so every avatar carries two clearly
	// different colours and neighbours do not blur into one family.
	const b = (a + 90 + ((h >>> 9) % 120)) % 360;
	const angle = (h >>> 17) % 360;
	return { a, b, angle };
}

/** Same thresholds as the collection pill in +layout.svelte. */
export function freshness(iso, nowMs = Date.now()) {
	const t = iso ? Date.parse(iso) : NaN;
	if (!Number.isFinite(t)) return { minutes: null, level: 'unknown' };
	const minutes = Math.max(0, Math.round((nowMs - t) / 60000));
	const level = minutes <= 160 ? 'ok' : minutes <= 360 ? 'warn' : 'stale';
	return { minutes, level };
}
