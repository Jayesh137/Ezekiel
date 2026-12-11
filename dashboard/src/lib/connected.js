// src/lib/connected.js
// The Connected page and the phone's Linked tab, as pure functions over
// data/connected/latest.json (written by scripts/build_connected.py from
// src/connected.py). Plain ES module so node --test can import it.
//
// Every wallet tied to him on any chain, with its evidence and a link for each
// address, plus how his Hyperliquid book is hedged by spot in his own wallets.
// A status is a reading of evidence: config is the only ground truth.

export const STATUS_LABEL = {
	his: 'His',
	suspect: 'Suspect',
	linked: 'Linked',
	historical: 'Historical',
	ruled_out: 'Ruled out'
};

export const STATUS_BADGE = {
	his: 'badge-green',
	suspect: 'badge-yellow',
	linked: 'badge-blue',
	historical: 'badge-grey',
	ruled_out: 'badge-red'
};

export const STATUS_HELP = {
	his: 'Config or an operator ruling says so, or a measured role in his world (a deposit address only his wallets pay).',
	suspect: 'A detector or the casebook points at it. Evidence, not proof.',
	linked: 'Money or shared infrastructure ties it to his wallets: one family of evidence.',
	historical: 'Confirmed long ago on public claims; does not connect to the target.',
	ruled_out: 'Checked and ruled out, kept so nobody chases it again.'
};

export const READING = {
	hedged: { label: 'Hedged', tone: 'green', help: 'His own spot covers the short (90-110%): a hedge, not a bet.' },
	net_long: { label: 'Net long', tone: 'cyan', help: 'His spot is larger than the short: across his wallets he is LONG this coin.' },
	partly_hedged: { label: 'Partly hedged', tone: 'yellow', help: 'His spot covers part of the short.' },
	unhedged: { label: 'Unhedged', tone: 'red', help: 'No matching spot read in his wallets: a directional short, as far as we can see.' },
	unknown: { label: 'Unknown', tone: 'grey', help: 'A balance read failed, so the coverage is a lower bound.' }
};

export const FILTERS = [
	{ value: 'all', label: 'All' },
	{ value: 'his', label: 'His' },
	{ value: 'suspect', label: 'Suspects' },
	{ value: 'linked', label: 'Linked' },
	{ value: 'other', label: 'History & ruled out' }
];

const EVM = /^0x[0-9a-fA-F]{40}$/;
const BASE58 = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;

/** 'evm', 'solana' or null for anything that is not a complete address. */
export function addressKind(address) {
	if (typeof address !== 'string') return null;
	const a = address.trim();
	if (EVM.test(a)) return 'evm';
	if (BASE58.test(a)) return 'solana';
	return null;
}

export function shortAddress(address) {
	if (!address || address.length < 12) return address || '—';
	return `${address.slice(0, 6)}…${address.slice(-4)}`;
}

const EVM_EXPLORERS = {
	ethereum: ['Etherscan', 'https://etherscan.io/address/'],
	arbitrum: ['Arbiscan', 'https://arbiscan.io/address/'],
	base: ['Basescan', 'https://basescan.org/address/'],
	optimism: ['Optimism', 'https://optimistic.etherscan.io/address/'],
	polygon: ['Polygonscan', 'https://polygonscan.com/address/'],
	bsc: ['BscScan', 'https://bscscan.com/address/']
};

/**
 * Explorer links for one address, built from the FULL address only. Any EVM
 * address is also a Hyperliquid address, so Hypurrscan always comes first:
 * the mission ends every trail by asking Hyperliquid.
 * @returns {{label: string, url: string}[]}
 */
export function explorerLinks(address, chains = []) {
	const kind = addressKind(address);
	if (!kind) return [];
	const a = encodeURIComponent(address.trim());
	if (kind === 'solana') {
		return [
			{ label: 'Solscan', url: `https://solscan.io/account/${a}` },
			{ label: 'Solana Explorer', url: `https://explorer.solana.com/address/${a}` },
			{ label: 'Arkham', url: `https://arkm.com/explorer/address/${a}` }
		];
	}
	const out = [{ label: 'Hypurrscan', url: `https://hypurrscan.io/address/${a}` }];
	const seen = new Set();
	for (const chain of chains || []) {
		const e = EVM_EXPLORERS[chain];
		if (e && !seen.has(chain)) {
			seen.add(chain);
			out.push({ label: e[0], url: `${e[1]}${a}` });
		}
	}
	if (!seen.has('ethereum')) out.push({ label: 'Etherscan', url: `${EVM_EXPLORERS.ethereum[1]}${a}` });
	out.push({ label: 'Arkham', url: `https://arkm.com/explorer/address/${a}` });
	out.push({ label: 'DeBank', url: `https://debank.com/profile/${a}` });
	return out;
}

/** Only an https link is ever rendered from the data file. */
export function safeUrl(url) {
	if (typeof url !== 'string') return null;
	try {
		const u = new URL(url);
		return u.protocol === 'https:' ? u.href : null;
	} catch {
		return null;
	}
}

