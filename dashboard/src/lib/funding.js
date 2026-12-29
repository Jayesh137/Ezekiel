import { DETECTOR_FEEDS, explorerTx, feedStatus, isAddress } from './api.js';

const feeds = Object.fromEntries(DETECTOR_FEEDS.map((f) => [f.name, f]));
const list = (value) => Array.isArray(value) ? value : [];
const amount = (value) => Number.isFinite(value) && value > 0;
const leg = (e) => amount(e?.ts) && amount(e.amount) && typeof e.hash === 'string';
const valid = (r) => isAddress(r?.anchor) && isAddress(r.wallet) && ['review', 'ambiguous'].includes(r.priority)
	&& [r.exits, r.deposits].every((legs) => list(legs).length && legs.every(leg));

const validBridge = (r) => isAddress(r?.anchor) && isAddress(r.wallet)
	&& leg(r.withdrawal) && leg(r.deposit) && list(r.payments).length && r.payments.every(leg)
	&& ['pending', 'credited', 'ambiguous', 'conflicting', 'missing'].includes(r.credit_status)
	&& (r.credit_status !== 'credited' || amount(r.credit_ts));

const relayLabels = new Map([
	['payer_ledger_pending', 'Payer ledger pending'], ['recipient_ledger_pending', 'Recipient ledger pending'],
	['no_matching_exit', 'No matching exit'], ['contested_exit', 'Competing exits or credits'],
	['credit_mismatch', 'Credit mismatch'], ['route_pending', 'Route check pending'],
	['route_mismatch', 'Payment mismatch'], ['route_unresolved', 'Route unresolved'],
	['route_unavailable', 'Read unavailable'], ['payment_verified', 'Payment verified']
]);

function validRelay(r) {
	if (!isAddress(r?.payer) || !isAddress(r.wallet) || r.payer === r.wallet
		|| r.research_only !== true || r.payer_enrolled !== false || r.ownership !== 'unverified'
		|| !amount(r.credit_ts) || !amount(r.credit_usd) || !transaction(r.credit_ref)
		|| !Number.isInteger(r.payment_count) || r.payment_count < 2 || !relayLabels.has(r.status)) return false;
	if (r.status !== 'payment_verified') return r.path == null;
	const p = r.path;
	return validBridge(p) && p.credit_status === 'credited' && r.credit_ts === p.credit_ts
		&& p.anchor === r.payer && p.wallet === r.wallet && transaction(r.exit?.hash)
		&& r.exit.hash === (p.withdrawal.ledger_hash ?? p.withdrawal.hash)
		&& r.credit_ref === (p.credit_hash ?? p.deposit.hash)
		&& p.payments.every((leg) => transaction(leg.hash)) && new Set(p.payments.map((leg) => leg.hash)).size >= 2;
}

/** Preserve the engine's ranking. Research pairs have no attributed participant. */
export function fundingReview(doc, now = Date.now()) {
	const c = doc?.coverage;
	const findings = list(doc?.findings).filter(valid);
	const bridges = list(doc?.bridge_routes).filter(validBridge);
	const relays = list(doc?.venue_relays).filter(validRelay)
		.map((r) => ({ ...r, label: relayLabels.get(r.status) }));
	const unlinked = list(doc?.research_pairs).filter((p) => isAddress(p?.peer) && isAddress(p.wallet)
		&& amount(p.end_ms) && Array.isArray(p.order_refs)
		&& (!p.funding || (valid(p.funding) && p.funding.anchor === p.peer && p.funding.wallet === p.wallet)));
	const invalid = !c || doc.schema !== 'rotations/1' || !Array.isArray(doc.findings)
		|| (doc.venue_relays != null && (!Array.isArray(doc.venue_relays) || doc.venue_relays.length !== relays.length))
		|| (doc.bridge_routes != null && (!Array.isArray(doc.bridge_routes) || doc.bridge_routes.length !== bridges.length))
		|| !Array.isArray(doc.research_pairs) || findings.length !== doc.findings.length
		|| unlinked.length !== doc.research_pairs.length;
	const mirror = { computed_at: c?.mirror_at, status: c?.mirror_status };
	return {
		status: !doc ? 'missing' : invalid ? 'invalid' : feedStatus(doc, feeds['Split funding'], {}, now).status,
		mirror: feedStatus(mirror, feeds['TWAP mirror'], {}, now).status,
		review: findings.filter((r) => !r.retained_since && r.priority === 'review'),
		ambiguous: findings.filter((r) => !r.retained_since && r.priority === 'ambiguous'),
		retained: findings.filter((r) => r.retained_since),
		unlinked, bridges, relays, issues: list(c?.issues)
	};
}

