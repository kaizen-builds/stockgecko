"""Agent tools. All return plain dicts; every result carries source."""
import logging
import os
import asyncio
from urllib.parse import quote

import httpx

import card
import coingecko as cg

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOURCE = "Data: CoinGecko"
# Jupiter: api.jup.ag with a free key from portal.jup.ag (JUPITER_API_KEY); the old keyless lite-api is being retired.
JUP_KEY = os.getenv("JUPITER_API_KEY", "").strip()
JUP_BASE = "https://api.jup.ag" if JUP_KEY else "https://lite-api.jup.ag"
JUP_HEADERS = {"x-api-key": JUP_KEY} if JUP_KEY else {}
JUPITER_QUOTE = f"{JUP_BASE}/swap/v1/quote"
SLIPPAGE_BPS = 150  # 1.5%: 0.5% failed often on these thin tokens; the sign page shows the guaranteed minimum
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


def dedupe(rows: list) -> list:
    """Drop wrapped duplicates like WNVDA when NVDA is also listed."""
    names = {s["ticker"] for s in rows}
    return [s for s in rows if not (s["ticker"].startswith("W") and s["ticker"][1:] in names)]


async def top_stocks(period: str = "24h", limit: int = 5, direction: str = "gainers") -> dict:
    key = PERIOD_KEY.get(period)
    if key is None:
        return _out({"error": "period must be 24h, 7d or 30d"})
    limit = max(1, min(int(limit or 5), 10))
    rows = [s for s in await cg.universe()
            if s.get(key) is not None and (s.get("volume_24h_usd") or 0) >= VOL_FLOOR
            and (s.get("market_cap_usd") or 0) >= MCAP_FLOOR]  # thin tokens give meaningless prices
    if not rows:
        return _out({"error": "no stocks met the liquidity floor right now"})
    rows = dedupe(rows)
    rows.sort(key=lambda s: s[key], reverse=(direction != "losers"))
    return _out({"period": period, "direction": direction, "stocks": rows[:limit]})


async def lookup_stock(symbol: str) -> dict:
    s = await cg.find(symbol)
    if not s:
        sug = await cg.suggest(symbol)
        return _out({"error": f"stock not found: {symbol}", **({"did_you_mean": sug} if sug else {})})
    return _out(dict(s))


