import hashlib
import hmac
import json
import logging
import math
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

import httpx
from django.conf import settings
from redis import Redis
from redis.exceptions import LockError, RedisError

from .market_feed_service import MarketDataUnavailable, latest_mark_quote

logger = logging.getLogger(__name__)

# Exchange-wide trading rules (tick/step size, min notional) change on the
# order of days-to-weeks, not per-request — fetching the full /fapi/v1/exchangeInfo
# payload (metadata for every symbol on the exchange) on every single order
# placement/close is pure waste, and was a direct contributor to tripping
# Binance's per-IP request-weight ban (error -1003 / HTTP 418) once bot cycles
# started running at their intended concurrency. Cache it process-wide.
_EXCHANGE_INFO_CACHE: dict | None = None
_EXCHANGE_INFO_CACHE_AT = 0.0
_EXCHANGE_INFO_TTL_SECONDS = 3600
_exchange_info_lock = threading.Lock()

# The 24hr-ticker snapshot behind "top movers" is the same for every caller
# at any given moment, but was being re-fetched from scratch per user: once
# per manual scan-button click, and once per *user* inside the scheduled
# auto_register_top_movers loop (tasks.py) every 15 minutes. That endpoint
# (/fapi/v1/ticker/24hr, all symbols) is one of Binance's heaviest, and N
# users meant N redundant weight-40 calls for identical data — a direct
# contributor to tripping the per-IP -1003 ban. Cache it in Redis (not a
# process-local global, since the Django/daphne process and the Celery
# worker process both need to share it) so every caller within the TTL
# window reuses one fetch.
_redis_client = Redis.from_url(settings.REDIS_URL)
_TICKERS_CACHE_TTL_SECONDS = 20
_TICKERS_CACHE_KEY_PREFIX = "binance:tickers24hr:"

# Same redundancy problem as the tickers cache above, but bigger: every
# user's scanner coin list is force-mirrored from admin's (see
# coin_mirror_service.mirror_admin_coins_to_regular_users), so N users end up
# with N separate TradingBotConfig rows for the *same* symbol/timeframe.
# run_active_bots processes every config unconditionally every 30s cycle
# with no cross-config dedup, so klines/market_metrics for one popular
# symbol were being fetched once per mirrored user for identical data —
# multiplying real request weight by however many users are mirrored, on
# top of however many scanner coins exist. Cache both per (symbol,
# timeframe) so only the first bot cycle to need it each window pays for
# the Binance round-trip.
_KLINES_CACHE_TTL_SECONDS = 20
_METRICS_CACHE_TTL_SECONDS = 20

# Once Binance returns 418/429, every further request from this IP during the
# ban window still counts against it and can push a short ban into a much
# longer repeat-offender one. Track the ban in Redis (not a process-local
# global) so it's shared by every Gunicorn/Daphne worker process and Celery
# worker sharing this IP, and refuse to make any more HTTP calls until it
# lifts, instead of finding out via another 418 per bot cycle. A per-process
# global would let each worker process independently rediscover the ban via
# its own 418, multiplying exactly the repeat-offender risk this is meant to
# prevent.
_BAN_KEY = "binance:banned_until"
_BAN_FALLBACK_SECONDS = 120.0
_BANNED_UNTIL_RE = re.compile(r"banned until (\d+)")
_SET_BAN_IF_LATER_SCRIPT = _redis_client.register_script(
    """
    local current = redis.call('GET', KEYS[1])
    local candidate = tonumber(ARGV[1])
    if (not current) or (candidate > tonumber(current)) then
        redis.call('SET', KEYS[1], candidate)
        redis.call('PEXPIREAT', KEYS[1], math.floor(candidate * 1000))
    end
    """
)


def _get_banned_until() -> float:
    try:
        value = _redis_client.get(_BAN_KEY)
    except RedisError:
        # Fail open: a Redis outage should degrade to "ban tracking is
        # unavailable", not "every Binance call raises" — the ban check is
        # an optimization to avoid tripping -1003, not something correctness
        # depends on.
        logger.warning("Could not read Binance ban state from Redis; assuming not banned", exc_info=True)
        return 0.0
    return float(value) if value is not None else 0.0


