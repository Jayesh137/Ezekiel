# src/solana_flows.py
"""Money moving in and out of his Solana wallet, decoded from each transaction.

What the repo called his Solana wallet, `2xm4bb8K…`, is a USDC TOKEN ACCOUNT
(measured 2026-12-09: `getAccountInfo` answers spl-token, mint USDC, holding
407,554.58 USDC). Its owner, `3ZhLGSCb…`, is the wallet: 266.7 SOL, about 45
token accounts, 748 transactions since 2024-01-01. Every Circle burn his
wallets made to Solana named the token account as `mintRecipient`, so the
token account is where an outside payer shows up, and the owner is who signs
anything he does on Solana: a Circle burn FROM Solana names the owner as its
`messageSender`, never the token account.

This module reads one transaction (`getTransaction`, `jsonParsed`) and says
what it did with his keys' money:

- **Circle in**: Circle's MessageTransmitter `receive_message` carries the
  whole message in its instruction data: the source domain, the amount, the
  mint recipient and the `messageSender` who burned on the source chain (an
  EVM address, or a Solana key). That is the payer, on any chain, in one place:
  P160F's three payments from Ethereum on 2025-01-19 are read here and nowhere
  else.
- **Circle out**: TokenMessengerMinter `deposit_for_burn(_with_caller|_with_hook)`
  names the destination domain and recipient; to Hyperliquid (domain 19) the
  hook names the account credited.
- **Direct transfers**: an SPL or SOL transfer whose authority is his key
  (he paid someone), or into his token account from an authority that is not
  his (someone paid him). A counterparty counts as a PERSON only when its key
  is on the ed25519 curve: pools, vaults and escrows are program-derived
  addresses, which are off the curve by construction, so a swap never reads
  as a payment to a stranger.

Pure. Amounts stay in native units with their decimals; only a stablecoin's
quantity may stand in for dollars (rule 11).
"""

from __future__ import annotations

import hashlib

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
PYUSD_MINT = "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo"
WSOL_MINT = "So11111111111111111111111111111111111111112"
# Mints whose quantity is a dollar figure: Circle's USDC and Tether's USDT,
# PayPal's PYUSD. By contract (mint), never by symbol (rule 2).
STABLE_MINTS = {USDC_MINT: "USDC", USDT_MINT: "USDT", PYUSD_MINT: "PYUSD"}
SOL = "SOL"
LAMPORTS = 10 ** 9

# Circle's Solana programs, v1 and v2, read off his own transactions
# (2026-12-09): 20 of his v1 transactions name each v1 program, 23 each v2.
# The v1 MessageTransmitter commonly quoted from memory ends in "YBi8M"; the
# one on chain ends in "TKaecd" (rule 3: verify a "well-known" address).
MESSAGE_TRANSMITTERS = {"CCTPmbSD7gX1bxKPAmg77w8oFzNFpaQiQUWD43TKaecd": 1,
                        "CCTPV2Sm4AdWt5296sk4P66VBZ7bEhcARwFaaS9YPbeC": 2}
TOKEN_MESSENGER_MINTERS = {"CCTPiPYPc6AsJuwueEnWgSgucamXDZwBd53dQ11YiKX3": 1,
                           "CCTPV2vPZJS2u2BBsUoscuikbYjnpFmbFsvVuJdgUMQe": 2}
SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                  "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}

