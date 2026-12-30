// src/lib/api.test.js
// Run with: node --test src/lib/  (from dashboard/). No test dependency:
// api.js is a plain ES module with no SvelteKit aliases, and node has a test
// runner built in. Pure functions only — nothing here touches the network.
//
// The dashboard had no tests at all, and it is the ONLY surface that reports
// whether alerting works: email cannot report its own failure, so a dead
// channel looks exactly like a quiet week everywhere else. A branch in
// getAlertDelivery that reads the health file wrongly is therefore a silent
// failure of the monitor of last resort.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { getAlertDelivery } from './api.js';

test('nothing to report when there is no health file', () => {
	assert.equal(getAlertDelivery(null), null);
});

test('a healthy channel reports how many alerts were withheld on purpose', () => {
	// The steady state since INFO was gated to the dashboard only: alerting
	// works, and the operator is deliberately not being buzzed for low-grade
	// discoveries. Both halves have to be visible, or the policy hides how
	// much it is withholding.
	const d = getAlertDelivery({
		healthy: true,
		suppressed: 7,
		last_success_at: '2026-09-11T17:23:59.575296+00:00'
	});

	assert.equal(d.down, false);
	assert.equal(d.withheld, 7);
});

test('a dead channel reports withheld alongside undelivered', () => {
	// Two different numbers that must never be read as each other: one is a
	// fault, the other is policy.
	const d = getAlertDelivery({
		healthy: false,
		undelivered: 2,
		suppressed: 7,
		last_failure_at: '2026-09-11T21:52:46+00:00',
		last_failure_reason: 'SMTPDataError: (502, ...)'
	});

	assert.equal(d.down, true);
	assert.equal(d.undelivered, 2);
	assert.equal(d.withheld, 7);
});

test('no suppressions reports zero, not undefined', () => {
	// The component compares `withheld > 0` to decide whether to show
	// anything. undefined > 0 is false too, but only by accident.
	const d = getAlertDelivery({ healthy: true, suppressed: 0 });
	assert.equal(d.withheld, 0);
});

test('a health file written before the split claims nothing', () => {
	// `suppressed` did not exist until 2026-09-11, and the deployed dashboard
	// reads whatever is on main. An absent counter means we do not know, so
	// the pill stays hidden — it must never render a wrong number or NaN.
	const d = getAlertDelivery({ healthy: true });
	assert.equal(d.withheld, 0);
});

import { feedFreshness, DETECTOR_FEEDS } from './api.js';

test('a feed inside its limit is fresh, past it stale', () => {
	const now = Date.parse('2026-09-17T03:00:00Z');
	assert.deepEqual(feedFreshness({ computed_at: '2026-09-17T02:30:00+00:00' }, 'computed_at', 60, now),
		{ status: 'fresh', ageMin: 30 });
	assert.deepEqual(feedFreshness({ computed_at: '2026-09-17T01:00:00+00:00' }, 'computed_at', 60, now),
		{ status: 'stale', ageMin: 120 });
});

test('a missing or undated feed is never fresh', () => {
	assert.equal(feedFreshness(null, 'computed_at', 60).status, 'missing');
	assert.equal(feedFreshness({ other: 1 }, 'computed_at', 60).status, 'missing');
	assert.equal(feedFreshness({ computed_at: 'not a date' }, 'computed_at', 60).status, 'missing');
});

test('every detector feed names a data path, a key and a limit above cadence', () => {
	for (const f of DETECTOR_FEEDS) {
		assert.ok(f.path.startsWith('data/') && f.path.endsWith('latest.json'), f.name);
		assert.ok(f.key && f.limitMin >= 360, f.name);
	}
});

import { blindSince, feedStatus } from './api.js';

test('a fresh feed whose reads are failing is blind, not healthy', () => {
	const now = Date.parse('2026-09-17T09:00:00Z');
	const feed = { name: 'Shared agents', key: 'computed_at', limitMin: 720 };
	const doc = { computed_at: '2026-09-17T08:30:00+00:00' };
	const blind = blindSince({ blind_since: { 'shared agents': '2026-09-17T02:00:00+00:00' } }, null);
	assert.deepEqual(feedStatus(doc, feed, blind, now), { status: 'blind', ageMin: 30, blindMin: 420 });
	assert.equal(feedStatus(doc, feed, {}, now).status, 'fresh');
	// Staleness outranks blindness: a feed that stopped writing is reported as stopped.
	assert.equal(feedStatus({ computed_at: '2026-09-16T00:00:00+00:00' }, feed, blind, now).status, 'stale');
});

