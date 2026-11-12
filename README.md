# BTC Signal Lab

A React dashboard and Python API for a read-only BTC/USDT research signal. The UI separates technical/derivatives evidence, CoinGecko market and supply context, and Bitcoin news headlines. It never places orders and does not request Binance credentials.

## Run locally

Python 3.10+ and Node.js 20+ are recommended.

### Backend (terminal 1)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
uvicorn backend.api:app --reload --port 8000
```

The API has a read-only health check at `http://localhost:8000/api/health`, dashboard payload at `http://localhost:8000/api/analysis`, historical simulation at `http://localhost:8000/api/backtest?interval=1h`, and paper controls under `/api/paper/` (`status`, `settings`, `enable`, `pause`, `flatten`). The dashboard has the same paper controls.

### Frontend (terminal 2)

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Optionally set `COINGECKO_DEMO_API_KEY` before starting the backend to pass your CoinGecko Demo API key. Set `CORS_ORIGINS` to a comma-separated list if the frontend runs on a different origin. The frontend can use another API host through `VITE_API_URL`.

## Deploy on Render and receive Telegram alerts

The repository includes a `render.yaml` Blueprint and a multi-stage `Dockerfile`. Connect this repository to Render and create a Blueprint from `render.yaml`. It deploys the dashboard and API together as the `ocean-bot` web service, with a persistent disk mounted at `/var/data` for the SQLite paper ledger. The disk requires a paid Render service plan. The app's paper-trading controls remain paper-only.

To configure Telegram:

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot`, and choose the display name **Ocean Bot** plus an available username ending in `bot` (for example, `OceanSignalBot`). Keep the token private.
2. Open the new bot using its `t.me/...` link and press **Start** so Telegram creates a chat with it.
3. In Render, open the `ocean-bot` service's **Environment** settings and add `TELEGRAM_BOT_TOKEN` with the BotFather token and `TELEGRAM_CHAT_ID` with your Telegram chat ID. Save; Render will redeploy.
4. The bot sends qualified LONG/SHORT alerts once per fully closed candle, after the app's price, news, and data-quality gates pass. Alerts include the indicative entry zone, stop, and target. It does not place exchange orders. No Telegram credentials are needed in the repository or frontend.

To find a private chat ID, after pressing **Start**, call Telegram's `getUpdates` method using the token privately and read `message.chat.id` in the returned update. Keep the token out of screenshots, source code, and chat messages; if it is exposed, revoke it with BotFather and replace the Render secret. The bot's display name can be Ocean Bot, but its username must be unique and end in `bot`.

Render's default filesystem is ephemeral, so keep the configured persistent disk attached to preserve the paper ledger. The bot's polling loop runs inside the web service; choose an always-on plan if alerts must continue while nobody is viewing the dashboard. The dashboard and paper-control API are publicly reachable at the Render service URL, so share that URL carefully.

## Analysis design

- **Technical / derivatives:** Binance spot candles, EMA12/EMA26, RSI(14), Bollinger Bands (20, 2σ), ATR, relative volume, candle formations, a 20-bar OHLCV liquidity-sweep heuristic, and Binance USDⓈ-M funding. The LONG/SHORT/WAIT output is a transparent rule score, not a probability.
- **Fundamental context:** CoinGecko Bitcoin market capitalization, volume, supply, all-time-high distance, and 24h/7d/30d returns. These slow-moving metrics are displayed separately and excluded from the short-term vote.
- **News:** CoinDesk and Bitcoin Magazine RSS headlines filtered for Bitcoin relevance. Headlines and source links are shown for human review. The app does not claim to infer article sentiment, materiality, or causality.

Signals are labeled `BUY / LONG`, `SELL / SHORT`, or `WAIT · NO TRADE`, with the selected candle interval and its close time. Technical calculations exclude Binance's still-forming candle. The API response includes provider/endpoint provenance and timestamps. The dashboard does not generate fallback prices, candles, headlines, or metrics: if the required Binance candle feed fails, it displays no signal. CoinGecko and RSS failures are shown as unavailable. News theme tags are keyword heuristics and are not fact checks; follow each source link before relying on a headline.

## Entry and risk display

For a directional signal, the dashboard shows an indicative entry zone around the live Binance spot ticker, a stop level one ATR beyond the zone, a 1.5R target, and a time expiry at the next selected-timeframe candle close. These are transparent formulas, not learned or validated execution levels. A user-entered dollar risk budget optionally estimates BTC size as budget divided by stop distance per BTC; fees, spread, funding, slippage, leverage, and liquidation risk are excluded. No orders are sent.

## Historical strategy check

The backtest endpoint fetches up to 1,000 closed Binance Spot candles for the selected interval. It only evaluates a signal after candle close, enters at the next candle open, uses a 1 ATR stop and 1.5R target, and exits after 12 candles if neither is reached. It applies a modeled 10 basis-point round-trip cost, compounds equal-notional trade returns, and counts a stop first when both stop and target occur in one OHLC candle. The UI shows net return, win rate, profit factor, expectancy, drawdown, sample dates, and recent trades. This is a short historical diagnostic—not a point-in-time replay of all live news/fundamental gates, not an out-of-sample validation, and not evidence of future performance. Cost assumptions and unmodeled funding/spread/market impact can materially change results.

Binance Spot candle and ticker requests try Binance's documented public market-data base endpoints in order. HTTP 418/429 rate-limit responses stop retries to respect Binance backoff. CoinGecko is an independent USD price cross-check; if its timestamp is over 30 minutes old, it is marked stale, and if its fresh quote differs from Binance by more than 1.5%, the direction is withheld and the app reports WAIT. A failed Binance candle feed has no synthetic or CoinGecko-candle fallback, because CoinGecko's OHLC availability/granularity depends on the plan and may not match the selected timeframe.

Data providers may rate-limit or become unavailable. CoinGecko market statistics are aggregated and may use different venues/currencies than Binance BTCUSDT. RSS feeds may be delayed or incomplete. Missing provider data should not be treated as neutral market evidence.

## Important limits and next steps

This is a research interface with an autonomous **paper-only** simulation loop, not a validated professional trading system. No strategy can promise a 98% success rate or profits. The paper engine starts paused, requires a manual enable action, uses one open position maximum, caps planned risk at 2% of virtual starting balance, caps daily loss at 10%, caps exposure at 100% of virtual equity, and stores its ledger in `backend/paper_trading.sqlite3`. `PAPER_DB_PATH` can point it elsewhere. It requires a consistent CoinGecko price cross-check and available RSS coverage with no recent keyword risk flag before opening a paper trade. It uses Binance Spot market data only; it never sends exchange orders or accesses balances/API keys. Funding is recorded as analysis context but is not required to start the simulation.

The price-monitor worker polls market data every five seconds, independently from a signal worker that refreshes full analysis about once per minute. It manages a simulated position with an ATR stop, target, and timeframe expiry. Provider outages pause new entries; when spot data is unreachable, the worker cannot update a simulated stop until the feed recovers. The virtual risk budget is an estimate: gaps, polling delays, and simplified fees can exceed it. Longer walk-forward validation and paper operation through varied market regimes are still needed before the strategy could be considered reliable. Real-money execution is deliberately out of scope.
