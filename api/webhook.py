"""Vercel serverless Telegram webhook. Long polling remains in bot.py for local use."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import runloop  # noqa: E402  (needs ROOT on sys.path)

logging.basicConfig(level=logging.INFO)


def _secret_ok(headers) -> bool:
    expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    got = (headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    return bool(expected) and got == expected


async def _register(url: str) -> None:
    import bot as stockbot

    bot, _ = stockbot.build_dispatcher()
    try:
        await stockbot.set_commands(bot)
        await bot.set_webhook(url, secret_token=os.environ["TELEGRAM_WEBHOOK_SECRET"].strip(),
                              allowed_updates=["message", "callback_query"], max_connections=100)  # fast taps don't queue
    finally:
        await bot.session.close()


async def _handle(data: dict) -> None:
    """Build a fresh bot+dispatcher on this event loop, then close the session."""
    from aiogram.types import Update
    import bot as stockbot

    bot, dp = stockbot.build_dispatcher()
    try:
        update = Update.model_validate(data)
        uid = getattr(update, "update_id", None)
        logging.info("webhook update id=%s", uid)
        try:  # Telegram retries deliveries: handle each update once, so a retry can't buy twice
            import store
            if uid is not None and await store._cmd("SET", f"upd:{uid}", "1", "NX", "EX", 86400) != "OK":
                logging.info("duplicate update %s skipped", uid)
                return
        except Exception:
            logging.warning("update dedupe unavailable", exc_info=True)
        await dp.feed_update(bot, update)
    finally:
        await bot.session.close()


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        got = parse_qs(urlparse(self.path).query).get("register", [""])[0]
        expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        msg = b"stockgecko webhook"
        if parse_qs(urlparse(self.path).query).get("warm"):  # the 5-minute cron keeps one instance loaded
            import bot  # noqa: F401  (imports aiogram and the bot so the next real message starts fast)
            msg = b"warm"
        if expected and hmac.compare_digest(got, expected):  # GET /api/webhook?register=<secret>
            runloop.run(_register(f"https://{self.headers['Host']}/api/webhook"))
            msg = b"webhook registered"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(msg)

    def do_POST(self):
        if not _secret_ok(self.headers):
            logging.warning("webhook rejected: bad or missing secret token")
            self.send_response(401)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"unauthorized")
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"bad json")
            return
        try:
            runloop.run(_handle(data))
        except Exception:
            logging.exception("webhook failed to handle update")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, fmt, *args):
        logging.info("webhook %s", fmt % args)
