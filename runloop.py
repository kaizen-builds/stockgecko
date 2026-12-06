"""One background event loop per warm serverless instance. Every request runs on it, so HTTPS connections (Redis,
Solana, CoinGecko, Finnhub) are reused, nothing leaks per request or per thread, and two requests at once simply
run side by side on the same loop."""
import asyncio
import threading

_loop: asyncio.AbstractEventLoop | None = None
_lock = threading.Lock()


def _ensure() -> asyncio.AbstractEventLoop:
    global _loop
    with _lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="stockgecko-loop", daemon=True).start()
        return _loop


def run(coro, timeout: float = 58):
    """Run a coroutine on the shared loop from any thread and wait for its result."""
    return asyncio.run_coroutine_threadsafe(coro, _ensure()).result(timeout)


def client(holder: dict, factory):
    """One shared client per loop (in practice: one per instance)."""
    loop = asyncio.get_running_loop()
    c = holder.get(id(loop))
    if c is None or holder.get(("loop", id(loop))) is not loop:
        c = holder[id(loop)] = factory()
        holder[("loop", id(loop))] = loop
    return c
