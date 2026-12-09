"""The substrate is read ONCE per linkage pass, not once per wallet.

Why this is worth a test of its own. `substrate_linkage` asked
`get_outbound_addresses` for each swept wallet in turn, and that calls
`records_for`, which walks every stored record on every collected chain to
find the ones touching one address. So the cost was O(swept wallets x whole
substrate), and both terms grow on their own: the frontier adds swept wallets,
and `data/transfers/` gains a file a day per chain and is never pruned.

It became a live outage on 2026-09-14. `_load_cached` holds parsed files under
a 256 MiB ceiling; the substrate passed it (394 MB on 2026-09-16), so the LRU
could no longer hold the whole walk and every wallet re-parsed most of it.
Measured on the live substrate: 9.519s per wallet against 0.263s with eviction
disabled — a 36x penalty — putting the phase at 344-472s of the graph step's
600s cap while every other phase together cost ~130s. The step then failed on
its timeout, and a failed step SKIPS the six detection steps behind it
(identities, agents, dormancy, portfolio overlap, roster, accounting).

Raising the cache ceiling is not the fix and this test says so by not
mentioning it: it buys one treadmill step against a substrate that grows daily,
and the ceiling counts FILE bytes while holding parsed objects (394 MB of JSON
measured at 575 MB of heap). Reading the substrate once is what removes the
wallet term altogether.

The assertion is deliberately about SCALING rather than an absolute count.
`target_l1_profile` and `high_fanin_addresses` make their own passes, and a
fixed number of constant passes is fine; what must never return is a pass PER
WALLET. So the same substrate is scored twice, with two swept wallets and with
six, and the file reads must come out equal.
"""

import json


def _write_substrate(root, chains=("arbitrum", "ethereum"), days=("2026-09-15", "2026-09-16")):
    """A small substrate shaped like the real one: chain dir / day file."""
    senders = [f"0x{i:040x}" for i in range(1, 9)]
    for chain in chains:
        d = root / chain
        d.mkdir(parents=True, exist_ok=True)
        for day in days:
            rows = [
                {"id": f"{chain}-{day}-{i}", "src": s, "dst": "0xdeposit",
                 "amount_usd": "100.0", "chain": chain}
                for i, s in enumerate(senders)
            ]
            (d / f"{day}.json").write_text(json.dumps(rows))
    return len(chains) * len(days)


def _count_substrate_reads(monkeypatch, tmp_path, swept):
    """Run substrate_linkage over a fixed substrate and count file reads."""
    import src.chain.collect as collect
    import src.chain.labels as labels
    import src.linkage as lk

    root = tmp_path / "transfers"
    files = _write_substrate(root)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", root)
    # A fresh cache per measurement, so one run cannot be scored against
    # another's warm entries.
    monkeypatch.setattr(collect, "_FILE_CACHE", {})

    reads = []
    real_load = collect._load_cached
    monkeypatch.setattr(collect, "_load_cached",
                        lambda path: (reads.append(str(path)), real_load(path))[1])

    # Everything that would reach the network or the real data dir. Each makes
    # a CONSTANT number of passes and is not what this test measures.
    monkeypatch.setattr(lk, "swept_wallets", lambda cfg: set(swept))
    monkeypatch.setattr(lk, "target_l1_profile",
                        lambda t, records=None: {"first_funder": None, "out_addrs": {"0xdeposit"}})
    monkeypatch.setattr(lk, "load_first_funders", dict)
    monkeypatch.setattr(lk, "high_fanin_addresses", lambda threshold=25: set())
    monkeypatch.setattr(lk, "activity_exclusions",
                        lambda addrs, chains, cache: (set(), []))
    monkeypatch.setattr(lk, "outbound_chains", lambda t, records=None: ["arbitrum"])
    monkeypatch.setattr(lk, "activity_cache",
                        lambda max_lookups=0, seconds=0: {})
    monkeypatch.setattr(labels, "load_registry", lambda path: {})
    monkeypatch.setattr(labels, "service_addresses",
                        lambda registry, categories=None: set())

    config = {"excluded_addresses": [], "known_self_wallets": [],
              "known_service_addresses": [], "hl_bridge_contract": "0xbridge",
              "target_wallet": "0xtarget"}
    got = lk.substrate_linkage("0xtarget", list(swept), config=config)
    return len(reads), files, got


