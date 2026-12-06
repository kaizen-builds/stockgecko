"""StockGecko Telegram bot (aiogram 3, long polling). The bot never holds keys or signs."""
import asyncio
import math
import html
from datetime import datetime, timezone
import logging
import re
import os
import time
import secrets

import alerts
import paper
import card
import coingecko  # loads .env
import policy
import store
import tools

HEAD = "🦎 <b>StockGecko</b>"
NFA = "Not financial advice."
ERR = "Something went wrong fetching data. Try again in a moment."

EXAMPLES = (
    "Why is NVDA moving today?",
    "Build me a $100 mix of NVDA, AAPL, TSLA",
    "Top gainers this week",
)

HELP_CORE = (
    "‹b›🎮 Practice‹/b>\n/practice — $1,000 of pretend money, live prices\n\n"
    "‹b›📈 Prices‹/b›\n/top — top movers · /stock NVDA — price card\n"
    "/research NVDA — smart research · /why NVDA — own move or sector?\n"
    "/basket NVDA TSLA AAPL 30 — a mix of stocks\n"
    "/premium — token vs real stock: premiums and discounts\n\n"
    "‹b›💸 Buying (real money)‹/b›\n/connect — link a wallet · /buy NVDA 10 — buy\n"
    "/portfolio — your stocks · /log — your trades\n\n"
    "‹b›🔔 Alerts‹/b›\n/watch NVDA 5 — big moves · /target NVDA below 120 — a price\n"
    "/subscribe — daily brief · /alerts — list · /stop — stop all\n\n"
    "‹b›🔐 Your data‹/b›\n/privacy — what I store · /forget — delete it all\n\n"
    "Or just ask in plain words, like ‹i›how's NVDA?‹/i›"
).replace("‹/b>", "‹/b›")
HELP_MORE = (HELP_CORE + "\n\n🔐 You approve every trade in your own wallet. I never hold funds or keys."
             "\nData: CoinGecko API. Not affiliated with CoinGecko. Not financial advice.")
EXPIRED = "That's expired, try again."
NAV = [("🏠 Menu", "menu:home")]
PH = "🦎 Checking CoinGecko…"
ERR_WORDS = ("request failed", "rate-limiting", "went wrong")
WATCH_DEFAULT_PCT = 5
_UNITS = {"usd", "usdc", "dollar", "dollars", "buck", "bucks", "$"}
CHECK = (("lookup", "Look up a stock"), ("watch", "Watch a stock"), ("connect", "Connect a wallet"))
TEXTS = {
    "menu:portfolio": "Send /portfolio ADDRESS, or paste a Solana wallet address. Read-only.",
}

BOT_SHORT_DESCRIPTION = (
    "Your tokenized stock desk, inside Telegram. Ask, research, and sign a trade in your own wallet."
)

BOT_DESCRIPTION = (
    "Your tokenized stock desk, inside Telegram.\n\n"
    "Ask about any stock in plain words. StockGecko researches it with live "
    "CoinGecko data, prepares a ready-to-sign trade, and you sign it in your own wallet.\n\n"
    "Ask → Research → Prepare → Sign in your wallet\n\n"
    "Try asking:\n"
    "Why is NVDA moving today?\n"
    "Build me a $100 mix of NVDA, AAPL, TSLA\n"
    "Top gainers this week\n\n"
    "Commands: /top, /stock, /why, /basket, /buy, /portfolio\n\n"
    "This bot never holds funds or signs for you. Not financial advice."
)

BOT_COMMANDS = [  # the short list people need; every other command still works when typed (see /help)
    ("start", "Open the menu"),
    ("practice", "Practice with pretend $1,000"),
    ("research", "Smart research on a stock"),
    ("premium", "Token vs real stock price"),
    ("top", "Top movers"),
    ("alerts", "My alerts"),
    ("buy", "Buy (real money)"),
    ("help", "All commands"),
]


