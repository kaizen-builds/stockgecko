"""Spending guardrails. check() runs before any order or link is created. Defaults here; Step 8 adds /limits."""
import time

import store

MAX_ORDER, MAX_DAY = 250.0, 1000.0


def _day() -> str:
    return time.strftime("%Y%m%d", time.gmtime())


async def check(chat: int, usd: float) -> str | None:
    """None if the order is allowed, otherwise the reason (shown to the user)."""
    p = await store.get(f"policy:{chat}") or {}
    if p.get("paused"):
        return "Trading is paused. Send /resume to turn it back on."
    mo, md = p.get("max_order", MAX_ORDER), p.get("max_day", MAX_DAY)
    if usd > mo:
        return f"That's above your ${mo:,.0f} per-order limit."
    spent = await store.get(f"trades:{chat}:{_day()}") or 0
    if spent + usd > md:
        return f"That would pass your ${md:,.0f} daily limit (${spent:,.0f} used today)."
    return None


async def _sweep(chat: int) -> None:
    """Give back limit held by orders that expired without being signed."""
    for oid, v in (await store.hgetall(f"resv:{chat}")).items():
        if await store.get(f"order:{oid}") is None:
            await store.hdel(f"resv:{chat}", oid)
            if (v or {}).get("day") == _day():
                await release(chat, v["usd"])


async def settle(chat: int, oid: str) -> None:
    """The order reached Solana (or failed and was released): stop tracking it."""
    await store.hdel(f"resv:{chat}", oid)


async def reserve(chat: int, usd: float, oid: str | None = None) -> str | None:
    """Atomically count this order against today's limit. None if it fits, else the reason.
    Two taps at once can't both squeeze under the limit."""
    try:
        await _sweep(chat)
    except Exception:
        pass
    p = await store.get(f"policy:{chat}") or {}
    md = p.get("max_day", MAX_DAY)
    k = f"trades:{chat}:{_day()}"
    total = await store.incrbyfloat(k, usd, ttl=2 * 86400)
    if total > md + 1e-9:
        await store.incrbyfloat(k, -usd)
        return f"That would pass your ${md:,.0f} daily limit (${total - usd:,.0f} used today)."
    if oid:
        await store.hset(f"resv:{chat}", oid, {"usd": usd, "day": _day()})
    return None


async def release(chat: int, usd: float) -> None:
    await store.incrbyfloat(f"trades:{chat}:{_day()}", -usd)


async def record(chat: int, usd: float) -> None:
    await store.incrbyfloat(f"trades:{chat}:{_day()}", usd, ttl=2 * 86400)
