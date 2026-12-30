// src/lib/api.js
// Data fetching utility — reads JSON from GitHub raw content

const OWNER = 'Jayesh137';
const REPO = 'Ezekiel';
const BRANCH = 'main';
// VITE_RAW_BASE serves the data from elsewhere (a local tree, to verify the
// dashboard before its data reaches main); the default is the committed main branch.
const RAW_BASE = (import.meta.env && import.meta.env.VITE_RAW_BASE)
	|| `https://raw.githubusercontent.com/${OWNER}/${REPO}/${BRANCH}`;

/**
 * Fetch a JSON file from the repo.
 * @param {string} path - Path relative to repo root (e.g., "data/fills/2026-02-19.json")
 * @returns {Promise<any>}
 */
export async function fetchJSON(path, options) {
	const url = `${RAW_BASE}/${path}`;
	try {
		const resp = await fetch(url, options);
		if (!resp.ok) return null;
		return await resp.json();
	} catch {
		return null;
	}
}

// Revalidate the live snapshots when a phone resumes. Historical downloads
// keep their normal caching and have no phone-sized time limit.
export async function currentSnapshot(path) {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), 20000);
	try {
		return await fetchJSON(path, { cache: 'no-cache', signal: controller.signal });
	} finally {
		clearTimeout(timer);
	}
}

export async function fetchReviewSignals() {
	const [queue, watch, other] = await Promise.all([
		currentSnapshot('data/identity/review.json'),
		currentSnapshot('data/feed_health/watch.json'),
		currentSnapshot('data/feed_health/other.json')
	]);
	return { queue, watch, other };
}

/**
 * Fetch the data index which lists all available data files.
 * @returns {Promise<object|null>}
 */
export async function fetchIndex() {
	return currentSnapshot('data/index.json');
}

/**
 * Fetch latest snapshot for a data type.
 * @param {string} dataType - e.g., "positions", "account", "scans"
 */
export async function fetchLatest(dataType) {
	return fetchJSON(`data/${dataType}/latest.json`);
}

/** Small optional reports; no per-wallet or raw-history downloads. */
export async function fetchDiscovery() {
	const keys = ['discovery', 'routes', 'investigations', 'quality', 'accounting'];
	const [reports, signals, state] = await Promise.all([
		Promise.all(keys.map(fetchLatest)), fetchReviewSignals(), fetchJSON('data/discovery/state.json')
	]);
	return { ...Object.fromEntries(keys.map((key, i) => [key, reports[i]])),
		state, signals };
}

/**
 * Fetch daily records for a data type and date.
 * @param {string} dataType - e.g., "fills", "funding"
 * @param {string} date - YYYY-MM-DD
 */
export async function fetchDaily(dataType, date) {
	return fetchJSON(`data/${dataType}/${date}.json`);
}

/**
 * Fetch the behavioral fingerprint.
 */
export async function fetchFingerprint() {
	return fetchJSON('profile/fingerprint.json');
}

/**
 * Fetch the trader profile.
 */
export async function fetchProfile() {
	return fetchJSON('profile/trader_profile.json');
}

/**
 * Fetch scanner results.
 */
export async function fetchScanResults() {
	return fetchJSON('data/scans/latest.json');
}

/**
 * Fetch persisted candidate wallet watchlist.
 */
export async function fetchCandidates() {
	return fetchJSON('data/candidates/latest.json');
}

/**
 * Fetch fund-flow tracing findings.
 */
export async function fetchFundFlows() {
	return fetchJSON('data/fund_flows/latest.json');
}

/**
 * Fetch Hyperliquid-native transfer counterparties (send / internalTransfer /
 * spotTransfer). These are wallets the target moved funds to/from entirely inside
 * Hyperliquid — the most likely migration path, invisible to L1 tracing.
 */
export async function fetchHlTransfers() {
	return fetchJSON('data/hl_transfers/latest.json');
}

/**
 * Fetch the transfer graph: normalised transfer edges plus classified and
 * confidence-scored wallets discovered outward from the target.
 */
export async function fetchTransferGraph() {
	return fetchJSON('data/transfer_graph/latest.json');
}

/**
 * Fetch the wallet roster: every detector's output merged into one ranked list,
 * tiered on how many INDEPENDENT vectors support each wallet.
 */
export async function fetchRoster() {
	return fetchJSON('data/roster/latest.json');
}

/**
 * Fetch the unified migration risk score (0-100 with contributing factors).
 */
export async function fetchRisk() {
	return fetchJSON('data/risk/latest.json');
}

/**
 * Fetch deposit/withdrawal correlation matches (re-linked across a CEX gap).
 */
export async function fetchCorrelations() {
	return fetchJSON('data/correlations/latest.json');
}

/**
 * Fetch the close watch: every wallet read per-run by watch.yml — the
 * operator's own `config.watch_wallets` plus every roster CONFIRMED/PROBABLE.
 *
 * Nothing on this dashboard read it until 2026-09-12, so the one reading that
 * shows a migration in progress — capital leaving him and appearing somewhere
 * else, as `size_ratio` — existed only in the JSON and in alert text.
 */
export async function fetchWatchlist() {
	return fetchJSON('data/watchlist/latest.json');
}

/**
 * Fetch withdrawal pairing: every HL withdrawal matched to where it landed,
 * by the Arbitrum bridge and by Circle/CCTP. An unresolved one is money that
 * left to an address nobody can name.
 */
