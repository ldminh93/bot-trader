# Futures Operator

A paper-first Binance USDT-M Futures trading bot with a Next.js operations console and a Django execution engine.

## Safety model

Paper trading is the default and works without Binance credentials. Real orders require every gate below:

1. `ENABLE_LIVE_TRADING=true` on the backend.
2. An active encrypted Binance API credential.
3. Explicit `live_mode_requested=true` in the user bot configuration.
4. Successful symbol precision and minimum-notional validation.

For fixed symbols, automated trend strategies follow the account-wide live switch. Classic and manual fixed-symbol entries remain paper. With BINANCE_TESTNET=true signed orders go to Testnet. In Settings, store credentials for the selected environment and test the connection. Enable "Live trading for all scanner coins" and save only when ready. Turning it off stops new live entries. Keep the server gate and credentials available for management of existing live positions.

### Breakout A

The breakout_1h option now runs A for new entries. Prior tags retain their original exits. A uses the previous 24 hours, a 0.15 ATR20 buffer and the last two closed 5m candles of the signal hour, with the session filters. Entries against BTC's 4h trend (close, EMA50 and EMA200 in order) are skipped for every symbol, including BTCUSDT; the coin's own 4h trend is not checked. The signal hour's volume must be at least 1.5 times its 168-hour average (signal hour included); a skipped signal is written to the bot log with both volumes. Its initial stop distance is 1.6 times the distance from the fill to the original 2.5 ATR stop. At 0.65 times the original distance (minimum move 0.35%), the bot moves the stop once to 0.30% beyond entry before costs. It keeps the full position until a stop or opposite 72h channel exit. A running worker is required to detect this trigger and move the exchange stop. An outage leaves the last accepted stop in effect. The price shown as Lock trigger is not a partial exit. Position size shrinks as the stop widens, so planned loss before costs stays at 3.4% of base notional (margin x leverage), or less when the 1.5x size cap applies.

Keep withdrawals disabled on every API key. Start on Binance Futures testnet and validate the strategy with paper data before considering live mode.

## Stack

- Next.js 15, TypeScript, Tailwind CSS 4, shadcn-compatible components, Recharts
- Django 5, Django REST Framework, Simple JWT
- Django Channels with JWT-authenticated WebSockets
- PostgreSQL, Redis, Celery worker and beat
- Binance USDT-M Futures REST API and market data WebSockets
- Docker Compose

## Quick start with Docker

Copy the environment file:

```bash
cp .env.example .env
```

Generate a Fernet key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Place the result in `FERNET_KEY`, then start the stack:

```bash
docker compose up --build
```

The backend container runs migrations on startup. To create an administrator:

```bash
docker compose exec backend python manage.py createsuperuser
```

Open:

- Frontend: http://localhost:3333
- Django admin: http://localhost:8080/admin/
- API status: http://localhost:8080/api/status

With the example environment, configure the BTCUSDT and SOLUSDT paper scanner for the admin who generates signals:

```bash
docker compose exec backend python manage.py configure_fixed_scanner YOUR_ADMIN_USERNAME
```

For an existing deployment, add `TRADING_FIXED_SYMBOLS=BTCUSDT,SOLUSDT` to its environment and rebuild/recreate the services before running the command. The command pauses entries on the admin's other symbols and turns off top-mover registration. Existing positions remain eligible for management. Clear `TRADING_FIXED_SYMBOLS` if you want to use the legacy scanner.

The feed service writes Binance mark prices and best bid/ask to Redis. New entries require a recent quote and an acceptable spread, and automated entries evaluate closed candles with 15m/1h defaults. The position task checks paper SL/TP roughly once per second using mark price for triggers and bid/ask for simulated fills when available. The signal scheduler runs every 20 seconds. Missing or stale quotes block entries, and market decisions require real candles.

## Comparing strategies

Select a strategy in the dashboard's Backtest panel. **Relaxed trend filters** lowers the score threshold to 45 and uses a distance-to-MA entry check. **MA7 or MA25 pullback** accepts a retest of either moving average. Both profiles keep higher-timeframe alignment and drop the additional confirmed-state and MA7-slope requirements. The panel reports net PnL, win rate, profit factor and closed-trade drawdown.

On 15m, select a 48-hour or 7-day sample. The replay uses 1m contract candles for simulated execution. If both a stop and a target are inside one execution candle, the stop is applied first.

