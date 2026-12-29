import test from 'node:test';
import assert from 'node:assert/strict';
import { fundingReview, fundingTimeline, transferLink, bridgeTimeline, examplePaths, counterpartyReview } from './funding.js';

const a = '0x' + 'a'.repeat(40);
const b = '0x' + 'b'.repeat(40);
const h = '0x' + '1'.repeat(64);
const now = Date.parse('2026-12-05T15:12:00Z');
const stamp = new Date(now).toISOString();
const lead = {
	anchor: a, wallet: b, priority: 'review', ownership: 'unverified', historical: true,
	exits: [{ ts: 5, amount: 300000, hash: h, via: 'system_send' }],
	deposits: [{ ts: 9, amount: 299999.8, hash: h, via: 'cctp' }],
	settlement: {
		status: 'partial', payments: [{ ts: 7, amount: 300000, event_id: `arbitrum:${h}:0x3` }],
		deposits: [{ ledger_hash: h, source_tx: h, destination_tx: h, fee_usd: 0.2 }]
	}
};
const complete = {
	schema: 'rotations/1', status: 'ok', computed_at: stamp, coverage: { indexed: 1, configured: 1,
		mirror_at: stamp, mirror_status: 'ok', issues: [] }, findings: [], research_pairs: []
};

test('missing and malformed reports differ from a current empty search and an expired one', () => {
	assert.equal(fundingReview(null, now).status, 'missing');
	for (const input of [{}, { ...complete, findings: {} }, { ...complete, findings: [null] },
		{ ...complete, research_pairs: [{ peer: a }] }]) {
		assert.equal(fundingReview(input, now).status, 'invalid');
	}
	assert.equal(fundingReview(complete, now).status, 'fresh');
	assert.equal(fundingReview(complete, now + 86400000).status, 'stale');
	assert.equal(fundingReview({ ...complete, status: 'partial' }, now).status, 'partial');
	assert.equal(fundingReview({ ...complete, coverage: {} }, now).mirror, 'missing');
});

test('retained evidence stays visible outside the current review', () => {
	const original = { ...lead, retained_since: 125 };
	const view = fundingReview({ ...complete, status: 'partial', findings: [original, lead] }, now);
	assert.deepEqual(view.review, [lead]);
	assert.deepEqual(view.retained, [original]);
	assert.deepEqual(view.ambiguous, []);
});

test('a payment between two unlinked accounts is separate from an anchored review', () => {
	const research = { peer: a, wallet: b, funding: lead, end_ms: 25000, order_refs: ['k1', 'k2'] };
	const view = fundingReview({ ...complete, findings: [lead, { ...lead, priority: 'ambiguous' }],
		research_pairs: [research, { ...research, funding: null }] }, now);
	assert.equal(view.review.length, 1);
	assert.equal(view.ambiguous.length, 1);
	assert.equal(view.unlinked.length, 2);
	assert.equal(view.unlinked[0].funding.settlement.status, 'partial');
	assert.equal(view.review[0].historical, true);
});

test('independent venue checks require an exact credited route and never enter the anchored queue', () => {
	const t = '0x' + '3'.repeat(64);
	const row = { payer: a, wallet: b, credit_ts: 90, credit_usd: 500000, credit_ref: h, payment_count: 2,
		payer_enrolled: false, ownership: 'unverified', research_only: true, status: 'route_unavailable' };
	const view = (item) => fundingReview({ ...complete, venue_relays: [item] }, now);
	assert.equal(view(row).relays[0].label, 'Read unavailable');
	assert.equal(view({ ...row, payer_enrolled: true }).status, 'invalid');
	const event = { ts: 60, hash: h, amount: 500000 };
	const path = { wallet: b, anchor: a, credit_ts: 90, credit_status: 'credited', withdrawal: event,
		payments: [event, { ...event, hash: t }], deposit: event };
	const paid = { ...row, status: 'payment_verified', path, exit: event };
	assert.equal(view(paid).relays[0].label, 'Payment verified');
	assert.deepEqual(view(paid).bridges, []);
	assert.deepEqual(view(paid).review, []);
	for (const change of [{ path: null }, { credit_ref: t }, { wallet: a }, { exit: { ...event, hash: t } },
		{ path: { ...path, payments: [event, event] } }, { path: { ...path, credit_status: 'missing' } }]) {
		assert.equal(view({ ...paid, ...change }).status, 'invalid');
	}
});

