// Run with: node --test src/lib/  (from dashboard/).
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
	addressKind, explorerLinks, safeUrl, sourceLinks, hlLine, flowLines, readingLines,
	connectedView, statusCounts, hedgeRows, hedgeSummary, unavailableInputs, linkedFeed, nameOf, hisAccounts
} from './connected.js';

const T = '0x45d26f28196d226497130c4bac709d808fed4029';
const TREASURY = '0x1419e75330c71ce463102e6a1eb62fe80b412d5f';
const P160F = '0x160f6ef9fcdde6ff3febc7a57edbfd476a8aab5b';
const SOL = '3ZhLGSCbnm1jsgfviS8fXmdzD1Z55MduG38Rgy6y9G9s';

const doc = {
	groups: [
		{ id: 'his_hl', title: 'His Hyperliquid accounts' },
		{ id: 'his_wallets', title: 'His wallets on other chains' },
		{ id: 'leads', title: 'Hyperliquid suspects' },
		{ id: 'ruled_out', title: 'Ruled out' }
	],
	wallets: [
		{ address: T, label: 'Target', group: 'his_hl', status: 'his', chains: ['hyperliquid', 'arbitrum'],
			hl: { on_hl: true, value: 61753856.6, value_source: 'close watch', perp_value: 61753856.6, positions: 52 },
			flows: [{ direction: 'out', counterparty: SOL, asset: 'USDC', usd: 23751990, count: 24, first: 1737326604, last: 1760797759, via: 'Circle from Arbitrum' }] },
		{ address: TREASURY, label: 'Treasury', group: 'his_hl', status: 'his', chains: [],
			hl: { on_hl: true, value: 34965279.9, value_source: 'casebook', perp_value: 0.01, positions: 0 },
			ruling: null, perimeter: { role: 'core', weight: 1 } },
		{ address: P160F, label: 'P160F', group: 'his_wallets', status: 'his', chains: ['ethereum', 'base'],
			hl: { on_hl: false, role: 'missing', value: 0 }, ruling: { verdict: 'him', note: 'relays' },
			evidence: ['Six relays into his Hyperliquid account'],
			sources: [{ label: 'Report', url: 'https://github.com/x' }, { label: 'bad', url: 'javascript:alert(1)' }] },
		{ address: SOL, label: 'His Solana wallet', group: 'his_wallets', status: 'his', chains: ['solana'], hl: null },
		{ address: '0x45d2...4029', label: 'a shortened label', group: 'leads', status: 'suspect' },
		{ address: '0x' + 'ab'.repeat(20), label: 'Loracle', group: 'ruled_out', status: 'ruled_out', hl: { on_hl: null } }
	],
	hedges: [
		{ coin: 'HYPE', short: 433080, short_usd: 26932942, spot: 703842, coverage: 1.625, reading: 'net_long',
			complete: true, net: 270762, net_usd: 16838000,
			holdings: [{ wallet: TREASURY, token: 'HYPE', amount: 599661.4, underlying: 599661.4 },
				{ wallet: T, token: 'HYPE', amount: 104180.6, underlying: 104180.6 }] },
		{ coin: 'BTC', short: 400, short_usd: 19899200, spot: 2.09, coverage: 0.005, reading: 'unknown',
			complete: false, net: -397.9, net_usd: -19795000,
			holdings: [{ wallet: P160F, token: 'WBTC', amount: 2.09, underlying: 2.09 },
				{ wallet: T, token: 'cbBTC', amount: null, underlying: null, error: 'timeout' }] }
	],
	book: { positions: 52, short_usd: 92077530.7, long_usd: 15279840, hedged_short_usd: 51747831, hedged_share: 0.562 },
	inputs: { casebook: { ok: true }, roster: { ok: false, error: 'missing' } }
};

test('only complete addresses are addresses, and each kind gets its own explorers', () => {
	assert.equal(addressKind(T), 'evm');
	assert.equal(addressKind(SOL), 'solana');
	assert.equal(addressKind('0x45d2...4029'), null);
	assert.deepEqual(explorerLinks('0x45d2...4029'), []);

	const evm = explorerLinks(P160F, ['ethereum', 'base', 'monad']);
	assert.deepEqual(evm.map((l) => l.label), ['Hypurrscan', 'Etherscan', 'Basescan', 'Arkham', 'DeBank']);
	assert.ok(evm.every((l) => l.url.endsWith(P160F)));            // the FULL address, every time
	assert.equal(explorerLinks(T, [])[1].label, 'Etherscan');       // always one L1 explorer

	const sol = explorerLinks(SOL, ['solana']);
	assert.deepEqual(sol.map((l) => l.label), ['Solscan', 'Solana Explorer', 'Arkham']);
	assert.equal(sol[0].url, `https://solscan.io/account/${SOL}`);
});

