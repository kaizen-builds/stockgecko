"""Reference prices for the real stocks behind xStocks, and the premium or discount of each token.

xStock price: CoinGecko (the on-chain token market).
Real stock price: Pyth's US equity feeds (Equity.US.<TICKER>/USD), free, no key. CoinGecko's own RWA guide says
tokenized stocks need the underlying stock's price from a third-party provider, so this is that provider.
Every-issuer price: CoinGecko /rwas (all tokenized versions of one stock, e.g. xStocks, Ondo, Robinhood).
No language model touches any of these numbers.
"""
from __future__ import annotations

import logging
import time

import httpx

import coingecko as cg
import runloop
import store

HERMES = "https://hermes.pyth.network"
STALE_REF = 15 * 60  # a Pyth price older than this means the US market is closed: it's the last close
SANE = 25.0  # a premium beyond this is more likely a share-ratio difference than a real premium
_HTTP: dict = {}
last_error = ""  # why the last lookup failed, shown by /premium so problems are visible


def _client() -> httpx.AsyncClient:
    return runloop.client(_HTTP, lambda: httpx.AsyncClient(timeout=httpx.Timeout(6, connect=3)))


async def _feed_id(ticker: str) -> str | None:
    """Pyth feed id for Equity.US.<TICKER>/USD, cached a day ('' = none)."""
    t = ticker.upper()  # universe tickers are already plain (NVDA, not NVDAx); NFLX must stay NFLX
    k = f"pyth:id2:{t}"  # v2: never trust an empty answer cached by an earlier version
    try:
        hit = await store.get(k)
        if hit is not None:
            return hit or None
    except Exception:
        hit = None
    r = await _client().get(f"{HERMES}/v2/price_feeds", params={"query": t, "asset_type": "equity"})
    r.raise_for_status()
    fid = next((f["id"] for f in r.json() if (f.get("attributes") or {}).get("symbol") == f"Equity.US.{t}/USD"), "")
    if fid:  # only cache hits: a miss is retried next time
        try:
            await store.set(k, fid, ttl=86400)
        except Exception:
            pass
    else:
        global last_error
        last_error = f"no Pyth feed named Equity.US.{t}/USD"
    return fid or None


async def real_prices(tickers: list[str]) -> dict[str, dict]:
    """{TICKER: {"price", "ts", "open"}} from Pyth, one batched request. Missing tickers are left out."""
    ids = {}
    for t in tickers:
        try:
            fid = await _feed_id(t)
        except Exception:
            logging.warning("pyth id lookup failed for %s", t, exc_info=True)
            fid = None
        if fid:
            ids[fid.lower().removeprefix("0x")] = t
    if not ids:
        return {}
    global last_error
    r = await _client().get(f"{HERMES}/v2/updates/price/latest",
                            params=[("ids[]", i) for i in ids] + [("parsed", "true")])
    if r.status_code >= 400:
        last_error = f"Pyth price request: HTTP {r.status_code} {r.text[:120]}"
    r.raise_for_status()
    out = {}
    for p in r.json().get("parsed") or []:
        t = ids.get(str(p.get("id", "")).lower().removeprefix("0x"))
        pr = p.get("price") or {}
        try:
            price = int(pr["price"]) * 10 ** int(pr["expo"])
            ts = int(pr["publish_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if t and price > 0:
            out[t] = {"price": price, "ts": ts, "open": time.time() - ts < STALE_REF}
    return out


def premium(token_price: float, real: float) -> float:
    return (token_price / real - 1) * 100


async def for_stock(stock: dict) -> dict | None:
    """Premium of one xStock vs its real stock. None if there's no reference feed."""
    global last_error
    try:
        ref = (await real_prices([stock["ticker"]])).get(stock["ticker"].upper())
    except Exception as e:
        logging.warning("pyth price failed for %s", stock.get("ticker"), exc_info=True)
        last_error = last_error or f"{type(e).__name__}: {str(e)[:120]}"
        return None
    if not ref:
        last_error = last_error or "Pyth returned no price for this feed"
        return None
    if not stock.get("price_usd"):
        return None
    p = premium(stock["price_usd"], ref["price"])
    return {**ref, "premium_pct": p, "sane": abs(p) <= SANE}


async def all_premiums() -> list[dict]:
    """Every liquid xStock with a reference feed, sorted by size of premium/discount."""
    import tools
    uni = [s for s in await cg.universe() if (s.get("volume_24h_usd") or 0) >= tools.VOL_FLOOR and s.get("price_usd")]
    uni = tools.dedupe(uni)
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