def kbd(buttons):
    """[(label, url-or-callback_data) | [row of those]] -> InlineKeyboardMarkup (or None)."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    rows = [[InlineKeyboardButton(text=l, **({"url": u} if u.startswith("http") else {"callback_data": u}))
             for l, u in (b if isinstance(b, list) else [b])] for b in buttons or []]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def fmt(text: str) -> str:
    """Header + html.escape: formatters stay plain text, so every dynamic string is escaped here."""
    out = html.escape(text, quote=False)
    for a, b in (("‹b›", "<b>"), ("‹/b›", "</b>"), ("‹i›", "<i>"), ("‹/i›", "</i>"), ("‹pre›", "<pre>"), ("‹/pre›", "</pre>")):
        out = out.replace(a, b)  # markers come from our own formatters; data is already escaped
    return out  # no header line: Telegram already titles the chat and notifications "StockGecko"


BARS = "▁▂▃▄▅▆▇█"


def _face(v) -> str:
    return "⚪" if v is None else ("🟢" if v >= 0 else "🔴")


def spark(pts) -> str:
    lo, hi = min(pts), max(pts)
    if hi == lo:
        return BARS[3] * len(pts)
    return "".join(BARS[min(7, int((p - lo) / (hi - lo) * 8))] for p in pts)


def age_line(iso) -> str:
    """CoinGecko's own last_updated, so an old price is never passed off as live."""
    try:
        m = int((datetime.now(timezone.utc) - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() // 60)
    except Exception:
        return ""
    if m < 2:
        return "Price updated just now"
    return ("⚠️ " if m >= 30 else "") + f"Price updated {m} min ago" if m < 120 else f"⚠️ Price updated {m // 60} h ago"


def usd(v) -> str:
    if v is None:
        return "n/a"
    return f"${v:,.2f}" if abs(v) >= 1 else f"${v:.6g}"


def pct(v) -> str:
    return "n/a" if v is None else f"{v:+.2f}%"


def big(v) -> str:
    if v is None:
        return "n/a"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            return f"${v / div:.2f}{suf}"
    return f"${v:,.2f}"


def _stale_prices() -> str | None:
    """Money paths refuse to price off old data. None when fresh enough (10 minutes)."""
    age = coingecko.snapshot_age()
    if age is None or age > 600:
        return "⏳ My prices aren't fresh right now, so I won't prepare a buy. Try again in a minute."
    return None


def _amounts(text: str) -> str:
    """'1,000' -> '1000' and '12,5' -> '12.5' before splitting on commas."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return re.sub(r"(?<=\d),(?=\d{1,2}\b)", ".", text)


def _num(tok: str):
    """A real, finite number or None: 'nan', 'inf', '1e3' and '0x10' are not amounts."""
    if not isinstance(tok, str) or re.search(r"[^0-9.+-]", tok):
        return None
    try:
        v = float(tok)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _foot(*extras: str, finnhub: bool = False) -> str:
    lines = [coingecko.footer().replace("Data: CoinGecko", "Data: CoinGecko · stock prices: Finnhub", 1)
             if finnhub else coingecko.footer()]
    note = coingecko.stale_note()
    if note:
        lines.append(note)
    lines.extend(extras)
    return "\n\n" + "\n".join(lines)


HINT_BASKET = "Make your own: /basket NVDA TSLA AAPL 30"
HINT_STOCK = "Or type /stock TICKER, e.g. /stock NVDA."
HINT_TRADE = "Or type /buy TICKER [usd], e.g. /buy TSLA 10."


HEADLINE = ("NVDA", "TSLA", "AAPL")


async def _liquid_tickers(n: int) -> list[str]:
    """Pickers: the names people expect (NVDA, TSLA, AAPL) first, then this week's liquid movers."""
    out = []
    for t in HEADLINE:
        s = await coingecko.exact(t)
        if s and (s.get("volume_24h_usd") or 0) >= tools.VOL_FLOOR:
            out.append(s["ticker"])
    r = await tools.ideas("7d", n + len(out))
    for i in (r.get("ideas") or []) if "error" not in r else []:
        if i["ticker"] not in out:
            out.append(i["ticker"])
    return out[:n]


def _ok(text, buttons=None, reply=None, photo=None):
    return text, buttons or [], reply, photo


async def reply_top(arg: str = ""):
    period = (arg.strip().lower() or "24h")
    if period not in ("24h", "7d", "30d"):
        return _ok("Usage: /top [24h|7d|30d]")
    r = await tools.top_stocks(period, 5, "gainers")
    if "error" in r:
        return _ok(r["error"])
    lines = [f"Top 5 tokenized stocks, {period} gainers:"]
    for i, s in enumerate(r["stocks"], 1):
        lines.append(f"{i}. {s['ticker']}  {usd(s['price_usd'])}  {pct(s[tools.PERIOD_KEY[period]])}")
    row = [(f"• {p}" if p == period else p, f"top:{p}") for p in ("24h", "7d", "30d")]
    tk = [(s["ticker"], f"stk:{s['ticker']}:n") for s in r["stocks"]]
    return _ok("\n".join(lines) + _foot(),
               [row, tk[:3], tk[3:], [("⚖️ Compare top 2", f"cmp:top:{period}")]])


async def reply_stock(arg: str = "", fresh: bool = False):
    if not arg.strip():
        title, kb = await picker("Pick a stock to research.", "stk")
        return _ok(title + "\n" + HINT_STOCK, kb)
    s = await tools.lookup_stock(arg.split()[0])
    if "error" in s:
        return _ok(s["error"])
    go_ = True
    if fresh:
        try:  # one live refresh per stock every 20s, however often Refresh is tapped
            go_ = await store._cmd("SET", f"rf:{s['id']}", "1", "NX", "EX", 20) == "OK"
        except Exception:
            go_ = True
        f, pts = (await coingecko.fresh_stock(s["id"])) if go_ else (None, await coingecko.sparkline(s["id"]))
        s = f or s
    else:
        pts = await coingecko.sparkline(s["id"])
    t = s["ticker"]
    lines = [f"‹b›{t} {usd(s['price_usd'])}‹/b› · {s['name']}",
             f"{_face(s['change_24h_pct'])} {pct(s['change_24h_pct'])} 24h · "
             f"{_face(s['change_7d_pct'])} {pct(s['change_7d_pct'])} 7d · "
             f"{_face(s['change_30d_pct'])} {pct(s['change_30d_pct'])} 30d"]
    if pts:
        lines.append(spark(pts) + "  7d")
    ag = age_line(s.get("last_updated"))
    lines.append(f"Mkt cap {big(s['market_cap_usd'])} · Vol {big(s['volume_24h_usd'])}" + (f" · {ag}" if ag else ""))
    try:  # vs the real stock: CoinGecko token price against Finnhub's Nasdaq/NYSE price
        import reference
        pm = await asyncio.wait_for(reference.for_stock(s), 3)
    except Exception:
        pm = None
    if pm:
        when = "live" if pm["open"] else f"{datetime.fromtimestamp(pm['ts'], timezone.utc):%a} close"
        lines.append(f"⚖️ Real {t} {usd(pm['price'])} ({when}, Finnhub): " + (
            _prem_words(pm["premium_pct"]) if pm["sane"]
            else "prices far apart, the token may not be 1 share"))
    if fresh and not go_:
        lines.append("✓ Already up to date (refreshed in the last 20s).")
    if (s.get("volume_24h_usd") or 0) < tools.VOL_FLOOR:
        lines.append("⚠️ Thin trading: this price may not be reliable.")
    kb = [[("🧠 Research", f"rsc:{t}"), ("⚖️ Premium", f"prm:{t}"), ("👁 Watch", f"wat:{t}")],
          [("🎮 Practice", f"pbuy:{t}"), ("💸 Buy (real money)", f"buy:{t}:10")]]
    return _ok("\n".join(lines) + _foot(finnhub=bool(pm)), kb)


def _prem_words(p: float) -> str:
    if abs(p) < 0.005:
        return "token at par (same price)"
    return f"token {p:+.2f}% {'premium' if p > 0 else 'discount'}"


async def reply_premium(arg: str = "", chat: int = 0):
    """xStock vs real stock. /premium = the biggest gaps; /premium NVDA = one stock in detail."""
    import reference
    tok = arg.split()[0] if arg.split() else ""
    if not tok:
        try:
            rows = await reference.all_premiums()
        except Exception:
            logging.exception("premiums failed")
            return _ok("Real-stock prices aren't available right now. Try again in a minute.")
        if not rows:
            return _ok("No reference prices right now. Try again in a minute.")
        live = any(r["open"] for r in rows)
        lines = ["⚖️ ‹b›Token vs real stock‹/b>".replace("‹/b>", "‹/b›"),
                 "Token (CoinGecko) vs real stock (Finnhub). 🟢 token above · 🔴 token below. Biggest gaps first."
                 + ("" if live else "\nUS market closed: compared with the last close.")]
        for r in rows[:8]:
            lines.append(f"{'🟢' if r['premium_pct'] >= 0 else '🔴'} ‹b›{r['ticker']} {r['premium_pct']:+.1f}%‹/b› "
                         f"{usd(r['token'])} vs {usd(r['real'])}")
        kb = [[(f"⚖️ {r['ticker']}", f"prm:{r['ticker']}") for r in rows[:4]]]
        return _ok("\n".join(lines) + _foot(NFA, finnhub=True), kb)
    s = await coingecko.exact(tok)
    if not s:
        return _ok(f"I don't know {tok.upper()}. Try /premium NVDA")
    t = s["ticker"]
    reference.last_error = ""
    pm = await reference.for_stock(s)
    if not pm:
        return _ok(f"I don't have a real-stock price for {t} right now."
                   + (f"\n(reason: {reference.last_error})" if reference.last_error else ""))
    when = "live" if pm["open"] else f"last close, {datetime.fromtimestamp(pm['ts'], timezone.utc):%a %H:%M} UTC"
    lines = [f"⚖️ ‹b›{t}: token vs real stock‹/b›",
             f"Token {usd(s['price_usd'])} (CoinGecko xStocks)",
             f"Stock {usd(pm['price'])} ({when}, Finnhub)"]
    if pm["sane"] and abs(pm["premium_pct"]) < 0.005:
        lines.append("‹b›At par‹/b›: the token costs the same as one real share.")
    elif pm["sane"]:
        word = "premium" if pm["premium_pct"] > 0 else "discount"
        lines.append(f"‹b›{pm['premium_pct']:+.2f}% {word}‹/b›: the token costs {'more' if pm['premium_pct'] > 0 else 'less'} "
                     "than one real share.")
    else:
        lines.append("The prices are far apart, so the token may not be exactly 1 share. Check the issuer's terms.")
    ev = await reference.every_issuer(t)
    if ev:
        lines.append(f"All tokenized {t} ({ev['tokens']} tokens, CoinGecko RWA): {usd(ev['price'])}")
    if not pm["open"]:
        lines.append("Tokens trade 24/7, the stock doesn't: off-hours gaps are normal and close when the market opens.")
    kb = [[(f"🔔 Alert me if the gap passes ±2%", f"pa:{t}:2")],
          [("📊 Card", f"stk:{t}"), ("⚖️ All premiums", "go:prem")]]
    return _ok("\n".join(lines) + _foot(NFA, finnhub=True), kb)


async def reply_research(arg: str = ""):
    if not arg.strip():
        title, kb = await picker("Pick a stock to research.", "rsc")
        return _ok(title, kb)
    r = await tools.research(arg.split()[0])
    if "error" in r:
        return _ok(r["error"])
    t, sg = r["ticker"], r["suggestion"]
    import agent
    take = await agent.note(t, r["signals"])
    lines = [f"🧠 ‹b›{t} research‹/b› · {usd(r['price_usd'])}",
             f"24h {pct(r['change_24h_pct'])} (sector {pct(r['sector_avg_24h_pct'])}) · "
             f"7d {pct(r['change_7d_pct'])} · 30d {pct(r['change_30d_pct'])}"]
    if r.get("rank_7d"):
        lines.append(f"Week rank: #{r['rank_7d']} of {r['rank_of']} liquid xStocks")
    if r.get("low_7d") is not None:
        lines.append(f"7d range: {usd(r['low_7d'])} – {usd(r['high_7d'])}")
    lines += ["", *[f"• {x}" for x in r["signals"]]]
    if take:
        lines += ["", f"💬 {take}"]
    lines += ["", f"Suggested: alert me {sg['label']} ({sg['dir']} {usd(sg['level'])})", NFA]
    lvl = f"{sg['level']:g}"
    kb = [[(f"🔔 Set that alert", f"rst:{t}:{sg['dir'][0]}:{lvl}")],
          [("📊 Card", f"stk:{t}"), ("🎮 Practice buy", f"pbuy:{t}")],
          [("💸 Buy (real money)", f"buy:{t}:10")]]
    return _ok("\n".join(lines) + _foot(), kb)


async def reply_why(arg: str = ""):
    if not arg.strip():
        return _ok("Usage: /why TICKER (e.g. /why NVDA)")
    w = await tools.why(arg.split()[0])
    if "error" in w:
        return _ok(w["error"])
    t = w["ticker"]
    return _ok(
        f"‹b›{t}‹/b› 24h: {pct(w['change_24h_pct'])}\n"
        f"Universe average 24h: {pct(w['universe_avg_24h_pct'])} ({w['universe_size']} stocks)\n"
        f"Verdict: {w['verdict']}\n({w['rule']})" + _foot(),
        [[("📊 Card", f"stk:{t}"), ("⚖️ Compare", f"cmp:{t}")]]
    )


async def reply_compare(a: str, b: str):
    sa, sb = await tools.lookup_stock(a), await tools.lookup_stock(b)
    if "error" in sa or "error" in sb:
        return _ok("Couldn't find both stocks. Try /stock NVDA.")
    rows = [("Price", usd(sa["price_usd"]), usd(sb["price_usd"]))]
    rows += [(lb, pct(sa[k]), pct(sb[k])) for lb, k in
             (("24h", "change_24h_pct"), ("7d", "change_7d_pct"), ("30d", "change_30d_pct"))]
    rows += [("MCap", big(sa["market_cap_usd"]), big(sb["market_cap_usd"])),
             ("Vol", big(sa["volume_24h_usd"]), big(sb["volume_24h_usd"]))]
    lines = [f"{'':7}{sa['ticker']:<13}{sb['ticker']}"] + [f"{lb:<7}{x:<13}{y}" for lb, x, y in rows]
    return _ok("‹pre›" + "\n".join(lines) + "‹/pre›" + _foot(),
               [[(f"📊 {sa['ticker']}", f"stk:{sa['ticker']}"), (f"📊 {sb['ticker']}", f"stk:{sb['ticker']}")]])


async def reply_basket(arg: str = ""):
    toks = arg.replace(",", " ").split()
    amount = None
    if toks and _num(toks[-1]) is not None:
        amount = _num(toks.pop())
    default = False
    if not toks:
        ideas = await tools.ideas("7d", 3)
        if "error" in ideas or not ideas.get("ideas"):
            return _ok(ideas.get("error") or "Could not build a default basket. Try /basket NVDA AAPL TSLA 100")
        toks = [i["ticker"] for i in ideas["ideas"]]
        default = True
    if amount is not None and amount <= 0:
        return _ok("Pick an amount above $0, e.g. /basket NVDA TSLA AAPL 30")
    dupes = sorted({x.upper() for x in toks if [y.upper() for y in toks].count(x.upper()) > 1})
    if len(toks) > 10:
        return _ok("A basket holds up to 10 stocks. Try /basket NVDA TSLA AAPL 30")
    b = await tools.build_basket(toks, None, amount)
    if "error" in b:
        return _ok("I don't know any of those stocks. Try /basket NVDA TSLA AAPL 30" if b["error"] == "no known stocks in basket"
                   else b["error"])
    lines = ["Default basket — top 3 liquid 7d ideas, equal weight:" if default
             else "Basket (equal weight):"]
    for l in b["legs"]:
        row = f"{l['ticker']} {l['weight_pct']:.1f}%  {usd(l['price_usd'])}  24h {pct(l['change_24h_pct'])}"
        if amount:
            row += f"  ~{usd(l['usd'])} = {l['approx_units']:.4g} units"
        lines.append(row)
    bl = b["blended"]
    lines.append(f"Blended: 24h {pct(bl['24h'])}, 7d {pct(bl['7d'])}, 30d {pct(bl['30d'])}")
    if b["not_found"]:
        lines.append("Not found: " + ", ".join(b["not_found"]))
    if dupes:
        lines.append("Listed twice, counted once: " + ", ".join(dupes))
    if amount and amount > 1000:
        lines.append(f"Heads up: {usd(amount)} is a plan only. Real buys are capped at $250 per order and $1,000 per day.")
    text = "\n".join(lines)
    if default:
        text += "\n" + HINT_BASKET
    legs = [l["ticker"] for l in b["legs"]][:5]
    each = max(1, round((amount or 100) / len(legs)))
    kb = [[(f"🎮 Practice this basket (${each} each)", f"pbk:{','.join(legs)}:{each}")],
          [(f"💸 Buy {t} (real)", f"buy:{t}:{min(each, 250)}") for t in legs[:3]]]
    return _ok(text + _foot(NFA), kb)


US_GATE = ("🌍 ‹b›One quick check before real money‹/b›\n"
           "Tokenized stocks aren't offered to US persons or to anyone in the US. "
           "Research, alerts and practice stay open to everyone.\n\n"
           "Are you outside the US, and not a US citizen or resident?")
US_NO = ("Thanks for telling me. Real trading isn't available to US persons, so I won't link a wallet or prepare buys. "
         "You can still research any stock, set alerts and use 🎮 Practice with pretend money.")
REAL_KEYS = ("buy", "cfm", "amt", "tbuy", "tb")
REAL_DATA = ("go:trade", "go:connect", "menu:connect", "disc:wallet")


async def non_us(chat: int) -> bool:
    """The user confirmed once that they are outside the US and not a US person."""
    try:
        return bool(await store.get(f"nonus:{chat}"))
    except Exception:
        return False


def us_gate(then: str = "go:trade"):
    """Ask once before any real-money step. `then` is where a 'yes' continues (callback data)."""
    nxt = then if len(f"usy|{then}") <= 64 else "go:trade"
    return _ok(US_GATE, [[("✅ Yes, I'm outside the US", f"usy|{nxt}")],
                         [("🇺🇸 No, I'm a US person", "usn"), ("🎮 Practice instead", "go:prac")]])


async def reply_trade(arg: str = ""):
    toks = arg.replace(",", " ").split()
    if not toks:
        title, kb = await picker("Pick a stock to trade.", "buy", ":10")
        return _ok(title + "\n" + HINT_TRADE, kb)
    amount = _num(toks[1]) if len(toks) > 1 else None
    t = await tools.trade_link(toks[0], amount)
    if "error" in t:
        return _ok(t["error"])
    lines = [f"Trade {t['ticker']} (CoinGecko price {usd(t['price_usd'])})"]
    j = t.get("jupiter")
    if j:
        if "error" in j:
            lines.append("Price check unavailable. The links below still work.")
        else:
            lines.append(f"Jupiter quote for {usd(t['amount_usd'])}: {usd(j['jupiter_price_usd'])} per token "
                         f"({pct(j['price_gap_pct'])} vs CoinGecko)")
            if j.get("warning"):
                lines.append("WARNING: " + j["warning"])
    lines.append("Swap happens in your own wallet; this bot never signs.")
    return _ok("\n".join(lines) + _foot(NFA), t["buttons"])


async def reply_buy(arg: str, chat: int):
    if not await non_us(chat):
        return us_gate("go:trade")
    toks = _amounts(arg).replace(",", " ").split()
    if not toks:
        title, kb = await picker("Pick a stock to buy.", "buy", ":10")
        return _ok(title, kb)
    amt = _num(toks[1].lstrip("$")) if len(toks) > 1 else 10.0
    if not amt or not 1 <= amt <= 100000:
        return _ok("Usage: /buy TICKER [USD], e.g. /buy NVDA 10 (minimum $1)")
    try:
        w = await store.get(f"wallet:{chat}")
    except Exception:
        w = None
    if not w:
        return _ok("Link your wallet first. It takes one tap and you only do it once.", [[("🔗 Link wallet", "go:connect")]])
    s = await coingecko.exact(toks[0])
    if not s:
        sug = await coingecko.suggest(toks[0])
        return _ok(f"I only buy by exact ticker, and {toks[0].upper()} isn't one." + (f" Did you mean {sug}?" if sug else ""),
                   [[(f"💸 Buy {sug}", f"buy:{sug}:{amt:g}")]] if sug else None)
    t = s["ticker"]
    if (stale := _stale_prices()):
        return _ok(stale)
    if (s.get("volume_24h_usd") or 0) < tools.VOL_FLOOR:
        return _ok(f"{t} has too little trading right now to price safely, so I won't prepare a buy.")
    q = await tools.trade_link(t, amt)
    if "error" in q:
        return _ok(q["error"])
    lines = [f"💸 Buy {usd(amt)} of {t}", f"Price (CoinGecko): {usd(q['price_usd'])}  ≈ {_fmt_units(amt / q['price_usd'])} {t}"]
    j = q.get("jupiter") or {}
    if "jupiter_price_usd" in j:
        lines.append(f"Jupiter quote: {usd(j['jupiter_price_usd'])} ({pct(j['price_gap_pct'])} vs CoinGecko)")
        if j.get("warning"):
            lines.append("⚠️ " + j["warning"])
    else:
        lines.append("Price check unavailable right now.")
    lines.append("You pay in USDC. Keep about 0.003 SOL in the wallet for fees: network under 1¢, plus ~0.002 SOL "
                 "(refundable) the first time you buy a stock, for its token account.")
    if j.get("min_units"):
        lines.append(f"You get at least {_fmt_units(j['min_units'])} {t} (1.5% max slippage).")
    lines.append(f"Wallet: {w['pubkey'][:4]}…{w['pubkey'][-4:]}\nYou approve in your own wallet. {NFA}")
    lines.append("xStocks aren't offered to US persons or in the UK, Canada or Australia. Check they're allowed where you live.")
    lines.append("Tap an amount to get your approve link.")
    amts = [(f"Buy ${a}", f"cfm:{t}:{a}") for a in (5, 10, 25)]
    rows = [amts, [("✏️ Other amount", f"amt:{t}"), ("✖ Cancel", "menu:home")]]
    if amt not in (5, 10, 25):  # a custom amount typed earlier
        rows.insert(0, [(f"✅ Buy {usd(amt)}", f"cfm:{t}:{amt:g}")])
    return _ok("\n".join(lines) + _foot(), rows)


async def _real_nudge(chat: int) -> list:
    """Once, after the first practice trade: point to the real thing if no wallet is linked yet."""
    try:
        if await store.get(f"wallet:{chat}"):
            return []
        if await store._cmd("SET", f"nudge:real:{chat}", "1", "NX", "EX", 30 * 86400) != "OK":
            return []
    except Exception:
        return []
    return [[("🔗 Ready for real? Link a wallet", "go:connect")]]


def _cash(v: float) -> str:
    """Money for P&L: always cents, sign in front: +$0.04, -$1,234.50."""
    return ("+" if v >= 0 else "-") + f"${abs(v):,.2f}"


async def reply_practice(arg: str, chat: int):
    """Practice mode: pretend $1,000, instant fills at the CoinGecko price. No wallet, no real money."""
    toks = _amounts(arg).replace(",", " ").split()
    if toks and toks[0].lower() not in ("buy", "sell", "reset", "card"):
        toks = ["buy"] + toks  # "practice NVDA 50" means a practice buy
    try:
        if toks and toks[0].lower() == "buy":
            if len(toks) < 2:
                title, kb = await picker("🎮 Pick a stock to practice-buy.", "pbuy")
                return _ok(title, kb)
            amt = _num(toks[2].lstrip("$")) if len(toks) > 2 else None
            if not amt:
                return await practice_amounts(toks[1])
            r = await paper.buy(chat, toks[1], amt)
            if "error" in r:
                return _ok("🎮 " + r["error"], [[("🎮 My practice", "go:prac")]])
            return _ok(f"🎮 ‹b›Practice buy filled‹/b›\n{usd(r['amount'])} of {r['ticker']} at {usd(r['price'])}"
                       f" = {_fmt_units(r['units'])} {r['ticker']}\nPractice cash left: {usd(r['cash'])}\n"
                       "Filled at the CoinGecko price. No real money moved." + _foot(),
                       [[("🎮 My practice", "go:prac"), (f"🎮 Practice more {r['ticker']}", f"pbuy:{r['ticker']}")],
                        [("🧠 Research it", f"rsc:{r['ticker']}")]] + await _real_nudge(chat))
        if toks and toks[0].lower() == "sell" and len(toks) > 1:
            pc = _num(toks[2].rstrip("%")) if len(toks) > 2 else 100
            if not pc or not 0 < pc <= 100:
                return _ok("Sell a percent from 1 to 100, e.g. practice sell NVDA 50")
            r = await paper.sell(chat, toks[1], pc / 100)
            if "error" in r:
                return _ok("🎮 " + r["error"], [[("🎮 My practice", "go:prac")]])
            face = "🟢" if r["pnl"] >= 0 else "🔴"
            what = "all" if r["frac"] >= 0.999 else f"{r['frac'] * 100:g}%"
            return _ok(f"🎮 ‹b›Practice sell filled‹/b›\nSold {what} of {r['ticker']} ({_fmt_units(r['units'])}) at {usd(r['price'])} "
                       f"for ${r['value']:,.2f}\n{face} Result: {_cash(r['pnl'])}\nPractice cash: ${r['cash']:,.2f}" + _foot(),
                       [[("🎮 My practice", "go:prac")]])
        if toks and toks[0].lower() == "card":
            v = await paper.view(chat)
            rows = [{"ticker": r["ticker"], "value_usd": r["value"], "pnl_pct": r["pnl_pct"], "units": r["units"]}
                    for r in v["rows"] if r["value"] is not None]
            if not rows:
                return _ok("🎮 Make a practice trade first, then share your card.", [[("🎮 My practice", "go:prac")]])
            data = {"address": "practice", "holdings": rows, "total_value_usd": v["total"], "title": "My practice xStocks",
                    "badge": "PRACTICE", "head_label": "P&L", "head_usd": v["pnl"], "head_pct": v["pnl_pct"],
                    "col_label": "P&L", "row_key": "pnl_pct"}
            return _ok(f"🎮 Your practice card: {_cash(v['pnl'])} ({pct(v['pnl_pct'])}) since start, pretend money.",
                       [[("🎮 My practice", "go:prac")]], photo=card.render_portfolio_card(data))
        if toks and toks[0].lower() == "reset":
            await paper.reset(chat)
            return _ok(f"🎮 Practice reset. You have {usd(paper.START)} of pretend cash again.",
                       [[("🎮 Practice-buy a stock", "pbuy:")]])
        v = await paper.view(chat)
    except Exception:
        logging.exception("practice failed")
        return _ok("Practice isn't available right now. Try again in a moment.", [[("🎮 My practice", "go:prac")]])
    face = "🟢" if v["pnl"] >= 0 else "🔴"
    lines = ["🎮 ‹b›Practice portfolio‹/b› (pretend money)",
             f"Total ${v['total']:,.2f} · {face} {_cash(v['pnl'])} ({pct(v['pnl_pct'])}) since start",
             f"Cash ${v['cash']:,.2f}"]
    if v["rows"]:
        lines.append("")
        for r in v["rows"]:
            head = f"‹b›{r['ticker']}‹/b› {_fmt_units(r['units'])} @ {usd(r['avg'])} avg"
            if r["value"] is None:
                lines.append(head + " · no live price")
                continue
            dot = "🟢" if r["pnl"] >= 0 else "🔴"
            lines.append(f"{head}\n   now ${r['value']:,.2f} · {dot} {_cash(r['pnl'])} ({pct(r['pnl_pct'])})")
    else:
        lines += ["", "Pick a trade: it fills instantly at the live CoinGecko price. No wallet needed."]
    kb = []
    if not v["rows"]:
        starters = await _liquid_tickers(3)
        kb.append([(f"{t} $100", f"pb:{t}:100") for t in starters])
    kb.append([("🎮 Practice-buy a stock", "pbuy:")])
    sells = [(f"Sell {r['ticker']}…", f"psq:{r['ticker']}") for r in v["rows"][:6]]
    kb += [sells[i:i + 3] for i in range(0, len(sells), 3)]
    kb.append(([("🖼 Share card", "prc")] if v["rows"] else []) + [("🔁 Reset", "prst"), ("🏠 Menu", "menu:home")])
    return _ok("\n".join(lines) + _foot(), kb)


async def practice_amounts(symbol: str):
    s = await coingecko.exact(symbol)
    if not s:
        return _ok(f"I don't know {symbol.upper()}.")
    t = s["ticker"]
    return _ok(f"🎮 Practice-buy {t} at {usd(s['price_usd'])}. How much pretend cash?",
               [[(f"${a}", f"pb:{t}:{a}") for a in (10, 50, 100, 250)], [("🎮 My practice", "go:prac")]])


async def reply_log(arg: str, chat: int):
    try:
        rows = await store.lrange(f"log:{chat}", 0, 9)
    except Exception:
        return _ok(NO_STORE)
    if not rows:
        return _ok("No trades yet. Your approved buys will show up here.", [[("💸 Buy a stock", "go:trade")]])
    day = lambda r: time.strftime("%-d %b %H:%M", time.gmtime(r["ts"]))
    lines = ["🧾 Recent trades (UTC)"] + [f"{day(r)} · ${r['usd']:g} {r['ticker']}" for r in rows]
    btn = [[(f"🔎 {r['ticker']} ${r['usd']:g} · {time.strftime('%-d %b', time.gmtime(r['ts']))}", f"https://solscan.io/tx/{r['sig']}")] for r in rows[:5]]
    return _ok("\n".join(lines) + "\nTap to open a receipt on Solscan.", btn)


async def reply_confirm(rest: str, chat: int):
    try:
        async with store.lock(f"lock:cfm:{chat}", ttl=60, wait=0.5):
            return await _confirm(rest, chat)
    except store.Busy:
        return _ok("⏳ Already preparing your order. One moment.")


async def _confirm(rest: str, chat: int):
    t, _, a = rest.partition(":")
    amt = _num(a)
    w = await store.get(f"wallet:{chat}")
    if not amt or not w or not await coingecko.exact(t):
        return None
    if (stale := _stale_prices()):
        return _ok(stale, [[("🔄 Try again", f"cfm:{t}:{amt:g}")]])
    why = await policy.check(chat, amt)  # always before any order or link
    if why:
        return _ok("🛑 " + why, [[("🏠 Menu", "menu:home")]])
    q = await tools.trade_link(t, amt)
    if "error" in q:
        return _ok(q["error"])
    if q.get("decimals") is None:
        return _ok("I can't price this token safely right now. Try again in a minute.")
    g = (q.get("jupiter") or {}).get("price_gap_pct")
    if g is None or abs(g) > 10:  # same limit as the sign page; no order is created
        return _ok(f"🛑 I won't prepare this buy. Jupiter's price for {t} is "
                   + ("unavailable right now." if g is None else f"{pct(g)} away from CoinGecko's.")
                   + " Try a different stock or try again later.", [[("🏠 Menu", "menu:home")]])
    order = {"chat": chat, "ticker": t, "mint": q["mint"], "decimals": q["decimals"], "price_usd": q["price_usd"],
             "usd": amt, "wallet": w["pubkey"]}
    try:  # say "add USDC" here in the chat, before any link or wallet popup
        from api import order as ord_
        fees, funds = await ord_._fees(order), await ord_._funds(order)
        short = ord_._short(order, funds, fees["rent_sol"])
    except Exception:
        logging.warning("balance precheck failed", exc_info=True)
        short = None
    if short:
        return _ok("💳 " + short, [[("🔄 Check again", f"cfm:{t}:{amt:g}")], [("🏠 Menu", "menu:home")]])
    oid = secrets.token_urlsafe(8)
    why = await policy.reserve(chat, amt, oid)  # atomic: double taps can't pass the daily limit
    if why:
        return _ok("🛑 " + why, [[("🏠 Menu", "menu:home")]])
    try:
        await store.set(f"order:{oid}", order, ttl=600)
        await store.set(f"ochat:{oid}", chat, ttl=3600)  # lets an expired order still be reported in Telegram
    except Exception:
        await policy.release(chat, amt)
        raise
    dl = (w.get("dl") or {}).get("w")
    if dl:  # linked by deeplink: one tap opens the wallet app with the swap ready
        import deeplink
        kb = [[(f"🔏 Approve in {deeplink.WALLETS[dl][2]}", f"{APP_URL}/api/dl?k=s&o={oid}")],
              [("🌐 Use the web page instead", f"{APP_URL}/sign.html?o={oid}")]]
    else:
        kb = [[("🔏 Approve in wallet", f"{APP_URL}/sign.html?o={oid}")]]
    mn = (q.get("jupiter") or {}).get("min_units")
    return _ok(f"✅ Order ready: {usd(amt)} of {t}." + (f" You get at least {_fmt_units(mn)} {t} (1.5% max slippage)." if mn else "")
               + "\nTap below within 10 minutes. Once your wallet opens, approve within about "
               "a minute, before the price quote expires. I never sign for you." + _foot(), kb)



def _fmt_units(v) -> str:
    if v is None:
        return "n/a"
    if abs(v) >= 100:
        return f"{v:,.2f}"
    if abs(v) >= 1:
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return f"{v:.6g}"


def apply_pnl(holdings: list, log: list) -> tuple[float, float] | None:
    """P&L on shares bought through StockGecko: cost from /log, value from CoinGecko. Adds pnl/pnl_pct to holdings.
    Shares from elsewhere have no known cost and are left out; if some were sold, the count is capped at what's held."""
    lots = {}
    for e in log or []:
        if e.get("units"):
            l = lots.setdefault(e["ticker"], [0.0, 0.0])
            l[0] += float(e["units"])
            l[1] += float(e["usd"])
    cost_t = val_t = 0.0
    for h in holdings:
        l = lots.get(h["ticker"])
        if not l or not l[0] or h.get("price_usd") is None:
            continue
        n = min(h["units"], l[0])
        cost, val = l[1] * n / l[0], n * h["price_usd"]
        h["pnl"], h["pnl_pct"] = val - cost, (val - cost) / cost * 100 if cost else None
        cost_t, val_t = cost_t + cost, val_t + val
    return (val_t - cost_t, (val_t - cost_t) / cost_t * 100) if cost_t else None


async def reply_portfolio(arg: str = "", log: list | None = None):
    addr = (arg or "").strip().split()[0] if (arg or "").strip() else ""
    if not addr:
        return _ok("Usage: /portfolio <solana_address>\nOr just paste a Solana wallet address.")
    r = await tools.portfolio(addr)
    if "error" in r:
        usage = r.get("usage")
        return _ok(r["error"] + (f"\n{usage}" if usage else ""))
    holdings = r.get("holdings") or []
    if not holdings:
        lines = [f"No tokenized stocks in wallet {addr[:4]}…{addr[-4:]} yet.",
                 "Try one with pretend money first, or buy a stock."]
        return _ok("\n".join(lines) + _foot(), [[("🎮 Practice $1,000", "go:prac"), ("💸 Buy (real money)", "go:trade")]])
    lines = ["Portfolio — balances from Solana, values from CoinGecko:"]
    shown = holdings[:15]
    for h in shown:
        lines.append(
            f"{h['ticker']}  {_fmt_units(h['units'])}  {usd(h['value_usd'])}  "
            f"24h {pct(h['change_24h_pct'])}  {h['weight_pct']:.1f}%"
        )
    if len(holdings) > len(shown):
        lines.append(f"… and {len(holdings) - len(shown)} more tokenized stocks.")
    lines.append(f"Total  {usd(r.get('total_value_usd'))}")
    d_usd, d_pct = card.change_24h(holdings, r)
    if d_usd is not None:
        sign = "+" if d_usd >= 0 else "-"
        lines.append(f"24h  {sign}{usd(abs(d_usd))}  {pct(d_pct)}")
    else:
        lines.append(f"24h  {pct(r.get('blended_24h_pct'))}")
    pnl = apply_pnl(holdings, log) if log else None
    if pnl:
        lines.append(f"P&L on stocks bought with StockGecko  {_cash(pnl[0])}  {pct(pnl[1])}")
        for h in holdings:
            if h.get("pnl") is not None:
                lines.append(f"   {h['ticker']} {_cash(h['pnl'])} ({pct(h['pnl_pct'])})")
        r = {**r, "head_label": "P&L", "head_usd": pnl[0], "head_pct": pnl[1], "col_label": "P&L", "row_key": "pnl_pct"}
    photo = card.render_portfolio_card(r)
    return _ok("\n".join(lines) + _foot(), photo=photo)


BOT_USERNAME = os.getenv("BOT_USERNAME", "Stockgecko_bot").lstrip("@")


async def reply_portfolio_chat(arg: str, chat: int):
    if not arg.strip():
        try:
            w = await store.get(f"wallet:{chat}")
        except Exception:
            w = None
        if not w:
            return _ok("Link your wallet to see your tokenized stocks, or paste any Solana address.", [[("🔗 Link wallet", "go:connect")]])
        arg = w["pubkey"]
        try:
            log = await store.lrange(f"log:{chat}")
        except Exception:
            log = None
    else:
        log = None
    msg, kb, rep, photo = await reply_portfolio(arg, log)
    if photo and BOT_USERNAME:
        from urllib.parse import quote
        kb = [*kb, [("📤 Share", "https://t.me/share/url?url=" + quote(f"https://t.me/{BOT_USERNAME}") + "&text=" + quote("My tokenized stock portfolio on StockGecko 🦎"))]]
    return msg, kb, rep, photo


HANDLERS = {"top": reply_top, "stock": reply_stock, "why": reply_why, "basket": reply_basket, "research": reply_research, "premium": reply_premium,
            "price": reply_stock, "quote": reply_stock}  # people try /price NVDA first

NO_STORE = "I can't reach my storage right now, so I couldn't do that. Try again in a moment."


async def reply_watch(arg: str, chat: int):
    toks = arg.split()
    if any(x in ("above", "below", ">", "<") for x in toks):  # "watch TSLA above 250" means a price target
        return await reply_target(arg, chat)
    if not toks:
        title, kb = await picker("Pick a stock to watch.", "wat")
        return _ok(title + "\nOr: /watch TICKER [PCT]", kb)
    s = await tools.lookup_stock(toks[0])
    if "error" in s:
        return _ok(s["error"])
    p = _num(toks[1].rstrip("%")) if len(toks) > 1 else WATCH_DEFAULT_PCT
    if p is None or not 0.5 <= p <= 100:
        return _ok("Usage: /watch TICKER [PCT], e.g. /watch NVDA 5")
    t = s["ticker"]
    try:
        await alerts.add_watch(chat, t, p)
    except Exception:
        logging.exception("add_watch failed")
        return _ok(NO_STORE)
    await tick(chat, "watch")
    return _ok(f"👁 Watching {t}. I'll message you when it moves ±{p:g}% in 24h.\nChange it: /watch {t} 3",
               [[("📋 My alerts", "menu:alerts"), ("🗑 Unwatch", f"unwq:{t}")]])


async def reply_target(arg: str, chat: int):
    toks = arg.split()
    d = next((("above" if x in ("above", ">") else "below") for x in toks if x in ("above", "below", ">", "<")), None)
    toks = [x for x in toks if x not in ("above", "below", ">", "<")]
    lvl = _num(toks[1].lstrip("$")) if len(toks) > 1 else None
    if not toks or not lvl or lvl <= 0:
        return _ok("Usage: /target TICKER above|below LEVEL, e.g. /target TSLA above 450 or /target TSLA below 380")
    s = await tools.lookup_stock(toks[0])
    if "error" in s:
        return _ok(s["error"])
    t, price = s["ticker"], s["price_usd"]
    if price is None:
        return _ok(f"No price for {t} right now. Try again soon.")
    d = d or ("above" if lvl > price else "below")
    if (d == "above") != (lvl > price):
        return _ok(f"{t} is {usd(price)} now, so {usd(lvl)} is already {'below' if d == 'above' else 'above'} it. "
                   f"Pick a level {d} the current price.")
    try:
        await alerts.add_target(chat, t, lvl, d, price)
    except Exception:
        logging.exception("add_target failed")
        return _ok(NO_STORE)
    return _ok(f"🎯 Target set: {t} {d} {usd(lvl)} (now {usd(price)}). One alert when it crosses, then it's removed.",
               [[("💸 Prepare a buy when it hits", f"tbuy:{t}")], [("📋 My alerts", "menu:alerts")]])


async def reply_alerts(arg: str, chat: int):
    try:
        w, tg = await alerts.listing(chat)
        pr = await store.hgetall(f"prem:{chat}")
    except Exception:
        logging.exception("alerts listing failed")
        return _ok(NO_STORE)
    if not w and not tg and not pr:
        return _ok("No alerts yet. Tap below to start.", [[("👁 Watch a stock", "go:watch")], [("☀️ Daily brief", "go:sub")]])
    lines = ["Your alerts:"] + [f"👁 {t}  ±{c['pct']:g}% in 24h" for t, c in w.items()]
    lines += [f"🎯 {t}  {c['dir']} {usd(c['level'])}" + (f" · buy ${c['buy']:g} ready" if c.get("buy") else "") for t, c in tg.items()]
    lines += [f"⚖️ {t}  token ±{c['pct']:g}% vs real stock" for t, c in pr.items()]
    lines.append("Remove: tap below, or /unwatch TICKER. Stop all: /stop")
    btn = ([(f"🗑 Remove {t} watch", f"unwq:{t}") for t in w] + [(f"🗑 Remove {t} target", f"untq:{t}") for t in tg]
           + [(f"🗑 Remove {t} premium", f"unpq:{t}") for t in pr])
    return _ok("\n".join(lines), [btn[i:i + 2] for i in range(0, min(len(btn), 8), 2)]
               + [[("👁 Watch another", "go:watch"), ("☀️ Daily brief", "go:sub")]])


async def reply_unwatch(arg: str, chat: int):
    if not arg.split():
        return await reply_alerts("", chat)
    t = arg.split()[0].upper().lstrip("$")
    try:
        await alerts.remove(chat, t)
    except Exception:
        return _ok(NO_STORE)
    return _ok(f"Removed every alert on {t} (move watch and price target).", [[("📋 My alerts", "menu:alerts")]])


async def reply_privacy(arg: str = ""):
    return _ok("🔐 I never hold your keys, seed phrase or funds. I store your alerts, practice portfolio, linked wallet "
               "address and trade log so the bot works, and you can delete all of it with /forget.",
               [[("📄 Read the privacy policy", f"{APP_URL}/privacy.html")]])


HANDLERS["privacy"] = reply_privacy


async def _forget_orders(chat: int) -> None:
    """Open orders and swaps still being confirmed: drop this chat's, so nothing messages them after /forget."""
    for pat in ("order:*", "ochat:*"):
        cursor = "0"
        while True:
            cursor, keys = await store._cmd("SCAN", cursor, "MATCH", pat, "COUNT", 200)
            for k in keys or []:
                v = await store.get(k)
                if v == chat or (isinstance(v, dict) and v.get("chat") == chat):
                    await store.delete(k)
            if str(cursor) == "0":
                break
    items = await store.lrange("pendsig")
    if any(it.get("chat") == chat for it in items):
        await store.delete("pendsig")
        for it in reversed([it for it in items if it.get("chat") != chat]):
            await store.lpush("pendsig", it, keep=500)


async def reply_forget(arg: str, chat: int):
    """Delete everything stored about this chat (privacy policy: /forget)."""
    if arg.strip().lower() != "yes":
        return _ok("🗑 This deletes everything I store about you: alerts, daily brief, practice portfolio, linked wallet "
                   "address, trade log and chat history. Your wallet and its funds are untouched.\nSend /forget yes to confirm.\n"
                   f"Privacy policy: {APP_URL}/privacy.html")
    try:
        await alerts.purge(chat)
        await store.hdel("sub:daily", str(chat))
        for k in (f"user:{chat}", f"wallet:{chat}", f"paper:{chat}", f"log:{chat}", f"hist:{chat}", f"policy:{chat}",
                  f"resv:{chat}", f"pend:{chat}", f"amt:{chat}", f"kbclr:{chat}", f"nudge:real:{chat}", f"nonus:{chat}"):
            await store.delete(k)
        for pat in (f"brief:{chat}:*", f"cd:{chat}:*", f"sent:*:{chat}:*", f"trades:{chat}:*", f"cb:{chat}:*"):
            await store.delete_matching(pat)  # dated and per-stock keys too, so nothing is left behind
        await _forget_orders(chat)
    except Exception:
        logging.exception("forget failed")
        return _ok(NO_STORE)
    return _ok("✅ Done. I've deleted everything I stored about you. Send /start any time to begin again.\n"
               f"Privacy policy: {APP_URL}/privacy.html")


async def reply_stop(arg: str, chat: int):
    try:
        await alerts.purge(chat)
    except Exception:
        return _ok(NO_STORE)
    return _ok("All alerts stopped. Start again anytime with /watch.")


TZS = [("🇺🇸 Los Angeles", -480), ("🇺🇸 New York", -300), ("🇧🇷 São Paulo", -180), ("🇬🇧 London", 0),
       ("🇳🇬 Lagos · Paris", 60), ("🇿🇦 Joburg · Cairo", 120), ("🇰🇪 Nairobi · Istanbul", 180),
       ("🇦🇪 Dubai", 240), ("🇮🇳 India", 330), ("🇸🇬 Singapore · Manila", 480), ("🇯🇵 Tokyo", 540), ("🇦🇺 Sydney", 600)]
TZ_PICK = [[(n, f"tz:{m}") for n, m in TZS[i:i + 2]] for i in range(0, len(TZS), 2)]
HOURS = [[(f"{h}:00", f"sub:{h}") for h in row] for row in ((6, 7, 8), (9, 12, 18))]
TZ_ASK = "☀️ Daily brief. Where are you? I'll send it at your local time."


async def reply_subscribe(arg: str, chat: int):
    h = _num(arg.split()[0].split(":")[0]) if arg.split() else None
    try:
        tz = (await store.hgetall(f"user:{chat}")).get("tz")
        if h is None and not arg.split():
            cur = (await store.hgetall("sub:daily")).get(str(chat))
            if cur and tz is not None:
                local = (cur["m"] + int(tz)) % 1440 // 60
                return _ok(f"☀️ You already get the daily brief at {local:02d}:00 your time. Pick a new time, or turn it off.",
                           HOURS + [[("🌍 Change timezone", "go:tz"), ("🔕 Turn off", "unsub:daily")]])
            h = 8
    except Exception:
        logging.exception("subscribe lookup failed")
        return _ok(NO_STORE)
    if h is None or h != int(h) or not 0 <= h <= 23:
        return _ok("Pick a time below.", HOURS + [[("👀 See a sample", "brief:sample")]])
    try:
        if tz is None:
            return _ok(TZ_ASK, TZ_PICK + [[("👀 See a sample first", "brief:sample")]])
        await store.hset("sub:daily", str(chat), {"m": (int(h) * 60 - int(tz)) % 1440})  # stored in UTC
        b = alerts.build_brief(await coingecko.universe(), await store.hgetall(f"watch:{chat}"))
    except Exception:
        logging.exception("subscribe failed")
        return _ok(NO_STORE)
    head = f"✅ Daily brief at {int(h):02d}:00 your time. Change it:\nHere's today's:\n\n"
    kb = HOURS + [[("🌍 Change timezone", "go:tz")]]
    return _ok(head + b[0], b[1][:-1] + kb + b[1][-1:]) if b else _ok(head + "Not enough fresh data right now.", kb)


async def reply_unsubscribe(arg: str, chat: int):
    try:
        await store.hdel("sub:daily", str(chat))
    except Exception:
        return _ok(NO_STORE)
    return _ok("Daily brief off. Turn it on again with /subscribe.")


APP_URL = os.getenv("APP_URL", "https://stockgecko.vercel.app").rstrip("/")


async def reply_connect(arg: str, chat: int):
    if not await non_us(chat):
        return us_gate("go:connect")
    try:
        w = await store.get(f"wallet:{chat}")
        if w:
            a = w["pubkey"]
            return _ok(f"👛 Wallet linked: {a[:4]}…{a[-4:]}\nRead-only. You approve every trade in your wallet.",
                       [[("👛 My portfolio", "pf:me")], [("🧾 Recent trades", "go:log"), ("🔄 Change wallet", "disc:wallet")]])
        tok = secrets.token_urlsafe(9)  # short link; single use and gone after 10 minutes
        conn = {"chat": chat, "msg": f"StockGecko wallet link. Code {tok[:8]}. Signing is free and moves no funds."}
        kb = []
        try:  # one-tap: the wallet app opens, you approve, it sends you back here
            import deeplink
            conn["dpub"], conn["dsec"] = deeplink.new_keypair()
            kb.append([(deeplink.WALLETS[n][2], deeplink.connect_url(n, conn["dpub"], tok)) for n in ("phantom", "solflare")])
        except Exception:
            logging.warning("deeplink keys unavailable", exc_info=True)
        await store.set(f"conn:{tok}", conn, ttl=600)
    except Exception:
        logging.exception("connect failed")
        return _ok("Wallet link isn't available right now. Try again in a moment.")
    kb.append([("🌐 Other wallet or computer", f"{APP_URL}/connect.html?t={tok}")])
    return _ok("🔗 ‹b›Link your wallet once‹/b›\nTap your wallet. It opens, you approve, and it brings you back here. "
               "No funds move, and I never see your keys. Works for 10 minutes.", kb)


CHAT_HANDLERS = {"forget": reply_forget, "practice": reply_practice, "paper": reply_practice, "portfolio": reply_portfolio_chat, "log": reply_log, "buy": reply_buy, "trade": reply_buy, "connect": reply_connect, "subscribe": reply_subscribe, "unsubscribe": reply_unsubscribe, "watch": reply_watch, "target": reply_target, "alerts": reply_alerts,
                 "unwatch": reply_unwatch, "stop": reply_stop}


def take_amount(toks):
    """'50', '$50', '50 usd', '50 bucks' at the end -> (amount, remaining tokens)."""
    t = list(toks)
    if len(t) > 1 and t[-1].lower() in _UNITS:
        t.pop()
    v = _num(t[-1].lstrip("$")) if t else None
    return (v, t[:-1]) if v and v > 0 else (None, list(toks))


PRIVATE_ONLY = {"practice", "paper", "portfolio", "log", "buy", "trade", "connect", "forget"}
PRIVATE_MSG = "🔒 Wallets, buys and practice are personal, so they only work in a private chat with me."


def _private_btn():
    return [[("💬 Open a private chat", f"https://t.me/{BOT_USERNAME}")]] if BOT_USERNAME else []


async def run(name: str, arg: str, chat: int):
    """Normalize amounts, remember last_amount, offer 'Did you mean X?' before a handler runs."""
    arg = arg.replace("‹", "").replace("›", "")  # our formatting markers: never from user input
    if chat < 0 and name in PRIVATE_ONLY:  # negative ids are groups: they share one chat id
        return _ok(PRIVATE_MSG, _private_btn())
    if name in ("trade", "basket"):
        amt, rest = take_amount(arg.replace(",", " ").split())
        try:
            if amt:
                await store.hset(f"user:{chat}", "last_amount", amt)
            elif name == "trade" and rest:
                amt = (await store.hgetall(f"user:{chat}")).get("last_amount")
        except Exception:
            logging.warning("last_amount unavailable", exc_info=True)
        arg = " ".join(rest + ([f"{amt:g}"] if amt and rest else []))
    tok = arg.split()[0] if name in ("stock", "price", "quote", "why", "trade", "research") and arg.strip() else ""
    if tok and not await coingecko.find(tok):
        s = await coingecko.suggest(tok)
        if s:
            try:
                await store.set(f"pend:{chat}", {"cmd": name, "arg": arg.replace(tok, s, 1)}, ttl=600)
            except Exception:
                logging.warning("pending save failed", exc_info=True)
            return _ok(f"Did you mean {s}?", [[("Yes", f"yes:{s}"), ("No", f"no:{s}")]])
    r = await (CHAT_HANDLERS[name](arg, chat) if name in CHAT_HANDLERS else HANDLERS[name](arg))
    if not r[1] and any(w in r[0] for w in ERR_WORDS):
        r = _ok(r[0], [("↻ Retry", f"retry:{name}:{arg}"[:60])])
    return r


async def tick(chat: int, key: str) -> None:
    try:
        ck = (await store.hgetall(f"user:{chat}")).get("checklist") or {}
        if not ck.get(key):
            await store.hset(f"user:{chat}", "checklist", {**ck, key: True})
    except Exception:
        logging.warning("checklist tick failed", exc_info=True)


async def start_view(chat: int):
    u = {}
    try:
        u = await store.hgetall(f"user:{chat}")
        if not u.get("onboarded"):
            await store.hset(f"user:{chat}", "onboarded", True)
    except Exception:
        logging.warning("user state unavailable", exc_info=True)
    return "What do you want to do?", MENU


MENU = [[("🎮 Try with pretend $1,000", "go:prac")],
        [("📈 Top movers", "menu:top"), ("🔎 Look up a stock", "go:research")],
        [("💸 Buy (real money)", "go:trade"), ("🔔 Alerts & brief", "menu:alerts")],
        [("➕ More", "menu:more")]]
MORE = [[("⚖️ Token vs stock", "go:prem"), ("🧺 Baskets", "menu:baskets")],
        [("👛 Portfolio", "menu:portfolio"), ("🧾 Recent trades", "go:log")],
        [("🔗 Link a wallet (real money)", "menu:connect")],
        [("❓ Help", "help:more"), ("« Back", "menu:home")]]

WELCOME = ("‹b›Trade tokenized US stocks from Telegram.‹/b›\n"
           "Live prices from CoinGecko. Real tokenized NVDA, TSLA, AAPL and more on Solana.\n\n"
           "‹b›Start in 10 seconds:‹/b› tap 🎮 and buy with $1,000 of ‹i›pretend‹/i› money. No wallet, no risk.\n\n"
           "Or just type:\n• ‹i›how's NVDA?‹/i›\n• ‹i›top movers this week‹/i›\n• ‹i›buy $10 of TSLA‹/i›\n\n"
           "🔐 Real buys are approved in your own wallet. I never hold your funds or keys, and never ask for your seed phrase.")
WELCOME_BACK = "Welcome back 🦎 Ask me anything, like ‹i›how's NVDA?‹/i›, or pick below."


async def start_welcome(chat: int):
    """/start: banner caption + menu. Returning users get a one-liner."""
    try:
        back = bool((await store.hgetall(f"user:{chat}")).get("onboarded"))
    except Exception:
        back = False
    _, kb = await start_view(chat)
    return (WELCOME_BACK if back else WELCOME), kb


async def picker(title: str, pre: str, tail: str = ""):
    t = await _liquid_tickers(6)
    if not t:
        return "No liquid stocks to show right now. Try again soon.", []
    return title, [[(x, f"{pre}:{x}{tail}") for x in t[i:i + 3]] for i in range(0, len(t), 3)]


async def route(data: str, chat: int):
    """callback_data -> (text, buttons) to edit in place, or None if unknown (stale)."""
    k, _, rest = data.partition(":")
    if chat < 0 and (k in ("buy", "cfm", "amt", "tbuy", "tb", "pbuy", "pb", "ps", "psq", "prst", "pf", "disc")
                     or data in ("go:prac", "go:trade", "go:connect", "menu:connect", "menu:portfolio", "go:log")):
        return PRIVATE_MSG, _private_btn()
    if data.startswith("usy|"):  # confirmed outside the US: remember it, then continue where they were going
        try:
            await store.set(f"nonus:{chat}", {"ts": int(time.time())})
        except Exception:
            return NO_STORE, NAV
        return await route(data[4:], chat)
    if data == "usn":
        return US_NO, [[("🎮 Practice", "go:prac"), ("🏠 Menu", "menu:home")]]
    if (k in REAL_KEYS or data in REAL_DATA) and not await non_us(chat):
        return us_gate(data)[:2]
    if data == "menu:home":
        return await start_view(chat)
    if data == "menu:more":
        return "More:", MORE
    if data == "help:more":
        return HELP_MORE, []
    if data in TEXTS and data != "menu:portfolio":
        return TEXTS[data], NAV
    if data in ("menu:stock", "go:research"):
        out = await picker("Pick a stock to research.", "rsc")
    elif data == "go:trade":
        out = await picker("💸 ‹b›Buy (real money)‹/b›: pays with USDC from your linked wallet, plus about 0.003 SOL "
                           "for network fees. Pick a stock.\n"
                           "Want to try first? Use 🎮 Practice.", "buy", ":10")
        out = out[0], out[1] + [[("🎮 Practice first", "go:prac")]]
    else:
        if k == "top" or data == "menu:top":
            r = await reply_top(rest if k == "top" else "24h")
        elif k == "stk" and rest:
            await tick(chat, "lookup")
            sym, _, fl = rest.partition(":")
            r = await reply_stock(sym, fresh=(fl == "r"))
        elif k == "why" and rest:
            r = await reply_why(rest)
        elif data == "go:prac":
            r = await reply_practice("", chat)
        elif k == "pbuy":
            r = await (practice_amounts(rest) if rest else reply_practice("buy", chat))
        elif k == "pb" and rest.count(":") == 1:
            t_, a_ = rest.split(":")
            r = await reply_practice(f"buy {t_} {a_}", chat)
        elif k == "psq" and rest:
            r = _ok(f"🎮 How much of your practice {rest} to sell?",
                    [[("25%", f"ps:{rest}:25"), ("50%", f"ps:{rest}:50"), ("All", f"ps:{rest}:100")], [("🎮 My practice", "go:prac")]])
        elif k == "ps" and rest:
            t_, _, pc_ = rest.partition(":")
            r = await reply_practice(f"sell {t_} {pc_ or 100}", chat)
        elif data == "prst":
            r = _ok("🎮 Reset practice? Your pretend positions are cleared and cash goes back to $1,000.",
                    [[("Yes, reset", "prst:y"), ("Cancel", "go:prac")]])
        elif data == "prst:y":
            r = await reply_practice("reset", chat)
        elif k == "rsc":
            r = await reply_research(rest)
        elif k == "rst" and rest.count(":") == 2:
            t_, d_, l_ = rest.split(":")
            r = await reply_target(f"{t_} {l_} {'above' if d_ == 'a' else 'below'}", chat)
        elif k == "wat":
            r = await reply_watch(rest, chat)
        elif data in ("menu:alerts", "go:track"):
            r = await reply_alerts("", chat)
        elif data == "go:watch":
            out = await picker("Pick a stock to watch.", "wat")
            return out[0], out[1] + [NAV]
        elif data == "go:sub":
            tz = (await store.hgetall(f"user:{chat}")).get("tz")
            if tz is None:
                return TZ_ASK, TZ_PICK + [[("👀 See a sample first", "brief:sample")]] + NAV
            return ("☀️ Daily brief: top movers and your watchlist, once a day. Pick a time (your local time).",
                    HOURS + [[("👀 See a sample", "brief:sample"), ("🌍 Change timezone", "go:tz")]] + NAV)
        elif data in ("menu:connect", "go:connect"):
            r = await reply_connect("", chat)
        elif data == "go:log":
            r = await reply_log("", chat)
        elif data == "disc:wallet":
            await store.delete(f"wallet:{chat}")
            r = await reply_connect("", chat)
        elif data in ("pf:me", "menu:portfolio"):
            r = await reply_portfolio_chat("", chat)
        elif data == "go:tz":
            return TZ_ASK, TZ_PICK + NAV
        elif k == "tz" and rest.lstrip("-").isdigit():
            await store.hset(f"user:{chat}", "tz", int(rest))
            return "Got it. What time do you want your daily brief? (your local time)", HOURS + NAV
        elif k == "sub" and rest.isdigit():
            r = await reply_subscribe(rest, chat)
        elif data == "unsub:daily":
            return (await reply_unsubscribe("", chat))[0], NAV
        elif k == "mute" and rest:
            await store.set(f"cd:{chat}:{rest}", 1, ttl=6 * 3600)
            return f"🔕 {rest} muted for 6h.", NAV
        elif data == "go:prem":
            r = await reply_premium("", chat)
        elif k == "prm" and rest:
            r = await reply_premium(rest, chat)
        elif k == "pa" and rest.count(":") == 1:
            t_, pc_ = rest.split(":")
            pc_ = _num(pc_)
            if not pc_ or not await coingecko.exact(t_):
                return None
            await alerts.add_prem(chat, t_, pc_)
            card = (await reply_premium(t_, chat))[0]
            return (f"🔔 ‹b›Alert set:‹/b› I'll message you when the {t_} token is {pc_:g}% or more above or below the real "
                    f"stock (checked every 5 min, max once per 6h).\n\n" + card,
                    [[("📋 My alerts", "menu:alerts"), ("⚖️ All premiums", "go:prem")]])
        elif k == "unpq" and rest:
            return (f"Remove the premium alert on {rest}?", [[("🗑 Yes, remove", f"unp:{rest}"), ("Keep it", "menu:alerts")]])
        elif k == "unp" and rest:
            await alerts.remove(chat, rest, ("prem",))
            return f"Removed the premium alert on {rest}.", [[("📋 My alerts", "menu:alerts")]] + NAV
        elif k in ("unwq", "untq") and rest:
            what = "move watch" if k == "unwq" else "price target"
            return (f"Remove the {what} on {rest}?", [[("🗑 Yes, remove", f"{k[:3]}:{rest}"), ("Keep it", "menu:alerts")]])
        elif k == "pbk" and rest.count(":") == 1:
            legs, _, each = rest.partition(":")
            done_, errs = [], []
            for t_ in legs.split(",")[:5]:
                res = await paper.buy(chat, t_, _num(each) or 0)
                (errs if "error" in res else done_).append(t_ if "error" not in res else f"{t_}: {res['error']}")
            msg = (f"🎮 Practice basket filled: ${each} each of {', '.join(done_)}." if done_ else "🎮 No practice fills.")
            return msg + ("\n" + "\n".join(errs) if errs else ""), [[("🎮 My practice", "go:prac")]]
        elif data == "brief:sample":
            b = alerts.build_brief(await coingecko.universe(), await store.hgetall(f"watch:{chat}"))
            return (("👀 ‹b›Sample‹/b› of today's brief:\n\n" + b[0]) if b else "Not enough fresh data for a sample right now."), \
                [[("☀️ Get it daily", "go:sub")]]
        elif k in ("unw", "unt") and rest:
            await alerts.remove(chat, rest, ("watch",) if k == "unw" else ("target",))
            return (f"Removed the {'move watch' if k == 'unw' else 'price target'} on {rest}.",
                    [[("📋 My alerts", "menu:alerts")]] + NAV)
        elif k == "cmp" and rest.startswith("top:"):
            tp = await tools.top_stocks(rest[4:], 2, "gainers")
            if "error" in tp or len(tp.get("stocks", [])) < 2:
                return None
            r = await reply_compare(tp["stocks"][0]["ticker"], tp["stocks"][1]["ticker"])
        elif k == "cmp" and ":" in rest:
            r = await reply_compare(*rest.split(":", 1))
        elif k == "cmp" and rest:
            out = await picker(f"Compare {rest} with:", f"cmp:{rest}")
            out = out[0], [r_ for r_ in ([b for b in row if not b[1].endswith(":" + rest)] for row in out[1]) if r_]
            return out[0], out[1] + [NAV]
        elif k == "buy" and rest:
            t, _, amt = rest.partition(":")
            r = await reply_buy(f"{t} {amt}", chat)
        elif k == "tbuy" and rest:
            return f"How much should I prepare when {rest} hits your target?", [[(f"${a}", f"tb:{rest}:{a}") for a in (5, 10, 25)], NAV[0]]
        elif k == "tb" and rest.count(":") == 1:
            t, _, a = rest.partition(":")
            a = _num(a)
            if not a or not 0 < a <= 250:
                return None
            ok = await alerts.set_target_buy(chat, t, a)
            return (f"✅ When {t} hits your target I'll prepare a ${a:g} buy. You still confirm and approve it in your wallet."
                    if ok else "Set a target first: /target " + t + " above LEVEL"), [[("📋 My alerts", "menu:alerts")]]
        elif k == "amt" and rest:
            await store.set(f"amt:{chat}", rest, ttl=600)
            return f"How much USD of {rest}? Send a number, like 15.", [[("✖ Cancel", "menu:home")]]
        elif k == "cfm" and rest:
            r = await reply_confirm(rest, chat)
            if r is None:
                return None
        elif data == "menu:baskets":
            r = await reply_basket("")
        elif k == "retry":
            n, _, a = rest.partition(":")
            if n not in HANDLERS and n not in CHAT_HANDLERS:
                return None
            r = await run(n, a, chat)
        elif k == "no":
            return "No problem. Send the exact ticker, like /stock NVDA.", NAV
        elif k == "yes":
            p = await store.get(f"pend:{chat}")
            if not p or rest not in p["arg"].split():
                return None
            r = await run(p["cmd"], p["arg"], chat)
            if p["cmd"] == "stock":
                await tick(chat, "lookup")
        else:
            return None
        out = r[0], r[1]
    has_menu = any(isinstance(b, (list, tuple)) and any(isinstance(x, tuple) and x[1] == "menu:home" for x in (b if isinstance(b, list) else [b]))
                   for b in out[1])
    return out[0], out[1] + ([] if has_menu else [NAV])


async def set_commands(bot) -> None:
    from aiogram.types import BotCommand
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in BOT_COMMANDS])
    try:
        await bot.set_my_short_description("Trade tokenized US stocks on Solana from Telegram. Practice free with pretend $1,000. "
                                           "Token prices: CoinGecko. Stock prices: Finnhub.")
        await bot.set_my_description("Trade tokenized US stocks from Telegram.\n\n"
                                     "🎮 Practice with $1,000 of pretend money: no wallet, no risk\n"
                                     "🧠 Ask anything: \"how's NVDA?\", \"top movers this week\"\n"
                                     "🔔 Price alerts and a daily brief\n"
                                     "💸 Real buys of NVDA, TSLA, AAPL and more on Solana, approved in your own wallet\n\n"
                                     "⚖️ Token vs real stock: premiums and discounts\n\n"
                                     "🔐 I never hold your funds or keys. Token prices: CoinGecko API. Stock prices: Finnhub.")
    except Exception:
        logging.warning("bot description not set", exc_info=True)


