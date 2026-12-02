"""StockGecko Telegram bot (aiogram 3, long polling). The bot never holds keys or signs."""
import asyncio
import logging
import os

import card
import coingecko  # loads .env
import tools

FOOT = "Data: CoinGecko (coingecko.com)"
NFA = "Not financial advice."
ERR = "Something went wrong fetching data. Try again in a moment."

EXAMPLES = (
    "Why is NVDA moving today?",
    "Build me a $100 mix of NVDA, AAPL, TSLA",
    "Top gainers this week",
)

START = (
    "Your tokenized stock desk, inside Telegram.\n\n"
    "Ask about any stock in plain words. StockGecko researches it with live "
    "CoinGecko data, prepares a ready-to-sign trade, and you sign it in your own wallet.\n\n"
    "Ask → Research → Prepare → Sign in your wallet\n\n"
    "Tap a question, or type your own:\n\n"
    + "\n".join(EXAMPLES)
    + "\n\nCommands are in /help.\n\n"
    "This desk never holds funds or signs for you."
)

HELP = (
    "Your tokenized stock desk, inside Telegram.\n\n"
    "Ask → Research → Prepare → Sign in your wallet\n\n"
    "Ask in plain words, or use a command:\n\n"
    "/top [24h|7d|30d] — top movers\n"
    "/stock TICKER — price, changes, market cap, volume\n"
    "/why TICKER — stock-specific or sector-wide\n"
    "/basket T1 T2 T3 [usd] — a mix, with swap links\n"
    "/trade TICKER [usd] — a ready-to-sign Jupiter or Phantom link\n""/portfolio ADDRESS — tokenized-stock holdings in a wallet (read-only)\n\n"
    "Try asking:\n"
    + "\n".join(EXAMPLES)
    + "\n\nYou always sign in your own wallet. This desk never holds funds or signs for you."
)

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
    "Commands: /top, /stock, /why, /basket, /trade, /portfolio\n\n"
    "This bot never holds funds or signs for you. Not financial advice."
)

BOT_COMMANDS = [
    ("start", "Open your tokenized stock desk"),
    ("help", "How this desk works"),
    ("top", "Top tokenized stock movers"),
    ("stock", "Research one stock"),
    ("why", "Stock-specific or sector-wide?"),
    ("basket", "Build a mix with swap links"),
    ("trade", "Get a ready-to-sign swap link"),
    ("portfolio", "Read tokenized stocks in a wallet"),
]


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


def _num(tok: str):
    try:
        return float(tok)
    except ValueError:
        return None


def _foot(*extras: str) -> str:
    lines = [FOOT]
    note = coingecko.stale_note()
    if note:
        lines.append(note)
    lines.extend(extras)
    return "\n\n" + "\n".join(lines)


HINT_BASKET = "Change it: /basket NVDA AAPL TSLA 100"
HINT_STOCK = "Or type /stock TICKER, e.g. /stock NVDA."
HINT_TRADE = "Or type /trade TICKER [usd], e.g. /trade TSLA 50."


async def _liquid_tickers(n: int) -> list[str]:
    r = await tools.ideas("7d", n)
    if "error" in r:
        return []
    return [i["ticker"] for i in r.get("ideas") or []]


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
    return _ok("\n".join(lines) + _foot())


async def reply_stock(arg: str = ""):
    if not arg.strip():
        tickers = await _liquid_tickers(5)
        if not tickers:
            return _ok("No liquid stocks to show right now. Try /stock NVDA.")
        return _ok("Pick a stock to research.\n" + HINT_STOCK,
                   reply=[f"/stock {t}" for t in tickers])
    s = await tools.lookup_stock(arg.split()[0])
    if "error" in s:
        return _ok(s["error"])
    text = (f"{s['ticker']} ({s['name']})\nPrice: {usd(s['price_usd'])}\n"
            f"24h: {pct(s['change_24h_pct'])}   7d: {pct(s['change_7d_pct'])}   30d: {pct(s['change_30d_pct'])}\n"
            f"Market cap: {big(s['market_cap_usd'])}\nVolume 24h: {big(s['volume_24h_usd'])}\n"
            f"{s['coingecko_url']}" + _foot())
    t = await tools.trade_link(s["ticker"])
    return _ok(text, t.get("buttons", []))


async def reply_why(arg: str = ""):
    if not arg.strip():
        return _ok("Usage: /why TICKER (e.g. /why NVDA)")
    w = await tools.why(arg.split()[0])
    if "error" in w:
        return _ok(w["error"])
    return _ok(
        f"{w['ticker']} 24h: {pct(w['change_24h_pct'])}\n"
        f"Universe average 24h: {pct(w['universe_avg_24h_pct'])} ({w['universe_size']} stocks)\n"
        f"Verdict: {w['verdict']}\n({w['rule']})" + _foot()
    )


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
    b = await tools.build_basket(toks, None, amount)
    if "error" in b:
        return _ok(b["error"])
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
    text = "\n".join(lines)
    if default:
        text += "\n" + HINT_BASKET
    return _ok(text + _foot(NFA), b["buttons"])


async def reply_trade(arg: str = ""):
    toks = arg.replace(",", " ").split()
    if not toks:
        tickers = await _liquid_tickers(5)
        if not tickers:
            return _ok("No liquid stocks to show right now. Try /trade TSLA 50.")
        return _ok("Pick a stock to trade.\n" + HINT_TRADE,
                   reply=[f"/trade {t} 50" for t in tickers])
    amount = _num(toks[1]) if len(toks) > 1 else None
    t = await tools.trade_link(toks[0], amount)
    if "error" in t:
        return _ok(t["error"])
    lines = [f"Trade {t['ticker']} (CoinGecko price {usd(t['price_usd'])})"]
    j = t.get("jupiter")
    if j:
        if "error" in j:
            lines.append(j["error"])
        else:
            lines.append(f"Jupiter quote for {usd(t['amount_usd'])}: {usd(j['jupiter_price_usd'])} per token "
                         f"({pct(j['price_gap_pct'])} vs CoinGecko)")
            if j.get("warning"):
                lines.append("WARNING: " + j["warning"])
    lines.append("Swap happens in your own wallet; this bot never signs.")
    return _ok("\n".join(lines) + _foot(NFA), t["buttons"])