const explorers = new Map([
	['ethereum', ['Ethereum', 'etherscan.io']], ['optimism', ['Optimism', 'optimistic.etherscan.io']],
	['base', ['Base', 'basescan.org']], ['polygon', ['Polygon', 'polygonscan.com']],
	['bsc', ['BNB Chain', 'bscscan.com']], ['monad', ['Monad', 'monadscan.com']]
]);
const transaction = (hash) => typeof hash === 'string' && /^0x[0-9a-f]{64}$/i.test(hash);
const relations = new Map([
	['reciprocal', 'Paid and received funds from a recurring counterparty'],
	['native_reciprocal', 'Exchanged ETH both ways with a recurring counterparty'],
	['repeated_sender', 'Repeated payments to a recurring counterparty'],
	['repeated_recipient', 'Repeated payments from a recurring counterparty'],
	['paid_anchor_eth', 'Repeated ETH payments to a tracked wallet'],
	['received_anchor_eth', 'Repeated ETH payments from a tracked wallet'],
	['common_recipient', 'Received funds from two recurring counterparties'],
	['common_sender', 'Paid two recurring counterparties']
]);

/** Keep review evidence separate from paths and from operator decisions. */
export function counterpartyReview(doc) {
	const rows = [];
	if (doc?.coverage?.enabled === false) return { rows, disabled: true, invalid: false };
	const entries = [...list(doc?.findings), ...list(doc?.inquiries)];
	for (const [index, r] of entries.entries()) {
		const inquiry = index >= list(doc?.findings).length;
		const directEth = inquiry && ['paid_anchor_eth', 'received_anchor_eth'].includes(r?.relation);
		if (r?.research_only !== true || r.ownership !== 'unverified' || !isAddress(r.wallet)
			|| !Array.isArray(r.needs_refresh) || !r.needs_refresh.every(isAddress)
			|| !relations.has(r.relation) || typeof r.chain !== 'string' || !amount(r.first_match_ts)
			|| !list(r.anchors).length || !r.anchors.every(isAddress)
			|| !Array.isArray(r.peers) || (!directEth && !r.peers.length) || !r.peers.every(isAddress)
			|| !list(r.evidence).length || !r.evidence.every((e) => amount(e?.ts) && amount(e.amount)
				&& transaction(e.tx_hash) && isAddress(e.src) && isAddress(e.dst))) continue;
		const evidence = r.evidence.map((e, i) => {
			const check = list(r.receipts)[i];
			const position = e.kind === 'native' ? check?.transaction_index : check?.log_index;
			const kindMatches = (e.kind === 'native') === (check?.kind === 'native');
			const valid = check?.status !== 'direct' || (kindMatches && Number.isSafeInteger(position) && position >= 0);
			const receipt = valid && r.chain === 'ethereum' && check?.tx_hash === e.tx_hash ? check : null;
			return { ...e, link: transferLink(r.chain, e.tx_hash), receipt };
		});
		const disputed = r.payment_check === 'disputed' || evidence.some((e) =>
			['disputed', 'other_execution'].includes(e.receipt?.status));
		const direct = r.payment_check === 'direct' && evidence.every((e) => e.receipt?.status === 'direct');
		const check = disputed ? 'disputed' : direct ? 'direct'
			: r.payment_check === 'unsupported' ? 'unsupported' : 'pending';
		const reasons = list(r.proofs)
			.filter((p) => relations.has(p?.relation) && amount(p.first_match_ts))
			.map((p) => ({ label: relations.get(p.relation), ts: p.first_match_ts }))
			.sort((a, b) => a.ts - b.ts);
		const conflicts = list(r.activity_conflicts).filter((v) =>
			isAddress(v?.address) && Number.isSafeInteger(v.sender_nonce) && v.sender_nonce > 0 && transaction(v.tx_hash));
		rows.push({ ...r, label: relations.get(r.relation), check, evidence, reasons, inquiry,
			unmeasured: list(r.unmeasured).filter(isAddress), conflicts });
	}
	return { rows, disabled: false, invalid: !Array.isArray(doc?.findings) ||
		(doc?.inquiries != null && !Array.isArray(doc.inquiries)) || rows.length !== entries.length };
}

