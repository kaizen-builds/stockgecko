# 🦎 StockGecko

A Telegram bot for researching tokenized stocks on Solana and buying them without leaving the chat. [@Stockgecko_bot](https://t.me/Stockgecko_bot)

Built for the Superteam x CoinGecko hackathon, "Long Tail: AI Agents with CoinGecko Data".

Tokenized stocks (NVDA, TSLA, SNDK and friends, issued as xStocks) trade on Solana all day, every day. But finding out what moved, whether it's liquid, and how to actually buy it means jumping between a data site, a DEX and a wallet. I wanted that whole loop to happen in one chat, with one rule I would not bend: **the numbers come from CoinGecko, never from a language model, and the bot never touches your keys.**

![Architecture](docs/architecture.svg)

## What it does

- **Research.** Ask in plain words ("how's nvda?") or use `/stock NVDA`. You get price, 24h/7d/30d change, market cap and volume.
- **Why it moved.** `/why TSLA` compares a stock's 24h move with the average of the whole universe and says whether it's stock-specific or sector-wide.
- **Top movers and baskets.** `/top` for gainers, `/basket NVDA TSLA AAPL 30` for an equal-weight basket with blended performance.
- **Alerts.** `/watch tsla 5` pings you when it moves 5% in 24h. `/target tsla above 450` pings you when the price crosses a level, and can attach a buy: when it hits, you get a "Review $25 buy" button.
- **Daily brief.** `/subscribe`, pick your timezone and hour, and get top and bottom movers plus your watchlist once a day. No typing needed after setup.
- **Wallet link.** `/connect` opens a page where you prove you own a Solana wallet by signing a message. Nothing is spent.
- **Buying.** Pick a stock and an amount, confirm in the chat, then approve in your wallet. The bot never signs for you.
- **Portfolio.** `/portfolio` reads your linked wallet and values your xStocks with CoinGecko prices. It also makes a shareable card image.
- **Log.** `/log` shows what the bot did and what you approved.

## New: token vs real stock (premium tracker)

Built 6 Dec. An xStock trades on Solana around the clock, but the stock it tracks only trades on weekdays. So the token can drift above the real share (a premium) or below it (a discount). StockGecko measures that gap:

- Every stock card shows the real stock's price and the token's premium or discount.
- `/premium` lists the biggest gaps right now. `/premium NVDA` shows one stock in detail, plus one price across all tokenized NVIDIA tokens from different issuers.
- One tap sets an alert at ±1%, ±2% or ±5%. It's checked every 5 minutes, with at most one message per stock every 6 hours.

The token price comes from CoinGecko. CoinGecko's tokenized data is the on-chain market price, so the real stock price comes from Pyth's US equity feeds (`Equity.US.NVDA/USD` and so on). It's a free, no-key Solana oracle. When the US market is closed, the bot says the comparison is against the last close. Gaps over 25% are shown as "may not be 1 share" instead of a premium, since that usually means a different share ratio.

## How the CoinGecko API is used

CoinGecko is the only source of market numbers. Every price, percent change, market cap and volume you see was fetched from CoinGecko in the same request that produced the message. All calls live in `coingecko.py`.

| Endpoint | What I use it for |
|---|---|
| `/coins/markets` (xStocks category, 24h/7d/30d changes) | The stock universe: prices, changes, market cap, volume. Powers `/stock`, `/top`, `/basket`, `/why`, alerts and the daily brief |
| `/coins/categories/list` | Confirming the xStocks category slug |
| `/coins/{id}` | Finding each token's Solana mint and decimals |
| `/coins/list?include_platform=true` | Mapping mints to stocks in one call, so `/portfolio` can value a wallet |
| `/simple/price` | SOL price, only to estimate network fees on the approve page |
| `/rwas/list`, `/rwas/{id}` | One price across every tokenized version of a stock (xStocks and other issuers), shown with `/premium` |

Things I did to be a good API citizen: the universe is cached for 90 seconds and shared across users, concurrent requests share one in-flight fetch, 429s back off and retry, and if a refresh fails the last good snapshot is served with a note saying how old it is.

Things I did to keep the numbers honest:

- The language model (OpenServ) only handles chat and wording. It is never asked for a number.
- Alerts, the daily brief and the cron jobs use no language model at all.
- Thin or fake-looking markets are filtered out (volume under $250k or market cap under $1M, and wrapped duplicates like WNVDA when NVDA exists).
- Data messages end with `Data: CoinGecko · HH:MM UTC`.

The portfolio card's "24h change" is computed from CoinGecko's 24h percentages and your current holdings. It is not lifetime profit, because there is no cost basis.

## How Solana is used

- **Wallet ownership.** The link page asks Phantom, Solflare or Backpack to sign a one-time message. The server verifies the ed25519 signature (PyNaCl). No transaction, no fee.
- **Reading the chain.** Solana RPC gives token accounts and balances for `/portfolio`, the USDC and SOL balance check before a buy, and token decimals when CoinGecko doesn't have them.
- **Swaps.** The approve page asks Jupiter for a quote and an unsigned transaction. Before your wallet opens, the page dry-runs it with `simulateTransaction`, checks you have enough USDC and SOL (including rent for a new token account), and compares Jupiter's price against CoinGecko's. If they're more than 10% apart, the order is blocked.
- **Signing.** Your wallet signs and sends the transaction. The server and the bot never hold a key.
- **Guard rails.** Per-order and per-day spending limits ($250 and $1,000 by default), a priority fee cap, and orders that expire after 10 minutes.

Pyth (no key) supplies the real stock prices for the premium tracker, through its Hermes API.

## Stack

Python and aiogram 3, running as Vercel serverless functions behind a Telegram webhook. Upstash Redis keeps watchlists, targets, orders and settings. GitHub Actions calls a protected `/api/cron` endpoint every 5 minutes for alerts and every 30 minutes for the daily brief. OpenServ is the chat model. Jupiter does swap routing. Set `JUPITER_API_KEY` (a free server key from portal.jup.ag) so swaps use Jupiter's current `api.jup.ag` endpoint.

## Run it yourself

```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # fill in your own values
python bot.py            # local long polling
```

For production, deploy the repo to Vercel, set the variables from `.env.example`, then register the webhook once by opening `/api/webhook?register=<TELEGRAM_WEBHOOK_SECRET>`. Add `APP_URL` and `CRON_SECRET` as GitHub Actions secrets so the alert and brief jobs can run.

Only `TELEGRAM_BOT_TOKEN` is needed for the basics. A CoinGecko key is optional but recommended. No keys are in this repo and `.env` is gitignored.

## Known limits

- Phantom may show a "dApp could be malicious" warning on the approve page. That's its standard check for a new domain, and it clears after a review. I'm not hiding it.
- Only tokens in CoinGecko's xStocks category are covered.
- Buying needs a little SOL for fees and USDC for the trade. The approve page tells you if you're short instead of letting the wallet fail.
- Telegram's in-app browser has no wallet, so the wallet pages offer deep links into Phantom, Solflare and Backpack, or a link to copy into your wallet's browser.
- I deliberately didn't build a sell command. Selling stays in your wallet.

Not financial advice. Data: CoinGecko API. Not affiliated with CoinGecko.

## Screenshots

<!-- add 2-4 screenshots: stock card, alert, daily brief, approve page -->