test('every detector the watch or trace job checks for blindness has a dashboard row', () => {
	const names = new Set(DETECTOR_FEEDS.map((f) => f.name.toLowerCase()));
	for (const n of ['close watch', 'circle flows', 'roster', 'hl account surface', 'identities',
		'shared agents', 'dormancy handoff', 'behavioural scan', 'amount correlation']) {
		assert.ok(names.has(n), n);
	}
});

import { traceFindings, perimeterRows, provenanceRows, DETECTOR_FEEDS as FEEDS2 } from './api.js';

test('trace findings merge both files newest first and keep severity', () => {
	const boundary = { findings: [
		{ kind: 'outside_account_paid_his_world', severity: 'CRITICAL', hl_account: '0xa', counterparty: '0xb', role: 'deposit', amount_usd: 5, ts: 10, source: 'bridge2' },
		{ kind: 'perimeter_member_active_on_hl', severity: null, hl_account: '0xc', counterparty: '0xc', role: 'associate', ts: 30 }] };
	const provenance = { findings: [
		{ kind: 'provenance_touches_his_world', severity: 'HIGH', account: '0xd', member: '0xe', role: 'sink', usd: 7, ts: 20, hop: 2, route: 'bridge2' }] };
	const rows = traceFindings(boundary, provenance);
	assert.deepEqual(rows.map((r) => r.account), ['0xc', '0xd', '0xa']);
	assert.equal(rows[1].other, '0xe');
	assert.equal(rows[2].severity, 'CRITICAL');
	assert.ok(rows.every((r) => typeof r.label === 'string' && r.label.length));
	assert.deepEqual(traceFindings(null, undefined), []);
});

test('perimeter rows are ordered by role strength', () => {
	const rows = perimeterRows({ members: {
		'0x3': { address: '0x3', role: 'associate', weight: 0.3, why: 'two-way' },
		'0x1': { address: '0x1', role: 'core', weight: 1, why: 'config', hl: { active: true, checked_at: 'x' } },
		'0x2': { address: '0x2', role: 'deposit', weight: 1, why: 'binance' } } });
	assert.deepEqual(rows.map((r) => r.role), ['core', 'deposit', 'associate']);
	assert.equal(rows[0].active, true);
	assert.deepEqual(perimeterRows(null), []);
});

test('provenance rows carry a readable verdict', () => {
	const rows = provenanceRows({ recent: [{ account: '0x9', verdict: 'same_exchange', routes: ['bridge2'], usd: 1, hop1: [], resolved_at: 1 }] });
	assert.equal(rows[0].verdictLabel, 'Shared exchange contact');
	assert.deepEqual(provenanceRows({}), []);
});

test('trace retains the two amounts, source references, delivery and read coverage separately', () => {
	const lead = { key: 'hit', kind: 'provenance_touches_his_world', source_refs: ['0xabc'],
		entry_ref: '0xdef', source_usd: 2e5, source_chain: 'arbitrum', source_ts: 111, usd: 1e6,
		partial: true, severity: 'HIGH', ts: 120 };
	const [hit] = traceFindings(null, { findings: [lead], alerted: ['hit'] });
	assert.equal(hit.sourceUsd, 2e5);
	assert.equal(hit.usd, 1e6);
	assert.deepEqual(hit.sourceRefs, ['0xabc']);
	assert.equal(hit.entryRef, '0xdef');
	assert.equal(hit.sourceChain, 'arbitrum');
	assert.equal(hit.partial, true);
	assert.equal(hit.alerted, true);
	assert.equal(traceFindings(null, { findings: [lead] })[0].alerted, false);
	const [review] = provenanceRows({recent: [{account: '0xa', complete: false, hop1: [{context_only:true}]}]});
	assert.equal(review.partial, true);
	assert.equal(review.hop1[0].context_only, true);
});

test('the trace feeds are on the detector list', () => {
	const names = new Set(FEEDS2.map((f) => f.name.toLowerCase()));
	for (const n of ['boundary attribution', 'his perimeter', 'funding provenance', 'split funding', 'twap mirror']) assert.ok(names.has(n), n);
});

test('a recent split funding or order report with a gap is visibly incomplete', () => {
	const now = Date.parse('2026-12-05T15:12:00Z');
	const doc = { computed_at: '2026-12-05T15:11:00Z', status: 'partial' };
	for (const name of ['Split funding', 'TWAP mirror']) {
		const feed = FEEDS2.find((f) => f.name === name);
		assert.equal(feedStatus(doc, feed, {}, now).status, 'partial');
		assert.equal(feedStatus(doc, feed, {}, now + 86400000).status, 'stale');
		assert.equal(feedStatus(doc, feed, { [name.toLowerCase()]: doc.computed_at }, now).status, 'blind');
	}
});