export function transferLink(chain, hash) {
	if (!transaction(hash)) return null;
	if (explorers.has(chain)) {
		const [label, host] = explorers.get(chain);
		return { label, href: `https://${host}/tx/${hash}` };
	}
	if (chain === 'arbitrum') return { label: 'Arbitrum', href: explorerTx(hash, chain) };
	if (chain === 'hyperevm') return { label: 'HyperEVM', href: explorerTx(hash, chain) };
	if (chain === 'hyperliquid') return { label: 'Hyperliquid', href: explorerTx(hash, chain) };
	return null;
}

/** Bridge2 shares the Arbitrum hash. Circle has three distinct chains of records. */
export function bridgeTimeline(r) {
	const event = (label, ts, amount, hash, chain = 'arbitrum', ref = hash) =>
		({ label, ts, amount, ref, links: [transferLink(chain, hash)].filter(Boolean) });
	const { withdrawal: w, deposit: d } = r;
	const out = [];
	if (w.via === 'cctp') {
		out.push(event('Ledger exit recorded', w.ledger_ts, w.gross, w.ledger_hash, 'hyperliquid'),
			event('Circle burn', w.core_ts, w.gross, w.source_tx, 'hyperevm'),
			{ ...event('Arbitrum mint', w.ts, w.amount, w.hash, 'arbitrum', w.event_id), fee: w.fee_usd });
	} else {
		out.push(event('Bridge payout', w.ts, w.amount, w.hash, 'arbitrum', w.event_id),
			event('Ledger exit recorded', w.ledger_ts, w.amount, w.hash));
	}
	const depositLabel = d.ingress === 'cctp_direct' ? 'Direct Circle burn'
		: d.ingress === 'cctp_extension' ? 'Circle extension deposit' : 'Bridge deposit';
	out.push(...r.payments.map((p) => event('Direct payment', p.ts, p.amount, p.hash, 'arbitrum', p.event_id)),
		event(depositLabel, d.ts, d.amount, d.hash, 'arbitrum', d.event_id));
	if (d.via === 'cctp') {
		out.push({ ...event('Forwarded to Core', d.core_ts, d.core_amount, d.destination_tx, 'hyperevm'),
			fee: d.fee_usd });
		if (r.credit_status === 'credited') {
			out.push(event('Ledger credit recorded', r.credit_ts, d.core_amount, r.credit_hash, 'hyperliquid'));
		}
	} else if (r.credit_status === 'credited') {
		out.push(event('Ledger credit recorded', r.credit_ts, d.amount, d.hash));
	}
	return out.sort((a, b) => a.ts - b.ts);
}

/** A largest supporting path and lifetime inflow are different measurements. */
export function examplePaths(report) {
	return [['Downstream', report?.reached_hl_accounts], ['Upstream', report?.upstream_paths]]
		.flatMap(([direction, rows]) => list(rows)
			.filter((r) => amount(r?.path_usd) && list(r.path).length
				&& r.path.every((hop) => isAddress(hop?.src) && isAddress(hop.dst)))
			.map((r) => ({ direction, amount: r.path_usd, hops: r.path })));
}

/** Only use a ledger hash to bind a receipt. Amount and time are not identifiers. */
export function fundingTimeline(row) {
	if (!row) return [];
	const proof = row.settlement;
	function ledger(legs, receipts, incoming) {
		const chains = incoming ? ['arbitrum', 'hyperevm'] : ['hyperevm', 'arbitrum'];
		return list(legs).filter(leg).map((e) => {
			const match = list(receipts).filter((r) => r?.ledger_hash === e.hash);
			const receipt = match.length === 1 ? match[0] : null;
			const links = [transferLink(chains[0], receipt?.source_tx), transferLink(chains[1], receipt?.destination_tx)];
			return { ts: e.ts, label: incoming ? 'Ledger credit' : 'Ledger exit', amount: e.amount,
				ref: e.hash, fee: receipt?.fee_usd, links: links.filter(Boolean) };
		});
	}
	const payments = list(proof?.payments).filter((p) => amount(p?.ts) && amount(p.amount)
		&& typeof p.event_id === 'string').map((p) => {
		const [chain, tx] = p.event_id.split(':');
		return { ts: p.ts, label: 'Direct payment', ref: p.event_id, amount: p.amount,
			links: [transferLink(chain, tx)].filter(Boolean) };
	});
	return [...ledger(row.exits, proof?.withdrawals, false), ...payments,
		...ledger(row.deposits, proof?.deposits, true)].sort((a, b) => a.ts - b.ts);
}