def _fmt_units(v) -> str:
    if v is None:
        return "n/a"
    if abs(v) >= 100:
        return f"{v:,.2f}"
    if abs(v) >= 1:
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return f"{v:.6g}"


async def reply_portfolio(arg: str = ""):
    addr = (arg or "").strip().split()[0] if (arg or "").strip() else ""
    if not addr:
        return _ok("Usage: /portfolio <solana_address>\nOr just paste a Solana wallet address.")
    r = await tools.portfolio(addr)
    if "error" in r:
        usage = r.get("usage")
        return _ok(r["error"] + (f"\n{usage}" if usage else ""))
    holdings = r.get("holdings") or []
    ignored = r.get("ignored_non_stock") or 0
    if not holdings:
        lines = ["No tokenized stocks in this wallet."]
        if ignored:
            lines.append(f"Ignored {ignored} other token{'s' if ignored != 1 else ''} (not in the tokenized-stock universe).")
        lines.append("Balances: Solana mainnet. Values: CoinGecko.")
        return _ok("\n".join(lines) + _foot())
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
    if ignored:
        lines.append(f"Ignored {ignored} other token{'s' if ignored != 1 else ''} (not in the tokenized-stock universe).")
    photo = card.render_portfolio_card(r)
    return _ok("\n".join(lines) + _foot(), photo=photo)


HANDLERS = {"top": reply_top, "stock": reply_stock, "why": reply_why,
            "basket": reply_basket, "trade": reply_trade, "portfolio": reply_portfolio}


async def handle_plain_text(user_id: int, text: str) -> tuple[str, list, bytes | None]:
    """Same path as the Telegram text handler, without sending. Never returns empty text."""
    raw = (text or "").strip()
    if tools.is_solana_address(raw):
        msg, buttons, _, photo = await reply_portfolio(raw)
        return (msg or ERR), buttons or [], photo
    import agent
    photo = None
    try:
        reply, buttons, photo = await agent.ask(user_id, text)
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
    from aiogram.filters import Command, CommandObject
    from aiogram.types import (BufferedInputFile, ErrorEvent, InlineKeyboardButton,
                               InlineKeyboardMarkup, KeyboardButton, LinkPreviewOptions,
                               Message, ReplyKeyboardMarkup)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (see .env.example)")
    bot, dp = Bot(token), Dispatcher()
    nopreview = LinkPreviewOptions(is_disabled=True)

    async def send(m: Message, text: str, buttons=None, reply=None, photo=None):
        if not (text or "").strip():
            logging.warning("send() got empty text; using fallback")
            text, buttons, reply = ERR, None, None
        if reply:
            kb = ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text=label)] for label in reply],
                resize_keyboard=True,
            )
        elif buttons:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text=l, url=u)] for l, u in buttons]
            )
        else:
            kb = None
        logging.info("outgoing reply len=%s buttons=%s reply_kb=%s photo=%s",
                     len(text), len(buttons or []), len(reply or []),
                     0 if not photo else len(photo))
        try:
            await m.answer(text, reply_markup=kb, link_preview_options=nopreview)
        except Exception:
            logging.exception("send failed (len=%s)", len(text or ""))
            await m.answer(ERR, link_preview_options=nopreview)
        if photo:
            try:
                await m.answer_photo(
                    BufferedInputFile(photo, filename="xstocks-portfolio.png"),
                    caption="My xStocks • 24h",
                )
            except Exception:
                logging.exception("send_photo failed")

    example_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=q)] for q in EXAMPLES],
        resize_keyboard=True,
        input_field_placeholder="Ask about a tokenized stock…",
    )

    @dp.message(Command("start"))
    async def _start(m: Message):
        await m.answer(START, reply_markup=example_kb, link_preview_options=nopreview)

    @dp.message(Command("help"))
    async def _help(m: Message):
        await m.answer(HELP, reply_markup=example_kb, link_preview_options=nopreview)

    def mk(name):
        async def h(m: Message, command: CommandObject):
            try:
                await m.bot.send_chat_action(m.chat.id, "typing")
            except Exception:
                logging.warning("typing action failed", exc_info=True)
            text, buttons, reply, photo = await HANDLERS[name](command.args or "")
            await send(m, text, buttons, reply, photo)
        return h

    for n in HANDLERS:
        dp.message.register(mk(n), Command(n))

    @dp.message()
    async def _text(m: Message):
        if not m.text or m.text.startswith("/"):
            logging.info("text handler skip: %r", (m.text or "")[:80])
            return
        try:
            await m.bot.send_chat_action(m.chat.id, "typing")
        except Exception:
            logging.warning("typing action failed", exc_info=True)
        text, buttons, photo = await handle_plain_text(m.from_user.id, m.text)
        await send(m, text, buttons, photo=photo)

    @dp.errors()
    async def _err(event: ErrorEvent):
        logging.exception("handler error", exc_info=event.exception)
        msg = event.update.message
        if msg:
            await msg.answer(ERR)
        return True

    return bot, dp


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    bot, dp = build_dispatcher()
    me = await bot.get_me()
    logging.info("polling as @%s", me.username)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