export async function fetchWithdrawals() {
	return fetchJSON('data/withdrawals/latest.json');
}

/**
 * Fetch scan history across all dates to track wallet score trends.
 * @param {object} index - Data index with files.scans dates
 */
export async function fetchScanHistory(index) {
	const dates = index?.files?.scans || [];
	if (!dates.length) return [];
	const all = await mapLimit(dates, (d) => fetchDaily('scans', d));
	return all.filter(Boolean).flat();
}

/**
 * Fetch portfolio data (hourly account value + PnL history from HL API).
 */
export async function fetchPortfolio() {
	const data = await fetchJSON('data/portfolio/latest.json');
	if (!data || !Array.isArray(data)) return null;
	// Structure: [["day", { accountValueHistory: [[ts, val], ...], pnlHistory: [[ts, val], ...] }]]
	const entry = data.find(d => d[0] === 'day');
	if (!entry) return null;
	return entry[1];
}

/**
 * Fetch account snapshots across all dates using index.account_snapshots.
 * Fetches in batches to avoid overwhelming GitHub.
 * @param {object} index - The data index with account_snapshots map
 * @returns {Promise<Array<{time, accountValue, totalPnl, marginUsed, totalNotional}>>}
 */
/**
 * Run async tasks with bounded concurrency.
 *
 * The previous fetchAccountHistory issued one Promise.all over every task —
 * ~2,600 simultaneous fetches — while its comment claimed it batched. Anything
 * fanning out over dated files must go through here.
 * @template T,R
 * @param {T[]} items
 * @param {(item: T) => Promise<R>} fn
 * @param {number} limit
 * @returns {Promise<R[]>}
 */
async function mapLimit(items, fn, limit = 8) {
	const results = new Array(items.length);
	let next = 0;
	const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
		while (next < items.length) {
			const i = next++;
			results[i] = await fn(items[i]);
		}
	});
	await Promise.all(workers);
	return results;
}

/**
 * Fetch account value history.
 *
 * Days older than the live window are compacted into `data/account/daily/{date}.json`
 * (a few KB each) by scripts/compact_data.py; recent days still have per-minute
 * snapshots. Prefers the compact form and falls back to sampling snapshots.
 * @param {object} index - The data index
 * @returns {Promise<Array<{time:number, accountValue:number, totalPnl:number, marginUsed:number, totalNotional:number}>>}
 */
export async function fetchAccountHistory(index) {
	const out = [];

	// 1. Compact daily series for archived days.
	const dailyDates = index?.account_daily || [];
	const dailyRows = await mapLimit(dailyDates, async (date) => {
		const rows = await fetchJSON(`data/account/daily/${date}.json`);
		if (!Array.isArray(rows)) return [];
		return rows.map((r) => {
			const [hh, mm] = String(r.t).split('-');
			return {
				time: new Date(`${date}T${hh}:${mm}:00Z`).getTime(),
				accountValue: r.av ?? 0,
				totalPnl: r.pnl ?? 0,
				marginUsed: r.mu ?? 0,
				totalNotional: r.ntl ?? 0
			};
		});
	});
	for (const rows of dailyRows) out.push(...rows);

	// 2. Live (un-archived) days still stored as per-minute snapshots.
	const snapMap = index?.account_snapshots || {};
	const tasks = [];
	for (const [date, files] of Object.entries(snapMap)) {
		if (dailyDates.includes(date)) continue; // already covered by the compact series
		const step = files.length > 20 ? Math.ceil(files.length / 20) : 1;
		for (let i = 0; i < files.length; i += step) tasks.push({ date, file: files[i] });
	}
	const snapRows = await mapLimit(tasks, async ({ date, file }) => {
		const data = await fetchJSON(`data/account/${date}/${file}`);
		if (!data) return null;
		const perp = data.perp || data;
		const ms = perp.marginSummary || perp.crossMarginSummary || {};
		const totalPnl = (perp.assetPositions || []).reduce(
			(sum, ap) => sum + parseFloat(ap?.position?.unrealizedPnl || 0),
			0
		);
		const [hh, mm] = file.replace('.json', '').split('-');
		return {
			time: new Date(`${date}T${hh}:${mm}:00Z`).getTime(),
			accountValue: parseFloat(ms.accountValue || 0),
			totalPnl,
			marginUsed: parseFloat(ms.totalMarginUsed || 0),
			totalNotional: parseFloat(ms.totalNtlPos || 0)
		};
	});
	for (const r of snapRows) if (r) out.push(r);

	return out.sort((a, b) => a.time - b.time);
}

/**
 * Fetch all funding data across all available dates.
 * @param {object} index - The data index object
 */
export async function fetchAllFunding(index) {
	const dates = index?.files?.funding || [];
	if (!dates.length) return [];
	const all = await mapLimit(dates, (d) => fetchDaily('funding', d));
	return all.flat().filter(Boolean).sort((a, b) => (a.time || 0) - (b.time || 0));
}

/**
 * Effective match thresholds, as resolved by the backend for the latest scan.
 *
 * The backend adapts thresholds to the self-match ceiling from the backtest
 * (typically ~0.51/0.46/0.41, not the raw 0.90/0.80/0.65 in config.json). The
 * dashboard used to hardcode 0.90/0.80, so a wallet that emailed as a HIGH match
 * rendered as unremarkable grey. Always tier through these.
 * @param {object|null} scan - data/scans/latest.json
 * @returns {{high:number, medium:number, low:number, source:string}}
 */