# Programs worth naming in a summary. A label is a convenience for the reader;
# nothing is decided on it.
PROGRAM_LABELS = {
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
    "jupoNjAxXgZ4rjzxzPMP4oxduvQsQtZzyknqvzYNrNu": "Jupiter limit order",
    "DCA265Vj8a9CEuX1eb1LWRnDT7uK6q1xMipnNyatn23M": "Jupiter DCA",
    "PERPHjGBqRHArX4DySjwM6UJHiR3sWAatqfdBS2qQJu": "Jupiter perps",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
    "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB": "Meteora pools",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "pump.fun",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "pump.fun AMM",
    "KLend2g3cP87fffoy8q1mQqGKjrxjC8boSyAYavgmjD": "Kamino",
    "MFv2hWf31Z9kbCa1snEPYctwafyhdvnV7FZnsebVacA": "marginfi",
    "dRiftyHA39MWEi3m9aunc5MzRF1JYuBsbn6VPcn33UH": "Drift",
    "worm2ZoG2kUd4vFXhvjh93UUH596ayRfgQ2MgjNMTth": "Wormhole",
    "wormDTUJ6AWPNvk59vGQbDvGJmqbDTdgWgAqcLBCgUb": "Wormhole token bridge",
    "src5qyZHqTqecJV4aY6Cb6zDZLMDzrDKKezs22MPHr4": "deBridge (source)",
    "dst5MGcFPoBeREFAA5E3tU5ij8m5uVYwkzkSAbsLbNo": "deBridge (destination)",
    "Stake11111111111111111111111111111111111111": "Stake",
    "SMPLecH534NA9acpos4G6x7uf3LWbCAwZQE9e8ZekMu": "Squads",
    "CCTPmbSD7gX1bxKPAmg77w8oFzNFpaQiQUWD43TKaecd": "Circle CCTP",
    "CCTPV2Sm4AdWt5296sk4P66VBZ7bEhcARwFaaS9YPbeC": "Circle CCTP v2",
    "CCTPiPYPc6AsJuwueEnWgSgucamXDZwBd53dQ11YiKX3": "Circle CCTP",
    "CCTPV2vPZJS2u2BBsUoscuikbYjnpFmbFsvVuJdgUMQe": "Circle CCTP v2",
}
# Plumbing every transaction carries; never worth a label.
PLUMBING = {SYSTEM_PROGRAM, "ComputeBudget111111111111111111111111111111",
            "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
            "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
            "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"} | TOKEN_PROGRAMS


def _disc(name: str) -> bytes:
    """An Anchor instruction discriminator."""
    return hashlib.sha256(f"global:{name}".encode()).digest()[:8]


RECEIVE_MESSAGE = _disc("receive_message")
DEPOSIT_FOR_BURN = {_disc("deposit_for_burn"): "plain",
                    _disc("deposit_for_burn_with_caller"): "caller",
                    _disc("deposit_for_burn_with_hook"): "hook"}

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(text: str) -> bytes | None:
    n = 0
    for ch in text or "":
        i = _B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * (len(text) - len(text.lstrip("1"))) + raw


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + out


