// src/lib/review.test.js
// Run with: npm test (from dashboard/). Pure functions, no network, no DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { VECTOR_LABEL, avatar, freshness, styleRechecks, reviewSignals } from './review.js';

const A = '0x' + 'a'.repeat(40);
const B = '0x' + 'b'.repeat(40);
const upper = (addr) => '0x' + addr.slice(2).toUpperCase();

test('role checks distinguish a missing reading, missing role and an empty queue', () => {
	const now = Date.parse('2026-12-29T10:00:00Z');
	const recent = new Date(now - 900000).toISOString();
	const queue = { research_only: true, ranked_at: recent, total: 2, rows: [
		{wallet: A, signals: ['orders', 'credit'], role: 'user', role_failed: true},
		{wallet: B, signals: ['payment'], role: 'missing', role_checked_at: recent}
	] };
	const reports = {queue, watch: {blind_since: {}}, other: {blind_since: {'transfer graph': recent}}};
	const view = reviewSignals(reports, now);
	assert.deepEqual(view.affected, ['transfer graph']);
	assert.equal(view.healthKnown, true);
	assert.equal(view.rows[0].reason, 'Order pattern + Circle credit');
	assert.equal(view.rows[0].role, 'Role check failed');
	assert.equal(view.rows[1].role, 'No role found');
	assert.equal(reviewSignals({}, now).healthKnown, false);
	assert.equal(reviewSignals({}, now).total, null);
	assert.equal(reviewSignals({queue: {...queue, total: 0, rows: []}}, now).total, 0);
	assert.equal(reviewSignals(reports, now + 12 * 3600000).total, null);
	assert.equal(reviewSignals(reports, now - 3600000).total, null);
	assert.equal(reviewSignals({queue: {...queue, research_only: false}}, now).total, null);
	assert.equal(reviewSignals({queue: {...queue, rows: [null, null]}}, now).total, null);
});

test('every roster vector has a plain-English label', () => {
	for (const v of ['transfer', 'linkage', 'correlation', 'behavioural', 'hl_native',
		'shared_agent', 'explicit_link', 'dormancy_handoff', 'referral', 'execution_program']) {
		assert.ok(VECTOR_LABEL[v] && VECTOR_LABEL[v] !== v, `${v} has a label`);
	}
});

test('rechecks show only a dated, unexpired rank in a selected scan group', () => {
	const lead = { review_only: true, wallet: A, scored_at: '2026-11-23T08:07:00Z',
		expires_at: '2026-12-14T08:07:00Z', score_without_bonus: .6436, peers: 231,
		rank: 1, last_read_status: 'partial', measured: ['order_profile', 'activity'] };
	const result = { leads: [lead], status: 'ok' };
	const now = Date.parse('2026-12-09T12:00:00Z');
	assert.deepEqual(styleRechecks(result, now), [lead]);
	assert.deepEqual(styleRechecks(result, Date.parse(lead.expires_at)), []);
	assert.deepEqual(styleRechecks(null), []);
	for (const change of [{ wallet: 'x' }, { review_only: false }, { peers: 0 }, { measured: ['activity'] },
		{ measured: ['order_profile', null] }, { measured: ['order_profile', 'order_profile'] },
		{ rank: 0 }, { scored_at: '2026-12-10T08:07:00Z' }]) {
		assert.deepEqual(styleRechecks({ ...result, leads: [{ ...lead, ...change }] }, now), []);
	}
});

test('avatar is deterministic and case-insensitive', () => {
	assert.deepEqual(avatar(A), avatar(upper(A)));
	assert.notDeepEqual(avatar(A), avatar(B));
	const { a, b, angle } = avatar(A);
	for (const v of [a, b, angle]) assert.ok(Number.isInteger(v) && v >= 0 && v < 360);
});

test('freshness thresholds', () => {
	const now = Date.parse('2026-09-22T12:00:00Z');
	const at = (m) => new Date(now - m * 60000).toISOString();
	assert.equal(freshness(at(10), now).level, 'ok');
	assert.equal(freshness(at(160), now).level, 'ok');
	assert.equal(freshness(at(161), now).level, 'warn');
	assert.equal(freshness(at(360), now).level, 'warn');
	assert.equal(freshness(at(361), now).level, 'stale');
	assert.deepEqual(freshness(null, now), { minutes: null, level: 'unknown' });
	assert.deepEqual(freshness('garbage', now), { minutes: null, level: 'unknown' });
});
