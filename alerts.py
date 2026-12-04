"""Alert storage, templates and cron jobs. No LLM anywhere in this file."""
import logging
import time

import coingecko as cg
import store
import tools

COOLDOWN = 6 * 3600  # one alert per ticker per 6h
KINDS = ("watch", "target")


def money(v) -> str:
    if v is None:
        return "n/a"
    return f"${v:,.2f}" if abs(v) >= 1 else f"${v:.6g}"


def avg24(uni: list) -> float:
    ch = [s["change_24h_pct"] for s in uni  # liquid stocks only: thin tokens skew the average
          if s.get("change_24h_pct") is not None and (s.get("volume_24h_usd") or 0) >= tools.VOL_FLOOR]
    return sum(ch) / len(ch) if ch else 0.0


def format_alert(kind: str, stock: dict, extra: dict | None = None) -> tuple[str, list]:
    """kind: watch|target|dca|brief|thesis -> (plain text, buttons). Header is added when sent."""
    extra, t = extra or {}, stock.get("ticker", "")
    buy, why = (f"💸 Buy", f"buy:{t}:50:n"), ("❓ Why", f"why:{t}:n")
    if kind == "watch":
        ch, avg = stock["change_24h_pct"], extra["avg"]
        verdict = "stock-specific" if abs(ch - avg) >= tools.SPECIFIC_PP else "sector-wide"
        text = (f"{'🟢' if ch >= 0 else '🔴'} {t} {ch:+.1f}% in 24h, now {money(stock['price_usd'])}\n"
                f"Sector avg {avg:+.1f}%: {verdict}.")
        kb = [[buy, why], [("🔕 Mute 6h", f"mute:{t}"), ("🗑 Unwatch", f"unw:{t}")]]
    elif kind == "target":
        up = extra["dir"] == "above"
        text = (f"{'📈' if up else '📉'} {t} is now {money(stock['price_usd'])}, "
                f"{extra['dir']} your {money(extra['level'])} target.")
        kb = [[buy, why]]
    else:  # dca, brief, thesis: later steps pass their own text
        text, kb = extra.get("text", ""), extra.get("buttons", [])
    return text + "\n\n" + cg.footer(), kb


async def add_watch(chat: int, t: str, pct: float) -> None:
    await store.hset(f"watch:{chat}", t, {"pct": pct, "last_alert_ts": 0})
    await store.sadd("idx:watch", str(chat))


async def add_target(chat: int, t: str, level: float, direction: str, last_price: float) -> None:
    await store.hset(f"target:{chat}", t, {"level": level, "dir": direction, "last_price": last_price})
    await store.sadd("idx:target", str(chat))


async def remove(chat: int, t: str, kinds=KINDS) -> None:
    for kind in kinds:
        await store.hdel(f"{kind}:{chat}", t)
        if not await store.hgetall(f"{kind}:{chat}"):
            await store.srem(f"idx:{kind}", str(chat))


async def purge(chat: int) -> None:
    for kind in KINDS:
        await store.delete(f"{kind}:{chat}")
        await store.srem(f"idx:{kind}", str(chat))


async def listing(chat: int) -> tuple[dict, dict]:
    return await store.hgetall(f"watch:{chat}"), await store.hgetall(f"target:{chat}")


async def _watch_chat(bot, sb, chat: int, by: dict, avg: float) -> int:
    watch = await store.hgetall(f"watch:{chat}")
    if not watch:
        await store.srem("idx:watch", str(chat))
        return 0
    now, n = time.time(), 0
    for t, cfg in watch.items():
        s = by.get(t)
        if not s or s.get("change_24h_pct") is None or (s.get("volume_24h_usd") or 0) < tools.VOL_FLOOR:
            continue
        if abs(s["change_24h_pct"]) < cfg["pct"] or now - cfg.get("last_alert_ts", 0) < COOLDOWN:
            continue
        if await store.get(f"cd:{chat}:{t}"):  # muted
            continue
        text, kb = format_alert("watch", s, {"avg": avg})
        await bot.send_message(chat, sb.fmt(text), reply_markup=sb.kbd(kb))
        await store.hset(f"watch:{chat}", t, {**cfg, "last_alert_ts": now})
        n += 1
    return n


async def _target_chat(bot, sb, chat: int, by: dict, avg: float) -> int:
    targets = await store.hgetall(f"target:{chat}")
    if not targets:
        await store.srem("idx:target", str(chat))
        return 0
    n = 0
    for t, cfg in targets.items():
        price = (by.get(t) or {}).get("price_usd")
        if price is None:
            continue
        lvl, d, last = cfg["level"], cfg["dir"], cfg["last_price"]
        if (d == "above" and last < lvl <= price) or (d == "below" and last > lvl >= price):
            text, kb = format_alert("target", by[t], {"dir": d, "level": lvl})
            await bot.send_message(chat, sb.fmt(text), reply_markup=sb.kbd(kb))
            await remove(chat, t, ("target",))  # one-shot
            n += 1
        elif price != last:
            await store.hset(f"target:{chat}", t, {**cfg, "last_price": price})
    return n


async def run_job(job: str, bot) -> str:
    import bot as sb  # lazy: bot.py imports this module
    uni = await cg.universe()
    age = cg.snapshot_age()
    if age is None or age > 600:
        logging.warning("skipped: data stale")
        return f"{job}: skipped: data stale"
    by, avg = {s["ticker"]: s for s in uni}, avg24(uni)
    chats = await store.smembers(f"idx:{job}")
    step = _watch_chat if job == "watch" else _target_chat
    sent = 0
    for raw in chats:
        chat = int(raw)
        try:
            sent += await step(bot, sb, chat, by, avg)
        except Exception as e:
            if type(e).__name__ == "TelegramForbiddenError":  # user blocked the bot: delete their data
                logging.info("chat %s blocked the bot; deleting its alerts", chat)
                await purge(chat)
            else:
                logging.exception("alert run failed for chat %s", chat)
    return f"{job}: chats={len(chats)} sent={sent}"
