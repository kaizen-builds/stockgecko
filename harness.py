"""Offline harness: calls handlers/tools directly against live CoinGecko (no Telegram)."""
import asyncio, json, time
import bot, tools, coingecko as cg

async def main():
    for name, arg in [("top", ""), ("stock", "NVDA"), ("why", "NVDA"), ("trade", "TSLA 50"),
                      ("basket", "NVDA, AAPL, TSLA 100")]:
        t, b = await bot.HANDLERS[name](arg)
        print(f"\n=== /{name} {arg} ===\n{t}\nbuttons: {[l for l,_ in b]}")

    t0 = time.perf_counter()
    await asyncio.gather(*(cg.universe() for _ in range(8)))
    print(f"\n=== cache: 8 concurrent universe() after warm: {time.perf_counter()-t0:.3f}s (expect ~0) ===")
    print("fresh stale_note:", cg.stale_note())
    print("mint_cache.json exists:", cg.MINT_CACHE_PATH.exists(), "entries:", len(cg._mints))

    # Simulate a CoinGecko failure after the snapshot expires.
    cg._uni_fetched_at -= 200
    cg._cache.clear()
    orig = cg._request

    async def boom(*_a, **_k):
        raise RuntimeError("simulated 429")

    cg._request = boom
    t0 = time.perf_counter()
    text, _ = await bot.reply_top("")
    print(f"\n=== stale /top after simulated 429 ({time.perf_counter()-t0:.3f}s, no long backoff) ===\n{text}")
    print("stale_note:", cg.stale_note())
    assert cg.stale_note() and "data may be up to" in cg.stale_note().lower()
    assert "data may be up to" in text.lower()
    cg._request = orig

asyncio.run(main())
