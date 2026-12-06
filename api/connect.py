"""Wallet link. GET ?t=TOKEN -> message to sign. POST {t, pubkey, sig} -> verify ed25519, save wallet:{chat}.
We only verify a signature. We never hold keys and never sign anything for the user."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geo  # noqa: E402
import runloop  # noqa: E402  (needs ROOT on sys.path)

logging.basicConfig(level=logging.INFO)
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + B58.index(c)  # ValueError on a bad character
    return b"\0" * (len(s) - len(s.lstrip("1"))) + n.to_bytes((n.bit_length() + 7) // 8, "big")


def verify(pubkey: str, msg: str, sig_b64: str) -> bool:
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey

    try:
        pk, sig = b58decode(pubkey), base64.b64decode(sig_b64)
        if len(pk) != 32 or len(sig) != 64:
            return False
        VerifyKey(pk).verify(msg.encode(), sig)
        return True
    except (BadSignatureError, ValueError):
        return False


async def _get(token: str):
    import store
    return await store.get(f"conn:{token}")


async def _save(token: str, chat: int, pubkey: str) -> None:
    import bot as stockbot
    import store

    await store.set(f"wallet:{chat}", {"pubkey": pubkey, "ts": int(time.time())})
    await store.delete(f"conn:{token}")  # one use
    await stockbot.tick(chat, "connect")
    bot, _ = stockbot.build_dispatcher()
    try:
        await bot.send_message(chat, stockbot.fmt(f"✅ Wallet linked: {pubkey[:4]}…{pubkey[-4:]}\nRead-only. You approve every trade in your wallet."),
                               reply_markup=stockbot.kbd([[("👛 My portfolio", "pf:me"), ("📈 Top", "menu:top")]]))
    finally:
        await bot.session.close()


class handler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj: dict) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        if geo.blocked(self.headers):
            return self._json(451, {"error": geo.MESSAGE})
        t = parse_qs(urlparse(self.path).query).get("t", [""])[0]
        try:
            c = runloop.run(_get(t)) if t else None
        except Exception:
            logging.exception("connect lookup failed")
            return self._json(500, {"error": "try again"})
        self._json(200, {"msg": c["msg"]}) if c else self._json(404, {"error": "expired"})

    def do_POST(self):
        if geo.blocked(self.headers):
            return self._json(451, {"error": geo.MESSAGE})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 4096)))
            t, pub, sig = body["t"], body["pubkey"], body["sig"]
            c = runloop.run(_get(t))
            if not c:
                return self._json(404, {"error": "expired"})
            if not verify(pub, c["msg"], sig):
                return self._json(400, {"error": "bad signature"})
            runloop.run(_save(t, int(c["chat"]), pub))
            self._json(200, {"ok": True})
        except Exception:
            logging.exception("connect failed")
            self._json(400, {"error": "try again"})

    def log_message(self, fmt, *args):
        logging.info("connect %s", fmt % args)
