"""Offline harness: bare commands plus live Serv prompts."""
import asyncio
import agent, bot, tools

async def main():
    for name, arg in [("basket", ""), ("stock", ""), ("trade", "")]:
        text, buttons, reply, _photo = await bot.HANDLERS[name](arg)
        print(f"\n=== /{name} (bare) ===")
        print(text)
        print("url buttons:", [l for l, _ in buttons])
        print("reply keyboard:", reply)

    print("\n=== agent: best stock to buy ===")
    t, b, _ = await agent.ask(93001, "best stock to buy")
    print(t)
    print("buttons:", [l for l, _ in b])

    print("\n=== agent: how many stocks can I trade ===")
    t2, b2, _ = await agent.ask(93002, "how many stocks can I trade")
    print(t2)
    print("buttons:", [l for l, _ in b2])

asyncio.run(main())
