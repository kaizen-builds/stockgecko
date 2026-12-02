"""Vercel serverless Telegram webhook. Long polling remains in bot.py for local use."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO)


def _secret_ok(headers) -> bool:
    expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    got = (headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    return bool(expected) and got == expected


async def _handle(data: dict) -> None:
    """Build a fresh bot+dispatcher on this event loop, then close the session."""
    from aiogram.types import Update
    import bot as stockbot

    bot, dp = stockbot.build_dispatcher()
    try:
        update = Update.model_validate(data)
        logging.info("webhook update id=%s", getattr(update, "update_id", None))
        await dp.feed_update(bot, update)
    finally:
        await bot.session.close()


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"stockgecko webhook")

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
            asyncio.run(_handle(data))
        except Exception:
            logging.exception("webhook failed to handle update")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, fmt, *args):
        logging.info("webhook %s", fmt % args)