/** Curated sources, with anything that is not an https link dropped. */
export function sourceLinks(row) {
	return (row?.sources || [])
		.map((s) => ({ label: s?.label || 'Source', url: safeUrl(s?.url) }))
		.filter((s) => s.url);
}

const isNum = (x) => typeof x === 'number' && Number.isFinite(x);

export function money(v) {
	if (!isNum(v)) return '—';
	const sign = v < 0 ? '−' : '';
	const a = Math.abs(v);
	if (a >= 1e9) return `${sign}$${(a / 1e9).toFixed(2)}B`;
	if (a >= 1e6) return `${sign}$${(a / 1e6).toFixed(2)}M`;
	if (a >= 1e3) return `${sign}$${(a / 1e3).toFixed(1)}K`;
	return `${sign}$${a.toFixed(2)}`;
}

export function quantity(v) {
	if (!isNum(v)) return '—';
	const a = Math.abs(v);
	const digits = a >= 1e6 ? 0 : a >= 1 ? 2 : 4;   // 195,499.95 against 195,500 is the point
	return v.toLocaleString('en-US', { maximumFractionDigits: digits });
}

export function pct(v) {
	if (!isNum(v)) return '—';
	return `${Math.round(v * 100)}%`;
}

function day(ts) {
	if (ts == null || ts === '') return null;
	const ms = typeof ts === 'number' ? (ts < 1e12 ? ts * 1000 : ts) : Date.parse(ts);
	return Number.isFinite(ms) ? new Date(ms).toISOString().slice(0, 10) : null;
}

const ROLE = { user: 'account', subAccount: 'sub-account', vault: 'vault', agent: 'agent wallet' };

/**
 * One line on what Hyperliquid says about this address. An empty account is
 * still an account: only userRole "missing" means there is none.
 */
export function hlLine(row) {
	if (addressKind(row?.address) === 'solana') return 'Solana address';
	const hl = row?.hl;
	if (!hl || hl.on_hl == null) return 'Not read on Hyperliquid';
	if (hl.on_hl === false) {
		if (ROLE[hl.role]) return `Hyperliquid ${ROLE[hl.role]}, empty now`;
		return hl.role === 'missing' ? 'No Hyperliquid account' : 'Nothing on Hyperliquid';
	}
	const parts = [`${money(hl.value)} on Hyperliquid`];
	if (hl.role && hl.role !== 'user' && ROLE[hl.role]) parts[0] += ` (${ROLE[hl.role]})`;
	if (isNum(hl.perp_value) && hl.value_source !== 'close watch' && Math.abs(hl.perp_value - (hl.value || 0)) > 1)
		parts.push(`perp ${money(hl.perp_value)}`);
	if (hl.positions) parts.push(`${hl.positions} position${hl.positions === 1 ? '' : 's'}`);
	if (isNum(hl.month_volume) && hl.month_volume > 0) parts.push(`${money(hl.month_volume)} traded in 30 days`);
	const last = day(hl.last_fill_ms);
	if (last) parts.push(`last fill ${last}`);
	return parts.join(' · ');
}

/** The name a counterparty goes by on this page, or its short address. */
export function nameOf(address, doc) {
	if (!address) return '—';
	const key = addressKind(address) === 'evm' ? address.toLowerCase() : address;
	const row = (doc?.wallets || []).find((r) => r.address === key);
	return row?.label || shortAddress(address);
}

/** A row's money movements as display lines, largest first. */
export function flowLines(row, doc) {
	return (row?.flows || []).map((f) => {
		const size = isNum(f.usd)
			? money(f.usd)
			: isNum(f.amount)
				? `${quantity(f.amount)} ${f.asset || ''}`.trim()
				: 'amount unread';
		const asset = isNum(f.usd) && f.asset ? ` ${f.asset}` : '';
		const who = f.counterparty ? nameOf(f.counterparty, doc) : 'unknown';
		const span = [day(f.first), day(f.last)].filter(Boolean);
		const when = span.length === 2 && span[0] !== span[1] ? `${span[0]} → ${span[1]}` : span[0] || '';
		return {
			dir: f.direction === 'in' ? 'in' : 'out',
			text: `${f.direction === 'in' ? '← from' : '→ to'} ${who}: ${size}${asset}`,
			meta: [f.via, f.count ? `${f.count}×` : null, when].filter(Boolean).join(' · '),
			counterparty: f.counterparty || null
		};
	});
}