def test_substrate_is_not_re_read_for_every_wallet(monkeypatch, tmp_path):
    """Two swept wallets and six must cost the same number of substrate reads.

    Before the fix this was 8 reads against 24 — one full pass per wallet.
    """
    two = [f"0x{i:040x}" for i in range(1, 3)]
    six = [f"0x{i:040x}" for i in range(1, 7)]

    reads_two, files, _ = _count_substrate_reads(monkeypatch, tmp_path, two)
    reads_six, _, _ = _count_substrate_reads(monkeypatch, tmp_path, six)

    assert reads_six == reads_two, (
        f"substrate re-read per wallet: {reads_two} file reads for 2 wallets, "
        f"{reads_six} for 6. The walk must not scale with the wallet count."
    )
    # And the pass itself is a single sweep of the files, not many.
    assert reads_two <= files, (
        f"{reads_two} reads over a {files}-file substrate — more than one pass."
    )


def test_batching_does_not_change_the_evidence(monkeypatch, tmp_path):
    """The point is the cost, not the answer: every swept wallet sharing the
    target's deposit address must still be reported, exactly as before."""
    six = [f"0x{i:040x}" for i in range(1, 7)]
    _reads, _files, got = _count_substrate_reads(monkeypatch, tmp_path, six)

    assert set(got) == set(six), "a wallet with real evidence went missing"
    for w in six:
        assert got[w]["shared_deposit_addresses"] == ["0xdeposit"]


def test_linkage_holds_destination_sets_not_records(monkeypatch, tmp_path):
    """2026-10-27: on the first trace run to finish in eight days the linkage
    phase peaked at 15,039 MB RSS - `records_by_wallet` over every swept wallet
    held most of the substrate at once. Only each wallet's destinations are
    ever used, so the walk keeps those sets and never a record list."""
    import src.chain.collect as collect

    def never(*a, **k):
        raise AssertionError("records_by_wallet holds every record; linkage must not call it")
    monkeypatch.setattr(collect, "records_by_wallet", never)
    six = [f"0x{i:040x}" for i in range(1, 7)]
    reads, files, got = _count_substrate_reads(monkeypatch, tmp_path, six)
    assert reads <= files
    assert set(got) == set(six)
    for w in six:
        assert got[w]["shared_deposit_addresses"] == ["0xdeposit"]


def test_outbound_destinations_by_wallet_follows_the_single_wallet_rule(monkeypatch, tmp_path):
    import src.chain.collect as collect
    import src.linkage as lk

    a, b, c = "0x" + "a" * 40, "0x" + "b" * 40, "0x" + "c" * 40
    root = tmp_path / "transfers" / "arbitrum"
    root.mkdir(parents=True)
    rows = [
        {"id": "1", "src": a, "dst": "0xdep1", "amount_usd": "5.0"},
        {"id": "2", "src": a, "dst": "0xrouter", "amount_usd": "5.0"},      # excluded
        {"id": "3", "src": a, "dst": "0xdep2", "amount_usd": "0"},          # worthless
        {"id": "4", "src": a, "dst": "0xdep3", "amount_usd": None},         # unpriced
        {"id": "5", "src": a, "dst": "0xspam", "amount_usd": "9", "spam": True},
        {"id": "6", "src": b, "dst": a, "amount_usd": "7"},                 # inbound to a
        {"id": "7", "src": c, "dst": "0xdep9", "amount_usd": "7"},          # not asked for
    ]
    (root / "2026-10-01.json").write_text(json.dumps(rows))
    monkeypatch.setattr(collect, "TRANSFERS_DIR", tmp_path / "transfers")
    collect.clear_record_cache()
    got = lk.outbound_destinations_by_wallet([a, b, "0x" + "d" * 40], {"0xrouter"})
    assert got == {a: {"0xdep1"}, b: {a}, "0x" + "d" * 40: set()}
    # And it agrees with the one-wallet reader on the same substrate.
    rule = lk.get_outbound_addresses
    monkeypatch.setattr(lk, "swept_wallets", lambda cfg: {a, b})
    config = {"known_service_addresses": ["0xrouter"], "hl_bridge_contract": "0xbridge"}
    monkeypatch.setattr("src.chain.labels.load_registry", lambda path: {})
    monkeypatch.setattr("src.chain.labels.service_addresses", lambda r, categories=None: set())
    assert rule(a, config, records=collect.records_for(a)) == got[a]
    assert rule(b, config, records=collect.records_for(b)) == got[b]