test('a source link is rendered only when it is https', () => {
	assert.equal(safeUrl('javascript:alert(1)'), null);
	assert.equal(safeUrl('http://example.com'), null);
	assert.equal(safeUrl('https://arbiscan.io/tx/0x1'), 'https://arbiscan.io/tx/0x1');
	assert.deepEqual(sourceLinks(doc.wallets[2]).map((s) => s.label), ['Report']);
});

test('the Hyperliquid line tells no account from not read, and shows the perp beside a total', () => {
	assert.equal(hlLine(doc.wallets[0]), '$61.75M on Hyperliquid · 52 positions');
	assert.equal(hlLine(doc.wallets[1]), '$34.97M on Hyperliquid · perp $0.01');
	assert.equal(hlLine(doc.wallets[2]), 'No Hyperliquid account');
	assert.equal(hlLine(doc.wallets[3]), 'Solana address');
	assert.equal(hlLine(doc.wallets[5]), 'Not read on Hyperliquid');
	// An empty account is still an account; only userRole "missing" means none.
	assert.equal(hlLine({ address: T, hl: { on_hl: false, role: 'subAccount', value: 0 } }), 'Hyperliquid sub-account, empty now');
	assert.equal(hlLine({ address: T, hl: { on_hl: false, role: 'user', value: 0 } }), 'Hyperliquid account, empty now');
	assert.equal(hlLine({ address: T, hl: { on_hl: false, role: 'missing', value: 0 } }), 'No Hyperliquid account');
	assert.equal(hlLine({ address: T, hl: { on_hl: false, role: null, value: 0 } }), 'Nothing on Hyperliquid');
	assert.equal(hlLine({ address: T, hl: { on_hl: true, role: 'subAccount', value: 5e6 } }), '$5.00M on Hyperliquid (sub-account)');
});

test('a flow names its counterparty by the label this page gives it', () => {
	const [line] = flowLines(doc.wallets[0], doc);
	assert.equal(line.dir, 'out');
	assert.equal(line.text, '→ to His Solana wallet: $23.75M USDC');
	assert.equal(line.meta, 'Circle from Arbitrum · 24× · 2025-01-19 → 2025-10-18');
	assert.equal(nameOf(P160F.toUpperCase().replace('0X', '0x'), doc), 'P160F');
	assert.ok(readingLines(doc.wallets[2])[0].startsWith('Operator ruling: him (relays)'));
});

test('filters keep the builder order and drop what is not an address', () => {
	const all = connectedView(doc);
	assert.deepEqual(all.map((g) => g.id), ['his_hl', 'his_wallets', 'ruled_out']);  // the bad row's group is empty
	assert.deepEqual(all[0].rows.map((r) => r.label), ['Target', 'Treasury']);
	assert.deepEqual(connectedView(doc, { status: 'other' }).map((g) => g.id), ['ruled_out']);
	assert.deepEqual(connectedView(doc, { query: 'relays six' })[0].rows.map((r) => r.label), ['P160F']);
	assert.deepEqual(connectedView(doc, { query: 'solana' }).flatMap((g) => g.rows).map((r) => r.label), ['His Solana wallet']);
	assert.deepEqual(statusCounts(doc), { all: 5, his: 4, suspect: 0, linked: 0, other: 1 });
	assert.deepEqual(connectedView(null), []);
	assert.equal(linkedFeed(doc, 1)[0].more, 1);
});

test('the hedge table says where the spot sits and never calls an incomplete read unhedged', () => {
	const [hype, btc] = hedgeRows(doc);
	assert.equal(hype.reading.label, 'Net long');
	assert.equal(hype.coverage, '163%');
	assert.equal(hype.net, 'net long 270,762 HYPE ($16.84M)');
	assert.deepEqual(hype.where, ['599,661.4 HYPE in Treasury', '104,180.6 HYPE in Target']);
	assert.equal(btc.reading.label, 'Unknown');
	assert.ok(btc.incomplete && btc.unread === 1);
	assert.equal(hedgeSummary(doc),
		'56% of his $92.08M short notional is covered by spot in his own wallets ($51.75M); his longs total $15.28M across 52 positions.');
	assert.equal(hedgeSummary({}), null);
	assert.equal(hedgeSummary({ book: { ...doc.book, hedged_share: null, hedged_short_usd: null } }),
		'His book is $92.08M short and $15.28M long across 52 positions. How much of it his own spot covers was not read in this build.');
	assert.deepEqual(unavailableInputs(doc), ['roster (missing)']);
});

test('hisAccounts: the phone lists only his Hyperliquid accounts, target first', () => {
	const rows = hisAccounts(doc);
	assert.deepEqual(rows.map((r) => r.address), [T, TREASURY]);
	assert.deepEqual(hisAccounts(null), []);
	assert.deepEqual(hisAccounts({ groups: [], rows: [] }), []);
});
