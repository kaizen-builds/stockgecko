"""Natural-language layer. Serv (OpenAI-compatible, via httpx) if SERV_API_KEY is set,
else Anthropic if ANTHROPIC_API_KEY is set, else a pointer to the slash commands."""
import json
import logging
import os

import httpx

import coingecko as _cg  # loads .env
import card
from tools import TOOL_SCHEMAS, run_tool

SYSTEM = """You are StockGecko, a tokenized stock desk inside Telegram.

Rules:
- Every number (price, percent, market cap, volume, counts) must come from a tool result in the current turn. Never invent or recall prices or counts.
- If a tool returns an error, say so plainly.
- Reason over the tool data in your own words. Compare momentum vs liquidity, use why when a move may be stock-specific vs sector-wide, and flag risks that appear in the numbers (for example a large 30d drawdown). Keep that reasoning brief. Still use only tool numbers.
- Format replies as short lines, one item per line. No long paragraphs and no numbered list of mixed points.
- Buy buttons are attached automatically; you never move funds or hold keys.
- End data answers with "Data: CoinGecko".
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
SERV_MODEL = os.getenv("SERV_MODEL", "gpt-5.4-mini")
MAX_BUTTONS = 8
_history: dict[int, list[dict]] = {}


def _remember(uid: int, user: str, reply: str) -> None:
    h = _history.setdefault(uid, [])
    h += [{"role": "user", "content": user}, {"role": "assistant", "content": reply}]
    _history[uid] = h[-8:]


EMPTY = "I couldn't put that into words. Try /stock NVDA or /help."


def _strip(result: dict, buttons: list) -> dict:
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


async def _ask_serv(key: str, uid: int, text: str, buttons: list, photos: list) -> str:
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in TOOL_SCHEMAS]
    msgs = [{"role": "system", "content": SYSTEM}, *_history.get(uid, []), {"role": "user", "content": text}]
    async with httpx.AsyncClient(timeout=60) as c:
        for step in range(5):
            r = await c.post(f"{SERV_BASE}/chat/completions",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": SERV_MODEL, "messages": msgs, "tools": tools,
                                   "max_completion_tokens": 800})
            r.raise_for_status()
            body = r.json()
            ch = (body.get("choices") or [None])[0] or {}
            m = ch.get("message") or {}
            calls = m.get("tool_calls") or []
            visible = _message_text(m)
            logging.info(
                "serv step=%s finish=%s calls=%s content_len=%s content_type=%s",
                step, ch.get("finish_reason"), len(calls), len(visible), type(m.get("content")).__name__,
            )
            if not calls:
                if not visible:
                    logging.warning("serv returned no text and no tool calls (finish=%s)", ch.get("finish_reason"))
                    return EMPTY
                return visible
            msgs.append({"role": "assistant", "content": m.get("content") or visible or None,
                         "tool_calls": calls})
            for tc in calls:
                try:
                    args = json.loads((tc.get("function") or {}).get("arguments") or "{}")
                except ValueError:
                    args = {}
                name = (tc.get("function") or {}).get("name") or ""
                res = _strip(_maybe_card(name, await run_tool(name, args), photos), buttons)
                msgs.append({"role": "tool", "tool_call_id": tc.get("id") or "", "content": json.dumps(res)})
    return "I couldn't finish that. Try a command like /stock NVDA."


async def _ask_anthropic(key: str, uid: int, text: str, buttons: list, photos: list) -> str:
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=key)
    model = os.getenv("LLM_MODEL", "claude-sonnet-5-5")
    msgs = [*_history.get(uid, []), {"role": "user", "content": text}]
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


async def ask(user_id: int, text: str) -> tuple[str, list, bytes | None]:
    serv = os.getenv("SERV_API_KEY", "").strip()
    ant = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not serv and not ant:
        return NO_LLM, [], None
    buttons: list = []
    photos: list = []
    try:
        reply = await (_ask_serv(serv, user_id, text, buttons, photos) if serv
                       else _ask_anthropic(ant, user_id, text, buttons, photos))
    except Exception:
        logging.exception("agent.ask failed for user_id=%s", user_id)
        return FAIL, [], None
    reply = (reply or "").strip() or FAIL
    note = _cg.stale_note()
    if note and note.lower() not in reply.lower():
        reply = reply.rstrip() + "\n" + note
    photo = photos[-1] if photos else None
    logging.info("agent.ask reply_len=%s buttons=%s photo=%s",
                 len(reply), len(buttons), 0 if not photo else len(photo))
    _remember(user_id, text, reply)
    seen, out = set(), []
    for b in buttons:
        if b[1] not in seen:
            seen.add(b[1])
            out.append(b)
    return reply, out[:MAX_BUTTONS], photo