import { executionGate } from './api.js';

test('the execution gate opens on the comparability bound when the p99 cannot form', () => {
	const leaderboard = { population: 2, ratio_p99: 0, attempted: 252, comparable_upper: 0.0285 };
	const gate = executionGate(leaderboard, null);
	assert.equal(gate.open, true);
	assert.equal(gate.path, 'bounded');
	assert.match(gate.why, /2\.9% of 252 read/);
});

test('the larger ceiling of the two populations decides, never the kinder', () => {
	const leaderboard = { population: 2, ratio_p99: 0, attempted: 252, comparable_upper: 0.0285 };
	const tape = { source: 'tape', population: 30, attempted: 300, comparable_upper: 0.13, sketch_wallets: 2900, windows: 40, hits: [] };
	const gate = executionGate(leaderboard, tape);
	assert.equal(gate.open, false);
	assert.match(gate.why, /13\.0%.*above the 5% cap/);
	assert.equal(gate.tape.sketched, 2900);
});

test('a young tape census does not count and no census means closed', () => {
	const young = { source: 'tape', population: 0, attempted: 40, comparable_upper: null };
	assert.equal(executionGate(null, young).open, false);
	assert.equal(executionGate(null, null).why, 'no census has read 200 accounts yet');
	const p99 = { population: 40, ratio_p99: 0.3, attempted: 400, comparable_upper: 0.2 };
	assert.equal(executionGate(p99, null).path, 'p99');
});

import { fetchTripwires } from './api.js';

test('the dashboard lists every additional cross-chain health check once', () => {
	const byName = new Map(DETECTOR_FEEDS.map(f => [f.name, f]));
	for (const [name, path, minutes] of [
		['Base tip', 'base', 360], ['Base history', 'base_history', 360],
		['Relay tripwire', 'relays', 360], ['Solana wallet', 'solana', 360],
		['Bridge destinations', 'bridge_destinations', 720], ['Hedge match', 'hedge_match', 720],
		['GCR tripwire', 'gcr_wallets', 4320]
	]) {
		assert.equal(byName.get(name)?.path, 'data/' + path + '/latest.json');
		assert.equal(byName.get(name)?.limitMin, minutes);
	}
	assert.equal(new Set(DETECTOR_FEEDS.map(f => f.path)).size, DETECTOR_FEEDS.length);
});

test('source readings surface gaps before the next background health check', () => {
	const now = Date.parse('2026-12-30T08:00:00Z');
	const status = (name, doc, blind = {}) => feedStatus({computed_at: now, ...doc},
		DETECTOR_FEEDS.find(f => f.name === name), blind, now);
	const graph = {health: {expansion: {activity_readings: {lookups: 30, failed: 2, partial: 15}}}};
	assert.equal(status('Transfer graph', graph).status, 'partial');
	assert.match(status('Transfer graph', graph).detail, /17 of 30/);
	assert.equal(status('Transfer graph', graph, {'transfer graph': new Date(now).toISOString()}).status, 'blind');
	assert.equal(status('Base tip', {read_ok: true}).status, 'fresh');
	assert.equal(status('Base tip', {read_ok: false}).status, 'partial');
	assert.equal(status('Base history', {read_ok: true, complete: false}).status, 'partial');
	assert.equal(status('Base history', {read_ok: true, complete: true}).status, 'fresh');
	assert.match(status('Base history', {read_ok: false, complete: false, blocks_read: 395}).detail, /395/);
	assert.match(status('TWAP mirror', {status: 'partial', behind_blocks: 25}).detail, /25/);
	assert.equal(status('Deposit-address sentinels', {substrate_files: {unreadable: ['a']}}).status, 'partial');
	assert.equal(status('Base tip', {computed_at: now + 120000}).status, 'missing');
});

test('a health summary outage stays visible and repeated cards reuse one snapshot', async (t) => {
	const paths = new Set();
	let requests = 0;
	t.mock.method(globalThis, 'fetch', async (url) => {
		requests++;
		paths.add(url);
		if (url.endsWith('feed_health/other.json')) return {ok:false};
		return {ok: true, json: async () => ({computed_at: Date.now(), blind_since: {}})};
	});
	const report = await fetchTripwires();
	assert.equal(requests, paths.size);
	assert.equal(report.healthKnown, false);
	assert.ok(report.sentinels && report.watch && report.circle && report.execution && report.tape);
});
