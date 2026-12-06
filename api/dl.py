"""Wallet deeplink callbacks. The wallet app opens from Telegram, the user approves there, the wallet sends
them here, and we send them straight back to Telegram.

GET ?k=c  wallet connect reply   -> save the wallet, confirm in Telegram, return to the bot
GET ?k=s  start signing an order -> build the unsigned swap, open the wallet to sign it
GET ?k=d  wallet sign reply      -> broadcast the signed swap, confirm on Solana, return to the bot
The wallet signs. We only broadcast the transaction the user signed; we never hold a spending key."""
from __future__ import annotations

import asyncio
import base64
import html
import logging
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import geo  # noqa: E402
import runloop  # noqa: E402  (needs ROOT on sys.path)

logging.basicConfig(level=logging.INFO)
BOT = "https://t.me/Stockgecko_bot"
CANCELLED = ("4001", "-32603")  # user rejected / wallet internal error


def _page(title: str, body: str, go: str | None = BOT, delay: int = 1200, button: tuple[str, str] | None = None) -> str:
    btn = button or ("↩︎ Back to Telegram", BOT)
    auto = f'<script>setTimeout(function(){{location.href={go!r}}},{delay})</script>' if go else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>StockGecko</title><link rel="icon" href="/favicon.png"><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b1410;color:#e8f3ec;font:16px/1.5 system-ui,sans-serif}}
