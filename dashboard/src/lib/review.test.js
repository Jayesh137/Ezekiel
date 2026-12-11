// src/lib/review.test.js
// Run with: npm test (from dashboard/). Pure functions, no network, no DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { VECTOR_LABEL, avatar, freshness } from './review.js';

const A = '0x' + 'a'.repeat(40);
const B = '0x' + 'b'.repeat(40);
const upper = (addr) => '0x' + addr.slice(2).toUpperCase();

test('every roster vector has a plain-English label', () => {
	for (const v of ['transfer', 'linkage', 'correlation', 'behavioural', 'hl_native',
		'shared_agent', 'explicit_link', 'dormancy_handoff', 'referral', 'execution_program']) {
		assert.ok(VECTOR_LABEL[v] && VECTOR_LABEL[v] !== v, `${v} has a label`);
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
