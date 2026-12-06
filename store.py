"""Async Upstash REST helpers. All bot state lives here (never process memory)."""
import json
import os

import httpx


_HTTP: dict = {}


async def _cmd(*args):
    import runloop
    url, tok = os.getenv("UPSTASH_REDIS_REST_URL", "").rstrip("/"), os.getenv("UPSTASH_REDIS_REST_TOKEN", "")
    if not url or not tok:
        raise RuntimeError("UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN not set")
    c = runloop.client(_HTTP, lambda: httpx.AsyncClient(timeout=5))  # one kept-alive connection, not one per call
    r = await c.post(url, headers={"Authorization": f"Bearer {tok}"}, json=list(args))
    r.raise_for_status()
    return r.json().get("result")


def _j(v):
    return None if v is None else json.loads(v)


async def get(k):
    return _j(await _cmd("GET", k))


async def set(k, v, ttl=None):
    await _cmd("SET", k, json.dumps(v), *(("EX", ttl) if ttl else ()))


async def delete(k):
    await _cmd("DEL", k)


async def hset(k, f, v):
    await _cmd("HSET", k, f, json.dumps(v))


async def hdel(k, *f):
    await _cmd("HDEL", k, *f)


async def hgetall(k) -> dict:
    flat = await _cmd("HGETALL", k) or []
    return {flat[i]: _j(flat[i + 1]) for i in range(0, len(flat), 2)}


async def sadd(k, *m):
    await _cmd("SADD", k, *m)


async def srem(k, *m):
    await _cmd("SREM", k, *m)


async def smembers(k) -> list:
    return await _cmd("SMEMBERS", k) or []


async def lpush(k, v, keep=10):
    await _cmd("LPUSH", k, json.dumps(v))
    await _cmd("LTRIM", k, 0, keep - 1)


async def lrange(k, a=0, b=-1) -> list:
    return [json.loads(x) for x in (await _cmd("LRANGE", k, a, b)) or []]


async def incrbyfloat(k, by: float, ttl=None) -> float:
    """Atomic add; returns the new total. Safe under double taps."""
    v = float(await _cmd("INCRBYFLOAT", k, str(by)))
    if ttl:
        await _cmd("EXPIRE", k, ttl)
    return v


class Busy(Exception):
    pass


class lock:
    """async with store.lock("lock:x"): one holder at a time across all serverless instances."""

    def __init__(self, k, ttl=10, wait=4.0):
        self.k, self.ttl, self.wait = k, ttl, wait

    async def __aenter__(self):
        import asyncio
        import time
        end = time.monotonic() + self.wait
        while True:
            if await _cmd("SET", self.k, "1", "NX", "EX", self.ttl) == "OK":
                return self
            if time.monotonic() > end:
                raise Busy(self.k)
            await asyncio.sleep(0.15)

    async def __aexit__(self, *exc):
        try:
            await _cmd("DEL", self.k)
        except Exception:
            pass


async def delete_matching(pattern: str, limit: int = 500) -> int:
    """Delete keys matching a pattern (SCAN, never KEYS). Used by /forget for dated and per-stock keys."""
    cursor, n = "0", 0
    while True:
        cursor, keys = await _cmd("SCAN", cursor, "MATCH", pattern, "COUNT", 200)
        for k in keys or []:
            await _cmd("DEL", k)
            n += 1
        if str(cursor) == "0" or n >= limit:
            return n