/**
 * Which validation policy produced this sweep's dispositions.
 *
 * CURRENT_VALIDATED             — self-match passed; thresholds proven now.
 * CARRIED_FORWARD               — self-match inconclusive; reusing the last
 *                                 proven ceiling (same scoring schema).
 * POPULATION_WATCHLIST_FALLBACK — unvalidated; candidates ranked against the
 *                                 measured population, capped at WATCHLIST
 *                                 unless independently corroborated.
 * OBSERVING                     — unvalidated and calibration too small; evidence
 *                                 retained, nothing alerts.
 * @param {object|null} scan - data/scans/latest.json
 */
export function getPolicy(scan) {
	const policy = scan?.policy ?? null;
	const detail = scan?.policy_detail ?? {};
	const LABEL = {
		CURRENT_VALIDATED: 'Validated',
		CARRIED_FORWARD: 'Carried forward',
		POPULATION_WATCHLIST_FALLBACK: 'Population fallback',
		OBSERVING: 'Observing'
	};
	const ALERTS_ENABLED = {
		CURRENT_VALIDATED: true,
		CARRIED_FORWARD: true,
		POPULATION_WATCHLIST_FALLBACK: 'corroborated-only',
		OBSERVING: false
	};
	return {
		policy,
		label: LABEL[policy] ?? policy ?? 'unknown',
		behaviouralAlerts: ALERTS_ENABLED[policy] ?? false,
		schema: detail.scoring_schema ?? null,
		validatedAt: detail.validated_at ?? null,
		provenance: detail.provenance ?? null,
		carryForwardRejected: detail.carry_forward_rejected ?? null,
		validationRejected: detail.validation_rejected ?? null
	};
}

/**
 * How long a fund-movement signal counts as "happening now".
 *
 * Mirrors RECENT_SIGNAL_DAYS in src/risk.py. fund_flows/latest.json keeps its
 * last 100 findings with no expiry, so an unbounded check latches on forever:
 * the backend expired two 33-day-old deposited_to_hl findings (l1_outbound
 * false) while this banner still showed CRITICAL about them, every day, for a
 * month. A banner that is always red is not a signal.
 */
export const RECENT_SIGNAL_DAYS = 21;

/**
 * Is this signal recent enough to describe the present?
 *
 * Accepts an ISO string or epoch milliseconds. A missing or unparseable
 * timestamp is treated as ancient, matching risk._detected_ts — an undated
 * finding must not be able to latch a banner on.
 * @param {string|number|null|undefined} when
 * @param {number} [days]
 * @returns {boolean}
 */
export function isRecentSignal(when, days = RECENT_SIGNAL_DAYS) {
	if (when == null) return false;
	const ms = typeof when === 'number' ? when : Date.parse(when);
	if (!Number.isFinite(ms) || ms <= 0) return false;
	return Date.now() - ms <= days * 86_400_000;
}

/**
 * Alert delivery health, written by src/alerts.py on every send attempt.
 *
 * Email cannot report its own failure, and a failed send does not fail the job —
 * so a dead output channel is invisible from the Actions tab. An audit on
 * 2026-08-12 found 25 candidates promoted to ALERT and not one delivered, with
 * the SMTP check having failed once in July and never been re-run. This is the
 * signal that makes that state legible.
 */
export async function fetchAlertHealth() {
	return currentSnapshot('data/alerts/latest.json');
}

/**
 * Is the alerting channel dead, and how badly?
 * Returns null when there is nothing to report.
 * @param {object|null} health - data/alerts/latest.json
 */
export function getAlertDelivery(health) {
	if (!health) return null;
	// Withheld is NOT a fault and never contributes to `down`: INFO is routed
	// to no channel on purpose, so those alerts live here and on the dashboard
	// by design. It is surfaced anyway, because a policy that withholds alerts
	// should not also hide how much it is withholding. Absent (a health file
	// written before the split) means we do not know, so it claims nothing.
	const withheld = Number(health.suppressed) || 0;
	if (health.healthy) {
		return {
			down: false,
			withheld,
			msg: `Alerting healthy — last delivered ${health.last_success_at ?? 'unknown'}.`
		};
	}
	const n = health.undelivered ?? health.consecutive_failures ?? 0;
	return {
		down: true,
		undelivered: n,
		withheld,
		since: health.last_failure_at,
		reason: health.last_failure_reason,
		msg:
			`ALERTING IS DOWN — ${n} alert${n === 1 ? '' : 's'} not delivered. ` +
			`You will not be told if the trader migrates. ${health.last_failure_reason ?? ''}`
	};
}

/**
 * How much room the scorer has between a known stranger and the target's own
 * self-match, as published by the backend. Null when nothing was validated.
 * @param {object|null} scan - data/scans/latest.json
 */
export function getSeparation(scan) {
	return scan?.separation ?? null;
}

