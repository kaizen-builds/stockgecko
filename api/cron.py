"""Cron endpoint: GET /api/cron?job=watch|target|brief with Authorization: Bearer CRON_SECRET. No LLM."""
from __future__ import annotations

import asyncio
import hmac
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


def _auth(headers) -> bool:
    expected = os.getenv("CRON_SECRET", "").strip()
    got = (headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    return bool(expected) and hmac.compare_digest(got, expected)


async def _run(job: str) -> str:
    import alerts
    import bot as stockbot

    bot, _ = stockbot.build_dispatcher()
    try:
        return await alerts.run_job(job, bot)
    finally:
        await bot.session.close()


class handler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if not _auth(self.headers):
            return self._reply(401, "unauthorized")
        job = parse_qs(urlparse(self.path).query).get("job", [""])[0]
        if job not in ("watch", "target", "brief"):
            return self._reply(400, "job must be watch, target or brief")
        try:
            self._reply(200, runloop.run(_run(job)))
        except Exception:
            logging.exception("cron %s failed", job)
            self._reply(500, "failed")

    def log_message(self, fmt, *args):
        logging.info("cron %s", fmt % args)
