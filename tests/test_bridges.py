# tests/test_bridges.py
"""Bridge calldata names the destination. Shapes captured from Blockscout on
2026-09-10 for the target's own transactions."""

from src.chain import bridges as br

T = "0x45d26f28196d226497130c4bac709d808fed4029"
FORWARDER = "0xb21d281dedb17ae5b501f6aa8256fe38c4e45757"
SOL = "0x1d2473d6af069a24485d049ff6bf90622e37969f3af1cffc826264304eaff447"
HOOK = "0x636374702d666f7277617264" + "0" * 38 + "18" + T[2:] + "00000000"


def _tx(method, params, to_name="", raw=""):
    return {"to": {"name": to_name},
            "decoded_input": {"method_call": method,
                              "parameters": [{"name": k, "value": v} for k, v in params.items()]},
            "raw_input": raw}


def test_cctp_extension_names_the_hyperliquid_account_in_the_hook():
    tx = _tx("batchDepositForBurnWithAuth(...)", {
        "_receiveWithAuthorizationData": ["3500000000000", "1", "2", "0x39", "28", "0xba", "0x3b"],
        "_depositForBurnData": ["3500000000000", "19",
                                "0x000000000000000000000000" + FORWARDER[2:],
                                "0x000000000000000000000000" + FORWARDER[2:],
                                "200000", "1000", HOOK]})
    got = br.decode_transaction(tx, T)
    assert got["protocol"] == "cctp_extension"
    assert got["chain"] == "hyperevm" and got["domain"] == 19
    assert got["recipient"] == FORWARDER
    assert got["hl_account"] == T


def test_cctp_v2_to_ethereum_names_himself():
    tx = _tx("depositForBurn(...)", {
        "amount": "999999000000", "destinationDomain": "0",
        "mintRecipient": "0x000000000000000000000000" + T[2:],
        "burnToken": "0xaf88", "destinationCaller": "0x" + "0" * 64,
        "maxFee": "0", "minFinalityThreshold": "2000"})
    got = br.decode_transaction(tx, T)
    assert got == {"protocol": "cctp", "domain": 0, "chain": "ethereum",
                   "recipient": T, "hl_account": None}


def test_cctp_v1_to_solana_keeps_the_32_byte_recipient():
    tx = _tx("depositForBurn(...)", {
        "amount": "999999000000", "destinationDomain": "5",
        "mintRecipient": SOL, "burnToken": "0xaf88"})
    got = br.decode_transaction(tx, T)
    assert got["chain"] == "solana" and got["recipient"] == SOL


def test_socket_receiver_is_read_by_heuristic():
    raw = ("0x000001aa3ca7f5bc"
           + "000000000000000000000000000000000000000000000000000000e8d4a51000"
           + "0000000000000000000000000000000000000000000000000000000000002710"
           + "000000000000000000000000" + T[2:]
           + "000000000000000000000000af88d065e77c8cc2239327c5edb3a432268e5831")
    got = br.decode_transaction({"to": {"name": "SocketGateway"}, "raw_input": raw}, T,
                                token="0xaf88d065e77c8cc2239327c5edb3a432268e5831")
    assert got["protocol"] == "socket" and got["recipient"] == T and got["heuristic"]


def test_unknown_contract_decodes_to_nothing():
    assert br.decode_transaction({"to": {"name": "Something"}, "raw_input": "0x"}, T) is None


