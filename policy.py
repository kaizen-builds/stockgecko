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


async def record(chat: int, usd: float) -> None:
    k = f"trades:{chat}:{_day()}"
    await store.set(k, (await store.get(k) or 0) + usd, ttl=2 * 86400)
