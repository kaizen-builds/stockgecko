"""CoinGecko data layer. The only module that calls CoinGecko."""
import asyncio
import difflib
import json
import math
import os
import time
from pathlib import Path

import httpx

import store

UNIVERSE_TTL = 90  # seconds; shared across all users
MINT_TTL = 86400
RETRY_BACKOFF = (3,)  # seconds, after a 429; one short retry, never a long stall
REQ_TIMEOUT = 8  # seconds per CoinGecko call
REFRESH_DEADLINE = 12  # seconds for a whole universe refresh before cached data is served
STALE_RETRY_AFTER = 30  # don't re-hit the API immediately after a failed refresh
MINT_CACHE_PATH = Path("/tmp/mint_cache.json") if os.getenv("VERCEL") else Path(__file__).with_name("mint_cache.json")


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
_inflight: dict = {}
_client: httpx.AsyncClient | None = None
_cooldown_until = 0.0

_uni_data: list[dict] | None = None
_uni_fetched_at = 0.0
_uni_served_stale = False
_uni_retry_after = 0.0
_uni_lock: asyncio.Lock | None = None
SNAP_KEY = "uni:v1"
_loop = None

_mints: dict = {}


def _config() -> tuple[str, dict]:
    plan = os.getenv("COINGECKO_PLAN", "demo").strip().lower()
    key = os.getenv("COINGECKO_API_KEY", "").strip()
    if key and plan == "pro":
        return "https://pro-api.coingecko.com/api/v3", {"x-cg-pro-api-key": key}
    if key:
        return "https://api.coingecko.com/api/v3", {"x-cg-demo-api-key": key}
    # No key: public endpoint, no header. Heavily rate limited; cache/stale absorb that.
    return "https://api.coingecko.com/api/v3", {}


def _categories() -> list[str]:
    raw = os.getenv("STOCK_CATEGORIES", "xstocks-ecosystem")
    return [c.strip() for c in raw.split(",") if c.strip()]


def _fresh_loop() -> None:
    """The webhook runs a new event loop per update: drop loop-bound objects when it changes."""
    global _client, _uni_lock, _loop
    cur = asyncio.get_running_loop()
    if cur is not _loop:
        _loop, _client, _uni_lock = cur, None, None
        _inflight.clear()


def _lock() -> asyncio.Lock:
    global _uni_lock
    _fresh_loop()
    if _uni_lock is None:
        _uni_lock = asyncio.Lock()
    return _uni_lock


def _load_mints() -> None:
    global _mints
    try:
        _mints = json.loads(MINT_CACHE_PATH.read_text())
        if not isinstance(_mints, dict):
            _mints = {}
    except (OSError, ValueError):
        _mints = {}


def _save_mints() -> None:
    try:
        tmp = MINT_CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_mints))
        tmp.replace(MINT_CACHE_PATH)
    except OSError as e:
        print(f"mint cache write failed: {type(e).__name__}", flush=True)


_load_mints()


_sol = (0.0, None)


async def sol_price() -> float | None:
    """SOL/USD from CoinGecko, cached 2 minutes. Used only to show fee costs in dollars."""
    global _sol
    if _sol[1] and time.time() - _sol[0] < 120:
        return _sol[1]
    try:
        d = await _request("/simple/price", {"ids": "solana", "vs_currencies": "usd"})
        _sol = (time.time(), float(d["solana"]["usd"]))
    except Exception:
        pass
    return _sol[1]


def footer() -> str:
    return f"Data: CoinGecko · {time.strftime('%H:%M', time.gmtime())} UTC"


def snapshot_age() -> float | None:
    """Seconds since the universe snapshot was fetched (None if never)."""
    return time.time() - _uni_fetched_at if _uni_data is not None and _uni_fetched_at else None


def stale_note() -> str | None:
    """Set only when market data was served from an expired cache after a failed refresh."""
    if not _uni_served_stale or _uni_data is None or not _uni_fetched_at:
        return None
    mins = max(1, math.ceil((time.time() - _uni_fetched_at) / 60))
    return f"Data is {mins} min old."


async def _request(path: str, params: dict, backoffs: tuple[int, ...] = RETRY_BACKOFF,
                   timeout: float = REQ_TIMEOUT):
    """GET with a cooldown and longer 429 backoff. Raises on failure."""
    global _client, _cooldown_until
    _fresh_loop()
    now = time.time()
    if now < _cooldown_until:
        if _cooldown_until - now > 2:  # rate-limited: fail fast so callers serve cached data
            raise RuntimeError("CoinGecko cooldown")
        await asyncio.sleep(_cooldown_until - now)
    base, headers = _config()
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(REQ_TIMEOUT, connect=4))
    r = await _client.get(base + path, params=params, headers=headers, timeout=timeout)
    if r.status_code != 429:
        r.raise_for_status()
        return r.json()
    for wait in backoffs:
        _cooldown_until = time.time() + wait
        await asyncio.sleep(wait)
        r = await _client.get(base + path, params=params, headers=headers, timeout=timeout)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
    _cooldown_until = time.time() + (backoffs[-1] if backoffs else STALE_RETRY_AFTER)
    r.raise_for_status()