test('ledger and payment events are ordered together, with network-specific receipt links', () => {
	const events = fundingTimeline(lead);
	assert.deepEqual(events.map((e) => e.ts), [5, 7, 9]);
	assert.equal(events[1].links[0].href, `https://arbiscan.io/tx/${h}`);
	assert.deepEqual(events[2].links.map((l) => l.href), [`https://arbiscan.io/tx/${h}`, `https://hyperevmscan.io/tx/${h}`]);
	assert.equal(events[0].links.length, 0);
	assert.equal(events[2].fee, 0.2);
	assert.equal(transferLink('arbitrum', 'javascript:malicious'), null);
	assert.equal(transferLink('other', h), null);
	assert.deepEqual(fundingTimeline(null), []);
});

test('Arbitrum deposits remain separate from actual ledger credits', () => {
	const event = { ts: 5, hash: h, amount: 1000 };
	const route = { anchor: a, wallet: b, withdrawal: { ...event, ledger_ts: 7 },
		payments: [{ ...event, ts: 10 }], deposit: { ...event, ts: 15 },
		credit_status: 'pending', credit_ts: 18 };
	assert.equal(fundingReview({ ...complete, bridge_routes: [route] }, now).bridges.length, 1);
	assert.equal(fundingReview({ ...complete, bridge_routes: [{ ...route, payments: [] }] }, now).status, 'invalid');
	assert.deepEqual(bridgeTimeline(route).map((e) => e.ts), [5, 7, 10, 15]);
	const done = bridgeTimeline({ ...route, credit_status: 'credited' });
	assert.equal(done[4].ts, 18);
	assert.ok(done.every((e) => e.links[0].href === `https://arbiscan.io/tx/${h}`));
});

test('Circle bridge history distinguishes gross, minted, forwarded and credited amounts', () => {
	const route = { anchor: a, wallet: b,
		withdrawal: { ts: 5, ledger_ts: 1, amount: 3999999.8, gross: 4000000, via: 'cctp',
			source_tx: h, hash: h, ledger_hash: h, core_ts: 2, fee_usd: 0.2 },
		payments: [{ ts: 6, amount: 300000, hash: h }],
		deposit: { ts: 7, hash: h, via: 'cctp', amount: 300000, core_amount: 299999.8,
			core_ts: 8, destination_tx: h, fee_usd: 0.2 },
		credit_status: 'pending' };
	const events = bridgeTimeline(route);
	assert.deepEqual(events.map((r) => r.ts), [1, 2, 5, 6, 7, 8]);
	assert.deepEqual(events.map((r) => r.amount), [4000000, 4000000, 3999999.8, 300000, 300000, 299999.8]);
	assert.equal(events[1].links[0].href, `https://hyperevmscan.io/tx/${h}`);
	assert.equal(events[2].links[0].href, `https://arbiscan.io/tx/${h}`);
	assert.equal(events[5].links[0].href, `https://hyperevmscan.io/tx/${h}`);
	const done = bridgeTimeline({ ...route, credit_status: 'credited', credit_ts: 9, credit_hash: h });
	assert.equal(done[6].amount, 299999.8);
	assert.equal(done[6].ref, h);
	assert.equal(done[6].links[0].label, 'Hyperliquid');
	for (const [ingress, label] of [['cctp_direct', 'Direct Circle burn'], ['cctp_extension', 'Circle extension deposit']]) {
		const test = bridgeTimeline({ ...route, deposit: { ...route.deposit, ingress } });
		assert.equal(test[4].label, label);
		assert.equal(test[4].amount, 300000);
	}
});

test('estimated paths show original direction and their individual values', () => {
	const hop = { src: a, dst: b, ts: 5, chain: 'arbitrum', tx_hash: h, amount_usd: 70000 };
	const path = { path: [hop], path_usd: 5000, in_usd: 70000 };
	const result = examplePaths({ reached_hl_accounts: [path, {}], upstream_paths: [path] });
	assert.deepEqual(result.map((r) => r.direction), ['Downstream', 'Upstream']);
	assert.equal(result[0].amount, 5000);
	assert.equal(result[1].hops[0].src, a);
	assert.deepEqual(examplePaths({}), []);
});

