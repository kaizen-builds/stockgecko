"""One event loop per thread in a warm serverless instance, so HTTPS connections (Redis, Solana, CoinGecko) are
reused across requests instead of being rebuilt for every message. Per thread, so two requests at once each get
their own loop and never collide."""
import asyncio
import threading

_local = threading.local()


def run(coro):
    loop = getattr(_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        _local.loop = loop
    asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def client(holder: dict, factory):
    """A shared client for the current loop: reused while that loop lives, one per loop."""
    loop = asyncio.get_running_loop()
    c = holder.get(id(loop))
    if c is None or holder.get(("loop", id(loop))) is not loop:
        c = holder[id(loop)] = factory()
        holder[("loop", id(loop))] = loop
    return c
