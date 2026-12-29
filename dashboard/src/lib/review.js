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

/** A comparison across selected scans is useful only during its measurement window. */
export function styleRechecks(report, now = Date.now()) {
	if (report?.status !== 'ok' || !Array.isArray(report.leads)) return [];
	return report.leads.filter((r) => r?.review_only === true && /^0x[a-f0-9]{40}$/i.test(r.wallet)
		&& Date.parse(r.scored_at) <= now && now < Date.parse(r.expires_at)
		&& Number.isInteger(r.peers) && r.peers > 0 && Number.isInteger(r.rank) && r.rank > 0 && r.rank <= r.peers + 1
		&& Number.isFinite(r.score_without_bonus) && r.score_without_bonus >= 0 && r.score_without_bonus <= 1
		&& Array.isArray(r.measured) && r.measured.includes('order_profile')
		&& r.measured.every((field) => typeof field === 'string' && field.length > 0)
		&& new Set(r.measured).size === r.measured.length);
}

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
	if (!Number.isFinite(t) || t > nowMs + 60000) return { minutes: null, level: 'unknown' };
	const minutes = Math.max(0, Math.round((nowMs - t) / 60000));
	const level = minutes <= 160 ? 'ok' : minutes <= 360 ? 'warn' : 'stale';
	return { minutes, level };
}

const SIGNAL = { orders: 'Order pattern', payment: 'Direct payment', credit: 'Circle credit' };

/** A detector can report on time while its provider refuses requests. */
export function reviewSignals(reports, now = Date.now()) {
	const groups = [reports?.watch?.blind_since, reports?.other?.blind_since];
	const valid = (g) => g && typeof g === 'object' && !Array.isArray(g);
	const affected = [...new Set(groups.filter(valid).flatMap(g => Object.keys(g)))];
	const queue = reports?.queue;
	const age = freshness(queue?.ranked_at, now);
	const result = { affected, healthKnown: groups.every(valid), age, total: null, rows: [] };
	if (queue?.research_only !== true || !Array.isArray(queue.rows)
		|| !Number.isInteger(queue.total) || queue.total < 0 || queue.rows.length !== Math.min(10, queue.total)
		|| age.minutes === null || age.minutes > 720) return result;
	const rows = [];
	for (const r of queue.rows) {
		if (!/^0x[a-f0-9]{40}$/i.test(r?.wallet) || !Array.isArray(r.signals)
			|| !r.signals.length || r.signals.some(s => !Object.hasOwn(SIGNAL, s))) return result;
		const checked = Date.parse(r.role_checked_at);
		const role = r.role_failed ? 'Role check failed'
			: !Number.isFinite(checked) || checked > now || now - checked > 86400000 ? 'Role needs checking'
			: r.role === 'missing' ? 'No role found' : r.role ? `Role · ${r.role}` : 'Role unknown';
		rows.push({ wallet: r.wallet, reason: r.signals.map(s => SIGNAL[s]).join(' + '), role });
	}
	return { ...result, rows, total: queue.total };
}