_PERIOD_WORDS = (("month", "30d"), ("30d", "30d"), ("week", "7d"), ("7d", "7d"))


COMMON_WORDS = {"pm", "am", "ma", "hd", "c", "u", "k", "now", "app", "hi", "hey", "hello", "ok", "okay", "yes", "no", "all", "are", "fun", "love", "go", "help",
                "menu", "thanks", "thank", "cool", "nice", "good", "bad", "wow", "lol", "what", "why", "how", "when",
                "who", "buy", "sell", "top", "news", "hold", "cash", "free", "money", "big", "hot", "new", "best"}


async def fast_route(text: str):
    """Obvious data questions skip the LLM entirely: (command, arg) or None."""
    t = text.strip().lower().replace("\u2019", "'").replace("\u2018", "'").rstrip("?!. ")  # phones type curly apostrophes
    if not t or len(t.split()) > 6:
        return None
    if t.split()[0] == "top" and len(t.split()) <= 4:
        return "top", next((p for w, p in _PERIOD_WORDS if w in t), "24h")
    bare = re.match(r"^(\$)?([a-z]{1,6})$", t)
    if bare:  # one word: only an exact ticker, and never a common word unless written as $TICKER
        if not bare.group(1) and (bare.group(2) in COMMON_WORDS or len(bare.group(2)) < 2):
            return None
        s = await coingecko.exact(bare.group(2))
        return ("stock", s["ticker"]) if s else None
    m = (re.match(r"^(?:how'?s|hows|price of|price|what'?s|whats|check)\s+\$?([a-z0-9.]{1,12})$", t)
         or re.match(r"^\$?([a-z0-9.]{1,12})\s+price$", t))
    if m:
        sym = m.group(1).upper()
        hits = [s for s in await coingecko.universe() if s["ticker"] == sym or s["ticker"].startswith(sym) and len(sym) >= 3]
        hits.sort(key=lambda s: (s["ticker"] != sym, -(s["market_cap_usd"] or 0)))  # exact ticker first
        return ("stock", hits[0]["ticker"]) if hits else None
    m = re.match(r"^(?:watch|follow)\s+\$?([a-z]{1,6})(?:\s+-?(\d+(?:\.\d+)?)%?)?$", t)
    if m and await coingecko.find(m.group(1)):
        return "watch", f"{m.group(1).upper()} {m.group(2) or ''}".strip()
    m = re.match(r"^basket\s+(.+)$", t)
    if m:
        return "basket", m.group(1)
    words = t.replace(",", " ").split()
    if len(words) >= 2:  # "nvda tsla aapl 30" -> a basket
        known = {u["ticker"].upper() for u in await coingecko.universe()}
        names = words[:-1] if _num(words[-1].lstrip("$")) is not None else words
        if len(names) >= 2 and all(w.lstrip("$").upper() in known for w in names):
            return "basket", " ".join(words)
    m = re.match(r"^(?:practice|paper)(?: (buy|sell))? ?\$?([a-z0-9.]{0,12}) ?\$?(\d+(?:\.\d+)?)?$", t)
    if m:
        return "practice", " ".join(x for x in m.groups() if x)
    if t.startswith("buy "):
        toks = [x.lstrip("$") for x in t[4:].replace("of ", " ").split()]
        sym = next((x for x in toks if x.isalpha() and len(x) <= 6), None)
        amt = next((x for x in toks if _num(x) is not None), None)
        if sym and await coingecko.exact(sym):
            return "buy", f"{sym.upper()} {amt or ''}".strip()
    m = (re.match(r"^(?:research|analy[sz]e|study|deep dive(?: on)?|tell me about|should i buy|is) \$?([a-z0-9.]{1,12})(?: a good buy| worth it| worth buying)?$", t)
         or re.match(r"^why is \$?([a-z0-9.]{1,12}) (?:moving|up|down|dropping|pumping|dumping)(?: today)?$", t))
    if m and await coingecko.exact(m.group(1)):
        return "research", m.group(1).upper()
    m = re.match(r"^why is \$?([a-z0-9.]{1,12}) (?:moving|up|down|dropping|pumping|dumping)(?: today)?$", t)
    if m and await coingecko.find(m.group(1)):
        return "why", m.group(1).upper()
    return None


