"""Alert storage, templates and cron jobs. No LLM anywhere in this file."""
import asyncio
import logging
import time
from datetime import datetime, timezone

import coingecko as cg
import store
import tools

COOLDOWN = 6 * 3600  # one alert per ticker per 6h
KINDS = ("watch", "target", "prem")  # prem = premium/discount vs the real stock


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
    buy, why = (f"💸 Buy", f"buy:{t}:10:n"), ("❓ Why", f"why:{t}:n")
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
        if extra.get("buy"):  # a buy was prepared for this target; the user still confirms and approves
            text += f"\nYour ${extra['buy']:g} buy is ready to review."
            kb = [[(f"💸 Review ${extra['buy']:g} buy", f"buy:{t}:{extra['buy']:g}:n")], [why]]
    else:  # dca, brief, thesis: later steps pass their own text
        text, kb = extra.get("text", ""), extra.get("buttons", [])
    return text + "\n\n" + cg.footer(), kb


async def add_watch(chat: int, t: str, pct: float) -> None:
    await store.hset(f"watch:{chat}", t, {"pct": pct, "last_alert_ts": 0})
    await store.sadd("idx:watch", str(chat))


async def add_target(chat: int, t: str, level: float, direction: str, last_price: float, buy: float | None = None) -> None:
    await store.hset(f"target:{chat}", t, {"level": level, "dir": direction, "last_price": last_price, **({"buy": buy} if buy else {})})
    await store.sadd("idx:target", str(chat))


async def set_target_buy(chat: int, t: str, amt: float) -> bool:
    cfg = (await store.hgetall(f"target:{chat}")).get(t)
    if not cfg:
        return False
    await store.hset(f"target:{chat}", t, {**cfg, "buy": amt})
    return True


async def remove(chat: int, t: str, kinds=KINDS) -> None:
    for kind in kinds:
        await store.hdel(f"{kind}:{chat}", t)
        if not await store.hgetall(f"{kind}:{chat}"):
            await store.srem(f"idx:{kind}", str(chat))


async def purge(chat: int) -> None:
    for kind in KINDS:
        await store.delete(f"{kind}:{chat}")
        await store.srem(f"idx:{kind}", str(chat))


async def claim(kind: str, chat: int, t: str, ttl: int) -> bool:
    """One send per alert, even if two cron runs (tick + GitHub backup) overlap: first to claim it sends."""
    return await store._cmd("SET", f"sent:{kind}:{chat}:{t}", "1", "NX", "EX", ttl) == "OK"


async def release_claim(kind: str, chat: int, t: str) -> None:
    try:
        await store.delete(f"sent:{kind}:{chat}:{t}")
    except Exception:
        pass


async def listing(chat: int) -> tuple[dict, dict]:
    return await store.hgetall(f"watch:{chat}"), await store.hgetall(f"target:{chat}")


async def add_prem(chat: int, t: str, pct: float) -> None:
    old = (await store.hgetall(f"prem:{chat}")).get(t) or {}
    await store.hset(f"prem:{chat}", t, {"pct": pct, "last_alert_ts": old.get("last_alert_ts", 0)})  # re-tapping can't re-fire
    await store.sadd("idx:prem", str(chat))