/**
 * Where a score sits between stranger territory and the trader himself.
 *
 * Mirrors thresholds.separation_position. 0 means it scores like a known
 * stranger, 1 means it scores as much like the target as the target does against
 * his own history. A raw percentage cannot convey this, because the meaningful
 * range is not 0..1 — on live data it is 0.45..0.5365, so 52% and 45% are much
 * further apart in meaning than they look.
 * @param {number} score
 * @param {object|null} sep
 * @returns {number|null}
 */
export function separationPosition(score, sep) {
	if (!sep) return null;
	const span = sep.ceiling - sep.best_stranger;
	if (!(span > 0) || !Number.isFinite(score)) return null;
	return Math.max(0, Math.min(1, (score - sep.best_stranger) / span));
}

/**
 * One sentence an operator can act on, qualifying what a tier badge is worth.
 * @param {object|null} sep
 */
export function separationCaveat(sep) {
	if (!sep) return null;
	const pct = (n) => `${(n * 100).toFixed(1)}%`;
	const base =
		`The alert bar sits ${pct(sep.alert_headroom)} above what a known stranger ` +
		`already scores (${pct(sep.best_stranger)}), and the confirmed band is ` +
		`${pct(sep.confirmed_band)} wide.`;
	if (sep.quality === 'THIN') {
		return `${base} That is a narrow separation — treat a match as a lead to check, not a finding.`;
	}
	if (sep.quality === 'MODERATE') {
		return `${base} Moderate separation — corroborate before acting.`;
	}
	return `${base} A wide separation for this scorer.`;
}

/**
 * How well a candidate matches the target *now*.
 *
 * Mirrors utils.candidate_current_score in the backend. `best_score` is a
 * high-water mark that only ratchets up, so tiering on it made the dashboard
 * assert a peak the wallet had already left — live data had a candidate showing
 * "75.1%" whose current score was 61.2%. The backend scores, grades and alerts
 * on the current value, and the displayed tier has to be the emailed tier.
 *
 * `best_score` is still the right thing to show as a labelled peak (the Recovery
 * table shows both); it is just not the answer to "does this wallet match?".
 * @param {{latest_score?:number, best_score?:number}|null|undefined} c
 * @returns {number}
 */
export function currentScore(c) {
	const v = c?.latest_score ?? c?.best_score;
	return typeof v === 'number' && Number.isFinite(v) ? v : 0;
}

/**
 * The candidate that matches best right now.
 *
 * candidates/latest.json is persisted sorted by best_score, so [0] is the
 * all-time leader rather than the current one. Re-rank instead of trusting the
 * file order, or the dashboard names a different wallet than risk.py does.
 * @param {Array<object>|null|undefined} cands
 * @returns {object|null}
 */
export function topCandidate(cands) {
	if (!Array.isArray(cands) || cands.length === 0) return null;
	return cands.reduce((best, c) => (currentScore(c) > currentScore(best) ? c : best));
}

export function getThresholds(scan) {
	const t = scan?.thresholds;
	if (t && typeof t.high === 'number') return t;
	// Pre-compaction scans stored raw config keys; fall back so old data still renders.
	if (t && typeof t.similarity_high === 'number') {
		return {
			high: t.similarity_high,
			medium: t.similarity_medium,
			low: t.similarity_low,
			source: 'legacy'
		};
	}
	return { high: 0.9, medium: 0.8, low: 0.65, source: 'default' };
}

/**
 * Tier label for a score under the given thresholds. Mirrors src/thresholds.py.
 * @param {number} score
 * @param {{high:number, medium:number, low:number}} th
 * @returns {'CONFIRMED'|'WATCH'|'WEAK'|'BACKGROUND'}
 */
export function tierFor(score, th) {
	if (score >= th.high) return 'CONFIRMED';
	if (score >= th.medium) return 'WATCH';
	if (score >= th.low) return 'WEAK';
	return 'BACKGROUND';
}

/**
 * Badge class for a score, tiered against the backend's effective thresholds.
 * @param {number} score
 * @param {{high:number, medium:number, low:number}} th
 */
export function badgeFor(score, th) {
	const tier = tierFor(score, th);
	if (tier === 'CONFIRMED') return 'badge-green';
	if (tier === 'WATCH') return 'badge-yellow';
	if (tier === 'WEAK') return 'badge-cyan';
	return 'badge-grey';
}

/**
 * Format a USD value.
 * @param {number} val
 * @returns {string}
 */
export function formatUSD(val) {
	if (val == null) return '—';
	// The sign goes before the currency symbol ("−$36.19M", not "$-36.19M"), and
	// as a true minus so it is the same width as "+" in tabular figures.
	const sign = val < 0 ? '−' : '';
	const a = Math.abs(val);
	if (a >= 1_000_000) return `${sign}$${(a / 1_000_000).toFixed(2)}M`;
	if (a >= 1_000) return `${sign}$${(a / 1_000).toFixed(1)}K`;
	return `${sign}$${a.toFixed(2)}`;
}

/**
 * Format a percentage.
 * @param {number} val - Decimal (e.g., 0.85)
 * @returns {string}
 */
export function formatPct(val) {
	if (val == null) return '—';
	return `${(val * 100).toFixed(1)}%`;
}

/**
 * Shorten a wallet address.
 * @param {string} addr
 * @returns {string}
 */
export function shortAddr(addr) {
	if (!addr || addr.length < 10) return addr || '—';
	return `${addr.slice(0, 6)}...${addr.slice(-4)}`;
}

