"""Reference prices for the real stocks behind xStocks, and the premium or discount of each token.

xStock price: CoinGecko (the on-chain token market).
Real stock price: Finnhub (free key, FINNHUB_API_KEY). CoinGecko's own RWA guide says tokenized stocks need the
underlying stock's price from a third-party provider and names Finnhub.
Every-issuer price: CoinGecko /rwas (all tokenized versions of one stock, e.g. xStocks, Ondo, Robinhood).
No language model touches any of these numbers.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time

import httpx

import coingecko as cg
import runloop
import store

FINNHUB = "https://finnhub.io/api/v1"
STALE_REF = 15 * 60  # a quote older than this means the US market is closed: it's the last close
SANE = 25.0  # a premium beyond this is more likely a share-ratio difference than a real premium
_HTTP: dict = {}
last_error = ""  # why the last lookup failed, shown by /premium so problems are visible


def _client() -> httpx.AsyncClient:
    return runloop.client(_HTTP, lambda: httpx.AsyncClient(timeout=httpx.Timeout(6, connect=3)))


async def _quote(ticker: str) -> dict | None:
    """Real-stock quote from Finnhub, cached 60s in Redis so 20 stocks stay inside the free 60/min limit."""
    global last_error
    key = os.getenv("FINNHUB_API_KEY", "").strip()
    if not key:
        last_error = "FINNHUB_API_KEY isn't set"
        return None
    t = ticker.upper()
    ck = f"ref:fh:{t}"
    try:
        hit = await store.get(ck)
        if hit:
            return None if hit.get("fail") else hit
    except Exception:
        pass
    # the key goes in a header, never the URL, so it can't leak into logs or error messages
    r = await _client().get(f"{FINNHUB}/quote", params={"symbol": t}, headers={"X-Finnhub-Token": key})
    if r.status_code >= 400:
        last_error = f"Finnhub: HTTP {r.status_code}"
        await _remember_fail(ck)
        return None
    d = r.json() or {}
    price, ts = d.get("c"), d.get("t")
    if not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0 or not ts:
        last_error = f"Finnhub has no quote for {t}"
        await _remember_fail(ck)
        return None
    q = {"price": float(price), "ts": int(ts), "open": time.time() - int(ts) < STALE_REF}
    try:
        await store.set(ck, q, ttl=60)
    except Exception:
        pass
    return q


async def _remember_fail(ck: str) -> None:
    try:  # a miss is cached for a minute, so a slow or missing quote isn't retried on every request
        await store.set(ck, {"fail": 1}, ttl=60)
    except Exception:
        pass


async def real_prices(tickers: list[str], budget: float = 10) -> dict[str, dict]:
    """{TICKER: {"price", "ts", "open"}}, fetched in parallel (8 at a time) within `budget` seconds.
    Anything not back in time is left out, so a slow Finnhub can never hold a reply or the cron."""
    gate, out = asyncio.Semaphore(8), {}

    async def one(t):
        global last_error
        async with gate:
            try:
                q = await _quote(t)
            except Exception as e:
                last_error = f"Finnhub: {type(e).__name__}"  # type only: no URL in the message
                q = None
        if q:
            out[t.upper()] = q
    try:
        await asyncio.wait_for(asyncio.gather(*(one(t) for t in tickers)), budget)
    except asyncio.TimeoutError:
        logging.warning("real prices: budget hit, %d of %d back", len(out), len(tickers))
        for t in tickers:  # the slow ones are skipped for a minute instead of slowing the next request too
            if t.upper() not in out:
                await _remember_fail(f"ref:fh:{t.upper()}")
    return out


def token_fresh(stock: dict, max_age: int = 900) -> bool:
    """The token price must be recent too, or the 'premium' is just two prices from different times."""
    from datetime import datetime
    try:
        ts = datetime.fromisoformat(str(stock.get("last_updated")).replace("Z", "+00:00")).timestamp()
    except Exception:
        return True  # no timestamp from CoinGecko: rely on the universe's own freshness checks
    return time.time() - ts <= max_age


def premium(token_price: float, real: float) -> float:
    return (token_price / real - 1) * 100


async def for_stock(stock: dict) -> dict | None:
    """Premium of one xStock vs its real stock. None if there's no reference feed."""
    global last_error
    try:
        ref = (await real_prices([stock["ticker"]])).get(stock["ticker"].upper())
    except Exception as e:
        logging.warning("real price failed for %s", stock.get("ticker"), exc_info=True)
        last_error = last_error or type(e).__name__
        return None
    if not ref:
        last_error = last_error or "no real-stock quote"
        return None
    if not stock.get("price_usd"):
        return None
    if not token_fresh(stock):
        last_error = "the token's CoinGecko price is too old to compare"
        return None
    p = premium(stock["price_usd"], ref["price"])
    return {**ref, "premium_pct": p, "sane": abs(p) <= SANE}


async def all_premiums(only: set[str] | None = None, top: int = 20) -> list[dict]:
    """Liquid xStocks with a fresh token price, sorted by size of premium/discount.
    `only` limits it to tickers someone tracks (the cron); otherwise the `top` most traded (stays inside Finnhub's free limit)."""
    import tools
    uni = [s for s in await cg.universe() if (s.get("volume_24h_usd") or 0) >= tools.VOL_FLOOR and s.get("price_usd")
           and token_fresh(s)]
    uni = tools.dedupe(uni)
    if only is not None:
        uni = [s for s in uni if s["ticker"] in only]
    else:
        uni = sorted(uni, key=lambda s: -(s.get("volume_24h_usd") or 0))[:top]
    refs = await real_prices([s["ticker"] for s in uni])
    rows = []
    for s in uni:
        ref = refs.get(s["ticker"].upper())
        if ref:
            p = premium(s["price_usd"], ref["price"])
            if abs(p) <= SANE:
                rows.append({"ticker": s["ticker"], "token": s["price_usd"], "real": ref["price"],
                             "premium_pct": p, "open": ref["open"], "ts": ref["ts"]})
    rows.sort(key=lambda r: -abs(r["premium_pct"]))
    return rows


async def every_issuer(ticker: str) -> dict | None:
    """CoinGecko RWA: one price across all tokenized versions of this stock (xStocks, Ondo, ...)."""
    t = ticker.upper()
    try:
        lst = await cg._get("/rwas/list", {"asset_type": "stock"}, ttl=86400)
        rid = next((x["id"] for x in lst or [] if str(x.get("symbol", "")).upper() == t), None)
        if not rid:
            return None
        d = await cg._get(f"/rwas/{rid}", {"tokenized_market_data": "true", "tokens": "true"}, ttl=120)
    except Exception:
        logging.info("rwa lookup unavailable for %s", t, exc_info=True)
        return None
    md = d.get("tokenized_market_data") or d.get("market_data") or {}
    price = md.get("current_price")
    if isinstance(price, dict):
        price = price.get("usd")
    if not isinstance(price, (int, float)) or price <= 0:
        return None
    return {"price": float(price), "tokens": len(d.get("tokens") or []), "name": d.get("name") or t}
