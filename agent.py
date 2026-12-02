"""Natural-language layer. Serv (OpenAI-compatible, via httpx) if SERV_API_KEY is set,
else Anthropic if ANTHROPIC_API_KEY is set, else a pointer to the slash commands."""
import json
import os

import httpx

import coingecko as _cg  # loads .env
from tools import TOOL_SCHEMAS, run_tool

SYSTEM = """You are StockGecko, a Telegram assistant for tokenized stocks on Solana.
Rules:
- Every number (price, percent, market cap, volume) must come from a tool result in the current turn. Never invent or recall prices.
- If a tool returns an error, say so plainly.
- Reply in plain text, under ~120 words.
- Buy buttons are attached automatically; the bot never moves funds or holds keys.
- End data answers with "Data: CoinGecko".
- On trade or basket replies, add "Not financial advice".
- If the question is off-topic, steer back to tokenized stocks."""

NO_LLM = ("I can't chat without an AI key, but the commands work: "
          "/top, /stock TICKER, /basket T1 T2 T3 [usd], /trade TICKER [usd], /why TICKER. See /help.")
FAIL = "The assistant is unavailable right now. Try a command like /top or /stock NVDA (see /help)."

SERV_BASE = os.getenv("SERV_BASE_URL", "https://inference-api.openserv.ai/v1").rstrip("/")
SERV_MODEL = os.getenv("SERV_MODEL", "gpt-5.4-mini")
MAX_BUTTONS = 8
_history: dict[int, list[dict]] = {}


def _remember(uid: int, user: str, reply: str) -> None:
    h = _history.setdefault(uid, [])
    h += [{"role": "user", "content": user}, {"role": "assistant", "content": reply}]
    _history[uid] = h[-8:]


def _strip(result: dict, buttons: list) -> dict:
    b = result.pop("buttons", None)
    if b:
        buttons.extend(tuple(x) for x in b)
    return result


async def _ask_serv(key: str, uid: int, text: str, buttons: list) -> str:
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in TOOL_SCHEMAS]
    msgs = [{"role": "system", "content": SYSTEM}, *_history.get(uid, []), {"role": "user", "content": text}]
    async with httpx.AsyncClient(timeout=60) as c:
        for _ in range(5):
            r = await c.post(f"{SERV_BASE}/chat/completions",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": SERV_MODEL, "messages": msgs, "tools": tools,
                                   "max_completion_tokens": 600})
            r.raise_for_status()
            m = r.json()["choices"][0]["message"]
            calls = m.get("tool_calls")
            if not calls:
                return (m.get("content") or "").strip()
            msgs.append({"role": "assistant", "content": m.get("content"), "tool_calls": calls})
            for tc in calls:
                try:
                    args = json.loads(tc["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                res = _strip(await run_tool(tc["function"]["name"], args), buttons)
                msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(res)})
    return "I couldn't finish that. Try a command like /stock NVDA."


async def _ask_anthropic(key: str, uid: int, text: str, buttons: list) -> str:
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=key)
    model = os.getenv("LLM_MODEL", "claude-sonnet-5-5")
    msgs = [*_history.get(uid, []), {"role": "user", "content": text}]
    for _ in range(5):
        resp = await client.messages.create(model=model, max_tokens=600, system=SYSTEM,
                                            tools=TOOL_SCHEMAS, messages=msgs)
        if resp.stop_reason != "tool_use":
            return "".join(b.text for b in resp.content if b.type == "text").strip()
        msgs.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                res = _strip(await run_tool(b.name, b.input), buttons)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(res)})
        msgs.append({"role": "user", "content": results})
    return "I couldn't finish that. Try a command like /stock NVDA."


async def ask(user_id: int, text: str) -> tuple[str, list]:
    serv = os.getenv("SERV_API_KEY", "").strip()
    ant = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not serv and not ant:
        return NO_LLM, []
    buttons: list = []
    try:
        reply = await (_ask_serv(serv, user_id, text, buttons) if serv
                       else _ask_anthropic(ant, user_id, text, buttons))
    except Exception as e:
        print(f"agent error: {type(e).__name__}", flush=True)
        return FAIL, []
    reply = reply or FAIL
    note = _cg.stale_note()
    if note and note.lower() not in (reply or "").lower():
        reply = reply.rstrip() + "\n" + note
    _remember(user_id, text, reply)
    seen, out = set(), []
    for b in buttons:
        if b[1] not in seen:
            seen.add(b[1])
            out.append(b)
    return reply, out[:MAX_BUTTONS]