async def _prem_job(bot, sb) -> int:
    """Premium/discount alerts: xStock (CoinGecko) vs the real stock (Finnhub). No LLM. 6h cooldown per stock."""
    import reference
    chats = await store.smembers("idx:prem")
    if not chats:
        return 0
    wanted = {}
    for raw in chats:
        wanted[raw] = await store.hgetall(f"prem:{raw}")
    tracked = {t for cfg in wanted.values() for t in (cfg or {})}
    rows = {r["ticker"]: r for r in await reference.all_premiums(only=tracked)}
    now, n = time.time(), 0
    for raw in chats:
        chat = int(raw)
        cfg_all = wanted.get(raw)
        if not cfg_all:
            await store.srem("idx:prem", raw)
            continue
        for t, cfg in cfg_all.items():
            r = rows.get(t)
            if not r or not r["open"]:  # US market closed: Friday's close vs a 24/7 token isn't news
                continue
            if abs(r["premium_pct"]) < cfg["pct"] or now - cfg.get("last_alert_ts", 0) < COOLDOWN:
                continue
            if not await claim("prem", chat, t, COOLDOWN):
                continue
            word = "premium" if r["premium_pct"] > 0 else "discount"
            when = "" if r["open"] else " (US market closed: vs last close)"
            text = (f"⚖️ {t} token trades at a {abs(r['premium_pct']):.2f}% {word} to the real stock{when}\n"
                    f"Token {money(r['token'])} (CoinGecko) · Stock {money(r['real'])} (Finnhub)")
            kb = [[("⚖️ Premiums", "go:prem"), ("📊 Card", f"stk:{t}:n")], [("🗑 Stop this alert", f"unpq:{t}")]]
            try:
                await bot.send_message(chat, sb.fmt(text + "\n\n" + sb._foot(finnhub=True).strip()), reply_markup=sb.kbd(kb))
            except Exception as e:
                await release_claim("prem", chat, t)
                if type(e).__name__ == "TelegramForbiddenError":
                    await purge(chat)
                    break
                logging.warning("premium alert to %s failed", chat, exc_info=True)  # one bad chat doesn't stop the rest
                continue
            await store.hset(f"prem:{chat}", t, {**cfg, "last_alert_ts": now})
            n += 1
    return n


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
        if not await claim("watch", chat, t, COOLDOWN):
            continue
        text, kb = format_alert("watch", s, {"avg": avg})
        try:
            await bot.send_message(chat, sb.fmt(text), reply_markup=sb.kbd(kb))
        except Exception:
            await release_claim("watch", chat, t)  # not delivered: let the next run try again
            raise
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
            if not await claim("target", chat, f"{t}:{lvl}", 3600):
                continue
            text, kb = format_alert("target", by[t], {"dir": d, "level": lvl, "buy": cfg.get("buy")})
            try:
                await bot.send_message(chat, sb.fmt(text), reply_markup=sb.kbd(kb))
            except Exception:
                await release_claim("target", chat, f"{t}:{lvl}")
                raise
            await remove(chat, t, ("target",))  # one-shot
            n += 1
        elif price != last:
            await store.hset(f"target:{chat}", t, {**cfg, "last_price": price})
    return n


def build_brief(uni: list, watch: dict) -> tuple[str, list] | None:
    rows = [s for s in uni if s.get("change_24h_pct") is not None and (s.get("volume_24h_usd") or 0) >= tools.VOL_FLOOR
            and (s.get("market_cap_usd") or 0) >= tools.MCAP_FLOOR]
    rows = tools.dedupe(rows)
    if len(rows) < 6:  # need distinct top 3 and bottom 3
        return None
    rows.sort(key=lambda s: s["change_24h_pct"], reverse=True)
    up, down, by = rows[:3], rows[::-1][:3], {s["ticker"]: s for s in rows}
    avg = avg24(uni)
    tag = lambda s: "its own move" if abs(s["change_24h_pct"] - avg) >= tools.SPECIFIC_PP else "moving with the sector"
    ln = lambda e, s: f"{e} {s['ticker']} {s['change_24h_pct']:+.1f}% · {money(s['price_usd'])} · {tag(s)}"
    lines = ["☀️ ‹b›Morning brief‹/b›", f"Sector avg {avg:+.1f}% (liquid stocks)", ""]
    lines += [ln("🟢", s) for s in up] + [ln("🔴", s) for s in down]
    mine = [f"{t} {by[t]['change_24h_pct']:+.1f}%" for t in watch if t in by]
    if mine:
        lines += ["", "Your watchlist: " + ", ".join(mine)]
    kb = [[(f"📊 {up[0]['ticker']}", f"stk:{up[0]['ticker']}:n"), (f"📊 {down[0]['ticker']}", f"stk:{down[0]['ticker']}:n")],
          [("🔕 Unsubscribe", "unsub:daily")]]
    return format_alert("brief", {}, {"text": "\n".join(lines), "buttons": kb})


async def _brief_job(bot, sb, uni: list) -> str:
    import asyncio
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    subs = await store.hgetall("sub:daily")
    now_min = now.hour * 60 + now.minute
    gate, sent = asyncio.Semaphore(10), []

    async def one(raw, hour):
        chat = int(raw)
        async with gate:
            try:
                m = hour["m"] if isinstance(hour, dict) else int(hour) * 60  # older entries stored a UTC hour
                late = (now_min - m) % 1440  # minutes since this user's slot
                if late >= 180:  # due within the last 3 hours: a delayed or skipped cron run still delivers
                    return
                day = (now - timedelta(minutes=late)).strftime("%Y%m%d")  # the date of the slot, not of this run
                if await store._cmd("SET", f"brief:{chat}:{day}", "1", "NX", "EX", 36 * 3600) != "OK":
                    return  # already sent for this slot
                b = build_brief(uni, await store.hgetall(f"watch:{chat}"))
                if not b:
                    await store.delete(f"brief:{chat}:{day}")  # not enough data now: the next run tries again
                    return
                await bot.send_message(chat, sb.fmt(b[0]), reply_markup=sb.kbd(b[1]))
                sent.append(chat)
            except Exception as e:
                if type(e).__name__ == "TelegramForbiddenError":
                    await store.hdel("sub:daily", raw)
                else:
                    logging.exception("brief failed for chat %s", chat)

    await asyncio.gather(*(one(r, h) for r, h in subs.items()))
    return f"brief: subs={len(subs)} sent={len(sent)}"