test('payment review keeps supporting links, flags stale parties and requires a receipt for every direct claim', () => {
	const c = '0x' + 'c'.repeat(40);
	const h2 = '0x' + '2'.repeat(64);
	const event = { ts: 20, src: a, dst: c, tx_hash: h, asset: 'USDT', amount: 1000000 };
	const row = {
		wallet: b, chain: 'ethereum', research_only: true, ownership: 'unverified',
		relation: 'reciprocal', anchors: [a], peers: [c], needs_refresh: [b], first_match_ts: 30,
		evidence: [event, { ...event, src: b, dst: c, tx_hash: h2, ts: 30 }],
		payment_check: 'direct', receipts: [h, h2].map((tx_hash, i) => ({ status: 'direct', tx_hash, log_index: i }))
	};
	const get = (overrides) => counterpartyReview({ findings: [{ ...row, ...overrides }] }).rows[0];
	const good = get();
	const inquiry = { ...row, relation: 'repeated_sender', unmeasured: [b],
		activity_conflicts: [{ address: b, tx_hash: h2, sender_nonce: 4000000 }] };
	const expanded = counterpartyReview({ findings: [row], inquiries: [inquiry] });
	assert.equal(expanded.invalid, false);
	assert.equal(expanded.rows[0].inquiry, false);
	assert.equal(expanded.rows[1].inquiry, true);
	assert.deepEqual(expanded.rows[1].unmeasured, [b]);
	assert.equal(expanded.rows[1].conflicts[0].sender_nonce, 4000000);
	const anchored = { ...inquiry, relation: 'paid_anchor_eth', peers: [] };
	assert.equal(counterpartyReview({ findings: [], inquiries: [anchored] }).invalid, false);
	assert.equal(counterpartyReview({ findings: [], inquiries: [null] }).invalid, true);
	assert.equal(good.check, 'direct');
	assert.deepEqual(good.needs_refresh, [b]);
	assert.equal(good.evidence[0].receipt.log_index, 0);
	assert.equal(good.evidence[1].link.href, 'https://etherscan.io/tx/' + h2);
	assert.equal(get({ receipts: row.receipts.slice(1) }).check, 'pending');
	assert.equal(get({ payment_check: 'disputed' }).check, 'disputed');
	assert.equal(get({ receipts: [{ ...row.receipts[0], status: 'other_execution' }] }).check, 'disputed');
	assert.equal(get({ chain: 'base', payment_check: 'unsupported' }).check, 'unsupported');
	assert.equal(get({ ownership: 'confirmed' }), undefined);
	assert.equal(get({ peers: [] }), undefined);
	assert.equal(get({ evidence: [null] }), undefined);
	assert.equal(get({ evidence: [{ ...event, tx_hash: '0xabc' }] }), undefined);
	assert.equal(counterpartyReview({ findings: [null] }).invalid, true);
	assert.equal(counterpartyReview({ findings: [] }).invalid, false);
	assert.deepEqual(counterpartyReview(null).rows, []);
	const disabled = counterpartyReview({ coverage: { enabled: false }, findings: [row] });
	assert.equal(disabled.disabled, true);
	assert.deepEqual(disabled.rows, []);
	assert.equal(get({ research_only: 'no' }), undefined);
	assert.equal(get({ needs_refresh: ['unreadable'] }), undefined);
	assert.equal(get({ receipts: row.receipts.map((e) => ({ ...e, log_index: -1 })) }).check, 'pending');
	const native = {
		relation: 'native_reciprocal', evidence: [{ ...event, asset: 'ETH', kind: 'native' }],
		receipts: [{ status: 'direct', tx_hash: h, kind: 'native', transaction_index: 0 }]
	};
	assert.equal(get(native).check, 'direct');
	assert.equal(get({ ...native, receipts: row.receipts }).check, 'pending');
	assert.equal(get({ receipts: native.receipts }).check, 'pending');
	const combined = get({ proofs: [{ relation: 'reciprocal', first_match_ts: 30 },
		{ relation: 'native_reciprocal', first_match_ts: 10 }] });
	assert.deepEqual(combined.reasons.map((r) => r.ts), [10, 30]);
	assert.match(combined.reasons[0].label, /ETH/);
});

test('only valid transaction hashes on supported chains link to an explorer', () => {
	for (const [chain, host] of Object.entries({
		ethereum: 'etherscan.io', optimism: 'optimistic.etherscan.io', base: 'basescan.org',
		polygon: 'polygonscan.com', bsc: 'bscscan.com', monad: 'monadscan.com'
	})) {
		assert.equal(transferLink(chain, h).href, 'https://' + host + '/tx/' + h);
		assert.equal(transferLink(chain, [h]), null);
		assert.equal(transferLink(chain, h + '?redirect'), null);
	}
	assert.equal(transferLink('constructor', h), null);
});