def test_decode_transfers_marks_foreign_and_caches_per_hash(tmp_path):
    cache = br.DecodeCache(tmp_path / "decodes.json")
    calls = []

    def fetch(h, chain):
        calls.append(h)
        if h == "0xself":
            return _tx("depositForBurn(...)", {"destinationDomain": "0",
                                               "mintRecipient": "0x" + "0" * 24 + T[2:]})
        if h == "0xother":
            return _tx("batchDepositForBurnWithAuth(...)", {
                "_depositForBurnData": ["1", "19", "0x" + "0" * 24 + FORWARDER[2:],
                                        "0x0", "0", "0",
                                        "0x636374702d666f7277617264" + "0" * 38 + "18"
                                        + "ab" * 20 + "00000000"]})
        return None

    recs = [
        {"src": T, "dst": "0xbridge", "tx_hash": "0xself", "chain": "arbitrum",
         "amount_usd": 5.0, "ts": 2},
        {"src": T, "dst": "0xbridge", "tx_hash": "0xself", "chain": "arbitrum",
         "amount_usd": 5.0, "ts": 2},                       # same tx, second row
        {"src": T, "dst": "0xbridge", "tx_hash": "0xother", "chain": "arbitrum",
         "amount_usd": 7.0, "ts": 1},
        {"src": T, "dst": "0xbridge", "tx_hash": "0xdead", "chain": "arbitrum",
         "amount_usd": 1.0, "ts": 0},
        {"src": "0xstranger", "dst": "0xbridge", "tx_hash": "0xnope", "chain": "arbitrum",
         "amount_usd": 1.0, "ts": 0},
    ]
    rows, spent = br.decode_transfers(recs, {"0xbridge"}, {T}, cache, fetch=fetch)
    assert spent == 3 and calls == ["0xself", "0xother", "0xdead"]
    by = {r["tx_hash"]: r for r in rows}
    assert by["0xself"]["foreign"] is False and by["0xself"]["destination_chain"] == "ethereum"
    assert by["0xother"]["foreign"] is True
    assert by["0xother"]["hl_account"] == "0x" + "ab" * 20
    assert by["0xdead"]["status"] == "unreadable"
    assert "0xnope" not in by
    # Second pass spends nothing: decodes are permanent.
    rows2, spent2 = br.decode_transfers(recs, {"0xbridge"}, {T},
                                        br.DecodeCache(tmp_path / "decodes.json"), fetch=fetch)
    assert spent2 == 1   # only the unreadable one is retried
    summary = br.summarise(rows)
    assert summary["decoded"] == 2 and summary["unreadable"] == 1
    assert [f["tx_hash"] for f in summary["foreign"]] == ["0xother"]


def test_lookup_budget_leaves_the_rest_pending(tmp_path):
    cache = br.DecodeCache(tmp_path / "d.json")
    recs = [{"src": T, "dst": "0xb", "tx_hash": f"0x{i}", "chain": "arbitrum",
             "amount_usd": 1.0, "ts": i} for i in range(3)]
    rows, spent = br.decode_transfers(recs, {"0xb"}, {T}, cache, fetch=lambda h, c: None,
                                      max_lookups=1)
    assert spent == 1
    assert sorted(r["status"] for r in rows) == ["pending", "pending", "unreadable"]


# --- the summary line, which failed a whole CI job on a None chain ------------

def test_a_destination_line_survives_every_missing_field():
    """A Socket route carries no destination chain, so `chain` is None. The
    first CI run formatted it with a width and raised TypeError AFTER the step
    had decoded everything — the work was done and the job still failed."""
    import scripts.check_bridge_destinations as check

    socket_row = {"chain": None, "address": None, "usd": None, "transfers": 3,
                  "foreign": False}
    line = check.describe(socket_row)
    assert "unknown" in line and "(no recipient)" in line and "$0" in line

    full = {"chain": "hyperevm", "address": "0x" + "4" * 40, "usd": 66461024.0,
            "transfers": 18, "foreign": True}
    assert check.describe(full) == f"hyperevm  0x{'4' * 40} $66,461,024 x18 FOREIGN"
    assert check.describe({}) == "unknown   (no recipient) $0 x0 self"


def test_summarise_keeps_a_chainless_socket_destination():
    rows = [{"status": "decoded", "protocol": "socket", "destination_chain": None,
             "recipient": "0x" + "5" * 40, "hl_account": None, "amount_usd": 10.0,
             "foreign": False}]
    got = br.summarise(rows)
    assert got["decoded"] == 1
    assert got["destinations"][0]["chain"] is None


def test_a_known_solana_recipient_is_not_foreign():
    """A CCTP burn to Solana names a 32-byte mint recipient, which can never
    match an EVM address. Without the hex form on record, all 23 of his burns
    to his own Solana wallet alert as "outside the cluster" forever."""
    import scripts.check_bridge_destinations as check

    hexes = check.solana_cluster_hexes({
        "2xm4bb8KmpafeC2Zcb37J7UFNcLfmKvaZmyhYKhRtVSv": {
            "role": "cluster", "mint_recipient_hex": SOL},
        "someLead": {"role": "lead", "mint_recipient_hex": "0xdead"},
    })
    assert hexes == {SOL}

    cache = br.DecodeCache(__import__("pathlib").Path("/nonexistent/decodes.json"))
    cache._table = {"0xsol": {"protocol": "cctp", "domain": 5, "chain": "solana",
                              "recipient": SOL, "hl_account": None}}
    recs = [{"src": T, "dst": "0xbridge", "tx_hash": "0xsol", "chain": "arbitrum",
             "amount_usd": 999999.0, "ts": 1}]
    rows, spent = br.decode_transfers(recs, {"0xbridge"}, {T} | hexes, cache,
                                      fetch=lambda h, c: None)
    assert spent == 0 and rows[0]["foreign"] is False


