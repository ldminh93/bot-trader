import json
import math
import time

from django.conf import settings
from redis import Redis


MAX_QUOTE_AGE_MS = 5000
redis_client = Redis.from_url(settings.REDIS_URL)


class MarketDataUnavailable(RuntimeError):
    pass


def _normalize_quote(message, event, allowed_symbols):
    symbol = message["s"]
    event_ms = int(message["E"])
    if message["e"] != event or symbol not in allowed_symbols:
        return None
    if abs(int(time.time() * 1000) - event_ms) > MAX_QUOTE_AGE_MS:
        return None
    if event == "markPriceUpdate":
        price, funding = float(message["p"]), float(message["r"])
        if price <= 0 or not math.isfinite(price) or not math.isfinite(funding):
            return None
        return symbol, {"event_ms": event_ms, "price": price, "funding_rate": funding}
    bid, ask = float(message["b"]), float(message["a"])
    if bid <= 0 or bid > ask or not math.isfinite(bid) or not math.isfinite(ask):
        return None
    return symbol, {"event_ms": event_ms, "bid": bid, "ask": ask}


def store_stream_quote(raw_message, event, allowed_symbols):
    try:
        quote = _normalize_quote(json.loads(raw_message)["data"], event, allowed_symbols)
    except (KeyError, TypeError, ValueError, OverflowError):
        return
    if quote is None:
        return
    symbol, payload = quote
    key = f"binance:stream:{event}:{symbol}"
    # Old messages can arrive after a reconnect. Update each symbol atomically.
    redis_client.eval(
        """
        local previous = redis.call('GET', KEYS[1])
        if not previous or cjson.decode(previous).event_ms <= tonumber(ARGV[1]) then
            redis.call('SET', KEYS[1], ARGV[2], 'PX', ARGV[3])
        end
        """,
        1, key, payload["event_ms"], json.dumps(payload), MAX_QUOTE_AGE_MS,
    )


def _read_quote(symbol, event):
    raw = redis_client.get(f"binance:stream:{event}:{symbol}")
    if raw is None:
        return None
    quote = json.loads(raw)
    if abs(int(time.time() * 1000) - quote["event_ms"]) > MAX_QUOTE_AGE_MS:
        return None
    return quote


def latest_mark_quote(symbol):
    return _read_quote(symbol, "markPriceUpdate")


def paper_exit_price(symbol, side, mark_price):
    book = _read_quote(symbol, "bookTicker")
    if book is None:
        return mark_price
    return book["bid"] if side == "LONG" else book["ask"]


def executable_entry_price(symbol, side, reference_price):
    if not settings.TRADING_FIXED_SYMBOLS:
        return reference_price
    mark = latest_mark_quote(symbol)
    book = _read_quote(symbol, "bookTicker")
    if mark is None or book is None:
        raise MarketDataUnavailable(f"{symbol} mark price or bid/ask is missing or stale.")
    bid, ask = book["bid"], book["ask"]
    spread_bps = (ask - bid) / ((bid + ask) / 2) * 10_000
    if spread_bps > settings.TRADING_MAX_SPREAD_BPS:
        raise MarketDataUnavailable(f"{symbol} spread {spread_bps:.2f} bps exceeds the entry limit.")
    return ask if side == "LONG" else bid
