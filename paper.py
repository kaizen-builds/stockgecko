"""Practice mode: a pretend $1,000 per chat. Buys and sells fill instantly at the CoinGecko price.
No wallet, no chain, no real money. Every price comes from CoinGecko at the moment of the trade."""
import math
import time

import coingecko
import store
import tools

START = 1000.0


def _key(chat: int) -> str:
    return f"paper:{chat}"


async def load(chat: int) -> dict:
    p = await store.get(_key(chat))
    return p or {"cash": START, "pos": {}, "started": int(time.time())}


async def reset(chat: int) -> None:
    await store.delete(_key(chat))


async def _price(symbol: str):
    try:
        await coingecko.universe()  # a cold server loads prices first instead of refusing
    except Exception:
        pass
    age = coingecko.snapshot_age()
    if age is None or age > 600:
        return None, "My prices aren't fresh right now, so practice fills are paused. Try again in a minute."
    s = await coingecko.exact(symbol)
    if not s or s.get("price_usd") is None:
        return None, f"I don't have a live price for {symbol.upper()} right now."
    if (s.get("volume_24h_usd") or 0) < tools.VOL_FLOOR:
        return None, f"{s['ticker']} trades too thinly to price fairly, so practice buys are off for it."
    return s, None


async def _buy(chat: int, symbol: str, amount: float) -> dict:
    p = await load(chat)
    s, err = await _price(symbol)
    if err:
        return {"error": err}
    if not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
        return {"error": "Pick an amount above $0."}
    if amount > p["cash"] + 1e-9:
        return {"error": f"You have ${p['cash']:,.2f} of practice cash left. Pick a smaller amount or sell something."}
    t, price = s["ticker"], s["price_usd"]
    units = amount / price
    pos = p["pos"].get(t, {"units": 0.0, "cost": 0.0})
    pos = {"units": pos["units"] + units, "cost": pos["cost"] + amount}
    p["pos"][t] = pos
    p["cash"] = round(p["cash"] - amount, 6)
    await store.set(_key(chat), p)
    return {"ticker": t, "price": price, "units": units, "amount": amount, "cash": p["cash"]}


async def _sell(chat: int, symbol: str, frac: float = 1.0) -> dict:
    p = await load(chat)
    t = next((k for k in p["pos"] if k.upper() == symbol.upper()), None)
    if not t:
        return {"error": f"You don't hold any {symbol.upper()} in practice."}
    s = await coingecko.find(t)
    if not s or s.get("price_usd") is None:
        if s is None:  # dropped off CoinGecko's list: close it at what you paid so it isn't stuck
            s = {"price_usd": p["pos"][t]["cost"] / p["pos"][t]["units"]}
        else:
            return {"error": f"I don't have a live price for {t} right now. Try again in a minute."}
    frac = min(max(frac, 0.0), 1.0) or 1.0
    pos = p["pos"][t]
    units, cost = pos["units"] * frac, pos["cost"] * frac
    if frac >= 0.999:
        p["pos"].pop(t)
    else:
        p["pos"][t] = {"units": pos["units"] - units, "cost": pos["cost"] - cost}
    value = units * s["price_usd"]
    p["cash"] = round(p["cash"] + value, 6)
    await store.set(_key(chat), p)
    return {"ticker": t, "price": s["price_usd"], "units": units, "value": value, "pnl": value - cost,
            "frac": frac, "cash": p["cash"]}


async def view(chat: int) -> dict:
    p = await load(chat)
    rows, total = [], p["cash"]
    for t, pos in p["pos"].items():
        s = await coingecko.find(t)
        price = (s or {}).get("price_usd")
        value = pos["units"] * price if price is not None else None
        total += value if value is not None else pos["cost"]
        rows.append({"ticker": t, "units": pos["units"], "cost": pos["cost"], "price": price, "value": value,
                     "avg": pos["cost"] / pos["units"] if pos["units"] else None,
                     "pnl": None if value is None else value - pos["cost"],
                     "pnl_pct": None if value is None or not pos["cost"] else (value - pos["cost"]) / pos["cost"] * 100})
    rows.sort(key=lambda r: -(r["value"] or 0))
    return {"cash": p["cash"], "rows": rows, "total": total, "pnl": total - START,
            "pnl_pct": (total - START) / START * 100}


async def buy(chat: int, symbol: str, amount: float) -> dict:
    """Serialized per chat: rapid taps fill one after another, none are lost."""
    try:
        async with store.lock(f"lock:paper:{chat}"):
            return await _buy(chat, symbol, amount)
    except store.Busy:
        return {"error": "Still filling your last practice trade. Tap again in a second."}


async def sell(chat: int, symbol: str, frac: float = 1.0) -> dict:
    try:
        async with store.lock(f"lock:paper:{chat}"):
            return await _sell(chat, symbol, frac)
    except store.Busy:
        return {"error": "Still filling your last practice trade. Tap again in a second."}