# --- Receipts: when Blockscout cannot serve a transaction (2026-12-09) -------
# arbitrum.blockscout.com answers 403 to every client and Monad has no
# Blockscout host, so 15 of his Circle burns ($59M+, 2026-09-23 to 11-13) sat
# "unreadable" run after run. Both CCTP routes emit TokenMessenger's
# DepositForBurn, whose data names the domain, the mint recipient and (v2) the
# hook. Logs below are his own, read over public RPC; the expected values are
# what Blockscout's decoded calldata gave for the same transactions.

V1_LOG = {  # 0x0204e24d... ethereum, v1 burn to his Solana wallet
    "address": "0xbd3fa81b58ba92a82136038b25adec7066af3155",
    "topics": ["0x2fa9ca894982930190727e75500a97d8dc500233a5065e0f3126c48fbe0343c0",
               "0x000000000000000000000000000000000000000000000000000000000002cd0e",
               "0x000000000000000000000000a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
               "0x00000000000000000000000045d26f28196d226497130c4bac709d808fed4029"],
    "data": "0x000000000000000000000000000000000000000000000000000000e8d495cdc0"
            "1d2473d6af069a24485d049ff6bf90622e37969f3af1cffc826264304eaff447"
            "0000000000000000000000000000000000000000000000000000000000000005"
            "a65fc943419a5ad590042fd67c9791fd015acf53a54cc823edb8ff81b9ed722e"
            "0000000000000000000000000000000000000000000000000000000000000000"}
V2_LOG = {  # 0x0456d87f... arbitrum, v2 burn to himself on Monad, no hook
    "address": "0x28b5a0e9c621a5badaa536219b3a228c8168cf5d",
    "topics": ["0x0c8c1cbdc5190613ebd485511d4e2812cfa45eecb79d845893331fedad5130a5",
               "0x000000000000000000000000af88d065e77c8cc2239327c5edb3a432268e5831",
               "0x000000000000000000000000f078969e55cabf9ae3f26afeb5ec627b4430f19e",
               "0x00000000000000000000000000000000000000000000000000000000000007d0"],
    "data": "0x0000000000000000000000000000000000000000000000000000065dd0806980"
            "000000000000000000000000f078969e55cabf9ae3f26afeb5ec627b4430f19e"
            "000000000000000000000000000000000000000000000000000000000000000f"
            "00000000000000000000000028b5a0e9c621a5badaa536219b3a228c8168cf5d"
            "0000000000000000000000000000000000000000000000000000000000000000"
            "0000000000000000000000000000000000000000000000000000000000000000"
            "00000000000000000000000000000000000000000000000000000000000000e0"
            "0000000000000000000000000000000000000000000000000000000000000000"}
HOOK_LOG = {  # 0x06b02454... arbitrum, through Hyperliquid's CctpExtension
    "address": "0x28b5a0e9c621a5badaa536219b3a228c8168cf5d",
    "topics": ["0x0c8c1cbdc5190613ebd485511d4e2812cfa45eecb79d845893331fedad5130a5",
               "0x000000000000000000000000af88d065e77c8cc2239327c5edb3a432268e5831",
               "0x000000000000000000000000a95d9c1f655341597c94393fddc30cf3c08e4fce",
               "0x00000000000000000000000000000000000000000000000000000000000003e8"],
    "data": "0x000000000000000000000000000000000000000000000000000003b4813aa1e0"
            "000000000000000000000000b21d281dedb17ae5b501f6aa8256fe38c4e45757"
            "0000000000000000000000000000000000000000000000000000000000000013"
            "00000000000000000000000028b5a0e9c621a5badaa536219b3a228c8168cf5d"
            "000000000000000000000000b21d281dedb17ae5b501f6aa8256fe38c4e45757"
            "0000000000000000000000000000000000000000000000000000000000030d40"
            "00000000000000000000000000000000000000000000000000000000000000e0"
            "0000000000000000000000000000000000000000000000000000000000000038"
            "636374702d666f72776172640000000000000000000000000000000000000018"
            "45d26f28196d226497130c4bac709d808fed4029000000000000000000000000"}
TRANSFER_LOG = {"address": "0xaf88d065e77c8cc2239327c5edb3a432268e5831",
                "topics": ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                           "0x" + "0" * 24 + T[2:], "0x" + "0" * 64],
                "data": "0x" + "0" * 63 + "1"}