# ed25519: a key is a wallet's (or any keypair's) only if it decompresses to a
# point on the curve. Program-derived addresses are chosen OFF the curve, so an
# off-curve owner is a pool, a vault or an escrow, never a person.
_P = 2 ** 255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def on_curve(key: str | bytes) -> bool | None:
    raw = b58decode(key) if isinstance(key, str) else key
    if raw is None or len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    y2 = y * y % _P
    u, v = (y2 - 1) % _P, (_D * y2 + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return True
    return pow(x2, (_P - 1) // 2, _P) == 1


def bytes32_party(raw: bytes) -> dict:
    """A 32-byte party from a Circle message: an EVM address when left-padded,
    else a Solana key. Both forms are kept, so a perimeter lookup can use either."""
    hex32 = "0x" + raw.hex()
    if len(raw) == 32 and raw[:12] == b"\x00" * 12 and raw[12:16] != b"\x00" * 4:
        return {"address": "0x" + raw[12:].hex(), "raw": hex32, "kind": "evm"}
    return {"address": b58encode(raw), "raw": hex32, "kind": "solana"}


def parse_message(msg: bytes) -> dict | None:
    """A Circle message (v1 or v2 header) carrying a burn body, or None."""
    if len(msg) < 12:
        return None
    version = int.from_bytes(msg[0:4], "big")
    if version == 0:
        header = 116
    elif version == 1:
        header = 148
    else:
        return None
    body = msg[header:]
    if len(body) < 132:
        return None
    hook = body[228:] if version == 1 and len(body) > 228 else b""
    return {"cctp_version": version + 1,
            "source_domain": int.from_bytes(msg[4:8], "big"),
            "destination_domain": int.from_bytes(msg[8:12], "big"),
            "burn_token": bytes32_party(body[4:36]),
            "mint_recipient": bytes32_party(body[36:68]),
            "amount_raw": int.from_bytes(body[68:100], "big"),
            "message_sender": bytes32_party(body[100:132]),
            "hook_hex": hook.hex()}


def decode_receive(data: bytes) -> dict | None:
    """MessageTransmitter `receive_message` instruction data -> the message."""
    if not data or data[:8] != RECEIVE_MESSAGE or len(data) < 12:
        return None
    n = int.from_bytes(data[8:12], "little")
    return parse_message(data[12:12 + n])


def decode_deposit(data: bytes, version: int) -> dict | None:
    """TokenMessengerMinter `deposit_for_burn*` instruction data -> the burn."""
    kind = DEPOSIT_FOR_BURN.get(bytes(data[:8])) if data else None
    if kind is None or len(data) < 8 + 44:
        return None
    p = data[8:]
    out = {"kind": kind, "cctp_version": version,
           "amount_raw": int.from_bytes(p[0:8], "little"),
           "destination_domain": int.from_bytes(p[8:12], "little"),
           "mint_recipient": bytes32_party(p[12:44]), "hook_hex": ""}
    if version == 2 and kind == "hook" and len(p) >= 92:
        n = int.from_bytes(p[88:92], "little")
        out["hook_hex"] = p[92:92 + n].hex()
    return out


def _keys(tx: dict) -> list[dict]:
    msg = ((tx or {}).get("transaction") or {}).get("message") or {}
    out = []
    for k in msg.get("accountKeys") or []:
        if isinstance(k, dict):
            out.append({"pubkey": k.get("pubkey"), "signer": bool(k.get("signer"))})
        else:
            out.append({"pubkey": k, "signer": False})
    return out


def _instructions(tx: dict) -> list[dict]:
    """Every instruction, top-level and inner, each tagged with `top`."""
    msg = ((tx or {}).get("transaction") or {}).get("message") or {}
    out = [{**ix, "top": True} for ix in msg.get("instructions") or [] if isinstance(ix, dict)]
    for group in ((tx or {}).get("meta") or {}).get("innerInstructions") or []:
        out += [{**ix, "top": False} for ix in (group or {}).get("instructions") or []
                if isinstance(ix, dict)]
    return out


def _token_accounts(tx: dict) -> dict[str, dict]:
    """token account -> {owner, mint, decimals} from the balance tables."""
    keys = _keys(tx)
    meta = (tx or {}).get("meta") or {}
    out = {}
    for row in (meta.get("preTokenBalances") or []) + (meta.get("postTokenBalances") or []):
        try:
            pubkey = keys[int(row["accountIndex"])]["pubkey"]
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        out.setdefault(pubkey, {"owner": row.get("owner"), "mint": row.get("mint"),
                                "decimals": (row.get("uiTokenAmount") or {}).get("decimals")})
    return out


def _amount(raw: int | None, decimals) -> float | None:
    try:
        return int(raw) / 10 ** int(decimals)
    except (TypeError, ValueError):
        return None


def token_deltas(tx: dict) -> dict[tuple, float]:
    """(owner, mint) -> net change in token units. Pure."""
    keys = _keys(tx)
    meta = (tx or {}).get("meta") or {}

    def table(rows):
        out = {}
        for row in rows or []:
            try:
                pubkey = keys[int(row["accountIndex"])]["pubkey"]
                amt = int((row.get("uiTokenAmount") or {}).get("amount") or 0)
                dec = int((row.get("uiTokenAmount") or {}).get("decimals") or 0)
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            out[pubkey] = (row.get("owner"), row.get("mint"), amt, dec)
        return out

    pre, post = table(meta.get("preTokenBalances")), table(meta.get("postTokenBalances"))
    deltas: dict[tuple, float] = {}
    for acct in set(pre) | set(post):
        owner, mint, _, dec = post.get(acct) or pre.get(acct)
        change = (post.get(acct, (0, 0, 0, dec))[2] - pre.get(acct, (0, 0, 0, dec))[2]) / 10 ** dec
        if change:
            deltas[(owner, mint)] = deltas.get((owner, mint), 0.0) + change
    return deltas


def sol_deltas(tx: dict) -> dict[str, float]:
    """key -> net SOL change, the fee given back to the payer (it is not a payment)."""
    keys = _keys(tx)
    meta = (tx or {}).get("meta") or {}
    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
    out = {}
    for i, k in enumerate(keys):
        if i < len(pre) and i < len(post) and post[i] != pre[i]:
            change = post[i] - pre[i] + (int(meta.get("fee") or 0) if i == 0 else 0)
            if change:
                out[k["pubkey"]] = change / LAMPORTS
    return out


def programs(tx: dict) -> list[str]:
    seen = []
    for ix in _instructions(tx):
        pid = ix.get("programId")
        if pid and pid not in seen:
            seen.append(pid)
    return seen


def program_labels(tx: dict) -> list[str]:
    out = []
    for pid in programs(tx):
        if pid in PLUMBING:
            continue
        label = PROGRAM_LABELS.get(pid) or f"program {pid[:6]}…"
        if label not in out:
            out.append(label)
    return out


def _transfers(tx: dict) -> list[dict]:
    """Every parsed SPL and SOL transfer: source/destination OWNERS, authority, mint, amount."""
    accounts = _token_accounts(tx)
    out = []
    for ix in _instructions(tx):
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict):
            continue
        kind, info = parsed.get("type"), parsed.get("info") or {}
        program = ix.get("program")
        if program in ("spl-token", "spl-token-2022") and kind in ("transfer", "transferChecked"):
            src, dst = info.get("source"), info.get("destination")
            a_src, a_dst = accounts.get(src) or {}, accounts.get(dst) or {}
            mint = info.get("mint") or a_src.get("mint") or a_dst.get("mint")
            if kind == "transferChecked":
                ta = info.get("tokenAmount") or {}
                amount = _amount(ta.get("amount"), ta.get("decimals"))
            else:
                amount = _amount(info.get("amount"), a_src.get("decimals") or a_dst.get("decimals"))
            out.append({"asset": STABLE_MINTS.get(mint) or mint, "mint": mint, "amount": amount,
                        "from_owner": a_src.get("owner"), "to_owner": a_dst.get("owner"),
                        "from_account": src, "to_account": dst,
                        "authority": info.get("authority") or info.get("multisigAuthority"),
                        "top": ix.get("top", False)})
        elif program == "system" and kind in ("transfer", "transferWithSeed", "createAccount"):
            # createAccount pays rent for an account some program will own (a
            # Circle burn creates one for its message event): not a payment,
            # unless the new account stays a plain system account.
            if kind == "createAccount" and info.get("owner") not in (None, SYSTEM_PROGRAM):
                continue
            to = info.get("destination") or info.get("newAccount")
            out.append({"asset": SOL, "mint": None,
                        "amount": _amount(info.get("lamports"), 9),
                        "from_owner": info.get("source"), "to_owner": to,
                        "from_account": info.get("source"), "to_account": to,
                        "authority": info.get("source"), "top": ix.get("top", False),
                        "create_account": kind == "createAccount"})
    return out


def is_dollars(asset) -> bool:
    return asset in STABLE_MINTS.values()


def decode(tx: dict, his_keys: set[str], his_token_accounts: set[str] | None = None) -> dict:
    """One transaction -> what it did with his money. Pure.

    `his_keys`: his Solana owner keys. `his_token_accounts`: token accounts of his
    a Circle mint can name (the owner never appears in a mint's account list).
    """
    his_keys = set(his_keys or ())
    his_accounts = set(his_token_accounts or ()) | his_keys
    meta = (tx or {}).get("meta") or {}
    keys = _keys(tx)
    signers = [k["pubkey"] for k in keys if k["signer"]]
    sig = (((tx or {}).get("transaction") or {}).get("signatures") or [None])[0]
    out = {"signature": sig, "block_time": (tx or {}).get("blockTime"),
           "slot": (tx or {}).get("slot"), "failed": meta.get("err") is not None,
           "signed_by_him": any(s in his_keys for s in signers), "signers": signers,
           "programs": program_labels(tx), "circle_in": [], "circle_out": [],
           "paid_him": [], "he_paid": []}
    if out["failed"]:
        return out
    accounts = _token_accounts(tx)
    for ix in _instructions(tx):
        pid = ix.get("programId")
        raw = b58decode(ix.get("data") or "") if isinstance(ix.get("data"), str) else None
        if pid in MESSAGE_TRANSMITTERS and raw:
            msg = decode_receive(raw)
            if msg is None:
                continue
            recipient = msg["mint_recipient"]["address"]
            if recipient in his_accounts or (accounts.get(recipient) or {}).get("owner") in his_keys:
                payer = msg["message_sender"]
                out["circle_in"].append({
                    "source_domain": msg["source_domain"], "payer": payer["address"],
                    "payer_raw": payer["raw"], "payer_kind": payer["kind"],
                    "recipient": recipient, "amount_usd": msg["amount_raw"] / 10 ** 6,
                    "cctp_version": msg["cctp_version"]})
        elif pid in TOKEN_MESSENGER_MINTERS and raw:
            burn = decode_deposit(raw, TOKEN_MESSENGER_MINTERS[pid])
            if burn is None or not out["signed_by_him"]:
                continue
            from src.chain.bridges import _hook_account
            recipient = burn["mint_recipient"]
            out["circle_out"].append({
                "destination_domain": burn["destination_domain"],
                "recipient": recipient["address"], "recipient_raw": recipient["raw"],
                "recipient_kind": recipient["kind"],
                "hl_account": _hook_account(burn["hook_hex"]) if burn["hook_hex"] else None,
                "amount_usd": burn["amount_raw"] / 10 ** 6, "cctp_version": burn["cctp_version"]})
    for t in _transfers(tx):
        if t["amount"] is None or t["amount"] <= 0:
            continue
        authority = t["authority"]
        # He paid someone: the authority is his and the receiving owner is a
        # person (on the curve) who is not him.
        if authority in his_keys and t["to_owner"] and t["to_owner"] not in his_keys \
                and on_curve(t["to_owner"]):
            out["he_paid"].append({"to": t["to_owner"], "asset": t["asset"], "mint": t["mint"],
                                   "amount": t["amount"], "direct": t["top"],
                                   "create_account": t.get("create_account", False)})
        # Someone paid him: into his account, by an authority that is a person
        # and not him (a swap's vault is off the curve and never counts).
        elif t["to_owner"] in his_keys and authority and authority not in his_keys \
                and on_curve(authority):
            out["paid_him"].append({"from": t["from_owner"] or authority, "authority": authority,
                                    "asset": t["asset"], "mint": t["mint"],
                                    "amount": t["amount"], "direct": t["top"]})
    return out


def net_flows(tx: dict, his_keys: set[str]) -> dict:
    """His net change per asset in one transaction (swaps included). Pure."""
    out: dict[str, float] = {}
    for (owner, mint), change in token_deltas(tx).items():
        if owner in his_keys:
            asset = STABLE_MINTS.get(mint) or mint
            out[asset] = out.get(asset, 0.0) + change
    for key, change in sol_deltas(tx).items():
        if key in his_keys:
            out[SOL] = out.get(SOL, 0.0) + change
    return {k: round(v, 9) for k, v in out.items() if abs(v) > 1e-12}
