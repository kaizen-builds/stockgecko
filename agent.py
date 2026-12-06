"""Natural-language layer. Serv (OpenAI-compatible, via httpx) if SERV_API_KEY is set,
else Anthropic if ANTHROPIC_API_KEY is set, else a pointer to the slash commands."""
import asyncio
import contextvars
import json
import logging
import os
import re

import httpx

import coingecko as _cg  # loads .env
import card
import store
from tools import TOOL_SCHEMAS, run_tool

SYSTEM = """You are StockGecko, a tokenized stock desk inside Telegram.

Rules:
- Every number (price, percent, market cap, volume, counts) must come from a tool result in the current turn. Never invent or recall prices or counts.
- If a tool returns an error, say so plainly.
- Reason over the tool data in your own words. Compare momentum vs liquidity, use why when a move may be stock-specific vs sector-wide, and flag risks that appear in the numbers (for example a large 30d drawdown). Keep that reasoning brief. Still use only tool numbers.
- Format replies as short lines, one item per line. No long paragraphs and no numbered list of mixed points.
- Buy buttons are attached automatically; you never move funds or hold keys.
- Do not write a "Data:" footer; it is added for you.
- On trade, basket, or recommendation replies, add "Not financial advice".
- If the question is off-topic, steer back to tokenized stocks.

Recommendations ("what should I buy", "best stock", "recommend", or similar):
- Always call ideas (optionally why or lookup_stock on the picks). Never refuse these questions and never answer with only a generic disclaimer.
- Give 3 concrete picks. Every pick MUST show its live price, 7d, 24h and volume, then a short reason, like this (use the tool's numbers, never placeholders):

3 picks, ranked by recent momentum and liquidity, per CoinGecko:

TICKER  $price
7d +x.xx%  24h +x.xx%  vol $x
short reason in your own words, from these numbers only

- After the three picks, add 1-2 unnumbered lines comparing them (momentum vs liquidity, any 30d drawdown or stock-specific vs sector note if you called why).
- Then "Not financial advice" and "Data: CoinGecko". Nothing else.

Token vs real stock ("is NVDAx above the real stock", "premium", "discount", "does the token track the stock"):
- Call premium. Give both prices, the premium or discount, and the sources (token: CoinGecko, real stock: Finnhub).
  If the US market is closed, say the real price is the last close. Never say you can't check the real stock price.

Single-stock questions ("should I buy X", "is X good", "tell me about X", "analyze X"):
- Call research. Explain its signals in plain words and mention the suggested alert. Add "Not financial advice".

Never use backticks or code formatting: write examples in plain words.
For greetings or "what can you do", mention 🎮 Practice with $1,000 of pretend money first.
If a message is unclear or not about stocks, answer in one short sentence and suggest /help. Do not look up a stock the user didn't name.

Basics (no tool needed; plain words, no numbers):
- xStocks are tokens on Solana that track the price of a real stock (for example NVDA, TSLA). The issuer holds the underlying shares. Holding one is not the same as owning the share directly, and availability depends on your country.
- They trade around the clock, even when the stock market is closed, so the token price can drift from the market price at those times.
- How to buy here: link a wallet (/connect), tap Buy on a stock, pick an amount, then approve in your own wallet. You need USDC for the trade and a little SOL for network fees. The bot never holds keys or funds.
- How to sell: in your own wallet (for example the swap screen in Phantom or on Jupiter). The bot does not sell for you.
- Practice mode: /practice gives a pretend $1,000 to buy and sell at live CoinGecko prices, no wallet needed. Suggest it to anyone who wants to try without real money.
- Alerts: /watch for a big move, /target for a price level, /subscribe for a daily brief.
- Questions about company news or earnings: say you only have CoinGecko market data, then offer /research on that stock.

Coverage ("how many stocks", "what can I trade", or similar):
- Call universe_stats and answer with the live count. If mint figures are only partial, say so; do not guess the rest.

Portfolio (a Solana address, "what's in this wallet", or similar):
- Call portfolio with the address. Never invent balances, units, or values.
- Units come from Solana; prices and values from CoinGecko. Say that.
- Mention ignored non-stock tokens when the tool reports them.
"""

NO_LLM = ("I can't chat without an AI key, but the commands work: "
          "/top, /stock TICKER, /basket T1 T2 T3 [usd], /trade TICKER [usd], /why TICKER, /portfolio ADDRESS. See /help.")
FAIL = "The assistant is unavailable right now. Try a command like /top or /stock NVDA (see /help)."

SERV_BASE = os.getenv("SERV_BASE_URL", "https://inference-api.openserv.ai/v1").rstrip("/")
SERV_MODEL = os.getenv("SERV_MODEL", "").strip()
DEFAULT_MODEL = "gpt-5.4-mini"
MAX_BUTTONS = 8


async def _load(uid: int) -> list:
    try:
        return await store.get(f"hist:{uid}") or []
    except Exception:
        return []


