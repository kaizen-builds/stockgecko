"""Cron endpoint: GET or POST /api/cron?job=tick|watch|target|brief with Authorization: Bearer CRON_SECRET
(or ?key=CRON_SECRET for schedulers that can't set headers). No LLM.
tick = everything in one call (price, target and premium alerts, daily brief, pending swaps) plus a webhook
warm-up, so one 5-minute schedule from any scheduler covers the whole bot."""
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


def _auth(headers, query: dict) -> bool:
    expected = os.getenv("CRON_SECRET", "").strip()
    got = (headers.get("Authorization") or "").removeprefix("Bearer ").strip() or query.get("key", [""])[0].strip()
    return bool(expected) and hmac.compare_digest(got, expected)


async def _warm_webhook() -> None:
    """Keep the chat function loaded too: a cold start there is what makes a first /start slow."""
    import httpx
    url = os.getenv("APP_URL", "https://stockgecko.vercel.app").rstrip("/") + "/api/webhook?warm=1"
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            await c.get(url)
    except Exception:
        logging.info("webhook warm-up failed", exc_info=True)


async def _run(job: str) -> str:
    import alerts
    import bot as stockbot

    bot, _ = stockbot.build_dispatcher()
    try:
        if job != "tick":
            return await alerts.run_job(job, bot)
        warm = asyncio.ensure_future(_warm_webhook())
        out = []
        for j in ("watch", "target", "brief"):  # brief only sends when someone's slot is due, once per day
            try:
                out.append(await asyncio.wait_for(alerts.run_job(j, bot), 18))
            except Exception:
                logging.exception("tick: %s failed", j)
                out.append(f"{j}: failed")
        await warm
        return " | ".join(out)
    finally:
        await bot.session.close()


class handler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        if not _auth(self.headers, q):
            return self._reply(401, "unauthorized")
        job = q.get("job", ["tick"])[0]
        if job not in ("tick", "watch", "target", "brief"):
            return self._reply(400, "job must be tick, watch, target or brief")
        try:
            self._reply(200, runloop.run(_run(job)))
        except Exception:
            logging.exception("cron %s failed", job)
            self._reply(500, "failed")

    do_POST = do_GET  # some schedulers (e.g. Upstash QStash) send POST

    def log_message(self, fmt, *args):
        import re
        logging.info("cron %s", re.sub(r"key=[^&\s\"]+", "key=[redacted]", fmt % args))  # never log the secret