async def _get(path: str, params: dict | None = None, ttl: int = 60,
               stale_ok: bool = True, backoffs: tuple[int, ...] | None = None,
               timeout: float = REQ_TIMEOUT):
    params = params or {}
    ck = (path, tuple(sorted(params.items())))
    now = time.time()
    hit = _cache.get(ck)
    if hit and now < hit["fresh_until"]:
        return hit["data"]
    if ck in _inflight:
        return await _inflight[ck]

    async def once():
        waits = backoffs if backoffs is not None else (
            () if (stale_ok and hit) else RETRY_BACKOFF
        )
        try:
            data = await _request(path, params, waits, timeout=timeout)
        except Exception:
            if stale_ok and hit:
                return hit["data"]
            raise
        _cache[ck] = {"data": data, "fetched_at": time.time(), "fresh_until": time.time() + ttl}
        return data

    task = asyncio.create_task(once())
    _inflight[ck] = task
    try:
        return await task
    finally:
        if _inflight.get(ck) is task:
            _inflight.pop(ck, None)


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
        "last_updated": row.get("last_updated"),
        "coingecko_url": f"https://www.coingecko.com/en/coins/{row['id']}",
        "spark": _eight((row.get("sparkline_in_7d") or {}).get("price")),
    }


def _eight(pts) -> list | None:
    """8 evenly spaced points from a 7d series."""
    pts = [p for p in (pts or []) if p is not None]
    if len(pts) < 2:
        return None
    return [pts[round(i * (len(pts) - 1) / 7)] for i in range(8)]


async def sparkline(coin_id: str) -> list | None:
    """7d sparkline (8 points). Comes with the shared universe call, so a card view costs no extra request."""
    row = next((s for s in (_uni_data or []) if s["id"] == coin_id), None)
    if row and row.get("spark"):
        return row["spark"]
    try:
        v = await store.get(f"spark:{coin_id}")
        if v:
            return v
    except Exception:
        pass
    return (await fresh_stock(coin_id))[1]


async def fresh_stock(coin_id: str) -> tuple[dict | None, list | None]:
    """One uncached call: current row + sparkline. Used by Refresh and sparkline cache misses."""
    try:
        rows = await _request("/coins/markets", {
            "vs_currency": "usd", "ids": coin_id, "sparkline": "true",
            "price_change_percentage": "24h,7d,30d"})
    except Exception:
        return None, None
    if not rows:
        return None, None
    pts = _eight(((rows[0].get("sparkline_in_7d") or {}).get("price")))
    if pts:
        try:
            await store.set(f"spark:{coin_id}", pts, ttl=300)
        except Exception:
            pass
    return _normalize(rows[0]), pts


def _copy_uni() -> list[dict]:
    return [dict(s) for s in _uni_data or []]


async def _load_snapshot() -> dict | None:
    """Universe snapshot shared across serverless instances (Upstash)."""
    try:
        return await store.get(SNAP_KEY)
    except Exception:
        return None


def _adopt(snap: dict, stale: bool = False) -> None:
    global _uni_data, _uni_fetched_at, _uni_served_stale
    _uni_data, _uni_fetched_at, _uni_served_stale = snap["data"], snap["ts"], stale


async def _refresh_universe() -> list[dict]:
    global _uni_data, _uni_fetched_at, _uni_served_stale, _uni_retry_after
    backoffs = () if _uni_data else RETRY_BACKOFF
    try:
        best: dict[str, dict] = {}
        for cat in _categories():
            rows = await _request(
                "/coins/markets",
                {
                    "vs_currency": "usd",
                    "category": cat,
                    "order": "market_cap_desc",
                    "per_page": 250,
                    "page": 1,
                    "price_change_percentage": "24h,7d,30d",
                    "sparkline": "true",  # every card's 7d chart comes from this one shared call
                },
                backoffs=backoffs,
            )
            for row in rows:
                if row.get("current_price") is None:
                    continue
                s = _normalize(row)
                cur = best.get(s["ticker"])
                rank = (s["market_cap_usd"] or 0, s["volume_24h_usd"] or 0)
                if cur is None or rank > (cur["market_cap_usd"] or 0, cur["volume_24h_usd"] or 0):
                    best[s["ticker"]] = s
        _uni_data = list(best.values())
        _uni_fetched_at = time.time()
        _uni_served_stale = False
        _uni_retry_after = 0.0
        try:
            await store.set(SNAP_KEY, {"ts": _uni_fetched_at, "data": _uni_data}, ttl=900)
        except Exception:
            pass
        return _copy_uni()
    except Exception:
        if _uni_data is not None:
            _uni_served_stale = True
            _uni_retry_after = time.time() + STALE_RETRY_AFTER
            return _copy_uni()
        raise


