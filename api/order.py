"""Sign page API. GET ?o=ID -> order summary with a Jupiter quote. POST {o, pubkey} -> UNSIGNED swap transaction
for the linked wallet. POST {o, pubkey, signature} -> tell the user in Telegram. The server never holds keys or signs."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO)
GAP_BLOCK = 10.0  # refuse when Jupiter's price is this far from CoinGecko's (percent)
SIG_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{60,100}$")


class Refused(Exception):
    pass


async def _order(oid: str) -> dict:
    import store
    o = await store.get(f"order:{oid}") if oid else None
    if not o:
        raise Refused("This order expired. Start again in the bot.")
    return o


async def _quote(c, o: dict) -> dict:
    import tools
    r = await c.get(tools.JUPITER_QUOTE, params={"inputMint": tools.USDC_MINT, "outputMint": o["mint"],
                                                  "amount": int(round(o["usd"] * 1_000_000)), "slippageBps": 50})
    r.raise_for_status()
    return r.json()


def _summary(o: dict, q: dict) -> dict:
    units = int(q["outAmount"]) / 10 ** o["decimals"]
    if units <= 0:
        raise Refused("No quote right now. Try again in a minute.")
    price = o["usd"] / units
    gap = (price - o["price_usd"]) / o["price_usd"] * 100
    return {"ticker": o["ticker"], "usd": o["usd"], "wallet": o["wallet"], "units": units, "jupiter_price": price,
            "cg_price": o["price_usd"], "gap_pct": gap, "impact_pct": float(q.get("priceImpactPct") or 0) * 100}


async def _fees(o: dict) -> dict:
    """Costs outside the swap price: network fee (we cap priority at 0.0001 SOL) and, for a new stock, the
    refundable token account rent. SOL price comes from CoinGecko."""
    import coingecko as cg
    import tools
    new = None
    try:
        r = await tools._rpc("getTokenAccountsByOwner", [o["wallet"], {"mint": o["mint"]}, {"encoding": "jsonParsed"}])
        new = not (r or {}).get("value")
    except Exception:
        logging.warning("token account check failed", exc_info=True)
    return {"sol_usd": await cg.sol_price(), "net_sol": 0.0001, "rent_sol": 0.00204 if new else 0, "rent_known": new is not None}


async def _get(oid: str) -> dict:
    import httpx
    o = await _order(oid)
    async with httpx.AsyncClient(timeout=15) as c:
        s = _summary(o, await _quote(c, o))
    return {**s, **await _fees(o)}


async def _build(oid: str, pubkey: str) -> dict:
    import httpx
    import store
    import tools
    o = await _order(oid)
    if pubkey != o["wallet"]:
        raise Refused(f"Use the wallet you linked ({o['wallet'][:4]}…{o['wallet'][-4:]}).")
    if (await store.get(f"policy:{o['chat']}") or {}).get("paused"):
        raise Refused("Trading is paused. Send /resume in the bot.")
    async with httpx.AsyncClient(timeout=20) as c:
        q = await _quote(c, o)
        if abs(_summary(o, q)["gap_pct"]) > GAP_BLOCK:
            raise Refused("Jupiter's price is too far from CoinGecko's right now. Try again later.")
        r = await c.post(tools.JUPITER_QUOTE.replace("/quote", "/swap"),
                         json={"quoteResponse": q, "userPublicKey": o["wallet"], "dynamicComputeUnitLimit": True,
                               "prioritizationFeeLamports": {"priorityLevelWithMaxLamports": {"maxLamports": 100000, "priorityLevel": "medium"}}})  # cap 0.0001 SOL
        r.raise_for_status()
        return {"tx": r.json()["swapTransaction"]}


async def _done(oid: str, sig: str) -> dict:
    import bot as stockbot
    import store
    o = await _order(oid)
    await store.lpush(f"log:{o['chat']}", {"ts": int(time.time()), "ticker": o["ticker"], "usd": o["usd"], "sig": sig}, keep=50)
    await store.delete(f"order:{oid}")
    bot, _ = stockbot.build_dispatcher()
    try:
        await bot.send_message(o["chat"], stockbot.fmt(f"✅ Sent: ${o['usd']:,.2f} of {o['ticker']}.\nIt can take a few seconds to land. Check it on Solscan."),
                               reply_markup=stockbot.kbd([[("🔎 View on Solscan", f"https://solscan.io/tx/{sig}")], [("👛 My portfolio", "pf:me")]]))
    finally:
        await bot.session.close()
    return {"ok": True}


class handler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj: dict) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def _run(self, coro):
        try:
            self._json(200, asyncio.run(coro))
        except Refused as e:
            self._json(400, {"error": str(e)})
        except Exception:
            logging.exception("order failed")
            self._json(500, {"error": "Something went wrong. Try again."})

    def do_GET(self):
        self._run(_get(parse_qs(urlparse(self.path).query).get("o", [""])[0]))

    def do_POST(self):
        try:
            b = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)))
            oid, pub, sig = b["o"], b.get("pubkey", ""), b.get("signature")
        except Exception:
            return self._json(400, {"error": "bad request"})
        if sig is not None:
            return self._run(_done(oid, sig)) if SIG_RE.match(str(sig)) else self._json(400, {"error": "bad signature"})
        self._run(_build(oid, pub))