def test_high_fanin_remembers_at_most_threshold_senders(monkeypatch, tmp_path):
    import src.chain.collect as collect
    import src.linkage as lk

    root = tmp_path / "transfers" / "arbitrum"
    root.mkdir(parents=True)
    rows = [{"id": f"h{i}", "src": f"0x{i:040x}", "dst": "0xhot", "amount_usd": "1"} for i in range(1, 31)]
    rows += [{"id": f"q{i}", "src": f"0x{i:040x}", "dst": "0xquiet", "amount_usd": "1"} for i in range(1, 4)]
    (root / "2026-10-01.json").write_text(json.dumps(rows))
    monkeypatch.setattr(lk, "DATA_DIR", tmp_path)
    collect.clear_record_cache()
    assert lk.high_fanin_addresses(threshold=25) == {"0xhot"}
    assert lk.high_fanin_addresses(threshold=3) == {"0xhot", "0xquiet"}


def test_the_whole_linkage_phase_is_one_walk(monkeypatch, tmp_path):
    """2026-12-08: the phase made FOUR walks (the target's rows twice, fan-in,
    destinations) and took 520 s of a 20-minute step over 17.8M records. With
    the real profile and chain helpers - nothing stubbed but the network - each
    substrate file is read exactly once and records_for is never asked."""
    import src.chain.collect as collect
    import src.chain.labels as labels
    import src.linkage as lk

    root = tmp_path / "transfers"
    files = _write_substrate(root)
    monkeypatch.setattr(collect, "TRANSFERS_DIR", root)
    monkeypatch.setattr(collect, "_FILE_CACHE", {})
    reads = []
    real_load = collect._load_cached
    monkeypatch.setattr(collect, "_load_cached",
                        lambda path: (reads.append(str(path)), real_load(path))[1])

    def no_walk(*a, **k):
        raise AssertionError("records_for walked the substrate again")
    monkeypatch.setattr(collect, "records_for", no_walk)
    swept = [f"0x{i:040x}" for i in range(1, 5)]
    monkeypatch.setattr(lk, "swept_wallets", lambda cfg: set(swept) | {"0xtarget"})
    monkeypatch.setattr(lk, "get_first_funder", lambda w: None)
    monkeypatch.setattr(lk, "load_first_funders", dict)
    monkeypatch.setattr(lk, "load_config", lambda: config)
    monkeypatch.setattr(lk, "activity_exclusions", lambda addrs, chains, cache: (set(), []))
    monkeypatch.setattr(lk, "activity_cache", lambda max_lookups=0, seconds=0: {})
    monkeypatch.setattr(labels, "load_registry", lambda path: {})
    monkeypatch.setattr(labels, "service_addresses", lambda registry, categories=None: set())
    config = {"excluded_addresses": [], "known_self_wallets": [],
              "known_service_addresses": [], "hl_bridge_contract": "0xbridge",
              "target_wallet": "0xtarget"}
    lk.substrate_linkage("0xtarget", swept, config=config)
    assert sorted(reads) == sorted(set(reads)) and len(reads) == files, \
        f"{len(reads)} file reads over a {files}-file substrate"
