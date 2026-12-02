"""Offline harness: calls handlers/tools directly against live CoinGecko (no Telegram)."""
import asyncio, json
import bot, tools, agent

async def main():
    async def show(title, coro):
        print(f"\n=== {title} ===")
        try:
            r = await coro
            print(r if isinstance(r, str) else json.dumps(r, indent=1, default=str)[:900])
        except Exception as e:
            print("EXC", type(e).__name__, e)
    for name, arg in [("top", ""), ("stock", "NVDA"), ("why", "NVDA"), ("trade", "TSLA 50"),
                      ("basket", "NVDA, AAPL, TSLA 100")]:
        t, b = await bot.HANDLERS[name](arg)
        print(f"\n=== /{name} {arg} ===\n{t}\nbuttons: {[l for l,_ in b]}")
    await show("tools.trade_link TSLA 50 (raw)", tools.trade_link("TSLA", 50))
    print("\n=== agent.ask (live Serv) ===")
    t, b = await agent.ask(1, "Why is NVDA moving today, and give me a link to buy $20?")
    print(t, "\nbuttons:", [l for l, _ in b])
asyncio.run(main())
