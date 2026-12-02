"""CoinGecko data layer. The only module that calls CoinGecko."""
import asyncio
import os
import time
from pathlib import Path

import httpx


def _load_env() -> None:
    """Tiny .env loader (no extra dependency). Real env vars win."""
    p = Path(__file__).with_name(".env")
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()

_cache: dict = {}
_client: httpx.AsyncClient | None = None


def _config() -> tuple[str, dict]:
    plan = os.getenv("COINGECKO_PLAN", "demo").strip().lower()
    key = os.getenv("COINGECKO_API_KEY", "").strip()
    if key and plan == "pro":
        return "https://pro-api.coingecko.com/api/v3", {"x-cg-pro-api-key": key}
    if key:
        return "https://api.coingecko.com/api/v3", {"x-cg-demo-api-key": key}
    # No key: public endpoint, no header (local testing only; heavily rate limited).
    return "https://api.coingecko.com/api/v3", {}


def _categories() -> list[str]:
    raw = os.getenv("STOCK_CATEGORIES", "xstocks-ecosystem")
    return [c.strip() for c in raw.split(",") if c.strip()]


async def _get(path: str, params: dict | None = None, ttl: int = 60):
    global _client
    params = params or {}
    ck = (path, tuple(sorted(params.items())))
    hit = _cache.get(ck)
    if hit and hit[0] > time.time():
        return hit[1]
    base, headers = _config()
    if _client is None:
        _client = httpx.AsyncClient(timeout=20)
    r = await _client.get(base + path, params=params, headers=headers)
    if r.status_code == 429:
        await asyncio.sleep(2)
        r = await _client.get(base + path, params=params, headers=headers)
    r.raise_for_status()
    data = r.json()
    _cache[ck] = (time.time() + ttl, data)
    return data


def _ticker(symbol: str, name: str) -> str:
    t = (symbol or "").upper()
    if "xstock" in (name or "").lower() and t.endswith("X") and len(t) > 1:
        t = t[:-1]
    return t


def _normalize(row: dict) -> dict:
    return {
        "id": row["id"],
        "ticker": _ticker(row.get("symbol"), row.get("name")),
        "name": row.get("name"),
        "price_usd": row.get("current_price"),
        "market_cap_usd": row.get("market_cap"),
        "volume_24h_usd": row.get("total_volume"),
        "change_24h_pct": row.get("price_change_percentage_24h_in_currency"),
        "change_7d_pct": row.get("price_change_percentage_7d_in_currency"),
        "change_30d_pct": row.get("price_change_percentage_30d_in_currency"),
        "coingecko_url": f"https://www.coingecko.com/en/coins/{row['id']}",
    }


async def universe() -> list[dict]:
    best: dict[str, dict] = {}
    for cat in _categories():
        rows = await _get(
            "/coins/markets",
            {
                "vs_currency": "usd",
                "category": cat,
                "order": "market_cap_desc",
                "per_page": 250,
                "page": 1,
                "price_change_percentage": "24h,7d,30d",
            },
        )
        for row in rows:
            if row.get("current_price") is None:
                continue
            s = _normalize(row)
            cur = best.get(s["ticker"])
            rank = (s["market_cap_usd"] or 0, s["volume_24h_usd"] or 0)
            if cur is None or rank > (cur["market_cap_usd"] or 0, cur["volume_24h_usd"] or 0):
                best[s["ticker"]] = s
    return list(best.values())


async def find(query: str) -> dict | None:
    q = (query or "").strip().lstrip("$").upper()
    if not q:
        return None
    uni = await universe()
    tiers = (
        [s for s in uni if s["ticker"] == q],
        [s for s in uni if s["ticker"].startswith(q)],
        [s for s in uni if q.lower() in (s["name"] or "").lower()],
    )
    for tier in tiers:
        if tier:
            return max(tier, key=lambda s: s["market_cap_usd"] or 0)
    return None


async def solana_token(coin_id: str) -> tuple[str, int | None] | None:
    """(mint, decimals) for the coin's Solana deployment, or None."""
    d = await _get(
        f"/coins/{coin_id}",
        {
            "localization": "false", "tickers": "false", "market_data": "false",
            "community_data": "false", "developer_data": "false", "sparkline": "false",
        },
        ttl=86400,
    )
    mint = (d.get("platforms") or {}).get("solana")
    if not mint:
        return None
    dec = ((d.get("detail_platforms") or {}).get("solana") or {}).get("decimal_place")
    return mint, dec


async def solana_mint(coin_id: str) -> str | None:
    t = await solana_token(coin_id)
    return t[0] if t else None
