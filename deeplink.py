"""Phantom / Solflare deeplinks: the wallet app opens straight from Telegram and comes back on its own.

Protocol (docs.phantom.com/phantom-deeplinks): a fresh x25519 keypair per link, NaCl box with the wallet's key,
base58 for keys, nonces and payloads. The wallet signs; we only broadcast what it signed. We never hold a
spending key: the x25519 key here only encrypts messages to the wallet app.
"""
from __future__ import annotations

import json
import os
from urllib.parse import quote

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
WALLETS = {  # name -> (base URL, response key param, label)
    "phantom": ("https://phantom.com/ul/v1", "phantom_encryption_public_key", "👻 Phantom"),
    "solflare": ("https://solflare.com/ul/v1", "solflare_encryption_public_key", "☀️ Solflare"),
}


def app_url() -> str:
    return os.getenv("APP_URL", "https://stockgecko.vercel.app").rstrip("/")


def b58encode(b: bytes) -> str:
    n, out = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + out


def b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + B58.index(c)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + body


def new_keypair() -> tuple[str, str]:
    """(public, secret), both base58. The secret only decrypts wallet replies; it can't move funds."""
    from nacl.public import PrivateKey
    k = PrivateKey.generate()
    return b58encode(bytes(k.public_key)), b58encode(bytes(k))


def _box(dsec: str, wpub: str):
    from nacl.public import Box, PrivateKey, PublicKey
    return Box(PrivateKey(b58decode(dsec)), PublicKey(b58decode(wpub)))


def decrypt(dsec: str, wpub: str, nonce: str, data: str) -> dict:
    return json.loads(_box(dsec, wpub).decrypt(b58decode(data), b58decode(nonce)))


def encrypt(dsec: str, wpub: str, obj: dict) -> tuple[str, str]:
    import nacl.utils
    from nacl.public import Box
    nonce = nacl.utils.random(Box.NONCE_SIZE)
    ct = _box(dsec, wpub).encrypt(json.dumps(obj).encode(), nonce).ciphertext
    return b58encode(nonce), b58encode(ct)


def verify_session(session: str, pubkey: str) -> bool:
    """Phantom's session is <64-byte ed25519 signature><JSON>, signed by the user's own wallet key.
    A forged connect reply can't produce it, so this proves the wallet is theirs."""
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey
    from urllib.parse import urlparse
    try:
        pk = b58decode(pubkey)
        if len(pk) != 32:
            return False
        data = json.loads(VerifyKey(pk).verify(b58decode(session)))
        if not isinstance(data, dict) or str(data.get("chain", "solana")).lower() != "solana":
            return False
        ts = data.get("timestamp")
        if not isinstance(ts, (int, float)):  # no timestamp, no proof it's fresh
            return False
        import time
        ts = ts / 1000 if ts > 1e11 else ts  # milliseconds or seconds
        if abs(time.time() - ts) > 900:  # the approval must be fresh: an old session can't be replayed to link
            return False
        app = data.get("app_url")
        if app is None:
            return True
        host = lambda u: (urlparse(u if "://" in u else "https://" + u).hostname or "").lower()
        return host(str(app)) == host(app_url())
    except (BadSignatureError, Exception):
        return False


ERRORS = {  # wallet deeplink error codes -> plain words
    "4001": "You cancelled in your wallet.",
    "4100": "The wallet says this app isn't connected. Link your wallet again.",
    "4900": "The wallet is disconnected. Link your wallet again.",
    "-32000": "The wallet couldn't read the request.",
    "-32002": "The wallet was busy. Try again.",
    "-32003": "The wallet rejected the transaction.",
    "-32603": "The wallet hit an internal error. Try again.",
}


def wallet_error(code: str) -> str:
    return ERRORS.get(str(code), f"The wallet returned an error ({str(code)[:12]}).")


def broadcast_error(text: str) -> str:
    t = (text or "").lower()
    if "blockhash" in t:
        return "The approval took over a minute, so the price quote expired."
    if "0x1771" in t or "slippage" in t:
        return "The price moved past your 1.5% limit before it ran."
    if "insufficient" in t:
        return "The wallet didn't have enough USDC or SOL when it ran."
    return "Solana rejected the swap before it ran."


def connect_url(wallet: str, dpub: str, token: str) -> str:
    base = WALLETS[wallet][0]
    back = f"{app_url()}/api/dl?k=c&t={token}&w={wallet}"
    return (f"{base}/connect?app_url={quote(app_url(), safe='')}&dapp_encryption_public_key={dpub}"
            f"&redirect_link={quote(back, safe='')}&cluster=mainnet-beta")


def sign_url(link: dict, oid: str, tx_b64: str) -> str:
    """link = the saved deeplink session: {w, dpub, dsec, wpub, session}."""
    import base64
    tx58 = b58encode(base64.b64decode(tx_b64))
    nonce, payload = encrypt(link["dsec"], link["wpub"], {"transaction": tx58, "session": link["session"]})
    back = f"{app_url()}/api/dl?k=d&o={oid}"
    return (f"{WALLETS[link['w']][0]}/signTransaction?dapp_encryption_public_key={link['dpub']}&nonce={nonce}"
            f"&redirect_link={quote(back, safe='')}&payload={payload}")
