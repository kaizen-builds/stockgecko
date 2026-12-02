"""Agent tools. All return plain dicts; every result carries source."""
from urllib.parse import quote

import httpx

import coingecko as cg

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOURCE = "Data: CoinGecko"
JUPITER_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
GAP_WARN_PCT = 2.0
SPECIFIC_PP = 2.0  # |stock - universe avg| >= 2 percentage points => stock-specific
PERIOD_KEY = {"24h": "change_24h_pct", "7d": "change_7d_pct", "30d": "change_30d_pct"}


def _out(d: dict) -> dict:
    d["source"] = SOURCE
    note = cg.stale_note()
    if note:
        d["stale_note"] = note
    return d


def _links(mint: str) -> dict:
    jup = f"https://jup.ag/swap/USDC-{mint}"
    phantom = f"https://phantom.app/ul/browse/{quote(jup, safe='')}?ref={quote('https://jup.ag', safe='')}"
    return {"jupiter_url": jup, "phantom_url": phantom}


async def top_stocks(period: str = "24h", limit: int = 5, direction: str = "gainers") -> dict:
    key = PERIOD_KEY.get(period)
    if key is None:
        return _out({"error": "period must be 24h, 7d or 30d"})
    limit = max(1, min(int(limit or 5), 10))
    rows = [s for s in await cg.universe() if s.get(key) is not None]
    rows.sort(key=lambda s: s[key], reverse=(direction != "losers"))
    return _out({"period": period, "direction": direction, "stocks": rows[:limit]})


async def lookup_stock(symbol: str) -> dict:
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    return _out(dict(s))