// --- explorer links ----------------------------------------------------------
// Single source of truth. Wallet addresses go to Hypurrscan; building the URL
// inline at each call site is how a shortened LABEL ends up in an href.

const HYPURRSCAN = 'https://hypurrscan.io';

/**
 * Is this a complete, well-formed EVM address?
 * A shortened label such as "0x45d2...4029" fails here by design.
 * @param {unknown} addr
 * @returns {boolean}
 */
export function isAddress(addr) {
	return typeof addr === 'string' && /^0x[0-9a-fA-F]{40}$/.test(addr.trim());
}

/**
 * Hypurrscan address page for a wallet, or null when the value is empty,
 * partial or malformed — callers must render plain text rather than a dead link.
 * Casing is preserved so a checksummed address stays checksummed.
 * @param {string} addr
 * @returns {string|null}
 */
export function addressUrl(addr) {
	if (!isAddress(addr)) return null;
	return `${HYPURRSCAN}/address/${encodeURIComponent(addr.trim())}`;
}

/**
 * Transaction link. Transactions are NOT addresses: Hyperliquid hashes resolve
 * on Hypurrscan, Arbitrum ones only on Arbiscan.
 * @param {{ref?: string, chain?: string}|string} hop
 * @param {string} [chain]
 * @returns {string|null}
 */
export function explorerTx(hop, chain) {
	const ref = typeof hop === 'string' ? hop : hop?.ref;
	const on = (typeof hop === 'string' ? chain : hop?.chain) || '';
	if (!ref || !/^0x[0-9a-fA-F]{6,}$/.test(String(ref).trim())) return null;
	const hash = encodeURIComponent(String(ref).trim());
	if (on === 'hyperevm') return 'https://hyperevmscan.io/tx/' + hash;
	return on === 'arbitrum'
		? `https://arbiscan.io/tx/${hash}`
		: `${HYPURRSCAN}/tx/${hash}`;
}

/**
 * Format a timestamp (ms) to readable date/time.
 * @param {number} ms
 * @returns {string}
 */
export function formatTime(ms) {
	if (!ms) return '—';
	return new Date(ms).toLocaleString('en-US', {
		month: 'short', day: 'numeric',
		hour: '2-digit', minute: '2-digit',
		hour12: false
	});
}

/**
 * Compute how many minutes ago data/index.json was last updated.
 * @param {object|null} index
 * @returns {number|null}
 */
export function getDataFreshnessMinutes(index) {
	if (!index?.last_updated) return null;
	const stamp = new Date(index.last_updated).getTime();
	if (!Number.isFinite(stamp) || stamp > Date.now() + 60000) return null;
	return Math.max(0, Math.round((Date.now() - stamp) / 60000));
}

/**
 * Derive the global alert state from fund flows, candidates, and HL-native transfers.
 * Returns null when everything is normal, or an object { level, msg, wallet? }.
 * @param {object|null} fundFlows
 * @param {object|null} candidates
 * @param {object|null} hlTransfers
 */
export function getAlertState(fundFlows, candidates, hlTransfers, scan = null) {
	const findings = (fundFlows?.findings || []).filter((f) => isRecentSignal(f.detected_at));
	const cands = candidates?.candidates || [];
	// Tier against the backend's effective thresholds. Hardcoding 0.90/0.80 here
	// meant the banner stayed silent on wallets the backend had already emailed
	// about as HIGH matches (live example: a 0.749 top candidate).
	const th = getThresholds(scan);

	if (findings.some(f => f.deposited_to_hl)) {
		return { level: 'critical', msg: 'Fund trace found a wallet that deposited to Hyperliquid.' };
	}
	// Large in-platform outbound transfer to a wallet that isn't already known-linked.
	// Bounded by last_seen_ms, matching risk._gather_signals — the variable was
	// already called freshOut but nothing checked that it was fresh.
	const freshOut = (hlTransfers?.counterparties || [])
		.filter(c => !c.known_self && c.total_out_usd >= 50000 && isRecentSignal(c.last_seen_ms))
		.sort((a, b) => b.total_out_usd - a.total_out_usd)[0];
	if (freshOut) {
		return { level: 'critical', msg: `Target sent ${formatUSD(freshOut.total_out_usd)} to a new wallet inside Hyperliquid.`, wallet: freshOut.wallet };
	}
	if (findings.length > 0) {
		return { level: 'warn', msg: 'Outbound USDC transfers detected from target wallet.' };
	}
	const top = topCandidate(cands);
	const score = top ? currentScore(top) : null;
	if (typeof score === 'number' && score > 0) {
		const pct = (score * 100).toFixed(1);
		if (score >= th.high) {
			return { level: 'high', msg: `Confirmed behavioral match at ${pct}%`, wallet: top.wallet };
		}
		if (score >= th.medium) {
			return { level: 'medium', msg: `Strong behavioral lead at ${pct}%`, wallet: top.wallet };
		}
		if (score >= th.low) {
			return { level: 'watch', msg: `Watchlisted behavioral lead at ${pct}%`, wallet: top.wallet };
		}
	}
	return null;
}

export { RAW_BASE };

// --- tripwires --------------------------------------------------------------------
// Mirrors src/feed_health.py: each detector's own latest.json, the timestamp it
// writes, and the age past which it is treated as stopped. Keep the two in step.

