"""Run via python manage.py shell in backend. Read-only market replay."""
import csv
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from apps.trading.models import TradingBotConfig
from apps.trading.services.binance_service import BinanceService
from apps.trading.services.trend_strategy_service import (
    HOUR_MS as H, LEGACY_BREAKOUT, PREVIOUS_BREAKOUT, _paged_klines, simulate_trend, trend_biases,
)

end = int(time.time() * 1000) // H * H
start = end - 720 * H
symbols = sorted(TradingBotConfig.objects.filter(is_running=True, strategy_mode='breakout_1h').values_list('symbol', flat=True))
assert len(set(symbols)) == len(symbols) == 12
out = Path('/tmp/breakout_comparison')
out.mkdir(exist_ok=True)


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


def run(s,spec,excluded):
    one,five,bias,funding = data[s]
    filtered = [None if b['close_timestamp']+1 in excluded else v for b,v in zip(one,bias)]
    result = simulate_trend(spec,one,five,funding,start_ms=start,balance=10000,risk_percent=.5,
                            leverage=10,cost_bps=2,biases=filtered,position_margin=10)
    return [dict(t,symbol=s) for t in result]


def portfolio(spec,original,order):
    # Suppress only the earliest blocked entry and replay its symbol. Later
    # breakouts may become eligible when the blocked trade never happened.
    trades = original.copy()
    blocked = {s:set() for s in symbols}
    while True:
        active = []
        merged = sorted((t for rows in trades.values() for t in rows),
                        key=lambda t:(t['opened_at_ms'],order.index(t['symbol'])))
        for t in merged:
            at,s = t['opened_at_ms'],t['symbol']
            active = [x for x in active if x>at]
            if len(active) == 5:
                assert at not in blocked[s]
                blocked[s].add(at)
                trades[s] = run(s,spec,blocked[s])
                break
            active.append(t['closed_at_ms'])
        else:
            return trades


with (out/'comparison.csv').open('w',newline='') as file, (out/'trades.csv').open('w',newline='') as ledger:
    w = csv.writer(file)
    log = csv.writer(ledger)
    w.writerow(['start_utc','end_exclusive_utc','scope','strategy','symbol','trades','wins','win_pct','net_usdt','fees','funding','closed_at_end','end_trade_net'])
    log.writerow(['scope','strategy','symbol','side','open_utc','close_utc','reason','tp1','net_usdt','fees','funding'])
    for label,spec in [('old',LEGACY_BREAKOUT),('new',PREVIOUS_BREAKOUT)]:
        original = {s:run(s,spec,set()) for s in symbols}
        for scope,group in [('individual',original),('cap5',portfolio(spec,original,symbols)),
                            ('reverse',portfolio(spec,original,symbols[::-1]))]:
            for s,rows in list(group.items())+[('ALL',sum(group.values(),[]))]:
                wins = sum(t['realized_pnl']>0 for t in rows)
                final = [t for t in rows if t['close_reason']=='End of replay']
                row = [scope,label,s,len(rows),wins,round(100*wins/len(rows),2) if rows else '',
                       *[round(sum(t[key] for t in rows),5) for key in ('realized_pnl','fees','funding_pnl')],
                       len(final),round(sum(t['realized_pnl'] for t in final),5)]
                w.writerow([utc(start),utc(end),*row])
                if s=='ALL' or scope=='individual':
                    print(*row)
                if s!='ALL':
                    for t in rows:
                        log.writerow([scope,label,s,t['side'],utc(t['opened_at_ms']),utc(t['closed_at_ms']),
                                      t['close_reason'],t['partial_taken'],t['realized_pnl'],t['fees'],t['funding_pnl']])
