# StockGecko

**Tokenized US stocks, researched, priced against the real stock, and bought from your own wallet, inside Telegram.**

[▶ Watch the demo (2:54)](https://youtu.be/a6gwJNetdKM) · [Open the bot](https://t.me/Stockgecko_bot) · [Privacy](https://stockgecko.vercel.app/privacy.html) · Built for Superteam × CoinGecko, *Long Tail: Trading & Financial Markets*

`PYTHON` · `AIOGRAM 3` · `VERCEL` · `UPSTASH REDIS` · `COINGECKO API` · `FINNHUB` · `SOLANA` · `JUPITER` · `PHANTOM / SOLFLARE`

---

## Contents

| # | Chapter | In one line |
|---|---|---|
| 01 | [The problem](#01-the-problem) | Tokenized stocks trade 24/7. The stock they track doesn't. |
| 02 | [The idea](#02-the-idea) | Numbers from data, words from AI, signatures from your wallet. |
| 03 | [What it does](#03-what-it-does) | Every feature, one table. |
| 04 | [Token vs real stock](#04-token-vs-real-stock) | The premium tracker, built 6 Dec. |
| 05 | [Architecture](#05-architecture) | Where each number comes from. |
| 06 | [How the CoinGecko API is used](#06-how-the-coingecko-api-is-used) | Every endpoint and why. |
| 07 | [How Solana is used](#07-how-solana-is-used) | Ownership, balances, swaps, confirmation. |
| 08 | [A buy, step by step](#08-a-buy-step-by-step) | From a tap to "Bought" on-chain. |
| 09 | [Risk rules](#09-risk-rules) | What stops a bad trade. |
| 10 | [Decisions](#10-decisions) | Trade-offs I made on purpose. |
| 11 | [What is true and what is not](#11-what-is-true-and-what-is-not) | Proven, tested, and not yet seen. |
| 12 | [Run it yourself](#12-run-it-yourself) | Setup and keys. |

---

## Demo

[![StockGecko demo video](https://img.youtube.com/vi/a6gwJNetdKM/hqdefault.jpg)](https://youtu.be/a6gwJNetdKM)

Research, the token-vs-stock check, practice, and a real $1.50 TSLA buy confirmed on Solana, in 2:54.

## Screenshots

| Top movers, live from CoinGecko | Research: six checks in code, AI writes the summary |
|---|---|
| ![Top movers](docs/screenshots/01-top-movers.png) | ![NVDA research](docs/screenshots/02-research.png) |
| **Token vs real stock:** NVDA token 2.43% under the real close | **Real buy:** $1.50 of TSLA, "confirmed" only after the on-chain check |
| ![Token vs real stock](docs/screenshots/03-token-vs-stock.png) | ![Real TSLA buy](docs/screenshots/04-real-buy-tsla.png) |

Real buys on Solscan: [NVDA, $2](https://solscan.io/tx/9D1SCvieNQwuJ4PrhxKGznvF3JomkRrGknpoiyZNV5jBSEuXMikzRTgH3nL4T1Tz6xjzyBdTfThrC34vdeUUT9E) · [TSLA, $1.50](https://solscan.io/tx/HKNT6CU3EykTMEodoqNgiufyC9EZo9L3aNYCyyr91KUEyC9KZa26bckZFQbJwzKctuCuFwKNKC1JMMeuA5vUShn) ([NVDA buy screenshot](docs/screenshots/05-real-buy-nvda.png))

---

## 01. The problem

xStocks put NVDA, TSLA, AAPL and dozens of other US stocks on Solana as tokens. They trade every hour of every day. The stocks they track trade 09:30–16:00 New York time, on weekdays.

That gap creates three problems for an ordinary person:

1. **Is the token priced right?** On a Sunday, nobody knows what NVDA "should" cost. The token can drift several percent above or below the real share, and nothing in a wallet or DEX tells you.
2. **What actually moved, and why?** Was it the stock, or the whole sector? Is it liquid enough to trade at all?
3. **Buying means three apps.** A data site to research, a DEX to swap, a wallet to sign, and a lot of copy-pasting of mint addresses in between.

StockGecko puts all of that in one Telegram chat.

---

## 02. The idea

Three rules shaped every line of code:

> **Numbers come from data, never from the AI.** Every price, percent, market cap and volume is fetched from CoinGecko (and the real stock price from Finnhub) in the request that shows it. The language model only reads tool results and writes sentences. Its two-line research note is thrown away if it contains a single digit.

> **The wallet signs, the bot never does.** StockGecko has no spending key. It prepares an unsigned swap, and you approve it in Phantom, Solflare or Backpack.

> **Try it before it costs anything.** Practice mode gives every user $1,000 of pretend money at live prices, so the first trade takes two taps and no wallet.

---

## 03. What it does

| Area | Command or tap | What you get |
|---|---|---|
| Practice | `/practice`, 🎮 | $1,000 pretend cash, one-tap buys and sells at live CoinGecko prices, P&L, a shareable card |
| Research | `/research NVDA`, "should I buy NVDA?" | Six checks computed in code, a two-sentence plain-words note, a suggested alert you set in one tap |
| Premium | `/premium`, `/premium NVDA` | Token vs real stock, the biggest gaps, and one price across every tokenized NVIDIA |
| Prices | `/stock NVDA`, `/top`, `/why NVDA` | Price card with 24h/7d/30d and a 7-day sparkline, top movers, own move or sector move |
| Baskets | `/basket NVDA TSLA AAPL 30` | An equal-weight mix with blended performance, practice or real |
| Alerts | `/watch`, `/target`, ⚖️ ±2% | A big move, a price level, or a premium gap, checked every 5 minutes |
| Daily brief | `/subscribe` | Top and bottom movers plus your watchlist, at your hour, in your timezone |
| Buying | `/connect`, `/buy NVDA 10` | Link once, then buy with a wallet approval; daily limits apply |
| Portfolio | `/portfolio` | Your xStocks valued by CoinGecko, P&L on what you bought here, a card image |
| Chat | anything in plain words | "how's NVDA?", "top movers this week", "is NVDAx above the real stock?" |
| Your data | `/privacy`, `/forget` | What is stored, and one command to delete all of it |

---

## 04. Token vs real stock

*Built 6 December 2026, during the hackathon, as a separate feature.*

The premium tracker answers one question: **how far is the token from the share it represents?**

```
premium % = (token price ÷ real stock price − 1) × 100

token price       CoinGecko, xStocks category (the on-chain market price)
real stock price  Finnhub quote (the Nasdaq / NYSE price, or the last close)
every issuer      CoinGecko /rwas: one price across all tokenized versions
```

CoinGecko's own RWA guide says tokenized data is the on-chain price and that the underlying stock's price must come from a third-party provider. It names Finnhub, so that is the source used.

What it shows:

- **On every stock card:** `⚖️ Real NVDA $138.81 (Fri close, Finnhub): token -3.18% discount`
- **`/premium`:** the 8 biggest gaps among the 20 most traded xStocks.
- **`/premium NVDA`:** both prices, the gap in plain words, and *All tokenized NVDA (14 tokens, CoinGecko RWA)*, which tells you whether the gap is xStocks-specific or shared by every issuer.
- **Alerts:** one tap at ±2%. Checked every 5 minutes, at most once per stock every 6 hours.

Guards, because a wrong premium is worse than none:

| Situation | What the bot does |
|---|---|
| US market closed | Labels the price "Fri close" and pauses premium alerts until the market opens |
| Token price older than 15 minutes | Shows no premium at all |
| Gap over 25% | Says "the token may not be 1 share" instead of calling it a premium |
| Gap under 0.005% | Says "at par", never "-0.00%" |
| Finnhub slow | 10-second budget, 8 requests at a time, misses cached for a minute |

> **Tip.** On a weekend, the biggest discounts tend to be MSTR and COIN, companies that move with crypto. The tokens keep trading through the weekend while the shares wait for Monday.

---

## 05. Architecture

```mermaid
flowchart LR
    U[You in Telegram] -->|messages, taps| W[Webhook and bot<br/>Vercel, Python]
    W -->|prices, RWA| CG[CoinGecko API]
    W -->|real stock quote| FH[Finnhub]
    W -->|words only| AI[OpenServ model]
    W <-->|alerts, orders, practice| R[(Upstash Redis)]
    W -->|quote, unsigned swap| J[Jupiter]
    W -->|balances, simulate, confirm| S[Solana RPC]
    U -->|approve| WL[Phantom / Solflare]
    WL -->|signed swap| S
    C[cron-job.org<br/>every 5 min] -->|tick| W
```

| Part | File | Job |
|---|---|---|
| Bot and menus | `bot.py` | Commands, buttons, replies; edits one message in place |
| Market data | `coingecko.py` | One shared, cached CoinGecko universe; stale-safe |
| Real stock prices | `reference.py` | Finnhub quotes, premiums, CoinGecko RWA aggregate |
| Research and tools | `tools.py` | Six research checks, baskets, portfolio, Jupiter quotes |
| AI | `agent.py` | Picks tools, writes words; never invents numbers |
| Alerts and brief | `alerts.py` | Watch, target, premium alerts, daily brief, late swaps |
| Practice | `paper.py` | Pretend portfolio, locked per user |
| Buying | `api/order.py`, `api/dl.py`, `public/sign.html` | Build, approve, broadcast, confirm on-chain |
| Wallet link | `api/connect.py`, `deeplink.py`, `public/connect.html` | Signed-message or Phantom/Solflare deeplink proof |
| Limits | `policy.py` | Per-order and daily caps, reserved atomically |
| Schedule | `api/cron.py` | One `tick` every 5 minutes runs everything |

![Architecture](docs/architecture.svg)

---

## 06. How the CoinGecko API is used

CoinGecko supplies every token number in the bot. The universe is fetched once, cached for 90 seconds and shared by all users, with the last good snapshot served (and labelled with its age) if a refresh fails.

| Endpoint | Used for |
|---|---|
| `/coins/markets` (xStocks category, `price_change_percentage=24h,7d,30d`, `sparkline=true`) | The whole universe: prices, changes, market cap, volume and the 7-day sparkline, in one call. Powers cards, research, `/top`, baskets, alerts, the brief and practice fills |
| `/coins/{id}` | A token's Solana mint and decimals, for swaps |
| `/coins/list?include_platform=true` | Mint-to-stock map, so `/portfolio` can value any wallet |
| `/rwas/list`, `/rwas/{id}` | One price across every tokenized version of a stock (14 for NVIDIA), shown with `/premium` |
| `/simple/price` | SOL price, only to show network fees in dollars |

Every screen that shows data ends with `Data: CoinGecko · HH:MM UTC` (plus `stock prices: Finnhub` where a real-stock price appears).

---

## 07. How Solana is used

| Step | How |
|---|---|
| Prove a wallet is yours | Sign a free message (ed25519, checked with PyNaCl), or a Phantom/Solflare deeplink whose session is signed by the wallet's own key and must be under 15 minutes old |
| Read holdings | `getTokenAccountsByOwner` across both token programs, valued with CoinGecko |
| Check you can afford it | USDC and SOL balances, including rent for a new token account, checked in chat before any link is made |
| Get the swap | Jupiter quote at 1.5% max slippage; the unsigned transaction is dry-run with `simulateTransaction` first |
| Sign | In your wallet. Deeplink path: Phantom/Solflare `signTransaction`, then the bot broadcasts the signed bytes once |
| Confirm | "Bought" only after `getTransaction` shows the transaction confirmed, signed by your wallet, and your balance of that stock up by at least the guaranteed minimum |
| Late confirmations | Checked for up to 20 s while you wait, then by the 5-minute cron. A swap Solana never saw after 3 minutes is reported as not sent, and your limit is freed |

---

## 08. A buy, step by step

```
you tap  💸 Buy (real money) → NVDA → $10
  │
  ├─ exact ticker only            (/buy N 10 asks "did you mean NKE?", never guesses)
  ├─ prices fresh (< 10 min)?     (otherwise: refuse)
  ├─ USDC ≥ $10, SOL ≥ fees?      (otherwise: "add USDC" in chat, no link)
  ├─ reserve $10 of today's limit (atomic; released if the order expires or fails)
  │
  ▼
order ready, valid 10 minutes   →  🔏 Approve in Phantom
  │
  ├─ Jupiter quote; refuse if > 10% from CoinGecko
  ├─ simulate the swap; refuse if it would fail
  ▼
your wallet shows the swap  →  you approve
  │
  ├─ broadcast once (a second page load says "Already sent")
  ├─ confirmed + signed by you + NVDA arrived ≥ minimum?
  ▼
✅ Bought $10 of NVDA · Solscan link · shares recorded for P&L
```

---

## 09. Risk rules

| Rule | Value | Why |
|---|---|---|
| Max per order | $250 | Limits a mistake |
| Max per day | $1,000 | Reserved atomically, so 20 quick taps can't pass it |
| Price check | Refuse if Jupiter is > 10% from CoinGecko | Catches a thin or broken pool |
| Slippage | 1.5%, minimum shown before you approve | Thin tokens failed at 0.5% |
| Priority fee | Capped at 0.0001 SOL | No surprise fees |
| Liquidity floor | $250k 24h volume, $1M market cap | Thin markets aren't priced or bought |
| Stale data | No buys or practice fills on prices older than 10 minutes | A buy must match today's market |
| Double taps | Same button within 4 seconds runs once; one confirm at a time | No accidental second order |
| Regions | Every buy screen says xStocks aren't offered to US persons, UK, Canada, Australia | The issuer's restriction, stated up front |
| US block | Before the first wallet link or buy, you confirm you're outside the US and not a US person. The wallet-link and sign pages also refuse US connections (Vercel's IP country). Research and practice stay open | Tokenized stocks aren't offered in the US |

---

## 10. Decisions

<details>
<summary>Six trade-offs: no custody, no sell button, AI for words only, and more</summary>

1. **No custody.** Bots like Trojan hold a key per user so trades are one tap. That model makes a solo builder responsible for everyone's funds, so StockGecko asks for a wallet approval on every real buy and offers practice mode for the one-tap feel.
2. **No sell button.** Selling stays in your wallet. Fewer money paths, fewer ways to get it wrong.
3. **AI for words only.** The model chooses tools and phrases results. The research note is rejected if it contains a digit.
4. **One message, edited in place.** Taps update the same message instead of filling the chat.
5. **Finnhub over a free issuer feed.** The issuer's own price isn't an independent check on its token.
6. **One 5-minute tick from an outside scheduler.** GitHub's scheduler ran "every 5 minutes" every 6 to 8 hours in practice. It stays as a backup, and every alert is claimed once so overlapping runs can't double-send.

</details>

---

## 11. What is true and what is not

<details>
<summary>What's been observed live, what's only tested, and what hasn't happened yet</summary>

> **Important.** This chapter separates what has been seen working from what has only been tested.

| Claim | Status |
|---|---|
| Live CoinGecko prices, research, premiums (incl. RWA aggregate), practice, alerts and the 5-minute tick | **Observed** on the live bot |
| Wallet link by signed message | **Observed** with Phantom |
| Buy flow up to the balance check ("add USDC") | **Observed** |
| Jupiter swaps for $5 of NVDA and TSLA pass Solana simulation | **Observed** (simulated, not sent) |
| Phantom/Solflare one-tap deeplink signing, double-send and race protections | **Tested** against fake wallets and replayed or tampered replies; the real buy above used the web approve page |
| A real swap landing on Solscan | **Observed** on 6 Dec 2026: $2 USDC → 0.014813 NVDAx through Jupiter, approved on the web sign page, reported as "✅ Bought" only after the on-chain check. [Transaction](https://solscan.io/tx/9D1SCvieNQwuJ4PrhxKGznvF3JomkRrGknpoiyZNV5jBSEuXMikzRTgH3nL4T1Tz6xjzyBdTfThrC34vdeUUT9E) Second buy, after the timeout fix: $1.50 USDC → TSLAx, recorded for the demo. [Transaction](https://solscan.io/tx/HKNT6CU3EykTMEodoqNgiufyC9EZo9L3aNYCyyr91KUEyC9KZa26bckZFQbJwzKctuCuFwKNKC1JMMeuA5vUShn) |
| Solflare deeplink session format | **Not yet observed** with a real Solflare app; the web link page is the fallback |
| Phantom's "new domain" warning on the approve page | **Expected** until Phantom reviews the domain |

</details>

---

## 12. Run it yourself

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in your own values
python bot.py               # local long polling
```

For production: deploy to Vercel, set the variables below, open `/api/webhook?register=<TELEGRAM_WEBHOOK_SECRET>` once, and point a 5-minute scheduler at `/api/cron?job=tick` with `Authorization: Bearer <CRON_SECRET>`.

| Variable | Needed for |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` | The bot |
| `COINGECKO_API_KEY`, `COINGECKO_PLAN` | Market data (`demo` or `pro`) |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | Alerts, orders, practice |
| `SERV_API_KEY` | Plain-language chat |
| `FINNHUB_API_KEY` | Real stock prices for premiums |
| `JUPITER_API_KEY` | Optional. Free server key; without it, Jupiter's older keyless endpoint is used |
| `SOLANA_RPC_URL` | Optional. Defaults to the public Solana mainnet RPC |
| `CRON_SECRET`, `APP_URL`, `BOT_USERNAME` | Scheduler and links |

No keys are in this repository; `.env` is gitignored.

---

Not financial advice. Token prices: CoinGecko API. Stock prices: Finnhub. Not affiliated with CoinGecko.