def _record_ban(response: "httpx.Response") -> None:
    cooldown = None
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            cooldown = float(retry_after)
        except ValueError:
            cooldown = None
    banned_until_ms = None
    if cooldown is None:
        try:
            body = response.json()
            match = _BANNED_UNTIL_RE.search(str(body.get("msg", "")))
        except ValueError:
            match = None
        if match:
            banned_until_ms = int(match.group(1))
    if banned_until_ms is not None:
        candidate = banned_until_ms / 1000.0
    else:
        # No ban-until timestamp available (e.g. a plain 429): back off,
        # doubling if we get hit again before the previous ban lifted —
        # Binance escalates repeat-offender bans, so blindly retrying at a
        # fixed interval risks turning a 2-minute ban into a multi-hour one.
        current = _get_banned_until()
        base = cooldown if cooldown is not None else _BAN_FALLBACK_SECONDS
        if time.time() < current:
            base = max(base, (current - time.time()) * 2)
        candidate = time.time() + base
    try:
        _SET_BAN_IF_LATER_SCRIPT(keys=[_BAN_KEY], args=[candidate])
    except RedisError:
        logger.warning("Could not persist Binance ban state to Redis", exc_info=True)


def _check_not_banned() -> None:
    remaining = _get_banned_until() - time.time()
    if remaining > 0:
        raise BinanceAPIError(
            418,
            -1003,
            f"IP is banned by Binance for {remaining:.0f} more second(s); refusing to send more requests",
        )


def _with_singleflight_cache(cache_key: str, ttl: int, fetch_fn):
    """Read-through Redis cache guarded by a per-key lock.

    A plain check-then-set cache (what fetch_klines/market_metrics/
    _fetch_24hr_tickers used to do directly) is vulnerable to a stampede: once
    mirroring made N users share the same scanner symbols
    (coin_mirror_service.mirror_admin_coins_to_regular_users), run_active_bots
    dispatches their configs concurrently, so N threads can all miss the cache
    for the same key at the same instant and all hit Binance at once — which
    is what multiplied real request weight enough to trip the per-IP -1003
    ban. Only the first caller per key does the fetch; the rest block on the
    lock and then read the cache entry it just wrote.

    fetch_fn returning None means "don't cache this" (e.g. an upstream error
    that should fall through to mock data without poisoning the cache).
    """
    cached = _redis_client.get(cache_key)
    if cached is not None:
        return json.loads(cached)
    lock = _redis_client.lock(f"{cache_key}:lock", timeout=45, blocking_timeout=15)
    acquired = lock.acquire()
    try:
        # Re-check: whoever held the lock before us may have just filled it.
        cached = _redis_client.get(cache_key)
        if cached is not None:
            return json.loads(cached)
        result = fetch_fn()
        if result is not None:
            _redis_client.set(cache_key, json.dumps(result), ex=ttl)
        return result
    finally:
        if acquired:
            try:
                lock.release()
            except LockError:
                pass


def _finite_float(value, default: float = 0.0) -> float:
    """float() silently returns inf for out-of-range numeric literals (no
    exception), so a malformed/extreme API field must be scrubbed before it
    reaches a DecimalField — Django rejects inf/nan outright on save."""
    value = float(value)
    return value if math.isfinite(value) else default


@dataclass(frozen=True)
class SymbolRules:
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal


