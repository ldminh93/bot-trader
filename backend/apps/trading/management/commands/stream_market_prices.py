import asyncio
import logging
import random
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from redis.exceptions import RedisError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ...services.market_feed_service import store_stream_quote


logger = logging.getLogger(__name__)
FLUSH_SECONDS = 0.2


def _stream_name(message):
    # Combined-stream frames start with {"stream":"btcusdt@bookTicker",...}
    start = message.find('"stream":"')
    if start < 0:
        return message
    start += 10
    return message[start:message.find('"', start)]


def _store_batch(messages, event, symbols):
    for message in messages:
        store_stream_quote(message, event, symbols)


async def receive_quotes(route, topic, event, symbols):
    streams = "/".join(f"{symbol.lower()}@{topic}" for symbol in symbols)
    url = f"wss://fstream.binance.com/{route}/stream?streams={streams}"
    delay = 1
    while True:
        try:
            async with connect(url, open_timeout=10, max_queue=1024) as connection:
                # bookTicker sends hundreds of updates a second across many
                # symbols; storing each one serially falls behind until every
                # quote is stale. Keep only the newest message per stream and
                # write them in one batch every FLUSH_SECONDS.
                latest, last_flush = {}, time.monotonic()
                while True:
                    message = await asyncio.wait_for(connection.recv(), timeout=15)
                    latest[_stream_name(message)] = message
                    delay = 1
                    if time.monotonic() - last_flush >= FLUSH_SECONDS:
                        batch, latest = list(latest.values()), {}
                        last_flush = time.monotonic()
                        await asyncio.to_thread(_store_batch, batch, event, symbols)
        except (OSError, TimeoutError, WebSocketException, RedisError) as exc:
            logger.warning("Binance %s stream disconnected: %s", topic, exc)
            await asyncio.sleep(delay + random.random())
            delay = min(delay * 2, 30)


async def stream_prices(symbols):
    await asyncio.gather(
        receive_quotes("market", "markPrice@1s", "markPriceUpdate", symbols),
        receive_quotes("public", "bookTicker", "bookTicker", symbols),
    )


class Command(BaseCommand):
    help = "Stream Binance Futures mark prices and top-of-book quotes into Redis."

    def handle(self, *args, **options):
        if settings.TRADING_FIXED_SYMBOLS:
            asyncio.run(stream_prices(settings.TRADING_FIXED_SYMBOLS))