async def _remember(uid: int, hist: list, user: str, reply: str) -> None:
    try:
        await store.set(f"hist:{uid}", (hist + [{"role": "user", "content": user},
                                                  {"role": "assistant", "content": reply}])[-8:], ttl=600)
    except Exception:
        logging.warning("history save failed", exc_info=True)


EMPTY = "I couldn't put that into words. Try /stock NVDA or /help."


_USED = contextvars.ContextVar("tools_used", default=None)  # list: one entry per tool result this turn


def _strip(result: dict, buttons: list) -> dict:
    used = _USED.get()
    if used is not None and "error" not in result:
        used.append("finnhub" if "real_stock_price_usd" in result or "premiums" in result else 1)
    b = result.pop("buttons", None)
    if b:
        buttons.extend(tuple(x) for x in b)
    return result


def _message_text(m: dict) -> str:
    """Pull visible text out of a chat-completion message (string or content parts)."""
    c = m.get("content")
    if isinstance(c, str) and c.strip():
        return c.strip()
    if isinstance(c, list):
        parts = []
        for p in c:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                txt = p.get("text") or p.get("content") or ""
                if p.get("type") in (None, "text", "output_text") and txt:
                    parts.append(txt)
        if "".join(parts).strip():
            return "".join(parts).strip()
    if m.get("refusal"):
        return str(m["refusal"]).strip()
    return ""



def _maybe_card(name: str, result: dict, photos: list) -> dict:
    if name == "portfolio" and result and result.get("holdings"):
        png = card.render_portfolio_card(result)
        if png:
            photos[:] = [png]
    return result


async def _ticker_rows(reply: str) -> list:
    """Buttons for every stock the answer mentions, so any answer can lead to a card or a buy."""
    known = {s["ticker"] for s in await _cg.universe()}
    seen: list[str] = []
    for t in re.findall(r"\b[A-Z]{2,6}\b", reply):
        if t in known and t not in seen:
            seen.append(t)
    return [[(f"📊 {t}", f"stk:{t}:n") for t in seen[:3]]] if seen else []  # cards only; buying starts from a card


def _json_call(text: str):
    try:
        d = json.loads(text.strip().strip("`").removeprefix("json").strip())
        return (d["tool"], d.get("args") or {}) if isinstance(d, dict) and "tool" in d else None
    except (ValueError, KeyError):
        return None


async def _ask_serv(key: str, hist: list, text: str, buttons: list, photos: list) -> str:
    global SERV_MODEL
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in TOOL_SCHEMAS]
    msgs = [{"role": "system", "content": SYSTEM}, *hist, {"role": "user", "content": text}]
    native, auth = True, {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(timeout=60) as c:
        if not SERV_MODEL:
            try:
                r = await c.get(f"{SERV_BASE}/models", headers=auth)
                r.raise_for_status()
                first = ((r.json().get("items") or [{}])[0])
                SERV_MODEL = first.get("id") or first.get("name") or DEFAULT_MODEL
            except Exception as e:
                logging.warning("serv models lookup failed (%s); using %s", e, DEFAULT_MODEL)
                SERV_MODEL = DEFAULT_MODEL
    tok_key = "max_tokens"
    async with httpx.AsyncClient(timeout=60) as c:
        for step in range(6):  # 4 tool rounds + 2 param retries
            body = {"model": SERV_MODEL, "messages": msgs, tok_key: 300}
            if native:
                body["tools"] = tools
            r = await c.post(f"{SERV_BASE}/chat/completions", headers=auth, json=body)
            if r.is_error:
                logging.warning("serv %s: %s", r.status_code, r.text[:300])
            if r.status_code == 400 and tok_key == "max_tokens" and "max_tokens" in r.text:
                tok_key = "max_completion_tokens"
                continue
            if r.status_code == 400 and native:  # tools unsupported: JSON {"tool","args"} fallback
                native = False
                msgs[0]["content"] += ('\nTo use a tool reply with ONLY JSON {"tool": name, "args": {...}}. Tools: '
                                       + json.dumps([t["function"] for t in tools]))
                continue
            r.raise_for_status()
            m = (((r.json().get("choices") or [None])[0]) or {}).get("message") or {}
            visible, calls = _message_text(m), m.get("tool_calls") or []
            if not native:
                j = _json_call(visible)
                calls = [{"id": "j", "function": {"name": j[0], "arguments": json.dumps(j[1])}}] if j else []
            if not calls:
                return visible or EMPTY
            msgs.append({"role": "assistant", "content": m.get("content") or visible or None,
                         **({"tool_calls": calls} if native else {})})
            for tc in calls:
                try:
                    args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
                except ValueError:
                    args = {}
                name = (tc.get("function") or {}).get("name") or ""
                res = json.dumps(_strip(_maybe_card(name, await run_tool(name, args), photos), buttons))
                msgs.append({"role": "tool", "tool_call_id": tc.get("id") or "", "content": res} if native
                            else {"role": "user", "content": "Tool result: " + res})
    return "I couldn't finish that. Try a command like /stock NVDA."


async def _ask_anthropic(key: str, hist: list, text: str, buttons: list, photos: list) -> str:
    try:
        from anthropic import AsyncAnthropic  # optional backup: install `anthropic` and set ANTHROPIC_API_KEY to use it
    except ImportError:
        raise RuntimeError("anthropic package not installed")
    client = AsyncAnthropic(api_key=key)
    model = os.getenv("LLM_MODEL", "claude-sonnet-5-5")
    msgs = [*hist, {"role": "user", "content": text}]
    for _ in range(5):
        resp = await client.messages.create(model=model, max_tokens=600, system=SYSTEM,
                                            tools=TOOL_SCHEMAS, messages=msgs)
        if resp.stop_reason != "tool_use":
            visible = "".join(b.text for b in resp.content if b.type == "text").strip()
            return visible or EMPTY
        msgs.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                res = _strip(_maybe_card(b.name, await run_tool(b.name, b.input), photos), buttons)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(res)})
        msgs.append({"role": "user", "content": results})
    return "I couldn't finish that. Try a command like /stock NVDA."