async def recheck_pending(bot) -> int:
    """Swaps that were sent but not confirmed in time: record them once Solana settles. No LLM."""
    import policy
    import tools
    from api import order
    try:  # take the whole queue atomically: a buy queued while we work lands in a fresh list, not lost
        await store._cmd("RENAME", "pendsig", "pendsig:work")
    except Exception:
        return 0  # nothing queued
    items = await store.lrange("pendsig:work")
    await store.delete("pendsig:work")
    keep, done = [], 0
    for it in items:
        try:
            st = (((await tools._rpc("getSignatureStatuses", [[it["sig"]], {"searchTransactionHistory": True}])) or {})
                  .get("value") or [None])[0]
        except Exception:
            keep.append(it)  # RPC trouble is not evidence either way
            continue
        scan = [[("🔎 View on Solscan", f"https://solscan.io/tx/{it['sig']}")]]
        no_buy = f"❌ Your {it['ticker']} buy didn't go through. No stock was bought."
        if st and st.get("err"):
            outcome, text = "failed", no_buy
        elif st and st.get("confirmationStatus") in ("confirmed", "finalized"):
            try:
                tx = await tools._rpc("getTransaction", [it["sig"], {"encoding": "jsonParsed",
                                                                     "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}])
            except Exception:
                tx = None
            if tx is None:  # not visible yet: try again next run
                keep.append(it)
                continue
            if it.get("mint") and order.bought(tx, it["wallet"], it["mint"], it.get("min_raw") or 1):
                outcome, text = "ok", f"✅ Your ${it['usd']:,.2f} {it['ticker']} buy is confirmed on Solana."
            else:
                outcome, text = "failed", no_buy
        elif st or time.time() - it["ts"] < order.DROPPED_AFTER:
            keep.append(it)  # seen but not confirmed yet, or still young enough to land
            continue
        else:  # Solana never saw it and its blockhash has expired, so it can't land any more
            outcome, text = "failed", (f"❌ Your {it['ticker']} swap never reached Solana, so nothing was bought "
                                       "and no money moved. Try again from the bot.")
        if not await order.finalize(it["sig"]):
            continue  # the buy request already reported this swap
        if outcome == "ok":
            units = order.received(tx, it["wallet"], it["mint"]) / 10 ** int(it.get("decimals") or 0) if it.get("decimals") else None
            await store.lpush(f"log:{it['chat']}", {"ts": it["ts"], "ticker": it["ticker"], "usd": it["usd"], "sig": it["sig"],
                                                    "units": units}, keep=50)
        else:
            await policy.release(it["chat"], it["usd"])
        await _send(bot, it["chat"], text, scan)
        done += 1
    for it in keep:
        await store.lpush("pendsig", it, keep=500)
    return done


async def _send(bot, chat: int, text: str, kb) -> None:
    import bot as sb
    try:
        await bot.send_message(chat, sb.fmt(text), reply_markup=sb.kbd(kb))
    except Exception:
        logging.warning("pending notice failed for %s", chat, exc_info=True)


async def run_job(job: str, bot) -> str:
    import bot as sb  # lazy: bot.py imports this module
    if job == "watch":
        try:
            await recheck_pending(bot)
        except Exception:
            logging.exception("pending recheck failed")
        try:  # bounded, so a slow quote provider can't starve the price alerts below
            await asyncio.wait_for(_prem_job(bot, sb), 15)
        except Exception:
            logging.exception("premium alerts failed or timed out")
    uni = await cg.universe()
    age = cg.snapshot_age()
    if age is None or age > 600:
        logging.warning("skipped: data stale")
        return f"{job}: skipped: data stale"
    if job == "brief":
        return await _brief_job(bot, sb, uni)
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
