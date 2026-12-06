"""One event loop per warm serverless instance, so HTTPS connections (Redis, Solana, CoinGecko) are reused
across requests instead of being rebuilt for every message."""
import asyncio

_loop: asyncio.AbstractEventLoop | None = None


def run(coro):
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
    return _loop.run_until_complete(coro)


def client(holder: dict, factory):
    """A shared client tied to the current loop: reused while the loop lives, rebuilt if it changes."""
    loop = asyncio.get_running_loop()
    if holder.get("loop") is not loop or holder.get("c") is None:
        holder["loop"], holder["c"] = loop, factory()
    return holder["c"]
