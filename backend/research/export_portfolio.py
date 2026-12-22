"""Run via python manage.py shell in backend. Read-only market replay."""
import gzip
import json

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from apps.trading.models import TradingBotConfig
from apps.trading.services.binance_service import BinanceService
from apps.trading.services.trend_strategy_service import (
    HOUR_MS as H, _paged_klines, trend_biases,
)

end = 1797926400000  # fixed window ending 2026-12-22 08:00 UTC
start = end - 720 * H
symbols = sorted(TradingBotConfig.objects.filter(is_running=True, strategy_mode='breakout_1h').values_list('symbol', flat=True))
assert len(set(symbols)) == len(symbols) == 12
def utc(t):
    return datetime.fromtimestamp(t/1000, timezone.utc).isoformat()


def fetch(s):
    client = BinanceService()
    def bars(tf, first, step):
        rows = _paged_klines(client, s, tf, first, end-1)
        assert [int(b['timestamp']) for b in rows] == list(range(first,end,step)), (s,tf,len(rows))
        return rows
    one = bars('1h',start-416*H,H)
    five = bars('5m',start,H//12)
    four = bars('4h',start-1600*H,4*H)
    bias = trend_biases(four,[b['close_timestamp'] for b in one])
    funding = [(int(r['fundingTime']),float(r['fundingRate'])) for r in client.funding_history(s,start,end-1)]
    assert len(funding)==90 and len(set(t for t,_ in funding))==90, (s,len(funding))
    return one,five,bias,funding


print(utc(start),utc(end),flush=True)
with ThreadPoolExecutor(3) as pool:
    data = dict(zip(symbols,pool.map(fetch,symbols)))


with gzip.open('/tmp/portfolio30.json.gz','wt') as file:
    json.dump([start,end,data],file)