main{{width:min(92vw,380px);padding:24px;border:1px solid #1f3a2b;border-radius:16px;background:#0f1d16;text-align:center}}
h1{{font-size:20px;margin:8px 0}}p{{color:#a9c4b3;margin:0 0 16px}}
a.b{{display:block;padding:14px;border-radius:12px;background:#7ed957;color:#0b1410;font-weight:600;text-decoration:none}}
</style></head><body><main><img src="/logo.png" width="64" height="64" style="border-radius:50%" alt="">
<h1>{html.escape(title)}</h1><p>{html.escape(body)}</p><a class="b" href="{html.escape(btn[1])}">{html.escape(btn[0])}</a>
</main>{auto}</body></html>"""


async def _tell(chat: int, text: str, kb=None) -> None:
    import bot as stockbot
    bot, _ = stockbot.build_dispatcher()
    try:
        await bot.send_message(chat, stockbot.fmt(text), reply_markup=stockbot.kbd(kb) if kb else None)
    finally:
        await bot.session.close()


async def _connected(q: dict) -> str:
    import bot as stockbot
    import deeplink
    import store
    t, w = q.get("t", ""), q.get("w", "")
    c = await store.get(f"conn:{t}") if t else None
    if not c or w not in deeplink.WALLETS or "dsec" not in c:
        return _page("Link expired", "Tap Wallet in the bot to get a fresh link.")
    if q.get("errorCode"):
        return _page("Not linked", deeplink.wallet_error(q["errorCode"]) + " Nothing changed.", go=None)
    wpub = q.get(deeplink.WALLETS[w][1], "")
    try:
        d = deeplink.decrypt(c["dsec"], wpub, q.get("nonce", ""), q.get("data", ""))
        pub, sess = d["public_key"], d["session"]
    except Exception:
        logging.warning("connect decrypt failed", exc_info=True)
        return _page("Couldn't link", "The wallet's reply didn't check out. Tap Wallet in the bot to try again.", go=None)
    if not deeplink.verify_session(sess, pub):  # proof the wallet is theirs: its own key signed the session
        logging.warning("connect session not verified (%s)", w)
        web = f"{deeplink.app_url()}/connect.html?t={t}"
        await _tell(c["chat"], "⚠️ I couldn't verify that wallet link, so nothing was linked. "
                               "Use the web page instead: it proves ownership with a free signature.", [[("🌐 Link on the web", web)]])
        return _page("Not linked", "I couldn't verify this wallet, so nothing was linked. Use the web page instead.",
                     go=None, button=("Link on the web", web))
    await store.set(f"wallet:{c['chat']}", {"pubkey": pub, "ts": int(time.time()),
                                            "dl": {"w": w, "dpub": c["dpub"], "dsec": c["dsec"], "wpub": wpub, "session": sess}})
    await store.delete(f"conn:{t}")  # one use
    await stockbot.tick(c["chat"], "connect")
    await _tell(c["chat"], f"✅ Wallet linked: {pub[:4]}…{pub[-4:]} ({deeplink.WALLETS[w][2]})\n"
                           "Buys now open your wallet directly. You approve every trade there.",
                [[("👛 My portfolio", "pf:me"), ("💸 Buy (real money)", "go:trade")]])
    return _page("Wallet linked ✅", "Taking you back to Telegram…")


async def _start_sign(q: dict) -> str:
    import deeplink
    import store
    from api import order
    oid = q.get("o", "")
    try:
        try:
            o = await order._order(oid)
        except order.Refused:
            chat = await store.get(f"ochat:{oid}")
            if chat:
                await _tell(chat, "⌛ That buy order expired (they last 10 minutes). Start a new one.",
                            [[("💸 Buy (real money)", "go:trade")]])
            raise
        link = ((await store.get(f"wallet:{o['chat']}")) or {}).get("dl")
        cur = (await store.get(f"wallet:{o['chat']}")) or {}
        if not link or cur.get("pubkey") != o["wallet"]:
            a, b = o["wallet"], cur.get("pubkey") or ""
            why = (f"This order is for wallet {a[:4]}…{a[-4:]}, but your linked wallet is now {b[:4]}…{b[-4:]}. Start a new buy."
                   if b and b != a else f"Wallet {a[:4]}…{a[-4:]} was linked on the web, so approve this one on the web page.")
            return _page("Open the web page instead", why,
                         go=None, button=("Continue on the web", f"{deeplink.app_url()}/sign.html?o={oid}"))
        tx = (await order._build(oid, o["wallet"]))["tx"]
    except order.Refused as e:
        return _page("Can't prepare this buy", str(e), go=None)
    url = deeplink.sign_url(link, oid, tx)
    name = deeplink.WALLETS[link["w"]][2]
    return _page(f"Opening {name}…", f"Check the numbers and approve ${o['usd']:,.2f} of {o['ticker']} in your wallet.",
                 go=url, delay=150, button=(f"Open {name}", url))


async def _signed(q: dict) -> str:
    import deeplink
    import store
    import tools
    from api import order
    oid = q.get("o", "")
    try:
        o = await order._order(oid)
    except order.Refused as e:
        if await store.get(f"done:{oid}"):
            return _page("Already sent", "This buy was already sent. The bot has the result.")
        chat = await store.get(f"ochat:{oid}")
        if chat:
            await _tell(chat, "⌛ That buy order expired before your wallet replied, so nothing was sent. Start a new one.",
                        [[("💸 Buy (real money)", "go:trade")]])
        return _page("Order expired", str(e) + " Nothing was sent.", go=None)
    if await store.get(f"done:{oid}"):  # this reply already went through once (page reloaded)
        return _page("Already sent", "This buy was already sent. The bot has the result.")
    if q.get("errorCode"):
        import policy
        why = deeplink.wallet_error(q["errorCode"])
        await store.delete(f"order:{oid}")  # a cancelled order frees its share of the daily limit now
        await policy.settle(o["chat"], oid)
        await policy.release(o["chat"], o["usd"])
        await _tell(o["chat"], f"✖ {why} The {o['ticker']} buy wasn't sent.", [[("💸 Buy again", "go:trade")]])
        return _page("Not sent", f"{why} Taking you back to Telegram…")
    link = ((await store.get(f"wallet:{o['chat']}")) or {}).get("dl") or {}
    try:
        signed = deeplink.b58decode(deeplink.decrypt(link["dsec"], link["wpub"], q.get("nonce", ""), q.get("data", ""))["transaction"])
    except Exception:
        logging.warning("sign decrypt failed", exc_info=True)
        await _tell(o["chat"], f"⚠️ I couldn't read your wallet's reply for the {o['ticker']} buy, so nothing was sent.",
                    [[("🔁 Try again", f"{deeplink.app_url()}/api/dl?k=s&o={oid}")]])
        return _page("Couldn't read the wallet's reply", "Nothing was sent. Try again from Telegram.", go=None)
    if await store._cmd("SET", f"bc:{oid}", "1", "NX", "EX", 600) != "OK":  # two loads at once: only one broadcasts
        return _page("Already sent", "This buy was already sent. The bot has the result.")
    try:
        sig = await tools._rpc("sendTransaction", [base64.b64encode(signed).decode(),
                                                   {"encoding": "base64", "maxRetries": 3, "preflightCommitment": "confirmed"}])
    except Exception as e:
        logging.warning("broadcast failed: %s", str(e)[:200])
        await store.delete(f"bc:{oid}")  # nothing went out: Try again may broadcast
        why = deeplink.broadcast_error(str(e))
        await _tell(o["chat"], f"❌ {why} No stock was bought.", [[(f"🔁 Try again", f"{deeplink.app_url()}/api/dl?k=s&o={oid}")]])
        return _page("Not sent", f"{why} Nothing was bought. Tap Try again in Telegram.", go=None)
    try:
        r = await order._done(oid, str(sig))  # confirms on Solana and messages the user in Telegram
    except order.Refused:
        return _page("Already sent", "This buy was already sent. The bot has the result.")
    title = {"ok": "Bought ✅", "failed": "Didn't go through"}.get(r.get("state"), "Sent ⏳")
    return _page(title, "Taking you back to Telegram. The bot has the details.")


class handler(BaseHTTPRequestHandler):
    def _html(self, page: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")  # keep wallet replies out of referrer headers
        self.end_headers()
        self.wfile.write(page.encode())

    def do_GET(self):
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        fn = {"c": _connected, "s": _start_sign, "d": _signed}.get(q.get("k", ""))
        if not fn:
            return self._html(_page("Not found", "Open StockGecko in Telegram."))
        if q.get("k") in ("c", "s") and geo.blocked(self.headers):  # no wallet link, no swap for a US connection
            return self._html(_page("Not available in the US", geo.MESSAGE, go=None))
        try:
            self._html(runloop.run(fn(q)))
        except Exception:
            logging.exception("deeplink %s failed", q.get("k"))
            self._html(_page("Something went wrong", "Nothing was sent. Try again from the bot.", go=None))