async def _jupiter_gap(mint: str, decimals: int | None, amount_usd: float, cg_price: float) -> dict:
    """Jupiter quote USDC->token. Derived numbers here are labelled as Jupiter quote."""
    if decimals is None:
        return {"error": "token decimals unavailable"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(JUPITER_QUOTE, headers=JUP_HEADERS, params={
                "inputMint": USDC_MINT, "outputMint": mint,
                "amount": int(round(amount_usd * 1_000_000)), "slippageBps": SLIPPAGE_BPS,
            })
            r.raise_for_status()
            q = r.json()
        units = int(q["outAmount"]) / 10 ** decimals
        if units <= 0:
            return {"error": "empty quote"}
        price = amount_usd / units
        gap = (price - cg_price) / cg_price * 100
        res = {"jupiter_price_usd": price, "price_gap_pct": gap, "label": "Jupiter quote",
               "min_units": int(q.get("otherAmountThreshold") or q["outAmount"]) / 10 ** decimals}
        if abs(gap) > GAP_WARN_PCT:
            res["warning"] = (
                f"Jupiter quote differs from CoinGecko price by {gap:+.2f}% "
                f"(more than {GAP_WARN_PCT:.0f}%). Check liquidity before swapping."
            )
        return res
    except Exception as e:  # quote is best-effort; never break the trade link
        return {"error": f"Jupiter quote unavailable ({type(e).__name__})"}


async def _chain_decimals(mint: str) -> int | None:
    """Token decimals when CoinGecko doesn't list them: Solana first, then Jupiter's token list."""
    try:
        return int((await _rpc("getTokenSupply", [mint]))["value"]["decimals"])
    except Exception:
        logging.warning("getTokenSupply failed for %s", mint, exc_info=True)
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{JUP_BASE}/tokens/v2/search", headers=JUP_HEADERS, params={"query": mint})
            r.raise_for_status()
            for row in r.json():
                if row.get("id") == mint and row.get("decimals") is not None:
                    return int(row["decimals"])
    except Exception:
        logging.warning("jupiter token lookup failed for %s", mint, exc_info=True)
    return None


async def trade_link(symbol: str, amount_usd: float | None = None) -> dict:
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    tok = await cg.solana_token(s["id"])
    if not tok:
        return _out({"error": "no Solana token"})
    mint, dec = tok
    if dec is None:
        dec = await _chain_decimals(mint)
    links = _links(mint)
    res = {
        "ticker": s["ticker"], "name": s["name"], "price_usd": s["price_usd"],
        "mint": mint, "decimals": dec, **links,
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
    ch = [u["change_24h_pct"] for u in await cg.universe()
          if u["change_24h_pct"] is not None and (u.get("volume_24h_usd") or 0) >= VOL_FLOOR]
    avg = sum(ch) / len(ch) if ch else 0.0
    diff = s["change_24h_pct"] - avg
    return _out({
        "ticker": s["ticker"], "change_24h_pct": s["change_24h_pct"],
        "universe_avg_24h_pct": avg, "universe_size": len(ch), "diff_pp": diff,
        "verdict": "stock-specific" if abs(diff) >= SPECIFIC_PP else "sector-wide",
        "rule": f"stock-specific if 24h change is {SPECIFIC_PP:.0f}+ points from the universe average",
    })


VOL_FLOOR = 250_000  # skip thin 24h volume
MCAP_FLOOR = 1_000_000  # skip tiny market caps


def _fmt_pct(v) -> str:
    return "n/a" if v is None else f"{v:+.2f}%"


def _fmt_big(v) -> str:
    if v is None:
        return "n/a"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            return f"${v / div:.1f}{suf}" if abs(v / div) >= 10 else f"${v / div:.2f}{suf}"
    return f"${v:,.0f}"


def _idea_reason(s: dict, period: str, key: str) -> str:
    parts = [f"{period} {_fmt_pct(s.get(key))}", f"24h volume {_fmt_big(s.get('volume_24h_usd'))}"]
    ch30 = s.get("change_30d_pct")
    if ch30 is not None and ch30 <= -10:
        parts.append(f"30d still {_fmt_pct(ch30)}")
    return ", ".join(parts) + "."


async def ideas(period: str = "7d", limit: int = 3) -> dict:
    """Rank liquid universe stocks by momentum. Default: 7d, 3 picks."""
    key = PERIOD_KEY.get(period)
    if key is None:
        return _out({"error": "period must be 24h, 7d or 30d"})
    limit = max(1, min(int(limit or 3), 5))
    uni = await cg.universe()
    liquid = [
        s for s in uni
        if (s.get("volume_24h_usd") or 0) >= VOL_FLOOR
        and (s.get("market_cap_usd") or 0) >= MCAP_FLOOR
        and s.get(key) is not None
    ]
    liquid.sort(key=lambda s: s[key], reverse=True)
    picks, buttons = [], []
    for s in liquid:
        if len(picks) >= limit:
            break
        item = {
            "ticker": s["ticker"], "name": s["name"], "price_usd": s["price_usd"],
            "change_24h_pct": s["change_24h_pct"], "change_7d_pct": s["change_7d_pct"],
            "change_30d_pct": s["change_30d_pct"],
            "volume_24h_usd": s["volume_24h_usd"], "market_cap_usd": s["market_cap_usd"],
            "reason": _idea_reason(s, period, key),
        }
        try:
            tok = await cg.solana_token(s["id"])
        except Exception:
            tok = None
        if tok:
            item["jupiter_url"] = _links(tok[0])["jupiter_url"]
            buttons.append((f"Buy {s['ticker']}", item["jupiter_url"]))
            picks.append(item)
        # Skip names with no Solana mint so every pick can have a trade button.
    if not picks:
        return _out({"error": "no stocks met the liquidity floor",
                     "volume_floor_usd": VOL_FLOOR, "market_cap_floor_usd": MCAP_FLOOR})
    return _out({
        "period": period,
        "method": (
            f"Ranked by {period} change among stocks with 24h volume of at least "
            f"$250K and market cap of at least $1M, per CoinGecko."
        ),
        "volume_floor_usd": VOL_FLOOR,
        "market_cap_floor_usd": MCAP_FLOOR,
        "liquid_count": len(liquid),
        "ideas": picks,
        "buttons": buttons[:8],
    })


async def universe_stats() -> dict:
    """Live count of researchable tokenized stocks. Mint counts are cache-only (no extra fetches)."""
    uni = await cg.universe()
    cov = cg.mint_coverage(s["id"] for s in uni)
    return _out({
        "stock_count": len(uni),
        "categories": [c.strip() for c in os.getenv("STOCK_CATEGORIES", "xstocks-ecosystem").split(",") if c.strip()],
        "solana_mints_checked": cov["checked"],
        "solana_mints_found": cov["found"],
        "solana_mints_note": (
            "Mint figures only cover names already looked up (cached). "
            "A name not yet checked can still be on Solana."
        ),
    })


TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58)}