async def universe() -> list[dict]:
    """Normalized stock universe, shared and cached for UNIVERSE_TTL seconds.

    Concurrent callers share one in-flight refresh. If CoinGecko 429s or fails
    and a previous snapshot exists, that snapshot is served (see stale_note()).
    """
    global _uni_served_stale
    now = time.time()
    if _uni_data is not None and now < _uni_retry_after:
        return _copy_uni()
    if _uni_data is not None and now - _uni_fetched_at < UNIVERSE_TTL:
        return _copy_uni()
    async with _lock():
        now = time.time()
        if _uni_data is not None and now < _uni_retry_after:
            return _copy_uni()
        if _uni_data is not None and now - _uni_fetched_at < UNIVERSE_TTL:
            return _copy_uni()
        snap = await _load_snapshot()
        if snap and now - snap["ts"] < UNIVERSE_TTL:
            _adopt(snap)
            return _copy_uni()
        if snap and _uni_data is None:
            _adopt(snap, stale=True)  # anything cached means no backoff waits below
        try:
            return await asyncio.wait_for(_refresh_universe(), REFRESH_DEADLINE)
        except Exception:
            if _uni_data is not None:
                _uni_served_stale = True
                return _copy_uni()
            if snap:  # CoinGecko failed on a cold instance: serve the shared snapshot as stale
                _adopt(snap, stale=True)
                return _copy_uni()
            raise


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


async def exact(query: str) -> dict | None:
    """Exact ticker only (case-insensitive). Used wherever money moves: no guessing NKE from 'N'."""
    q = (query or "").strip().lstrip("$").upper()
    hits = [s for s in await universe() if s["ticker"].upper() == q] if q else []
    return max(hits, key=lambda s: s["market_cap_usd"] or 0) if hits else None


async def suggest(query: str) -> str | None:
    """Fuzzy ticker guess from runtime aliases (tickers + names). None if unsure."""
    q = (query or "").strip().lstrip("$").lower()
    if not q:
        return None
    keys: dict[str, str] = {}
    for s in await universe():
        keys[s["ticker"].lower()] = s["ticker"]
        n = (s["name"] or "").lower().replace("xstock", "").replace("()", "").strip()
        for k in (n, n.split()[0] if n else ""):
            if k:
                keys.setdefault(k, s["ticker"])
    m = difflib.get_close_matches(q, list(keys), n=1, cutoff=0.75)
    return keys[m[0]] if m else None


def _mint_fresh(row: dict) -> bool:
    return bool(row) and (time.time() - float(row.get("ts") or 0)) < MINT_TTL


async def solana_token(coin_id: str) -> tuple[str, int | None] | None:
    """(mint, decimals) for the coin's Solana deployment, or None."""
    row = _mints.get(coin_id)
    if _mint_fresh(row):
        mint = row.get("mint")
        return (mint, row.get("decimals")) if mint else None
    try:
        d = await _get(
            f"/coins/{coin_id}",
            {
                "localization": "false", "tickers": "false", "market_data": "false",
                "community_data": "false", "developer_data": "false", "sparkline": "false",
            },
            ttl=MINT_TTL,
            stale_ok=False,
        )
        mint = (d.get("platforms") or {}).get("solana") or None
        dec = ((d.get("detail_platforms") or {}).get("solana") or {}).get("decimal_place")
        _mints[coin_id] = {"mint": mint, "decimals": dec, "ts": time.time()}
        _save_mints()
        return (mint, dec) if mint else None
    except Exception:
        if row and row.get("mint"):
            return row["mint"], row.get("decimals")
        raise


def mint_coverage(coin_ids) -> dict:
    """How many of these ids already have a cached Solana mint lookup (no network)."""
    checked = found = 0
    for cid in coin_ids:
        row = _mints.get(cid)
        if not row:
            continue
        checked += 1
        if row.get("mint"):
            found += 1
    return {"checked": checked, "found": found}


async def solana_mint(coin_id: str) -> str | None:
    t = await solana_token(coin_id)
    return t[0] if t else None


async def universe_mint_map() -> dict[str, dict]:
    """Solana mint -> universe stock. Prefers one /coins/list?include_platform=true (cached 24h)."""
    uni = await universe()
    ids = {s["id"] for s in uni}
    missing = [s for s in uni if not _mint_fresh(_mints.get(s["id"]))]
    if missing:
        try:
            rows = await _get("/coins/list", {"include_platform": "true"},
                              ttl=MINT_TTL, stale_ok=True, timeout=25)
            by_id = {r.get("id"): r for r in rows if r.get("id") in ids}
            ts = time.time()
            for s in uni:
                r = by_id.get(s["id"])
                if r is None:
                    continue
                mint = (r.get("platforms") or {}).get("solana") or None
                if isinstance(mint, str):
                    mint = mint.strip() or None
                prev = _mints.get(s["id"]) or {}
                _mints[s["id"]] = {"mint": mint, "decimals": prev.get("decimals"), "ts": ts}
            _save_mints()
        except Exception as e:
            print(f"coins/list mint map failed: {type(e).__name__}", flush=True)
    mapping: dict[str, dict] = {}
    for s in uni:
        row = _mints.get(s["id"])
        mint = (row or {}).get("mint")
        if mint:
            mapping[mint] = s
    return mapping