async def handle_plain_text(user_id: int, text: str) -> tuple[str, list, bytes | None]:
    """Same path as the Telegram text handler, without sending. Never returns empty text."""
    raw = (text or "").replace("‹", "").replace("›", "").strip()
    text = raw
    if _num(raw.lstrip("$")) is not None:  # answer to "How much USD?"
        try:
            pending = await store.get(f"amt:{user_id}")
            if pending:
                await store.delete(f"amt:{user_id}")
                msg, buttons, _, photo = await reply_buy(f"{pending} {raw}", user_id)
                return msg, buttons or [], photo
        except Exception:
            logging.warning("amount reply failed", exc_info=True)
    if re.fullmatch(r"(hi+|hey+|hello+|yo|gm|sup|start|menu|help|what can you do\??|what do you do\??)[!.?]*", raw.lower()):
        return ("Hi 🦎 I'm StockGecko. Try ‹b›🎮 Practice‹/b› with $1,000 of pretend money, or ask me something like "
                "‹i›how's NVDA?‹/i› or ‹i›top movers this week‹/i›."), MENU, None
    if tools.is_solana_address(raw):
        msg, buttons, _, photo = await reply_portfolio(raw)
        return (msg or ERR), buttons or [], photo
    try:
        fast = await fast_route(raw)
    except Exception:
        fast = None
    if fast:
        msg, buttons, _, photo = await run(fast[0], fast[1], user_id)
        return (msg or ERR), buttons or [], photo
    import agent
    photo = None
    try:
        reply, buttons, photo = await asyncio.wait_for(agent.ask(user_id, text), 50)
    except Exception:
        logging.exception("agent path raised")
        reply, buttons, photo = agent.FAIL, [], None
    if not (reply or "").strip():
        logging.warning("empty agent reply for %r", (text or "")[:80])
        reply = agent.FAIL
    logging.info("handle_plain_text reply_len=%s buttons=%s photo=%s",
                 len(reply), len(buttons or []), 0 if not photo else len(photo))
    return reply, buttons or [], photo