The replay uses the next candle's open for entry, an estimated 2 bps per side for spread and slippage, 5 bps per side for taker fees, and Binance historical funding. Contract OHLC approximates live mark-price triggers and actual fills. The replay omits account-wide history controls. To test separate historical windows, send `end_ms` (UTC epoch milliseconds) to `POST /api/bot/backtest`. Per-symbol paper results are available via `GET /api/trades/stats?mode=paper&symbol=BTCUSDT`.

## Local development

Backend:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
python backend/manage.py migrate
python backend/manage.py runserver 0.0.0.0:8080
```

In separate terminals:

```bash
cd backend && ../.venv/bin/celery -A config worker -l info
```

```bash
cd backend && ../.venv/bin/celery -A config beat -l info
```

With `TRADING_FIXED_SYMBOLS` set, also run the price feed:

```bash
python backend/manage.py stream_market_prices
```

Frontend:

```bash
cd frontend
nvm use
npm install
npm run dev
```

The frontend requires Node 20. Run `nvm use` inside `frontend` before installing dependencies or starting Next.js.

Redis must be reachable at `REDIS_URL` for Channels and Celery. SQLite is used automatically when `DATABASE_URL` is absent; PostgreSQL is used by Docker Compose.

## Environment variables

Backend:

- `DJANGO_SECRET_KEY`
- `DATABASE_URL`
- `REDIS_URL`
- `BINANCE_TESTNET=true`
- `ENABLE_LIVE_TRADING=false`
- `FERNET_KEY`
- `CORS_ALLOWED_ORIGINS`

Local Django and Celery processes load backend-safe values from the project-root `.env`.
Docker-only `DATABASE_URL` and `REDIS_URL` values are left to Docker Compose, so local
development keeps its SQLite and localhost defaults. Restart every backend, Celery
worker, and Celery beat process after changing trading environment flags.

Frontend:

- `NEXT_PUBLIC_API_URL=http://localhost:8080/api`
- `NEXT_PUBLIC_WS_URL=ws://localhost:8080/ws`

## API

- `POST /api/auth/register`
- `POST /api/auth/login`
- `GET /api/bot/config`
- `PUT /api/bot/config`
- `POST /api/bot/start`
- `POST /api/bot/stop`
- `GET /api/market/snapshot?symbol=BTCUSDT`
- `GET /api/trades`
- `GET /api/trades/stats`
- `GET /api/diagnostics?start=YYYY-MM-DD&end=YYYY-MM-DD&mode=all|paper|live&window=1h|4h|24h`
- `GET /api/logs`
- `POST /api/binance/credentials`
- `GET /api/binance/connection-test`

WebSocket updates are available at `/ws/bot/?token=<access-token>`.

### Diagnostics

Every entry decision the master (admin) account's bot makes is recorded in the `SignalDecision` ledger, either `taken` or rejected by a named gate. Celery beat fills in what the market did 1h / 4h / 24h later (`resolve_decision_outcomes`, every 5 minutes, real exchange candles only; outcomes stay `pending` if Binance is unreachable) and prunes rows older than 90 days (`prune_signal_decisions`, daily). Closed trades also store `r_multiple` and MFE/MAE (`mfe_r`, `mae_r`, `mfe_pct`, `mae_pct`). The `/diagnostics` page shows gate value, score and grade calibration, expectancy by setup tag and regime × side, and exit quality. It is read-only and never changes entry or exit behavior.

## Strategy implementation

The engine calculates SMA 7/25/99, ATR 14, ADX 14, volume MA20, taker-volume delta, CVD, slopes, and recent swing levels. It classifies the signal timeframe as SIDEWAY, EARLY, CONFIRMED, or WEAK uptrend/downtrend. Scores combine trend state, moving-average direction, price location, three-candle delta, CVD, open interest, funding, top-trader positioning, and volume expansion.

Entries require a score of at least 75, an EARLY or CONFIRMED trend state, available daily risk, no conflicting open position, and a valid location relative to MA25. EARLY states use 50% of configured risk; CONFIRMED states use 100%. Position sizing uses account risk divided by stop distance. Paper positions take 30% at 1R, 40% at 2R, leave 30% for 3R or the ATR trail, and move the stop to breakeven at 1R. Early exits require any three configured 15m deterioration conditions, and opposite entries wait for a newly closed signal candle.

## Tests

```bash
cd backend
pytest
```

The suite covers indicator calculations, trend classification, signal scoring, risk sizing, paper fills, fees, partial exits, and breakeven behavior.
