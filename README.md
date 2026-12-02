# StockGecko

Your tokenized stock desk, inside Telegram.

Ask about any stock in plain words, research it with live CoinGecko data, get a ready-to-sign trade, and sign it in your own wallet.

Ask → Research → Prepare → Sign in your wallet

A Telegram bot for tokenized stocks on Solana. CoinGecko is the only source of market numbers. The bot never holds funds or signs; you sign in your own wallet.

## Features
- `/top [24h|7d|30d]` top 5 gainers
- `/stock TICKER` price, 24h/7d/30d change, market cap, volume, plus swap buttons
- `/why TICKER` compares a stock's 24h move with the average of the whole universe and says **stock-specific** or **sector-wide** (stock-specific when it is 2+ points from the average)
- `/basket T1 T2 T3 [usd]` equal-weight basket with blended performance and per-leg Jupiter links
- `/trade TICKER [usd]` Jupiter and Phantom swap links; with an amount it also fetches a Jupiter quote and warns when it differs from the CoinGecko price by more than 2%
- `/portfolio ADDRESS` read-only tokenized-stock holdings in a Solana wallet (values from CoinGecko). If the wallet holds xStocks, the bot also sends a shareable 1200×675 PNG card (top 5 holdings, total value, and 24h change in $ and % — not lifetime PnL; there is no cost basis). Pasting a bare address does the same. No card is sent when the wallet has no xStocks.
- Plain-English questions via an LLM (optional), including “best stock to buy” (3 liquid momentum picks, with reasons) and “how many stocks can I trade”. All slash commands work with no LLM key.

## How the CoinGecko API is used
All CoinGecko calls live in `coingecko.py`. The stock universe is cached for 90 seconds and shared across users (concurrent requests share one in-flight fetch). On HTTP 429 the client waits 5s, then 15s, and retries; if the refresh still fails, the last good snapshot is served with a note such as "Data may be up to N min old.":
- `GET /coins/categories/list` used once to confirm the category slug (`xstocks-ecosystem` = "BackedFi xStocks Ecosystem")
- `GET /coins/markets` (category, `price_change_percentage=24h,7d,30d`) builds the stock universe
- `GET /coins/{id}` finds the Solana mint and decimals (cached 24h, also written to `mint_cache.json` so restarts don't re-fetch)
- `GET /coins/list?include_platform=true` (cached 24h) builds a mint→stock map for the whole universe in one call, used by `/portfolio`

Every price, percent, market cap and volume shown comes from these calls in the same request. Derived figures are the Jupiter quote gap in `/trade` (labelled as a Jupiter quote) and the portfolio 24h dollar change, which is computed from CoinGecko 24h percentages and current values — not lifetime PnL; there is no cost basis.

## How Solana is used
Tokenized stocks (xStocks) are SPL tokens. The bot looks up each token's Solana mint on CoinGecko and builds `https://jup.ag/swap/USDC-<mint>` and a Phantom deep link. It optionally reads a public Jupiter quote (`lite-api.jup.ag/swap/v1/quote`, USDC to token) for the price check. The bot never holds keys, never signs, and never moves funds: the swap happens in the user's own wallet. `/portfolio <address>` is read-only: it calls Solana mainnet RPC (`getTokenAccountsByOwner` on the Token and Token-2022 programs, jsonParsed) using `SOLANA_RPC_URL` or `https://api.mainnet-beta.solana.com`, matches mints to the CoinGecko universe, and values holdings with CoinGecko prices. Pasting a bare Solana address does the same thing.

## Run
```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in values
python bot.py
```
Keys: `TELEGRAM_BOT_TOKEN` (from @BotFather). A CoinGecko key is optional; without one the bot uses the public endpoint and relies on the 90s cache, stale fallback, and on-disk mint cache. `COINGECKO_API_KEY` + `COINGECKO_PLAN=demo` can be set if you have a demo key.
Optional chat: `SERV_API_KEY` (OpenServ, OpenAI-compatible) or `ANTHROPIC_API_KEY` (`LLM_MODEL`, default `claude-sonnet-5-5`).
`STOCK_CATEGORIES` is a comma-separated list of CoinGecko category ids.

## Deploy
It is a long-polling worker (no web port). Any free worker host works: Railway, Render (background worker) or Fly.io. Start command `python bot.py` (see `Procfile`); set the env vars above in the host's dashboard. Run only one instance per bot token.

## Safety
No secrets in the repo (`.env` is gitignored). Not financial advice.

## Deploy on Vercel (webhook)
Production runs as a Python serverless function at `/api/webhook` (see `vercel.json`, `maxDuration` 60s). Locally, `python bot.py` still uses long polling. Set `TELEGRAM_BOT_TOKEN`, `COINGECKO_API_KEY`, `COINGECKO_PLAN`, `SERV_API_KEY`, and `TELEGRAM_WEBHOOK_SECRET` in the Vercel project, then point Telegram at the production webhook URL with that secret (`setWebhook` + `secret_token`). The webhook checks the `X-Telegram-Bot-Api-Secret-Token` header. Run only one receiver at a time (either the webhook or a single local poller). On Vercel, `mint_cache.json` is written under `/tmp` and per-user chat history is per-instance and ephemeral. The portfolio card is rendered in memory (Pillow) in a banknote/engraving style. The default colorway is emerald-green paper with gold ink (optional navy via `colorway="navy"`), using bundled Playfair Display and Inter fonts (SIL Open Font License 1.1, in `assets/fonts/`) and an etched `assets/logo.png` medallion. `assets/**` is included in the Vercel function bundle.
