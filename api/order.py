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

import geo  # noqa: E402
import runloop  # noqa: E402  (needs ROOT on sys.path)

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
    r = await c.get(tools.JUPITER_QUOTE, headers=tools.JUP_HEADERS,
                    params={"inputMint": tools.USDC_MINT, "outputMint": o["mint"],
                            "amount": int(round(o["usd"] * 1_000_000)), "slippageBps": tools.SLIPPAGE_BPS})
    r.raise_for_status()
    return r.json()


def _summary(o: dict, q: dict) -> dict:
    units = int(q["outAmount"]) / 10 ** o["decimals"]
    if units <= 0:
        raise Refused("No quote right now. Try again in a minute.")
    price = o["usd"] / units
    gap = (price - o["price_usd"]) / o["price_usd"] * 100
    min_units = int(q.get("otherAmountThreshold") or q["outAmount"]) / 10 ** o["decimals"]
    return {"ticker": o["ticker"], "usd": o["usd"], "wallet": o["wallet"], "units": units, "min_units": min_units,
            "slippage_pct": int(q.get("slippageBps") or 0) / 100, "jupiter_price": price,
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


async def _funds(o: dict) -> dict:
    """Wallet balances from Solana, so we can say 'add USDC' before the wallet pops up. Empty if the lookup fails."""
    import tools
    try:
        lamports = (await tools._rpc("getBalance", [o["wallet"]]))["value"]
        accts = (await tools._rpc("getTokenAccountsByOwner", [o["wallet"], {"mint": tools.USDC_MINT}, {"encoding": "jsonParsed"}]))["value"]
        usdc = sum(float(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["uiAmount"] or 0) for a in accts)
        return {"sol_bal": lamports / 1e9, "usdc_bal": usdc}
    except Exception:
        logging.warning("balance check failed", exc_info=True)
        return {}


def _short(o: dict, f: dict, rent_sol: float) -> str | None:
    if f.get("usdc_bal") is not None and f["usdc_bal"] + 1e-9 < o["usd"]:
        return f"Your wallet has ${f['usdc_bal']:,.2f} USDC. Add at least ${o['usd']:,.2f} USDC, then try again."
    need = 0.0011 + rent_sol
    if f.get("sol_bal") is not None and f["sol_bal"] < need:
        return f"Your wallet has {f['sol_bal']:.4f} SOL. Add about {need:.4f} SOL for fees, then try again."
    return None


async def _get(oid: str) -> dict:
    import httpx
    o = await _order(oid)
    async with httpx.AsyncClient(timeout=15) as c:
        s = _summary(o, await _quote(c, o))
    fees, funds = await _fees(o), await _funds(o)
    return {**s, **fees, "short": _short(o, funds, fees["rent_sol"])}


async def _build(oid: str, pubkey: str) -> dict:
    import httpx
    import store
    import tools
    o = await _order(oid)
    if await store.get(f"done:{oid}"):
        raise Refused("This order is already being recorded.")
    if await store.incrbyfloat(f"built:{oid}", 1, ttl=600) > 3:
        raise Refused("This order was opened too many times. Start a new one in the bot.")
    if pubkey != o["wallet"]:
        p = pubkey or "?"
        raise Refused(f"This order is for wallet {o['wallet'][:4]}…{o['wallet'][-4:]}, but wallet {p[:4]}…{p[-4:]} opened it. "
                      "Switch to the first wallet, or relink in the bot and start a new buy.")
    if (await store.get(f"policy:{o['chat']}") or {}).get("paused"):
        raise Refused("Trading is paused. Send /resume in the bot.")
    fees, funds = await _fees(o), await _funds(o)
    if (why := _short(o, funds, fees["rent_sol"])):
        raise Refused(why)
    async with httpx.AsyncClient(timeout=20) as c:
        q = await _quote(c, o)
        if abs(_summary(o, q)["gap_pct"]) > GAP_BLOCK:
            raise Refused("Jupiter's price is too far from CoinGecko's right now. Try again later.")
        r = await c.post(tools.JUPITER_QUOTE.replace("/quote", "/swap"), headers=tools.JUP_HEADERS,
                         json={"quoteResponse": q, "userPublicKey": o["wallet"], "dynamicComputeUnitLimit": True,
                               "prioritizationFeeLamports": {"priorityLevelWithMaxLamports": {"maxLamports": 100000, "priorityLevel": "veryHigh"}}})  # lands faster; still capped at 0.0001 SOL
        r.raise_for_status()
        tx = r.json()["swapTransaction"]
    new_min = int(q.get("otherAmountThreshold") or q.get("outAmount") or 1)  # "Bought" needs at least this much
    o["min_raw"] = min(o.get("min_raw") or new_min, new_min)  # rebuilt quotes: the lowest one is the one that could be signed
    await store._cmd("SET", f"order:{oid}", json.dumps(o), "KEEPTTL")
    try:  # dry run, as Phantom recommends: a swap that would fail never reaches the wallet
        sim = await tools._rpc("simulateTransaction", [tx, {"encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True}])
        if (sim or {}).get("value", {}).get("err"):
            logging.warning("simulation failed: %s", sim["value"]["err"])
            raise Refused("This swap would fail right now, so I won't send it to your wallet. Try again in a minute.")
    except Refused:
        raise
    except Exception:
        logging.warning("simulation unavailable", exc_info=True)
    return {"tx": tx}


def received(tx: dict | None, wallet: str, mint: str) -> int:
    """Raw units of the stock this transaction added to the wallet (0 if none)."""
    if not tx:
        return 0
    meta = tx.get("meta") or {}

    def raw(r):
        try:
            return int(float(((r.get("uiTokenAmount") or {}).get("amount")) or 0))
        except (TypeError, ValueError):
            return 0
    held = lambda rows: sum(raw(r) for r in rows or [] if r.get("owner") == wallet and r.get("mint") == mint)
    return max(0, held(meta.get("postTokenBalances")) - held(meta.get("preTokenBalances")))


def bought(tx: dict | None, wallet: str, mint: str, min_raw: int = 1) -> bool:
    """True only if this confirmed transaction was signed by the wallet AND raised its balance of the stock
    by at least the guaranteed minimum (raw units)."""
    if not tx or (tx.get("meta") or {}).get("err"):
        return False
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    signer = keys[0].get("pubkey") if keys and isinstance(keys[0], dict) else (keys[0] if keys else None)
    if signer != wallet:
        return False

    def raw(r):
        try:
            return int(float(((r.get("uiTokenAmount") or {}).get("amount")) or 0))
        except (TypeError, ValueError):
            return 0

    def held(rows):
        return sum(raw(r) for r in rows or [] if r.get("owner") == wallet and r.get("mint") == mint)
    meta = tx.get("meta") or {}
    return held(meta.get("postTokenBalances")) - held(meta.get("preTokenBalances")) >= max(1, int(min_raw or 1))


_LAST_RAW: dict = {}  # sig -> raw units received, read by _done for the trade log


CONFIRM_BUDGET = 20  # seconds we wait for Solana inside a request; must stay well under the function's maxDuration
DROPPED_AFTER = 180  # a swap Solana still hasn't seen after this long has an expired blockhash: it can never land


async def finalize(sig: str) -> bool:
    """Claim the right to report this swap's result. Only one of the request and the cron recheck wins,
    so the user never gets two messages or two log rows for one swap."""
    import store
    return await store._cmd("SET", f"fin:{sig}", "1", "NX", "EX", 7 * 86400) == "OK"


async def _onchain(sig: str, wallet: str, mint: str, budget: float = CONFIRM_BUDGET, min_raw: int = 1) -> str:
    """'ok' | 'failed' | 'pending'. ok = confirmed, signed by the linked wallet, and the stock arrived."""
    import tools
    end = time.monotonic() + budget  # a slow RPC falls back to 'pending' (re-checked by cron), never to silence
    while time.monotonic() < end:
        try:
            st = ((await asyncio.wait_for(tools._rpc("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}]),
                                          max(1, end - time.monotonic()))) or {}).get("value") or [None]
            st = st[0]
        except Exception:
            st = None
        if st and st.get("err"):
            return "failed"
        if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
            try:
                tx = await asyncio.wait_for(tools._rpc("getTransaction", [sig, {
                    "encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}]),
                    max(1, end - time.monotonic()))
            except Exception:
                return "pending"  # can't see the details yet: don't claim a buy
            if tx is None:  # RPCs often return null for a few seconds after confirming: keep waiting
                await asyncio.sleep(2.5)
                continue
            _LAST_RAW[sig] = received(tx, wallet, mint)
            return "ok" if bought(tx, wallet, mint, min_raw) else "failed"
        await asyncio.sleep(2.5)
    return "pending"


async def _done(oid: str, sig: str) -> dict:
    import bot as stockbot
    import policy
    import store
    o = await _order(oid)
    if await store._cmd("SET", f"done:{oid}", "1", "NX", "EX", 600) != "OK":
        raise Refused("This order was already recorded.")
    # Hand the swap to the 5-minute cron FIRST. If this request is cut off while waiting, the cron still
    # finishes the job: it confirms the buy or tells the user it didn't land. Nothing is left silent.
    pend = {"sig": sig, "chat": o["chat"], "wallet": o["wallet"], "mint": o["mint"], "min_raw": o.get("min_raw") or 1,
            "decimals": o.get("decimals"), "ticker": o["ticker"], "usd": o["usd"], "ts": int(time.time())}
    await store.lpush("pendsig", pend, keep=500)
    await store.delete(f"order:{oid}")
    await policy.settle(o["chat"], oid)
    state = await _onchain(sig, o["wallet"], o["mint"], min_raw=o.get("min_raw") or 1)
    scan = [("🔎 View on Solscan", f"https://solscan.io/tx/{sig}")]
    if state in ("ok", "failed") and not await finalize(sig):
        return {"ok": state == "ok", "state": state}  # the cron already reported it
    if state in ("ok", "failed"):
        try:
            await store._cmd("LREM", "pendsig", 0, json.dumps(pend))
        except Exception:
            pass  # the fin: claim already stops a second report
    if state == "ok":
        units = _LAST_RAW.pop(sig, 0) / 10 ** int(o.get("decimals") or 0)
        await store.lpush(f"log:{o['chat']}", {"ts": int(time.time()), "ticker": o["ticker"], "usd": o["usd"], "sig": sig,
                                               "units": units}, keep=50)
        text, kb = f"✅ Bought: ${o['usd']:,.2f} of {o['ticker']}. Confirmed on Solana.", [scan, [("👛 My portfolio", "pf:me")]]
    elif state == "failed":  # the order ends here: a retry is a new order that counts against the limit again
        await policy.release(o["chat"], o["usd"])
        text, kb = f"❌ Your {o['ticker']} buy didn't go through. No stock was bought. Try again from the bot.", [scan]
    else:  # already queued above; the cron reports it as soon as Solana settles (see alerts.recheck_pending)
        text, kb = (f"⏳ Your {o['ticker']} swap was sent but isn't confirmed yet. I'll message you in a few minutes "
                    "with the result. Don't buy again until then."), [scan, [("🧾 Recent trades", "go:log")]]
    bot, _ = stockbot.build_dispatcher()
    try:
        await bot.send_message(o["chat"], stockbot.fmt(text), reply_markup=stockbot.kbd(kb))
    finally:
        await bot.session.close()
    return {"ok": state == "ok", "state": state}


class handler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj: dict) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def _run(self, coro):
        try:
            self._json(200, runloop.run(coro))
        except Refused as e:
            self._json(400, {"error": str(e)})
        except Exception:
            logging.exception("order failed")
            self._json(500, {"error": "Something went wrong. Try again."})

    def do_GET(self):
        if geo.blocked(self.headers):
            return self._json(451, {"error": geo.MESSAGE})
        self._run(_get(parse_qs(urlparse(self.path).query).get("o", [""])[0]))

    def do_POST(self):
        try:
            b = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)))
            oid, pub, sig = b["o"], b.get("pubkey", ""), b.get("signature")
        except Exception:
            return self._json(400, {"error": "bad request"})
        if sig is not None:  # already signed and sent by the wallet: record it so the user hears the result
            return self._run(_done(oid, sig)) if SIG_RE.match(str(sig)) else self._json(400, {"error": "bad signature"})
        if geo.blocked(self.headers):  # never build a swap for a US connection
            return self._json(451, {"error": geo.MESSAGE})
        self._run(_build(oid, pub))