export const DETECTOR_FEEDS = [
	{ name: 'Base tip', path: 'data/base/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Base history', path: 'data/base_history/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Relay tripwire', path: 'data/relays/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Solana wallet', path: 'data/solana/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Bridge destinations', path: 'data/bridge_destinations/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Hedge match', path: 'data/hedge_match/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'GCR tripwire', path: 'data/gcr_wallets/latest.json', key: 'computed_at', limitMin: 4320 },
	{ name: 'Close watch', path: 'data/watchlist/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Deposit-address sentinels', path: 'data/deposit_sentinels/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Circle flows', path: 'data/circle_flows/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Migration risk', path: 'data/risk/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Roster', path: 'data/roster/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'HL account surface', path: 'data/hl_surface/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Identities', path: 'data/identity/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Shared agents', path: 'data/agent_links/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Dormancy handoff', path: 'data/dormancy/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Behavioural scan', path: 'data/scans/latest.json', key: 'scan_time', limitMin: 720 },
	{ name: 'Amount correlation', path: 'data/correlations/latest.json', key: 'computed_at', limitMin: 2160 },
	{ name: 'Public wallet discovery', path: 'data/discovery/latest.json', key: 'last_successful_read_ms', limitMin: 720 },
	{ name: 'Funding route index', path: 'data/routes/latest.json', key: 'computed_at_ms', limitMin: 720 },
	{ name: 'Successor investigations', path: 'data/investigations/latest.json', key: 'computed_at_ms', limitMin: 720 },
	{ name: 'Boundary attribution', path: 'data/boundary/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'His perimeter', path: 'data/perimeter/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Funding provenance', path: 'data/provenance/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Split funding', path: 'data/rotations/latest.json', key: 'computed_at', limitMin: 720, checkPartial: true },
	{ name: 'TWAP mirror', path: 'data/twap_mirror/latest.json', key: 'computed_at', limitMin: 720, checkPartial: true },
	{ name: 'Casebook', path: 'data/casebook/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Transfer graph', path: 'data/transfer_graph/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'Live tape', path: 'data/tape/latest.json', key: 'computed_at', limitMin: 360 },
	{ name: 'Execution program', path: 'data/execution_program/latest.json', key: 'computed_at', limitMin: 720 },
	{ name: 'X profiles', path: 'data/x_watch/latest.json', key: 'computed_at', limitMin: 360 }
];

/** His X accounts' watch (scripts/check_x_profiles.py); null when unreadable. */
export async function fetchXWatch() {
	return fetchJSON('data/x_watch/latest.json');
}

/**
 * One feed's freshness verdict. Pure. A missing or undated file is never
 * "fresh": a detector that wrote nothing looks exactly like a quiet target.
 * @returns {{status: 'fresh'|'stale'|'missing', ageMin: number|null}}
 */
export function feedFreshness(doc, key, limitMin, nowMs = Date.now()) {
	if (!doc || typeof doc !== 'object') return { status: 'missing', ageMin: null };
	const t = typeof doc[key] === 'number' ? doc[key] : Date.parse(doc[key]);
	if (!Number.isFinite(t) || t > nowMs + 60000) return { status: 'missing', ageMin: null };
	const ageMin = Math.max(0, Math.round((nowMs - t) / 60000));
	return { status: ageMin > limitMin ? 'stale' : 'fresh', ageMin };
}

/**
 * Feeds that are writing on time but blind (src/feed_health.py `blind`), as
 * lower-cased feed name -> ISO time the blindness was first seen. Each workflow
 * keeps its own group file; a missing file means nothing is known to be blind.
 */
export function blindSince(...groups) {
	const out = {};
	for (const g of groups) {
		for (const [name, since] of Object.entries(g?.blind_since || {})) {
			out[name.toLowerCase()] = since;
		}
	}
	return out;
}

// The cross-checking jobs can be one cycle behind a new snapshot. Counts
// in that snapshot give an immediate warning without changing alert policy.
function coverageGap(doc, feed) {
	const count = (n) => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString('en-GB') : null;
	if (feed.name === 'Transfer graph') {
		const activity = doc.health?.expansion?.activity_readings;
		if (activity?.lookups > 0) {
			const missed = (activity.failed ?? 0) + (activity.partial ?? 0);
			if (missed > 0) return `${missed} of ${activity.lookups} activity readings incomplete`;
		}
	}
	if (feed.name === 'Deposit-address sentinels' && doc.substrate_files?.unreadable?.length) {
		return `${doc.substrate_files.unreadable.length} transfer files unreadable`;
	}
	if (feed.name === 'Base history' && (doc.complete !== true || doc.read_ok !== true)) {
		const progress = count(doc.blocks_read);
		const reason = doc.read_ok === false ? 'Read interrupted' : 'Backfill in progress';
		return progress === null ? reason : `${reason} · ${progress} blocks read this run`;
	}
	if (feed.name === 'TWAP mirror' && doc.behind_blocks > 0 && count(doc.behind_blocks)) {
		return `${count(doc.behind_blocks)} blocks behind the replica`;
	}
	if (doc.read_ok === false) return 'Latest read failed';
	if (feed.checkPartial && doc.status !== 'ok') return 'Coverage incomplete';
	return null;
}

/**
 * Freshness, then blindness: a fresh file from a detector whose reads all fail
 * is not a healthy detector. Pure.
 */
export function feedStatus(doc, feed, blind = {}, nowMs = Date.now()) {
	const fresh = feedFreshness(doc, feed.key, feed.limitMin, nowMs);
	if (fresh.status !== 'fresh') return fresh;
	const since = blind[feed.name.toLowerCase()];
	const detail = coverageGap(doc, feed);
	if (detail) fresh.detail = detail;
	if (!since) return detail ? { ...fresh, status: 'partial' } : fresh;
	const t = Date.parse(since);
	const blindMin = Number.isNaN(t) ? null : Math.max(0, Math.round((nowMs - t) / 60000));
	return { ...fresh, status: 'blind', blindMin };
}

export async function fetchTripwires() {
	// Feed status and the corresponding detail card must describe the same read.
	const snapshots = new Map();
	function snapshot(path) {
		if (!snapshots.has(path)) snapshots.set(path, currentSnapshot(path));
		return snapshots.get(path);
	}
	const [feeds, sentinels, circle, watch, blindWatch, blindOther, census, tapeCensus, tape, execution, digest,
		decisions, positions, cofireHistory, replica, treasury, venue, clientCensus] =
		await Promise.all([
			Promise.all(DETECTOR_FEEDS.map((f) => snapshot(f.path))),
			snapshot('data/deposit_sentinels/latest.json'),
			snapshot('data/circle_flows/latest.json'),
			snapshot('data/watchlist/latest.json'),
			snapshot('data/feed_health/watch.json'),
			snapshot('data/feed_health/other.json'),
			snapshot('data/execution_program/census.json'),
			snapshot('data/tape/census.json'),
			snapshot('data/tape/latest.json'),
			snapshot('data/execution_program/latest.json'),
			snapshot('data/digest/latest.json'),
			snapshot('data/decisions/latest.json'),
			snapshot('data/watchlist/positions.json'),
			snapshot('data/tape/cofire_history.json'),
			snapshot('data/replica/latest.json'),
			snapshot('data/replica/treasury_latest.json'),
			snapshot('data/tape/venue_latest.json'),
			snapshot('data/client_census/latest.json')
		]);
	const blind = blindSince(blindWatch, blindOther);
	const healthKnown = [blindWatch, blindOther].every(g => g?.blind_since
		&& typeof g.blind_since === 'object' && !Array.isArray(g.blind_since));
	const now = Date.now();
	return {
		healthKnown,
		feeds: DETECTOR_FEEDS.map((f, i) => ({ ...f, ...feedStatus(feeds[i], f, blind, now) })),
		sentinels,
		circle,
		watch,
		gate: executionGate(census, tapeCensus),
		tape,
		execution,
		digest,
		decisions,
		positions,
		cofireHistory,
		replica,
		treasury,
		venue,
		clientCensus,
		// Already read as a feed above; the card reads the same document.
		x: feeds[DETECTOR_FEEDS.findIndex((f) => f.path === 'data/x_watch/latest.json')] || null
	};
}

// Mirrors src/execution_program.is_discriminating's three paths for display only:
// a p99 from >= 20 comparable controls (exact or structure), or the comparability
// bound — the LARGER Wilson ceiling of the two populations, at most 5%, over >= 200
// reads. The Python decides the vote; this says why it is open or closed.
export const GATE_MIN_POPULATION = 20;
export const GATE_MIN_ATTEMPTS = 200;
export const GATE_MAX_CEILING = 0.05;

export function executionGate(census, tapeCensus) {
	const parts = [census, tapeCensus].filter((c) => c && typeof c === 'object');
	const bounds = parts
		.filter((c) => typeof c.comparable_upper === 'number' && (c.attempted || 0) >= GATE_MIN_ATTEMPTS)
		.map((c) => ({ ceiling: c.comparable_upper, attempted: c.attempted, source: c.source || 'leaderboard' }));
	const bound = bounds.length ? bounds.reduce((a, b) => (b.ceiling > a.ceiling ? b : a)) : null;
	const population = census?.population || 0;
	const p99Open = population >= GATE_MIN_POPULATION && typeof census?.ratio_p99 === 'number';
	const boundOpen = !!bound && bound.ceiling <= GATE_MAX_CEILING;
	let why;
	if (p99Open) why = `a 99th percentile measured over ${population} comparable controls`;
	else if (boundOpen) why = `comparable strangers are at most ${(100 * bound.ceiling).toFixed(1)}% of ${bound.attempted} read (${bound.source})`;
	else if (bound) why = `comparable strangers may be ${(100 * bound.ceiling).toFixed(1)}% of the population — above the 5% cap`;
	else why = 'no census has read 200 accounts yet';
	return {
		open: p99Open || boundOpen,
		path: p99Open ? 'p99' : boundOpen ? 'bounded' : null,
		why,
		leaderboard: census ? { attempted: census.attempted ?? null, comparable: census.population ?? 0,
			ceiling: census.comparable_upper ?? null } : null,
		tape: tapeCensus ? { attempted: tapeCensus.attempted ?? null, comparable: tapeCensus.population ?? 0,
			ceiling: tapeCensus.comparable_upper ?? null, sketched: tapeCensus.sketch_wallets ?? null,
			windows: tapeCensus.windows ?? null, hits: (tapeCensus.hits || []).length } : null
	};
}

// --- trace (src/boundary, docs/superpowers/specs/2026-10-06-boundary-trace-design.md) ---

/** Read summary reports only, with no per-wallet requests. */
export async function fetchTrace() {
	const [perimeter, boundary, provenance, engine, rotations] = await Promise.all([
		fetchJSON('data/perimeter/latest.json'),
		fetchJSON('data/boundary/latest.json'),
		fetchJSON('data/provenance/latest.json'),
		fetchJSON('data/trace/latest.json'),
		fetchJSON('data/rotations/latest.json')
	]);
	return { perimeter, boundary, provenance, engine, rotations };
}

export const TRACE_KIND_LABEL = {
	outside_account_paid_his_world: 'An outside account paid his address',
	his_world_funded_outside_account: 'His address funded an outside account',
	his_account_paid_outside_address: 'His account sent money to a new address',
	perimeter_member_active_on_hl: 'An address holding his money is active on Hyperliquid',
	provenance_touches_his_world: 'Tracked address in the funding history'
};

export const VERDICT_LABEL = {
	touches_his_world: 'Tracked address observed',
	same_exchange: 'Shared exchange contact',
	exchange: 'Exchange or busy service',
	unresolved: 'Could not be fully read',
	unrelated: 'No link observed'
};

export const ROLE_ORDER = ['core', 'deposit', 'identity', 'sink', 'funder', 'associate'];

/**
 * Attribution and provenance findings as one list, newest first. Pure.
 * A row with no severity was recorded, never alerted (an associate, say).
 */
export function traceFindings(boundary, provenance) {
	const rows = [];
	const boundarySent = new Set(Array.isArray(boundary?.alerted) ? boundary.alerted : []);
	const provenanceSent = new Set(Array.isArray(provenance?.alerted) ? provenance.alerted : []);
	for (const f of boundary?.findings || []) {
		rows.push({ origin: 'boundary', kind: f.kind, label: TRACE_KIND_LABEL[f.kind] || f.kind,
			severity: f.severity || null, account: f.hl_account, other: f.counterparty || f.counterparty_raw,
			role: f.role, usd: f.amount_usd ?? null, ts: f.ts || 0, route: f.source, hop: null,
			retro: !!f.retro, alerted: !!f.key && boundarySent.has(f.key) });
	}
	for (const f of [...(provenance?.findings || []), ...(provenance?.member_findings || [])]) {
		rows.push({ origin: 'provenance', kind: f.kind, label: TRACE_KIND_LABEL[f.kind] || f.kind,
			severity: f.severity || null, account: f.account || f.hl_account,
			other: f.member || f.counterparty, role: f.role, usd: f.usd ?? f.amount_usd ?? null,
			sourceUsd: f.source_usd ?? null, sourceChain: f.source_chain, sourceTs: f.source_ts,
			refChain: f.source_ref_chain || f.source_chain,
			sourceRefs: Array.isArray(f.source_refs) ? f.source_refs : [], entryRef: f.entry_ref,
			partial: !!f.partial, alerted: !!f.key && provenanceSent.has(f.key),
			ts: f.ts || 0, route: f.route || f.source, hop: f.hop ?? null, retro: !!f.retro });
	}
	return rows.sort((a, b) => b.ts - a.ts);
}

/** Perimeter members, strongest role first. Pure. */
export function perimeterRows(perimeter) {
	return Object.values(perimeter?.members || {})
		.map((m) => ({ address: m.address, role: m.role, weight: m.weight, why: m.why,
			active: m.hl?.active ?? null, checked: m.hl?.checked_at || null }))
		.sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role)
			|| String(a.address).localeCompare(String(b.address)));
}

/** The newest resolved accounts with a readable verdict. Pure. */
export function provenanceRows(provenance) {
	return (provenance?.recent || []).map((r) => ({ account: r.account, verdict: r.verdict,
		verdictLabel: VERDICT_LABEL[r.verdict] || r.verdict, reason: r.reason, routes: r.routes || [],
		usd: r.usd, hop1: r.hop1 || [], partial: r.complete === false,
		when: r.resolved_at ? new Date(r.resolved_at * 1000) : null }));
}

/** The candidate study's summary (data/study/latest.json), or null. */
export async function fetchStudy() {
	return fetchJSON('data/study/latest.json');
}

/** One studied wallet's dossier, or null for anything that is not an address. */
export async function fetchStudyDossier(wallet) {
	const w = String(wallet || '').toLowerCase();
	if (!/^0x[0-9a-f]{40}$/.test(w)) return null;
	return fetchJSON(`data/study/wallets/${w}.json`);
}

/** The casebook's ranked index (data/casebook/latest.json), or null. */
export async function fetchCasebook() {
	return currentSnapshot('data/casebook/latest.json');
}

/** One case file, or null for anything that is not an address. */
export async function fetchCase(address) {
	const a = String(address || '').toLowerCase();
	if (!/^0x[0-9a-f]{40}$/.test(a)) return null;
	return fetchJSON(`data/casebook/cases/${a}.json`);
}

/**
 * Every wallet tied to him on any chain, with evidence and links, and how his
 * book is hedged (scripts/build_connected.py, trace.yml). Null when unreadable:
 * the Connected page and the phone's Linked tab say so rather than look empty.
 */
export async function fetchConnected() {
	return currentSnapshot('data/connected/latest.json');
}