class BinanceAPIError(RuntimeError):
    def __init__(
        self, status_code: int, code: int | None, message: str, endpoint: str | None = None
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.endpoint = endpoint
        code_label = f" {code}" if code is not None else ""
        endpoint_label = f" [{endpoint}]" if endpoint else ""
        super().__init__(f"Binance API error{code_label}{endpoint_label}: {message}")


class BinanceService:
    def __init__(self, api_key: str = "", api_secret: str = "") -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.public_base_url = "https://fapi.binance.com"
        self.base_url = (
            "https://testnet.binancefuture.com"
            if settings.BINANCE_TESTNET
            else "https://fapi.binance.com"
        )

    def _get(self, path: str, params: dict | None = None) -> dict | list:
        _check_not_banned()
        response = httpx.get(f"{self.public_base_url}{path}", params=params, timeout=10)
        if response.status_code in (418, 429):
            _record_ban(response)
        response.raise_for_status()
        return response.json()

    def _signed_request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        base_url: str | None = None,
    ) -> dict | list:
        if not self.api_key or not self.api_secret:
            raise ValueError("API key and secret are required for signed requests")
        _check_not_banned()
        payload = {**(params or {}), "timestamp": int(time.time() * 1000), "recvWindow": 5000}
        query = urlencode(payload)
        signature = hmac.new(self.api_secret.encode(), query.encode(), hashlib.sha256).hexdigest()
        response = httpx.request(
            method,
            f"{base_url or self.base_url}{path}?{query}&signature={signature}",
            headers={"X-MBX-APIKEY": self.api_key},
            timeout=15,
        )
        if response.is_error:
            if response.status_code in (418, 429):
                _record_ban(response)
            try:
                error = response.json()
            except ValueError:
                error = {}
            raise BinanceAPIError(
                response.status_code,
                error.get("code"),
                error.get("msg") or response.reason_phrase,
                endpoint=f"{method} {path} {(params or {}).get('symbol', '')}".strip(),
            )
        return response.json()

    def fetch_klines(
        self, symbol: str, interval: str, limit: int = 150, *,
        require_real: bool = False, start_time: int | None = None, end_time: int | None = None,
    ) -> list[dict]:
        cache_key = f"binance:klines:{symbol.upper()}:{interval}:{limit}"
        params = {"symbol": symbol.upper(), "interval": interval, "limit": limit}
        if start_time is not None:
            params["startTime"] = start_time
            cache_key += f":{start_time}"
        if end_time is not None:
            params["endTime"] = end_time
            cache_key += f":end:{end_time}"

        def fetch() -> list[dict] | None:
            try:
                rows = self._get("/fapi/v1/klines", params)
            except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError):
                return None
            return [
                {
                    "timestamp": row[0],
                    "close_timestamp": row[6],
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                    "taker_buy_volume": float(row[9]),
                }
                for row in rows
            ]

        ttl = 3600 if end_time is not None else _KLINES_CACHE_TTL_SECONDS
        candles = _with_singleflight_cache(cache_key, ttl, fetch)
        if require_real and not candles:
            raise MarketDataUnavailable(f"{symbol} {interval} Binance candles are unavailable.")
        return candles if candles is not None else self._mock_klines(symbol, interval, limit)

    def fetch_klines_range(
        self, symbol: str, interval: str, start_ms: int, end_ms: int
    ) -> list[dict] | None:
        """Real exchange candles for [start_ms, end_ms], oldest first.

        Unlike fetch_klines this never falls back to mock data and bypasses
        the shared cache: it feeds diagnostics, where fabricated candles would
        silently corrupt results. Returns None on any failure (ban, HTTP or
        parse error) so callers can leave the work pending and retry.
        """
        candles: list[dict] = []
        cursor = int(start_ms)
        try:
            for _ in range(10):  # 10 x 1500 candles is far beyond any window we request
                rows = self._get(
                    "/fapi/v1/klines",
                    {
                        "symbol": symbol.upper(),
                        "interval": interval,
                        "startTime": cursor,
                        "endTime": int(end_ms),
                        "limit": 1500,
                    },
                )
                if not rows:
                    break
                candles.extend(
                    {
                        "timestamp": row[0],
                        "close_timestamp": row[6],
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4]),
                    }
                    for row in rows
                )
                if len(rows) < 1500:
                    break
                cursor = int(rows[-1][6]) + 1
        except Exception:
            return None
        return candles

    def trading_klines(self, symbol: str, interval: str, limit: int) -> list[dict]:
        if symbol not in settings.TRADING_FIXED_SYMBOLS:
            return self.fetch_klines(symbol, interval, limit, require_real=True)
        unit_ms = 3_600_000 if interval.endswith("h") else 60_000
        interval_ms = int(interval[:-1]) * unit_ms
        last_close = int(time.time() * 1000) // interval_ms * interval_ms - 1
        candles = self.fetch_klines(symbol, interval, limit, require_real=True, end_time=last_close)
        if candles[-1]["close_timestamp"] != last_close:
            # A request right on the boundary can arrive before Binance has
            # published the just-closed candle. Retry on the next cycle.
            _redis_client.delete(f"binance:klines:{symbol.upper()}:{interval}:{limit}:end:{last_close}")
            raise MarketDataUnavailable(f"{symbol} {interval} closed candle is not available yet.")
        return candles

    def market_metrics(self, symbol: str, period: str = "15m") -> dict:
        use_stream = symbol in settings.TRADING_FIXED_SYMBOLS
        cache_key = f"binance:metrics:{symbol}:{period}"
        if use_stream:
            cache_key += ":statistics"
        statistics_period = {
            "1m": "5m",
            "3m": "5m",
            "4h": "1h",
        }.get(period, period)

        def fetch() -> dict | None:
            premium = None
            if not use_stream:
                try:
                    premium = self._get("/fapi/v1/premiumIndex", {"symbol": symbol})
                except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError):
                    return None

            # The four calls below are independent reads (no shared state, no
            # ordering requirement) — fetching them concurrently instead of one
            # after another turns ~4 sequential round-trips into the time of the
            # slowest single one, which is most of this method's latency.
            def fetch_open_interest() -> float | None:
                try:
                    oi = self._get("/fapi/v1/openInterest", {"symbol": symbol})
                    return float(oi["openInterest"])
                except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError):
                    return None

            def fetch_oi_history() -> list | None:
                try:
                    return self._get(
                        "/futures/data/openInterestHist",
                        {"symbol": symbol, "period": statistics_period, "limit": 5},
                    )
                except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError):
                    return None

            def fetch_account_ratio() -> float:
                try:
                    accounts = self._get(
                        "/futures/data/topLongShortAccountRatio",
                        {"symbol": symbol, "period": statistics_period, "limit": 2},
                    )
                    return float(accounts[-1]["longShortRatio"])
                except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError, IndexError):
                    return 1.0

            def fetch_position_ratio() -> tuple[float, float]:
                try:
                    positions = self._get(
                        "/futures/data/topLongShortPositionRatio",
                        {"symbol": symbol, "period": statistics_period, "limit": 2},
                    )
                    ratio = float(positions[-1]["longShortRatio"])
                    direction = ratio - float(positions[-2]["longShortRatio"])
                    return ratio, direction
                except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError, IndexError):
                    return 1.0, 0.0

            with ThreadPoolExecutor(max_workers=4) as pool:
                oi_future = pool.submit(fetch_open_interest)
                oi_history_future = pool.submit(fetch_oi_history)
                account_ratio_future = pool.submit(fetch_account_ratio)
                position_future = pool.submit(fetch_position_ratio)
                latest_oi = oi_future.result()
                oi_history = oi_history_future.result()
                account_ratio = account_ratio_future.result()
                position_ratio, position_direction = position_future.result()

            try:
                previous_oi = float(oi_history[-2]["sumOpenInterest"])
                if latest_oi is None:
                    latest_oi = float(oi_history[-1]["sumOpenInterest"])
                if not (previous_oi > 0 and latest_oi > 0):
                    raise ValueError("Invalid open interest")
                oi_change = (latest_oi - previous_oi) / previous_oi * 100
                oi_change_available = True
            except (TypeError, ValueError, KeyError, IndexError):
                oi_change = 0.0
                oi_change_available = False

            oi_samples = [
                _finite_float(row.get("sumOpenInterest")) for row in (oi_history or [])
                if isinstance(row, dict)
            ]

            return {
                **({
                    "price": _finite_float(premium["markPrice"]),
                    "funding_rate": _finite_float(premium["lastFundingRate"]),
                } if premium is not None else {}),
                "open_interest": _finite_float(latest_oi),
                "open_interest_change_percent": _finite_float(oi_change),
                "open_interest_change_available": oi_change_available,
                "open_interest_history": [oi for oi in oi_samples if oi > 0],
                "statistics_period": statistics_period,
                "top_trader_account_ratio": _finite_float(account_ratio),
                "top_trader_position_ratio": _finite_float(position_ratio),
                "top_ratio_direction": _finite_float(position_direction),
                "source": "binance",
            }

        result = _with_singleflight_cache(cache_key, 60 if use_stream else _METRICS_CACHE_TTL_SECONDS, fetch)
        if use_stream:
            quote = latest_mark_quote(symbol)
            if quote is None:
                raise MarketDataUnavailable(f"{symbol} Binance mark price stream is missing or stale.")
            return {**result, **quote}
        return result if result is not None else self._mock_metrics(symbol)

    def open_interest_history(
        self, symbol: str, period: str, limit: int = 200, *, end_time: int | None = None,
    ) -> list[dict]:
        return self._historical_statistic(
            "/futures/data/openInterestHist", symbol, period, limit, end_time,
            "sumOpenInterest", "open_interest",
        )

    def funding_history(self, symbol: str, start_time: int, end_time: int) -> list[dict]:
        rows = []
        cache_key = f"binance:funding:{symbol}:{start_time}:{end_time}"
        while start_time <= end_time:
            params = {"symbol": symbol, "startTime": start_time, "endTime": end_time, "limit": 200}
            try:
                page = _with_singleflight_cache(
                    f"{cache_key}:{start_time}", 300,
                    lambda: self._get("/fapi/v1/fundingRate", params),
                )
                rows.extend(page)
                if len(page) < 200:
                    break
                start_time = int(page[-1]["fundingTime"]) + 1
            except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise MarketDataUnavailable(f"{symbol} Binance funding history is unavailable.") from exc
        return rows

    def top_position_ratio_history(self, symbol: str, period: str, limit: int, end_time: int) -> list[dict]:
        return self._historical_statistic(
            "/futures/data/topLongShortPositionRatio", symbol, period, limit, end_time,
            "longShortRatio", "ratio",
        )

    def _historical_statistic(self, path, symbol, period, limit, end_time, field, name):
        rows = {}
        remaining = limit
        try:
            while remaining > 0:
                count = min(remaining, 500)
                params = {"symbol": symbol.upper(), "period": period, "limit": count}
                if end_time is not None:
                    params["endTime"] = end_time
                cache_key = f"binance:statistics:{path}:{symbol}:{period}:{count}:{end_time}"
                page = _with_singleflight_cache(cache_key, 300, lambda: self._get(path, params))
                timestamps = [int(row["timestamp"]) for row in page]
                rows.update((timestamp, float(row[field])) for timestamp, row in zip(timestamps, page))
                if len(page) < count:
                    break
                remaining -= len(page)
                end_time = min(timestamps) - 1
            return [
                {"timestamp": timestamp, name: value}
                for timestamp, value in sorted(rows.items())
            ]
        except (BinanceAPIError, httpx.HTTPError, ValueError, KeyError, TypeError):
            return []

    def mark_price(self, symbol: str) -> Decimal:
        data = self._get("/fapi/v1/premiumIndex", {"symbol": symbol.upper()})
        return Decimal(str(data["markPrice"]))

    def _cached_exchange_info(self) -> dict:
        global _EXCHANGE_INFO_CACHE, _EXCHANGE_INFO_CACHE_AT
        now = time.time()
        with _exchange_info_lock:
            if _EXCHANGE_INFO_CACHE is None or now - _EXCHANGE_INFO_CACHE_AT > _EXCHANGE_INFO_TTL_SECONDS:
                _EXCHANGE_INFO_CACHE = self._get("/fapi/v1/exchangeInfo")
                _EXCHANGE_INFO_CACHE_AT = now
            return _EXCHANGE_INFO_CACHE

    def symbol_rules(self, symbol: str) -> SymbolRules:
        data = self._cached_exchange_info()
        item = next(entry for entry in data["symbols"] if entry["symbol"] == symbol.upper())
        filters = {entry["filterType"]: entry for entry in item["filters"]}
        return SymbolRules(
            tick_size=Decimal(filters["PRICE_FILTER"]["tickSize"]),
            step_size=Decimal(filters["LOT_SIZE"]["stepSize"]),
            min_notional=Decimal(filters["MIN_NOTIONAL"]["notional"]),
        )

    @staticmethod
    def normalize_order(
        price: Decimal,
        quantity: Decimal,
        rules: SymbolRules,
        skip_min_notional: bool = False,
    ) -> tuple[Decimal, Decimal]:
        price = Decimal(str(price))
        quantity = Decimal(str(quantity))
        normalized_price = (price / rules.tick_size).to_integral_value(rounding=ROUND_DOWN) * rules.tick_size
        normalized_quantity = (
            (quantity / rules.step_size).to_integral_value(rounding=ROUND_DOWN) * rules.step_size
        )
        # MIN_NOTIONAL exists to stop opening trivial new exposure; Binance does not
        # enforce it against reduce-only orders that unwind an existing position, so
        # callers closing a position (e.g. the runner leftover after TP1/TP2 fills)
        # pass skip_min_notional=True rather than getting permanently stuck retrying
        # a close that's too small to ever pass this check locally.
        if not skip_min_notional and normalized_price * normalized_quantity < rules.min_notional:
            raise ValueError("Order is below Binance minimum notional")
        return normalized_price, normalized_quantity

    def _fetch_24hr_tickers(self, quote_asset: str = "USDT") -> list[dict]:
        """Fetch and normalize 24hr ticker stats for all Binance Futures symbols."""
        cache_key = f"{_TICKERS_CACHE_KEY_PREFIX}{quote_asset}"

        def fetch() -> list[dict] | None:
            try:
                tickers = self._get("/fapi/v1/ticker/24hr")
            except (httpx.HTTPError, ValueError, KeyError):
                return None
            return [
                {
                    "symbol": t["symbol"],
                    "price": float(t["lastPrice"]),
                    "price_change_percent": float(t["priceChangePercent"]),
                    "price_change": float(t["priceChange"]),
                    "high": float(t["highPrice"]),
                    "low": float(t["lowPrice"]),
                    "volume": float(t["volume"]),
                    "quote_volume": float(t["quoteVolume"]),
                }
                for t in tickers
                if isinstance(t, dict)
                and t.get("symbol", "").endswith(quote_asset)
                and t.get("lastPrice")
            ]

        normalized = _with_singleflight_cache(cache_key, _TICKERS_CACHE_TTL_SECONDS, fetch)
        return normalized if normalized is not None else []

    def fetch_top_movers(self, limit: int = 20, quote_asset: str = "USDT") -> dict:
        """Return top gainers and losers from Binance Futures 24hr ticker data."""
        filtered = self._fetch_24hr_tickers(quote_asset)

        sorted_by_change = sorted(filtered, key=lambda x: x["price_change_percent"], reverse=True)
        gainers = sorted_by_change[:limit]
        losers = sorted_by_change[-limit:][::-1]

        return {"gainers": gainers, "losers": losers}

    def test_connection(self) -> dict:
        if not self.api_key:
            return {"connected": False, "message": "No API key configured"}
        try:
            account = self._signed_request("GET", "/fapi/v2/account")
            permissions = self.api_permissions()
            futures_enabled = bool(permissions.get("enableFutures"))
            can_trade = bool(account.get("canTrade")) and futures_enabled
            return {
                "connected": True,
                "message": (
                    "Binance Futures credential verified"
                    if can_trade
                    else "Credential is readable, but Enable Futures trading is disabled for this API key"
                ),
                "can_trade": can_trade,
                "futures_enabled": futures_enabled,
                "ip_restricted": bool(permissions.get("ipRestrict")),
            }
        except (httpx.HTTPError, BinanceAPIError) as exc:
            return {"connected": False, "message": str(exc)}

    def api_permissions(self) -> dict:
        if settings.BINANCE_TESTNET:
            return {"enableFutures": True, "ipRestrict": False}
        return self._signed_request(
            "GET",
            "/sapi/v1/account/apiRestrictions",
            base_url="https://api.binance.com",
        )

    def account_balance(self, asset: str = "USDT") -> float:
        balances = self._signed_request("GET", "/fapi/v2/balance")
        item = next(row for row in balances if row["asset"] == asset)
        return float(item["availableBalance"])

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        return self._signed_request(
            "POST",
            "/fapi/v1/leverage",
            {"symbol": symbol.upper(), "leverage": leverage},
        )

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        try:
            return self._signed_request(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": symbol.upper(), "marginType": margin_type.upper()},
            )
        except BinanceAPIError as exc:
            if exc.code == -4046:
                return {"status": "unchanged"}
            raise

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: Decimal,
        reduce_only: bool = False,
    ) -> dict:
        return self._signed_request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": symbol.upper(),
                "side": side,
                "type": "MARKET",
                "quantity": format(quantity, "f"),
                "reduceOnly": str(reduce_only).lower(),
                "newOrderRespType": "RESULT",
            },
        )

    def place_close_algo_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        trigger_price: Decimal,
        client_algo_id: str,
        quantity: Decimal | None = None,
        close_position: bool = False,
        callback_rate: Decimal | None = None,
    ) -> dict:
        # STOP_MARKET/TAKE_PROFIT_MARKET/TRAILING_STOP_MARKET/STOP/TAKE_PROFIT
        # were migrated by Binance (effective 2025-12-09) from the regular
        # /fapi/v1/order endpoint to the dedicated Algo Order service — placing
        # them on /fapi/v1/order now fails with -4120 "Order type not
        # supported for this endpoint. Please use the Algo Order API
        # endpoints instead." /fapi/v1/algoOrder is the correct, current
        # endpoint; its param names differ slightly from the regular order
        # endpoint (triggerPrice instead of stopPrice, activatePrice instead
        # of activationPrice, clientAlgoId instead of newClientOrderId).
        params = {
            "algoType": "CONDITIONAL",
            "symbol": symbol.upper(),
            "side": side,
            "positionSide": "BOTH",
            "type": order_type,
            "workingType": "MARK_PRICE",
            "priceProtect": "false",
            "clientAlgoId": client_algo_id,
        }
        if order_type == "TRAILING_STOP_MARKET":
            if callback_rate is None:
                raise ValueError("TRAILING_STOP_MARKET requires callback_rate")
            # Binance rejects TRAILING_STOP_MARKET + closePosition=true outright
            # (error -4136 "Target strategy invalid for orderType
            # TRAILING_STOP_MARKET,closePosition true") — unlike STOP_MARKET/
            # TAKE_PROFIT_MARKET, it only ever accepts an explicit quantity.
            if close_position:
                raise ValueError("TRAILING_STOP_MARKET does not support close_position; pass quantity instead")
            params["callbackRate"] = format(callback_rate, "f")
            params["activatePrice"] = format(trigger_price, "f")
        else:
            params["triggerPrice"] = format(trigger_price, "f")
        if close_position:
            params["closePosition"] = "true"
        elif quantity is not None:
            params["quantity"] = format(quantity, "f")
            params["reduceOnly"] = "true"
        else:
            raise ValueError("Protective order requires quantity or close_position=True")
        return self._signed_request("POST", "/fapi/v1/algoOrder", params)

    def cancel_all_algo_orders(self, symbol: str) -> dict:
        return self._signed_request(
            "DELETE",
            "/fapi/v1/algoOpenOrders",
            {"symbol": symbol.upper()},
        )

    def get_open_algo_orders(self, symbol: str) -> list[dict]:
        # Not a typo: querying open algo orders and cancelling all open algo
        # orders are two different endpoints with their words swapped —
        # GET uses openAlgoOrders, DELETE (see cancel_all_algo_orders above)
        # uses algoOpenOrders. Mixing them up gets a bare 404 "Not Found"
        # (no Binance error body) instead of the expected order list.
        # Confirmed against the live account (2026-09-27): unlike the
        # TWAP/VP "Algo Order" execution service, which wraps its list
        # endpoints in {"total", "orders"}, this CONDITIONAL-order endpoint
        # (the STOP_MARKET/TAKE_PROFIT_MARKET migration target) returns a
        # bare array, same as /fapi/v1/openOrders.
        return self._signed_request(
            "GET",
            "/fapi/v1/openAlgoOrders",
            {"symbol": symbol.upper()},
        )

    def cancel_algo_order(self, symbol: str, algo_id) -> dict:
        return self._signed_request(
            "DELETE",
            "/fapi/v1/algoOrder",
            {"symbol": symbol.upper(), "algoId": algo_id},
        )

    def position_amount(self, symbol: str) -> Decimal:
        rows = self._signed_request(
            "GET",
            "/fapi/v2/positionRisk",
            {"symbol": symbol.upper()},
        )
        position = next(
            (row for row in rows if row["symbol"] == symbol.upper()),
            None,
        )
        return abs(Decimal(position["positionAmt"])) if position else Decimal("0")

    def position_unrealized_pnl(self, symbol: str) -> Decimal:
        rows = self._signed_request(
            "GET",
            "/fapi/v2/positionRisk",
            {"symbol": symbol.upper()},
        )
        position = next((row for row in rows if row["symbol"] == symbol.upper()), None)
        if not position:
            return Decimal("0")
        return Decimal(str(position.get("unRealizedProfit", "0")))

    def user_trades(
        self, symbol: str, start_time_ms: int, end_time_ms: int | None = None, limit: int = 200
    ) -> list[dict]:
        """
        Fetch actual trade fills for a symbol since start_time_ms.

        /fapi/v1/userTrades rejects a startTime more than 7 days before
        endTime (Binance error -1127), so a position held open longer than
        that would otherwise always fail this call and silently fall back to
        an estimated close price (see live_trading_service._sync_close_from_fills,
        which is exactly the caller that hit this). Chunk into <=6-day windows,
        staying under the 7-day cap with margin, so long-held trades still get
        their real fill history instead of failing outright.
        """
        end_time_ms = end_time_ms if end_time_ms is not None else int(time.time() * 1000)
        max_window_ms = 6 * 24 * 60 * 60 * 1000
        fills: list[dict] = []
        chunk_start = start_time_ms
        while chunk_start < end_time_ms:
            chunk_end = min(chunk_start + max_window_ms, end_time_ms)
            fills.extend(
                self._signed_request(
                    "GET",
                    "/fapi/v1/userTrades",
                    {
                        "symbol": symbol.upper(),
                        "startTime": chunk_start,
                        "endTime": chunk_end,
                        "limit": limit,
                    },
                )
            )
            chunk_start = chunk_end + 1
        return fills

    @staticmethod
    def _mock_klines(symbol: str, interval: str, limit: int) -> list[dict]:
        seed = sum(ord(char) for char in f"{symbol}:{interval}")
        rng = random.Random(seed + int(time.time() // 300))
        base = 64000 if "BTC" in symbol else 25 if "ZEC" not in symbol else 420
        candles = []
        price = float(base)
        interval_ms = {
            "1m": 60_000,
            "3m": 180_000,
            "5m": 300_000,
            "15m": 900_000,
            "30m": 1_800_000,
            "1h": 3_600_000,
            "4h": 14_400_000,
        }.get(interval, 900_000)
        now = int(time.time() * 1000)
        for index in range(limit):
            drift = math.sin(index / 13) * base * 0.0007 + base * 0.00012
            close = max(0.0001, price + drift + rng.gauss(0, base * 0.0018))
            high = max(price, close) + abs(rng.gauss(0, base * 0.0008))
            low = min(price, close) - abs(rng.gauss(0, base * 0.0008))
            volume = abs(rng.gauss(1200, 280))
            taker_ratio = min(0.85, max(0.15, 0.5 + (close - price) / max(base * 0.02, 1)))
            candles.append(
                {
                    "timestamp": now - (limit - index) * interval_ms,
                    "close_timestamp": now - (limit - index - 1) * interval_ms - 1,
                    "open": price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "taker_buy_volume": volume * taker_ratio,
                }
            )
            price = close
        return candles

    @staticmethod
    def _mock_metrics(symbol: str) -> dict:
        seed = sum(ord(char) for char in symbol) + int(time.time() // 60)
        rng = random.Random(seed)
        base_price = 64000 if "BTC" in symbol else 420 if "ZEC" in symbol else 0.08
        return {
            "price": base_price * (1 + rng.uniform(-0.004, 0.004)),
            "funding_rate": rng.uniform(-0.0002, 0.00035),
            "open_interest": rng.uniform(800_000, 1_400_000),
            "open_interest_change_percent": rng.uniform(-1.2, 2.4),
            "open_interest_change_available": False,
            "statistics_period": "mock",
            "top_trader_account_ratio": rng.uniform(0.85, 1.35),
            "top_trader_position_ratio": rng.uniform(0.85, 1.35),
            "top_ratio_direction": rng.uniform(-0.05, 0.05),
            "source": "mock",
        }