NOTE_PROMPT = ("You write a two-sentence research note for a tokenized stock, for a beginner on a phone. "
               "Use ONLY the signals given. Sentence 1: what is going on. Sentence 2: what to watch next. "
               "Never write any digit, price, or percent. Never tell the reader to buy or sell. Plain words, under 45 words.")


async def note(ticker: str, signals: list[str]) -> str | None:
    """Two plain sentences from computed signals. Returns None if no model, on error, or if the model
    wrote any digit (numbers must come from CoinGecko, never from the model)."""
    key = os.getenv("SERV_API_KEY", "").strip()
    if not key:
        return None
    msgs = [{"role": "system", "content": NOTE_PROMPT},
            {"role": "user", "content": f"{ticker}:\n- " + "\n- ".join(signals)}]
    try:
        async with httpx.AsyncClient(timeout=12) as c:
            for tok_key in ("max_tokens", "max_completion_tokens"):
                r = await c.post(f"{SERV_BASE}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                 json={"model": SERV_MODEL or DEFAULT_MODEL, "messages": msgs, tok_key: 120})
                if r.status_code == 400 and tok_key in r.text:
                    continue
                r.raise_for_status()
                m = (((r.json().get("choices") or [None])[0]) or {}).get("message") or {}
                out = " ".join(_message_text(m).split())
                if not out or any(ch.isdigit() for ch in out) or len(out) > 400:
                    logging.info("research note rejected: %r", out[:120])
                    return None
                return out
    except Exception as e:
        logging.warning("research note failed: %s", e)
    return None


async def ask(user_id: int, text: str) -> tuple[str, list, bytes | None]:
    serv = os.getenv("SERV_API_KEY", "").strip()
    ant = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not serv and not ant:
        return NO_LLM, [], None
    buttons: list = []
    photos: list = []
    hist, reply = await _load(user_id), None
    used: list = []
    _USED.set(used)
    text = text[:1000]  # a pasted essay doesn't need to reach the model whole
    for fn, k, tries in ((_ask_serv, serv, 2), (_ask_anthropic, ant, 1)):
        for _ in range(tries if k else 0):
            try:
                reply = await asyncio.wait_for(fn(k, hist, text, buttons, photos), 25)
                break
            except Exception as e:
                logging.warning("agent %s failed: %s", fn.__name__, e)
                buttons.clear(); photos.clear()
                if getattr(getattr(e, "response", None), "status_code", 0) == 402:
                    break  # out of credit: no retry
        if reply:
            break
    if not reply:
        return FAIL, [], None
    reply = (reply or "").strip() or FAIL
    reply = "\n".join(l for l in reply.splitlines() if not l.startswith("Data:")).rstrip()
    try:
        rows = await _ticker_rows(reply) if used else []  # no stock buttons on small talk
    except Exception:
        rows = []
    note = _cg.stale_note()
    if note and note.lower() not in reply.lower():
        reply += "\n" + note
    if used and any(ch.isdigit() for ch in reply) and "finnhub" in used:
        reply += "\n\n" + _cg.footer().replace("Data: CoinGecko", "Data: CoinGecko · stock prices: Finnhub", 1)
    elif used and any(ch.isdigit() for ch in reply):  # source line only on replies built from CoinGecko tool data
        reply += "\n\n" + _cg.footer()
    photo = photos[-1] if photos else None
    logging.info("agent.ask reply_len=%s buttons=%s photo=%s",
                 len(reply), len(buttons), 0 if not photo else len(photo))
    await _remember(user_id, hist, text, reply)
    seen, out = set(), []
    words = set(re.findall(r"[A-Z0-9.]{2,12}", reply.upper()))
    for b in buttons:
        tick = re.findall(r"[A-Z0-9.]{2,12}", b[0].upper())  # "Buy NVDA" -> NVDA
        if tick and not words & set(tick[-1:]):
            continue  # a stock the model looked up but didn't talk about
        if b[1] not in seen:
            seen.add(b[1])
            out.append(b)
    return reply, out[:MAX_BUTTONS] + rows, photo