def build_dispatcher():
    """Build the Bot and Dispatcher with all handlers. Used by polling and the webhook."""
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.filters import Command, CommandObject
    from aiogram.types import (BufferedInputFile, ErrorEvent, InlineKeyboardButton,
                               InlineKeyboardMarkup, KeyboardButton, LinkPreviewOptions,
                               CallbackQuery, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (see .env.example)")
    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    nopreview = LinkPreviewOptions(is_disabled=True)

    async def send(m: Message, text: str, buttons=None, reply=None, photo=None, ph=None):
        if not (text or "").strip():
            logging.warning("send() got empty text; using fallback")
            text, buttons, reply = ERR, None, None
        if len(text) > 3800:  # Telegram's limit is 4096 after formatting
            text = text[:3800].rsplit("\n", 1)[0] + "\n…"
        if reply:
            kb = ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text=label)] for label in reply],
                resize_keyboard=True,
            )
        elif buttons:
            kb = kbd(buttons)
        else:
            kb = None
        logging.info("outgoing reply len=%s buttons=%s reply_kb=%s photo=%s",
                     len(text), len(buttons or []), len(reply or []),
                     0 if not photo else len(photo))
        done = False
        if ph is not None:
            try:
                if photo or reply:  # can't edit into a photo or reply keyboard
                    await ph.delete()
                else:
                    await ph.edit_text(fmt(text), reply_markup=kb, link_preview_options=nopreview)
                    done = True
            except Exception:
                logging.warning("placeholder edit failed", exc_info=True)
        if not done:
            try:
                await m.answer(fmt(text), reply_markup=kb, link_preview_options=nopreview)
            except Exception:
                logging.exception("send failed (len=%s)", len(text or ""))
                try:  # formatting problem: send the same words as plain text
                    plain = re.sub(r"‹/?(b|i|pre)›", "", text)
                    await m.answer(plain, reply_markup=kb, parse_mode=None, link_preview_options=nopreview)
                except Exception:
                    await m.answer(fmt(ERR), link_preview_options=nopreview)
        if photo:
            try:
                await m.answer_photo(
                    BufferedInputFile(photo, filename="xstocks-portfolio.png"),
                    caption=fmt(f"🦎 Made with @{BOT_USERNAME}"),
                )
            except Exception:
                logging.exception("send_photo failed")

    async def typing(m: Message):
        try:
            await m.bot.send_chat_action(m.chat.id, "typing")
        except Exception:
            logging.warning("typing action failed", exc_info=True)

    async def slow(m: Message, coro):
        """Run coro; if it takes >1s show 'Checking CoinGecko…' to edit into the answer later."""
        task = asyncio.ensure_future(coro)
        done, _ = await asyncio.wait({task}, timeout=1.0)
        ph = None if done else await m.answer(fmt(PH))
        return await task, ph

    async def clear_old_keyboard(m: Message):
        """Older versions left a persistent reply keyboard on screen; remove it once per chat, not on every /start."""
        try:
            if await store._cmd("SET", f"kbclr:{m.chat.id}", "1", "NX") != "OK":
                return
        except Exception:
            return
        try:
            x = await m.answer("🦎", reply_markup=ReplyKeyboardRemove())
            await x.delete()
        except Exception:
            logging.warning("keyboard clear failed", exc_info=True)

    @dp.message(Command("start", ignore_case=True))
    async def _start(m: Message):
        await clear_old_keyboard(m)
        text, kb = await start_welcome(m.chat.id)
        # the banner lives on the "What can this bot do?" screen (BotFather picture); /start stays text so taps edit cleanly
        await m.answer(fmt(text), reply_markup=kbd(kb), link_preview_options=nopreview)

    @dp.message(Command("help", ignore_case=True))
    async def _help(m: Message):
        await m.answer(fmt(HELP_CORE), reply_markup=kbd([[("More", "help:more")]]), link_preview_options=nopreview)

    @dp.callback_query()
    async def _cb(q: CallbackQuery):
        try:
            await q.answer()
        except Exception:
            logging.warning("callback answer failed", exc_info=True)
        msg = q.message
        chat = msg.chat.id if msg else q.from_user.id
        out = None
        if q.data in ("prc", "pf:card"):  # answers with a picture, so it can't edit the message in place
            try:
                res = await (reply_practice("card", chat) if q.data == "prc" else reply_portfolio_chat("", chat))
                await q.bot.send_message(chat, fmt(res[0]), reply_markup=kbd(res[1]), link_preview_options=nopreview)
                if res[3]:
                    await q.bot.send_photo(chat, BufferedInputFile(res[3], filename="stockgecko-card.png"),
                                           caption=fmt(f"🦎 Made with @{BOT_USERNAME}"))
            except Exception:
                logging.exception("card callback failed")
                await q.bot.send_message(chat, fmt(ERR))
            return
        try:  # the same button tapped twice in a row runs once
            mid = getattr(msg, "message_id", 0)
            if await store._cmd("SET", f"cb:{chat}:{mid}:{(q.data or '')[:60]}", "1", "NX", "EX", 4) != "OK":
                return
        except Exception:
            pass
        try:
            data = q.data or ""
            new = data.endswith(":n")  # ":n" = open as a new message so the list stays on screen
            task = asyncio.ensure_future(route(data[:-2] if new else data, chat))
            photo = bool(getattr(msg, "photo", None))
            done, _ = await asyncio.wait({task}, timeout=1.0)
            if not done and not new and hasattr(msg, "edit_text"):
                try:  # placeholder only; an old message that can't be edited must not abort the action
                    await (msg.edit_caption(caption=fmt(PH)) if photo else msg.edit_text(fmt(PH)))
                except TelegramBadRequest:
                    pass
            out = await task
            if out is None:
                raise LookupError(q.data)
            if not hasattr(msg, "edit_text"):  # messages older than 48h arrive as inaccessible: answer with a new one
                await q.bot.send_message(chat, fmt(out[0]), reply_markup=kbd(out[1]), link_preview_options=nopreview)
                return
            body = fmt(out[0])
            if new or (photo and len(body) > 1000):  # captions hold 1024 chars; longer screens get a new message
                await msg.answer(body, reply_markup=kbd(out[1]), link_preview_options=nopreview)
            elif photo:
                await msg.edit_caption(caption=body, reply_markup=kbd(out[1]))
            else:
                await msg.edit_text(body, reply_markup=kbd(out[1]), link_preview_options=nopreview)
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                logging.warning("callback edit failed: %s", e)
                done_out = out
                if done_out:  # the action already ran (e.g. a very old message): show its result, don't say "expired"
                    await q.bot.send_message(chat, fmt(done_out[0]), reply_markup=kbd(done_out[1]), link_preview_options=nopreview)
                else:
                    await q.bot.send_message(chat, fmt(EXPIRED))
        except Exception:
            logging.info("stale or failed callback %r", q.data, exc_info=True)
            await q.bot.send_message(chat, fmt(EXPIRED))

    def mk(name):
        async def h(m: Message, command: CommandObject):
            asyncio.ensure_future(typing(m))
            try:
                (text, buttons, reply, photo), ph = await slow(m, run(name, command.args or "", m.chat.id))
            except Exception:
                logging.exception("handler %s failed", name)
                text, buttons, reply, photo, ph = ERR, [("↻ Retry", f"retry:{name}:{command.args or ''}"[:60])], None, None, None
            await send(m, text, buttons, reply, photo, ph)
            if name == "stock" and command.args:
                await tick(m.chat.id, "lookup")
        return h

    for n in (*HANDLERS, *CHAT_HANDLERS):
        dp.message.register(mk(n), Command(n, ignore_case=True))

    @dp.message()
    async def _text(m: Message):
        if not m.text:
            return
        if m.text.startswith("/"):
            cmd = m.text.split()[0].split("@")[0]
            await m.answer(fmt(f"I don't know {cmd}. Send /help to see what I can do, or just ask in plain words."),
                           reply_markup=kbd([[("❓ Help", "help:more"), ("🏠 Menu", "menu:home")]]))
            return
        asyncio.ensure_future(typing(m))
        who = m.chat.id if m.chat.id < 0 else m.from_user.id  # groups share one id, so group rules apply
        (text, buttons, photo), ph = await slow(m, handle_plain_text(who, m.text[:4000]))
        await send(m, text, buttons, photo=photo, ph=ph)

    @dp.errors()
    async def _err(event: ErrorEvent):
        logging.exception("handler error", exc_info=event.exception)
        msg = event.update.message
        if msg:
            await msg.answer(fmt(ERR))
        return True

    return bot, dp


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    bot, dp = build_dispatcher()
    me = await bot.get_me()
    logging.info("polling as @%s", me.username)
    await set_commands(bot)
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    asyncio.run(main())