def is_solana_address(text: str) -> bool:
    """True if text is a base58 Solana pubkey (32 bytes)."""
    s = (text or "").strip()
    if not (32 <= len(s) <= 44):
        return False
    n = 0
    try:
        for ch in s:
            n = n * 58 + _B58_INDEX[ch]
    except KeyError:
        return False
    if n == 0:
        raw = b""
    elif n.bit_length() > 256:
        return False
    else:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    pad = len(s) - len(s.lstrip("1"))
    return len(b"\x00" * pad + raw) == 32


def _rpc_url() -> str:
    return os.getenv("SOLANA_RPC_URL", "").strip() or DEFAULT_RPC


_RPC_HTTP: dict = {}


async def _rpc(method: str, params: list):
    url = _rpc_url()
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    last = None
    import runloop
    c = runloop.client(_RPC_HTTP, lambda: httpx.AsyncClient(timeout=httpx.Timeout(10, connect=4)))  # kept alive
    if True:  # a hung RPC can't stall a reply
        for i, wait in enumerate((0, 1.5)):
            if wait:
                await asyncio.sleep(wait)
            r = await c.post(url, json=payload)
            if r.status_code == 429:
                last = r
                continue
            r.raise_for_status()
            data = r.json()
            if data.get("error"):
                msg = data["error"]
                if isinstance(msg, dict):
                    msg = msg.get("message") or str(msg)
                raise RuntimeError(str(msg))
            return data.get("result")
    if last is not None:
        last.raise_for_status()
    raise RuntimeError("Solana RPC failed")


async def _spl_balances(address: str) -> dict[str, float]:
    """mint -> ui units, summing both Token and Token-2022 accounts.

    If one program call fails, still return the other. Raise only if both fail.
    """
    bals: dict[str, float] = {}
    errors: list[str] = []
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        try:
            result = await _rpc(
                "getTokenAccountsByOwner",
                [address, {"programId": program}, {"encoding": "jsonParsed"}],
            )
        except Exception as e:
            errors.append(f"{program[:6]}…: {type(e).__name__}")
            continue
        for acc in (result or {}).get("value") or []:
            info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            mint = info.get("mint")
            ta = info.get("tokenAmount") or {}
            units = ta.get("uiAmount")
            if units is None:
                try:
                    units = int(ta.get("amount") or 0) / (10 ** int(ta.get("decimals") or 0))
                except (TypeError, ValueError, ZeroDivisionError):
                    units = 0
            if not mint or not units:
                continue
            bals[mint] = bals.get(mint, 0.0) + float(units)
    if not bals and errors:
        raise RuntimeError("; ".join(errors))
    return bals


async def portfolio(address: str) -> dict:
    """Read-only tokenized-stock holdings for a Solana address."""
    addr = (address or "").strip()
    if not is_solana_address(addr):
        return _out({"error": "That doesn't look like a Solana address",
                     "usage": "/portfolio <solana_address>"})
    try:
        bals = await _spl_balances(addr)
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429 or "429" in str(e):
            return _out({"error": "Solana RPC is rate-limiting right now. Try again in a moment."})
        logging.warning("portfolio rpc failed: %s", type(e).__name__)  # never echo the URL: it can hold an API key
        return _out({"error": "I couldn't read that wallet from Solana right now. Try again in a moment."})
    mint_map = await cg.universe_mint_map()
    holdings, ignored = [], 0
    for mint, units in bals.items():
        s = mint_map.get(mint)
        if not s or s.get("price_usd") is None:
            ignored += 1
            continue
        value = units * s["price_usd"]
        holdings.append({
            "ticker": s["ticker"], "name": s["name"], "mint": mint,
            "units": units, "price_usd": s["price_usd"], "value_usd": value,
            "change_24h_pct": s["change_24h_pct"],
        })
    holdings.sort(key=lambda h: h["value_usd"], reverse=True)
    total = sum(h["value_usd"] for h in holdings)
    for h in holdings:
        h["weight_pct"] = (h["value_usd"] / total * 100) if total else 0.0
    pts = [(h["weight_pct"], h["change_24h_pct"]) for h in holdings if h.get("change_24h_pct") is not None]
    tw = sum(w for w, _ in pts)
    blended = sum(w * v for w, v in pts) / tw if tw else None
    d_usd, d_pct = card.change_24h(holdings)
    return _out({
        "address": addr,
        "balances_source": "Solana mainnet",
        "values_source": "CoinGecko",
        "holdings": holdings,
        "total_value_usd": total,
        "blended_24h_pct": blended,
        "change_24h_usd": d_usd,
        "change_24h_pct": d_pct,
        "ignored_non_stock": ignored,
        "token_account_mints": len(bals),
    })