async def _jupiter_gap(mint: str, decimals: int | None, amount_usd: float, cg_price: float) -> dict:
    """Jupiter quote USDC->token. Derived numbers here are labelled as Jupiter quote."""
    if decimals is None:
        return {"error": "token decimals unavailable"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(JUPITER_QUOTE, params={
                "inputMint": USDC_MINT, "outputMint": mint,
                "amount": int(round(amount_usd * 1_000_000)), "slippageBps": 50,
            })
            r.raise_for_status()
            q = r.json()
        units = int(q["outAmount"]) / 10 ** decimals
        if units <= 0:
            return {"error": "empty quote"}
        price = amount_usd / units
        gap = (price - cg_price) / cg_price * 100
        res = {"jupiter_price_usd": price, "price_gap_pct": gap, "label": "Jupiter quote"}
        if abs(gap) > GAP_WARN_PCT:
            res["warning"] = (
                f"Jupiter quote differs from CoinGecko price by {gap:+.2f}% "
                f"(more than {GAP_WARN_PCT:.0f}%). Check liquidity before swapping."
            )
        return res
    except Exception as e:  # quote is best-effort; never break the trade link
        return {"error": f"Jupiter quote unavailable ({type(e).__name__})"}


async def trade_link(symbol: str, amount_usd: float | None = None) -> dict:
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    tok = await cg.solana_token(s["id"])
    if not tok:
        return _out({"error": "no Solana token"})
    mint, dec = tok
    links = _links(mint)
    res = {
        "ticker": s["ticker"], "name": s["name"], "price_usd": s["price_usd"],
        "mint": mint, **links,
        "buttons": [("Buy on Jupiter", links["jupiter_url"]), ("Open in Phantom", links["phantom_url"])],
    }
    if amount_usd:
        res["amount_usd"] = amount_usd
        res["jupiter"] = await _jupiter_gap(mint, dec, float(amount_usd), s["price_usd"])
    return _out(res)


def _wavg(legs: list[dict], key: str):
    pts = [(l["weight_pct"], l[key]) for l in legs if l.get(key) is not None]
    tw = sum(w for w, _ in pts)
    return sum(w * v for w, v in pts) / tw if tw else None


async def build_basket(symbols: list[str], weights: list[float] | None = None,
                       amount_usd: float | None = None) -> dict:
    if weights is not None and len(weights) != len(symbols):
        weights = None
    found, not_found = [], []
    for i, sym in enumerate(symbols):
        s = await cg.find(sym)
        if s and all(s["id"] != f[0]["id"] for f in found):
            found.append((s, weights[i] if weights else 1.0))
        elif not s:
            not_found.append(sym)
    if not found:
        return _out({"error": "no known stocks in basket", "not_found": not_found})
    total = sum(w for _, w in found) or 1.0
    legs, buttons = [], []
    for s, w in found:
        leg = {
            "ticker": s["ticker"], "price_usd": s["price_usd"],
            "weight_pct": w / total * 100,
            "change_24h_pct": s["change_24h_pct"], "change_7d_pct": s["change_7d_pct"],
            "change_30d_pct": s["change_30d_pct"],
        }
        if amount_usd:
            leg["usd"] = amount_usd * leg["weight_pct"] / 100
            leg["approx_units"] = leg["usd"] / s["price_usd"]
        tok = await cg.solana_token(s["id"])
        if tok:
            leg["jupiter_url"] = _links(tok[0])["jupiter_url"]
            buttons.append((f"Buy {s['ticker']}", leg["jupiter_url"]))
        legs.append(leg)
    return _out({
        "legs": legs, "not_found": not_found, "amount_usd": amount_usd,
        "blended": {p: _wavg(legs, k) for p, k in PERIOD_KEY.items()},
        "buttons": buttons[:8],
    })


async def why(symbol: str) -> dict:
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    if s["change_24h_pct"] is None:
        return _out({"error": "no 24h change for this stock"})
    ch = [u["change_24h_pct"] for u in await cg.universe() if u["change_24h_pct"] is not None]
    avg = sum(ch) / len(ch)
    diff = s["change_24h_pct"] - avg
    return _out({
        "ticker": s["ticker"], "change_24h_pct": s["change_24h_pct"],
        "universe_avg_24h_pct": avg, "universe_size": len(ch), "diff_pp": diff,
        "verdict": "stock-specific" if abs(diff) >= SPECIFIC_PP else "sector-wide",
        "rule": f"stock-specific if 24h change is {SPECIFIC_PP:.0f}+ points from the universe average",
    })


_SYM = {"symbol": {"type": "string", "description": "Ticker like NVDA or TSLA"}}
TOOL_SCHEMAS = [
    {"name": "top_stocks", "description": "Top tokenized stocks by price change over a period.",
     "input_schema": {"type": "object", "properties": {
         "period": {"type": "string", "enum": ["24h", "7d", "30d"]},
         "limit": {"type": "integer", "description": "1-10"},
         "direction": {"type": "string", "enum": ["gainers", "losers"]}}}},
    {"name": "lookup_stock", "description": "Price, changes, market cap and volume for one stock.",
     "input_schema": {"type": "object", "properties": _SYM, "required": ["symbol"]}},
    {"name": "trade_link", "description": "Jupiter/Phantom swap links for a stock; with amount_usd also a Jupiter quote check.",
     "input_schema": {"type": "object", "properties": {**_SYM, "amount_usd": {"type": "number"}}, "required": ["symbol"]}},
    {"name": "build_basket", "description": "Basket of stocks with weights, blended performance and swap links.",
     "input_schema": {"type": "object", "properties": {
         "symbols": {"type": "array", "items": {"type": "string"}},
         "weights": {"type": "array", "items": {"type": "number"}},
         "amount_usd": {"type": "number"}}, "required": ["symbols"]}},
    {"name": "why", "description": "Is a stock's 24h move stock-specific or sector-wide vs the universe average.",
     "input_schema": {"type": "object", "properties": _SYM, "required": ["symbol"]}},
]

_DISPATCH = {"top_stocks": top_stocks, "lookup_stock": lookup_stock, "trade_link": trade_link,
             "build_basket": build_basket, "why": why}


async def run_tool(name: str, args: dict) -> dict:
    fn = _DISPATCH.get(name)
    if fn is None:
        return _out({"error": f"unknown tool: {name}"})
    try:
        return await fn(**(args or {}))
    except Exception as e:
        return _out({"error": f"CoinGecko request failed: {type(e).__name__}"})
