"""Offline harness: handlers/tools against live CoinGecko, plus live Serv prompts."""
import asyncio, json
import bot, tools, agent

async def main():
    r = await tools.ideas("7d", 3)
    print("=== tools.ideas ===")
    print(json.dumps({k: v for k, v in r.items() if k != "buttons"}, indent=1, default=str)[:2000])
    print("buttons:", [l for l, _ in r.get("buttons") or []])

    s = await tools.universe_stats()
    print("\n=== tools.universe_stats ===")
    print(json.dumps(s, indent=1, default=str))

    print("\n=== agent: best stock to buy ===")
    t, b = await agent.ask(91001, "best stock to buy")
    print(t)
    print("buttons:", [l for l, _ in b])

    print("\n=== agent: how many stocks can I trade ===")
    t2, b2 = await agent.ask(91002, "how many stocks can I trade")
    print(t2)
    print("buttons:", [l for l, _ in b2])

asyncio.run(main())