async def research(symbol: str) -> dict:
    """Several CoinGecko checks on one stock, computed in code. Returns facts, plain-word signals and one
    suggested alert. No language model is involved here: every number below comes from CoinGecko."""
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    if s.get("price_usd") is None or s.get("change_24h_pct") is None:
        return _out({"error": f"no live price for {s['ticker']} right now"})
    t, price = s["ticker"], s["price_usd"]
    liquid = dedupe([u for u in await cg.universe() if u.get("change_24h_pct") is not None
                     and (u.get("volume_24h_usd") or 0) >= VOL_FLOOR and (u.get("market_cap_usd") or 0) >= MCAP_FLOOR])
    avg = lambda k: (sum(u[k] for u in liquid if u.get(k) is not None) / max(1, sum(u.get(k) is not None for u in liquid)))
    a24, a7 = avg("change_24h_pct"), avg("change_7d_pct")
    c24, c7, c30 = s["change_24h_pct"], s.get("change_7d_pct"), s.get("change_30d_pct")
    signals, facts = [], {"ticker": t, "name": s.get("name"), "price_usd": price, "change_24h_pct": c24,
                          "change_7d_pct": c7, "change_30d_pct": c30, "sector_avg_24h_pct": a24,
                          "sector_avg_7d_pct": a7, "universe_size": len(liquid)}

    # 1. Own move or the sector's?
    own = abs(c24 - a24) >= SPECIFIC_PP
    signals.append(("Today's move is its own, not the sector's." if own else "Today it is moving with the sector.")
                   + (" It is doing better than the group." if c24 > a24 + SPECIFIC_PP else
                      " It is doing worse than the group." if c24 < a24 - SPECIFIC_PP else ""))

    # 2. Rank on the week among liquid stocks.
    ranked = sorted([u for u in liquid if u.get("change_7d_pct") is not None], key=lambda u: u["change_7d_pct"], reverse=True)
    pos = next((i + 1 for i, u in enumerate(ranked) if u["ticker"] == t), None)
    if pos:
        facts.update(rank_7d=pos, rank_of=len(ranked))
        third = len(ranked) / 3
        signals.append("One of the stronger stocks this week." if pos <= third else
                       "One of the weaker stocks this week." if pos > 2 * third else "Middle of the pack this week.")

    # 3. Trend shape: week vs month, and today vs the week.
    if c7 is not None and c30 is not None:
        if c7 < 0 and c30 < -10:
            signals.append("It has been falling for a month, not just this week.")
        elif c7 > 0 and c30 > 10:
            signals.append("It has been climbing for a month, not just this week.")
        elif c30 < -10 and c7 > 0:
            signals.append("It is bouncing this week after a weak month.")
        elif c30 > 10 and c7 < 0:
            signals.append("It is pulling back this week after a strong month.")
    if c7 is not None and abs(c7) >= 3 and (c24 > 0) != (c7 > 0) and abs(c24) >= 1:
        signals.append("Today runs against this week's direction.")

    # 4. Where the price sits in its 7-day range (CoinGecko sparkline).
    pts = await cg.sparkline(s["id"])
    lo = hi = None
    if pts:
        lo, hi = min(pts + [price]), max(pts + [price])
        facts.update(low_7d=lo, high_7d=hi)
        if hi > lo:
            where = (price - lo) / (hi - lo)
            facts["range_position_pct"] = round(where * 100)
            signals.append("Trading near its 7-day high." if where >= 0.8 else
                           "Trading near its 7-day low." if where <= 0.2 else "Trading mid-range for the week.")

    # 5. Trading activity for its size vs other xStocks (volume / market cap).
    vol, mcap = s.get("volume_24h_usd") or 0, s.get("market_cap_usd") or 0
    turns = sorted(u["volume_24h_usd"] / u["market_cap_usd"] for u in liquid if u.get("market_cap_usd"))
    if mcap and turns:
        ratio = (vol / mcap) / (turns[len(turns) // 2] or 1)
        facts["activity_vs_typical"] = round(ratio, 1)
        if ratio >= 2:
            signals.append("Unusually heavy trading for its size.")
        elif ratio <= 0.5:
            signals.append("Quiet trading for its size.")

    # 6. Can it be traded safely?
    thin = vol < VOL_FLOOR or mcap < MCAP_FLOOR
    signals.append("Thin trading: prices can jump, so be careful." if thin else "Liquid enough to trade.")
    facts["liquid"] = not thin

    # One suggested alert, computed here (round levels, always on the right side of the price).
    step = 0.05
    if c24 <= -3 or (lo is not None and hi > lo and (price - lo) / (hi - lo) <= 0.2):
        lvl, d, why_ = price * (1 - step), "below", "if it falls another 5%"
    elif lo is not None and hi > lo and (price - lo) / (hi - lo) >= 0.8:
        lvl, d, why_ = max(hi, price) * 1.02, "above", "if it breaks above this week's high"
    else:
        lvl, d, why_ = price * (1 + step), "above", "if it rises 5%"
    lvl = round(lvl, 2 if lvl < 100 else 1 if lvl < 1000 else 0)
    facts["suggestion"] = {"level": lvl, "dir": d, "label": why_}
    facts["signals"] = signals
    return _out(facts)


async def premium(symbol: str = "") -> dict:
    """Token (CoinGecko) vs real stock (Finnhub). With a symbol: that stock. Without: the biggest gaps."""
    import reference
    if not symbol:
        rows = await reference.all_premiums()
        return _out({"premiums": [{"ticker": r["ticker"], "token_price_usd": r["token"], "real_stock_price_usd": r["real"],
                                   "premium_pct": r["premium_pct"], "us_market_open": r["open"]} for r in rows[:10]],
                     "sources": "token: CoinGecko; real stock: Finnhub"} if rows else {"error": "no real-stock prices right now"})
    s = await cg.find(symbol)
    if not s:
        return _out({"error": f"stock not found: {symbol}"})
    pm = await reference.for_stock(s)
    if not pm:
        return _out({"error": f"no real-stock price for {s['ticker']} right now"})
    return _out({"ticker": s["ticker"], "token_price_usd": s["price_usd"], "real_stock_price_usd": pm["price"],
                 "premium_pct": pm["premium_pct"], "us_market_open": pm["open"], "likely_one_share": pm["sane"],
                 "sources": "token: CoinGecko; real stock: Finnhub (last close when the US market is shut)"})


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
    {"name": "premium", "description": "Token vs real stock: is the xStock (e.g. NVDAx) trading above or below the real share? Returns both prices and the premium or discount in percent. Without a symbol, lists the biggest gaps. Use for 'premium', 'discount', 'is NVDAx above the real stock', 'token vs stock', 'does the token track the stock'.",
     "input_schema": {"type": "object", "properties": _SYM}},
    {"name": "research", "description": "Full research on one stock: own move vs sector, rank this week, month trend, place in 7-day range, trading activity, liquidity, plus a suggested alert. Use for 'research X', 'analyze X', 'should I buy X', 'is X a good buy', 'tell me about X'.",
     "input_schema": {"type": "object", "properties": _SYM, "required": ["symbol"]}},
    {"name": "why", "description": "Is a stock's 24h move stock-specific or sector-wide vs the universe average.",
     "input_schema": {"type": "object", "properties": _SYM, "required": ["symbol"]}},
    {"name": "ideas",
     "description": "Best tokenized-stock ideas: rank liquid names (volume and market-cap floors) by momentum. Use for 'what should I buy', 'best stock', or 'recommend'. Default period 7d, limit 3.",
     "input_schema": {"type": "object", "properties": {
         "period": {"type": "string", "enum": ["24h", "7d", "30d"]},
         "limit": {"type": "integer", "description": "1-5, default 3"}}}},
    {"name": "universe_stats",
     "description": "How many tokenized stocks can be researched or traded right now. Use for 'how many stocks', 'what can I trade', or coverage questions.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "portfolio",
     "description": "Read-only tokenized-stock holdings for a Solana wallet. Use when the user pastes a Solana address or asks what's in a wallet. Values from CoinGecko, balances from Solana.",
     "input_schema": {"type": "object", "properties": {
         "address": {"type": "string", "description": "Solana base58 address"}},
         "required": ["address"]}},
]

_DISPATCH = {"top_stocks": top_stocks, "lookup_stock": lookup_stock, "trade_link": trade_link,
             "build_basket": build_basket, "why": why, "research": research, "premium": premium, "ideas": ideas, "universe_stats": universe_stats,
             "portfolio": portfolio}


async def run_tool(name: str, args: dict) -> dict:
    fn = _DISPATCH.get(name)
    if fn is None:
        return _out({"error": f"unknown tool: {name}"})
    try:
        return await fn(**(args or {}))
    except Exception as e:
        if name == "portfolio":
            return _out({"error": f"Solana request failed: {type(e).__name__}"})
        return _out({"error": f"CoinGecko request failed: {type(e).__name__}"})