/** Detector readings beyond the write-up: tier, casebook rank, perimeter role, sentinel. */
export function readingLines(row) {
	const out = [];
	if (row?.ruling?.verdict) {
		out.push(`Operator ruling: ${row.ruling.verdict.replace('_', ' ')}${row.ruling.note ? ` (${row.ruling.note})` : ''}`);
	}
	if (row?.perimeter?.role) out.push(`Perimeter: ${row.perimeter.role} (weight ${row.perimeter.weight})`);
	if (row?.tier) out.push(`Roster: ${row.tier}${row.vectors?.length ? ` on ${row.vectors.join(', ')}` : ''}`);
	const cb = row?.casebook;
	if (cb && (cb.rank || isNum(cb.p))) {
		out.push(`Casebook${cb.rank ? ` #${cb.rank}` : ''}${isNum(cb.p) ? `: ${(cb.p * 100).toFixed(1)}% likely his` : ''}${cb.families?.length ? ` (${cb.families.join(', ')})` : ''}`);
	}
	const s = row?.sentinel;
	if (s) {
		out.push(`Deposit sentinel: his wallets paid it ${money(s.cluster_paid_usd)}${s.outside_senders?.length ? `; ${s.outside_senders.length} outside sender(s)` : '; no outside sender'}`);
	}
	if (row?.solana?.last_activity) out.push(`Solana watch: last activity ${day(row.solana.last_activity)}`);
	return out;
}

function matches(row, q) {
	if (!q) return true;
	const hay = [row.address, row.label, row.headline, ...(row.evidence || []), ...(row.basis || []),
		...(row.chains || [])].join(' ').toLowerCase();
	return q.split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
}

function statusMatches(row, status) {
	if (!status || status === 'all') return true;
	if (status === 'other') return row.status === 'historical' || row.status === 'ruled_out';
	return row.status === status;
}

/**
 * The page's sections: each group of the document with the rows that pass the
 * filters, in the builder's order. Empty groups are dropped.
 */
export function connectedView(doc, { query = '', status = 'all' } = {}) {
	if (!doc) return [];
	const q = (query || '').trim().toLowerCase();
	const rows = (doc.wallets || []).filter((r) => addressKind(r.address) && statusMatches(r, status) && matches(r, q));
	return (doc.groups || [])
		.map((g) => ({ ...g, rows: rows.filter((r) => r.group === g.id) }))
		.filter((g) => g.rows.length);
}

export function statusCounts(doc) {
	const out = { all: 0, his: 0, suspect: 0, linked: 0, other: 0 };
	for (const r of doc?.wallets || []) {
		if (!addressKind(r.address)) continue;
		out.all += 1;
		if (r.status in out) out[r.status] += 1;
		else out.other += 1;
	}
	return out;
}

/** The hedge table, with the words each row needs. */
export function hedgeRows(doc) {
	return (doc?.hedges || []).map((h) => {
		const reading = READING[h.reading] || READING.unknown;
		const where = (h.holdings || [])
			.filter((x) => isNum(x.underlying) && x.underlying > 0 && x.underlying >= (h.short || 0) * 1e-6)
			.map((x) => `${quantity(x.amount)} ${x.token} in ${nameOf(x.wallet, doc)}`);
		const unread = (h.holdings || []).filter((x) => x.underlying == null).length;
		const net = isNum(h.net) && Math.abs(h.net) > 0
			? `${h.net > 0 ? 'net long' : 'net short'} ${quantity(Math.abs(h.net))} ${h.coin}${isNum(h.net_usd) ? ` (${money(Math.abs(h.net_usd))})` : ''}`
			: 'flat';
		return {
			coin: h.coin,
			short: `${quantity(h.short)} ${h.coin}`,
			shortUsd: money(h.short_usd),
			spot: `${quantity(h.spot)} ${h.coin}`,
			coverage: pct(h.coverage),
			reading,
			net,
			where: where.length ? where : ['none read'],
			incomplete: !h.complete,
			unread
		};
	});
}

/** One sentence on how much of his short book his own spot covers. */
export function hedgeSummary(doc) {
	const b = doc?.book;
	if (!b || !isNum(b.short_usd) || !b.short_usd) return null;
	if (!isNum(b.hedged_share)) {
		return `His book is ${money(b.short_usd)} short and ${money(b.long_usd)} long across `
			+ `${b.positions} positions. How much of it his own spot covers was not read in this build.`;
	}
	return `${pct(b.hedged_share)} of his ${money(b.short_usd)} short notional is covered by spot `
		+ `in his own wallets (${money(b.hedged_short_usd)}); his longs total ${money(b.long_usd)} `
		+ `across ${b.positions} positions.`;
}

/** Inputs the builder could not read: the page says so instead of looking empty. */
export function unavailableInputs(doc) {
	return Object.entries(doc?.inputs || {})
		.filter(([, v]) => v && v.ok === false)
		.map(([k, v]) => `${k}${v.error ? ` (${v.error})` : ''}`);
}

/** The phone's Linked tab: the same sections, each capped, his first. */
export function linkedFeed(doc, perGroup = 12) {
	return connectedView(doc).map((g) => ({ ...g, more: Math.max(0, g.rows.length - perGroup), rows: g.rows.slice(0, perGroup) }));
}

/** The phone's first list: his Hyperliquid accounts, the ones to follow. */
export function hisAccounts(doc) {
	if (!doc || typeof doc !== 'object') return [];
	return connectedView(doc).find((g) => g.id === 'his_hl')?.rows || [];
}
