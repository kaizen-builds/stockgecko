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

_bot = None
_dp = None


def _app():
    global _bot, _dp
    if _bot is None or _dp is None:
        import bot as stockbot
        _bot, _dp = stockbot.build_dispatcher()
        logging.info("webhook dispatcher ready")
    return _bot, _dp


def _secret_ok(headers) -> bool:
    expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    got = (headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    return bool(expected) and got == expected


async def _feed(data: dict) -> None:
    from aiogram.types import Update

    bot, dp = _app()
    update = Update.model_validate(data)
    logging.info("webhook update id=%s", getattr(update, "update_id", None))
    await dp.feed_update(bot, update)


def _run(coro) -> None:
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    loop.run_until_complete(coro)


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
            _run(_feed(data))
        except Exception:
            logging.exception("webhook failed to handle update")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, fmt, *args):
        logging.info("webhook %s", fmt % args)