def _rpc_doc(logs, to="0x28b5a0e9c621a5badaa536219b3a228c8168cf5d", raw="0x"):
    return {"to": {"hash": to, "name": None}, "decoded_input": None,
            "raw_input": raw, "logs": logs, "source": "rpc"}


def test_a_receipt_decodes_exactly_as_blockscout_did():
    assert br.decode_transaction(_rpc_doc([TRANSFER_LOG, V1_LOG]), T) == {
        "protocol": "cctp", "domain": 5, "chain": "solana", "recipient": SOL,
        "hl_account": None}
    assert br.decode_transaction(_rpc_doc([TRANSFER_LOG, V2_LOG]), T) == {
        "protocol": "cctp", "domain": 15, "chain": "monad",
        "recipient": "0xf078969e55cabf9ae3f26afeb5ec627b4430f19e", "hl_account": None}
    assert br.decode_transaction(_rpc_doc([TRANSFER_LOG, HOOK_LOG]), T) == {
        "protocol": "cctp_extension", "domain": 19, "chain": "hyperevm",
        "recipient": FORWARDER, "hl_account": T}


def test_a_hook_that_names_no_account_is_never_judged_on_its_forwarder():
    # The mint recipient of a hooked burn is a forwarder contract, never the
    # person: judging it would page a false CRITICAL on every such deposit.
    data = HOOK_LOG["data"].replace(
        "636374702d666f72776172640000000000000000000000000000000000000018",
        "636374702d666f7277617264000000000000000000000000ffffffff00000018")  # version
    got = br.decode_transaction(_rpc_doc([{**HOOK_LOG, "data": data}]), T)
    assert got["protocol"] == "cctp_extension" and got["hl_account"] is None
    rows, _ = br.decode_transfers(
        [{"src": T, "dst": "0xbridge", "tx_hash": "0x1", "chain": "arbitrum"}],
        {"0xbridge"}, {T}, _MemoryCache(), fetch=lambda h, c: _rpc_doc([{**HOOK_LOG, "data": data}]))
    assert rows[0]["foreign"] is False


def test_socket_is_recognised_by_its_gateway_address_when_unnamed():
    raw = ("0x000001aa3ca7f5bc"
           + "000000000000000000000000000000000000000000000000000000e8d4a51000"
           + "0000000000000000000000000000000000000000000000000000000000002710"
           + "000000000000000000000000" + T[2:])
    got = br.decode_transaction(
        _rpc_doc([TRANSFER_LOG], to="0x3a23f943181408eac424116af7b7790c94cb97a5", raw=raw), T)
    assert got["protocol"] == "socket" and got["recipient"] == T


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class _MemoryCache:
    def __init__(self):
        self.t = {}

    def get(self, h):
        return self.t.get(h)

    def put(self, h, v):
        self.t[h] = v


def _rpc_answer(receipt=True, tx=True, status=200):
    def post(url, json=None, timeout=None):
        body = [{"jsonrpc": "2.0", "id": 1,
                 "result": {"status": "0x1", "logs": [V2_LOG]} if receipt else None},
                {"jsonrpc": "2.0", "id": 2,
                 "result": {"to": "0x28b5a0e9c621a5badaa536219b3a228c8168cf5d",
                            "input": "0x8e0250ee"} if tx else None}]
        post.urls.append(url)
        return _Resp(status, body)
    post.urls = []
    return post


def test_a_refused_blockscout_read_is_taken_from_a_receipt_instead():
    post = _rpc_answer()
    doc = br.fetch_transaction("0xabc", "arbitrum", get=lambda *a, **k: _Resp(403),
                               post=post, sleep=lambda s: None)
    assert br.decode_transaction(doc, T)["chain"] == "monad"
    assert post.urls and "blockscout" not in post.urls[0]


def test_a_chain_with_no_blockscout_host_reads_receipts():
    post = _rpc_answer()
    doc = br.fetch_transaction("0xabc", "monad", get=lambda *a, **k: 1 / 0,
                               post=post, sleep=lambda s: None)
    assert doc is not None and doc["source"] == "rpc"


def test_half_a_reading_is_no_reading():
    # A receipt without its transaction (or the reverse) cannot say where the
    # money went or which contract it went through: unreadable, retried.
    for post in (_rpc_answer(tx=False), _rpc_answer(receipt=False), _rpc_answer(status=429)):
        assert br.fetch_transaction("0xabc", "arbitrum", get=lambda *a, **k: _Resp(403),
                                    post=post, sleep=lambda s: None) is None
