"""Replay hourly signals at 1, 5 and 60 minute resolution."""
import csv
from dataclasses import dataclass, replace
from time import gmtime
import numpy as np
from audit_breakout import BASE, SYMBOLS, START, SPLIT, END, H, load, candidates, metrics, trend
from fetch_validation import FIRST, OLD, WARM
from fetch_minute import ROOT, M, request

PERIODS = [('early', FIRST, START), ('train', START, SPLIT), ('test', SPLIT, END)]


def candles(symbol, bars, start, end):
    months = sorted(ROOT.glob(f'{symbol}-????-??.npy'))
    first = '%04d-%02d' % gmtime(start/1000)[:2]
    last = '%04d-%02d' % gmtime((end-1)/1000)[:2]
    paths = [p for p in months if first <= p.stem[-7:] <= last]
    minute = np.concatenate([np.load(p) for p in paths]).reshape(-1,60,4)
    assert len(minute) == (end-start)//H, (symbol, first, last, len(minute))
    expected = np.array([[b[k] for k in ('open','high','low','close')] for b in bars
                         if start <= b['timestamp'] < end])
    assert np.all(minute[:,:,1] >= minute[:,:,2]) and minute.min() > 0

    def aggregate(n):
        groups = minute.reshape(-1,n,4)
        return np.column_stack((groups[:,0,0],groups[:,:,1].max(1),
                                groups[:,:,2].min(1),groups[:,-1,3])).reshape(-1,60//n,4)
    diff = np.flatnonzero((aggregate(60)[:,0,:] != expected).any(1))
    for i in diff:
        ts = start+int(i)*H
        path = ROOT / f"fix-{symbol}-{ts}.npy"
        if not path.exists():
            rows = request("https://fapi.binance.com/fapi/v1/klines",params=dict(
                symbol=symbol,interval="1m",startTime=ts,endTime=ts+H-1,limit=60)).json()
            assert [r[0] for r in rows] == list(range(ts,ts+H,M))
            np.save(path,np.array([r[1:5] for r in rows],dtype=float))
        minute[i] = np.load(path)
    checked = aggregate(60)[:,0,:]
    residual = np.flatnonzero((checked != expected).any(1))
    if len(diff):
        print(symbol, 'REST hours', len(diff), 'residual', len(residual),flush=True)
    # Keep the signal series frozen but prune intrahour checks with actual minute extrema.
    if len(residual):
        for i in residual:
            ts = start+int(i)*H
            b = bars[(ts-bars[0]['timestamp'])//H]
            b['exec_high'], b['exec_low'] = checked[i,1:3]
    return {1: minute, 5: aggregate(5), 60: expected[:,None,:]}


@dataclass(frozen=True)
class Rule:
    buffer: float = .15
    fraction: float = .30
    pullback: float = 0
    wait: int = 15
    delay: int = 0
    confirm: bool = False
    lock: float = 0
    atr: float = .85
    hold: int = 0


RULES = {'base':Rule(buffer=0), 'prev':Rule(buffer=0,atr=1,fraction=.2),
         'base15':Rule(), 'take20':Rule(fraction=.2),
         'delay5':Rule(delay=5), 'confirm5':Rule(delay=5,confirm=True),
         'confirm15':Rule(delay=15,confirm=True),
         'pull15':Rule(pullback=.15), 'pull30':Rule(pullback=.30),
         'pull60':Rule(pullback=.15,wait=60), 'lock10':Rule(lock=.10),
         'lock25':Rule(lock=.25), 'buffer25':Rule(buffer=.25),
         'hold10_take25':Rule(hold=10,fraction=.25),
         'hold10_take20':Rule(hold=10,fraction=.20),
         'hold10_lock10':Rule(hold=10,lock=.1), 'hold10':Rule(hold=10),
         'hold15':Rule(hold=15), 'delay1':Rule(delay=1),
         'buffer10':Rule(buffer=.10), 'buffer20':Rule(buffer=.20),
         'take25':Rule(fraction=.25), 'take25_lock10':Rule(fraction=.25,lock=.1)}


def simulate(data, series, signals, start, end, step, rule, bps=2, pessimistic=False, reverse=False, spot_funding=False):
    cost = bps/10000
    occupied, trades = {}, []
    if reverse:
        signals = sorted(signals, key=lambda t:(t[0],-SYMBOLS.index(t[1])))
    for i, symbol, side, stop, states, rates in signals:
        state = states[i-1]
        sign = 1 if side == 'LONG' else -1
        level = state.entry_high if sign == 1 else state.entry_low
        if state.atr_ratio < rule.atr or sign*(state.close-level) < rule.buffer*state.atr:
            continue
        bars = data[symbol][0]
        hour = bars[i]['timestamp']
        occupied = {k:v for k,v in occupied.items() if v > hour}
        if symbol in occupied or len(occupied) >= 5:
            continue
        micro = series[symbol][step]
        offset = (hour-start)//H
        if rule.hold:
            # Last fully closed 5m bars before the hourly entry, no forward data.
            if offset == 0 or any(sign*(v-level) <= 0 for v in series[symbol][5][offset-1,-rule.hold//5:,3]):
                continue
        k = rule.delay//step
        if rule.confirm and sign*(micro[offset,k-1,3]-level) <= 0:
            continue
        if rule.pullback:
            # Market on retrace, reserving capacity from the hourly signal.
            occupied[symbol] = hour+rule.wait*M
            trigger = state.close - sign*rule.pullback*state.atr
            for k in range(rule.wait//step):
                o,h,l,_ = micro[offset,k]
                if l <= trigger if sign == 1 else h >= trigger:
                    raw = min(o,trigger) if sign == 1 else max(o,trigger)
                    break
            else:
                continue
        else:
            raw = micro[offset,k,0]
        at = hour + k*step*M
        entry = float(raw)*(1+sign*cost)
        plan = trend.trend_plan(side, entry, stop, 10000, .5, 10, BASE.partial_r, 10)
        if not plan:
            continue
        qty = plan.quantity
        pnl = -entry*qty*trend.TAKER_FEE
        partial = False
        target = plan.take_profit_1
        risk = abs(entry-stop)

        def proceeds(price, size):
            fill = price*(1-sign*cost)
            return size*(sign*(fill-entry)-fill*trend.TAKER_FEE)

        done = False
        for j in range(i,len(bars)):
            bar = bars[j]
            ts = bar['timestamp']
            if j > i and states[j-1].exit_signal(side):
                closed, px = ts, bar['open']
                break
            t, rate = rates.get(ts//H,(0,0))
            if t > at:
                pnl -= sign*qty*rate*(bar['open'] if spot_funding else bar['close'])
            low, high = bar['low'], bar['high']
            if step < 60 and 'exec_high' in bar:
                low, high = bar['exec_low'], bar['exec_high']
            stop_possible = low <= stop if sign == 1 else high >= stop
            tp_possible = not partial and (high >= target if sign == 1 else low <= target)
            if stop_possible or tp_possible:
                for n in range(k if j == i else 0,60//step):
                    o,h,l,c = micro[offset+j-i,n]
                    closed = ts+(n+1)*step*M-1
                    if l <= stop if sign == 1 else h >= stop:
                        px = min(o,stop) if sign == 1 else max(o,stop)
                        done = True
                        break
                    if rule.pullback and j == i and n == k:
                        continue
                    if not partial and (h >= target if sign == 1 else l <= target):
                        amount = plan.quantity*rule.fraction
                        pnl += proceeds(max(o,target) if sign == 1 else min(o,target),amount)
                        qty -= amount
                        partial = True
                        stop = entry + sign*risk*rule.lock
                        if pessimistic and (l <= stop if sign == 1 else h >= stop):
                            px, done = stop, True
                            break
                if done:
                    break
            if ts+H >= end:
                closed, px = end-1, bar['close']
                break
        occupied[symbol] = closed
        trades.append((closed,symbol,at,side,float(pnl+proceeds(px,qty))))
    return sorted(trades)


def dataset(start,end):
    data = {s:load(s,OLD,WARM,FIRST,START) if start == FIRST else load(s) for s in SYMBOLS}
    series = {s:candles(s,data[s][0],start,end) for s in SYMBOLS}
    signals = candidates(data,BASE,start,end,{})
    return data,series,signals,start,end


def main():
    import sys
    from audit_breakout import replay
    selected = sys.argv[1:] or [x[0] for x in PERIODS]
    totals = {}
    for label,start,end in PERIODS:
        if label not in selected:
            continue
        args = dataset(start,end)
        with open(f'minute_{label}.csv','w',newline='') as f:
            w = csv.writer(f,lineterminator='\n')
            w.writerow(['period','rule','minutes','scenario','n','win_pct','net','pf','closed_dd','net_ex_top5'])
            for name,rule in RULES.items():
                for step in (60,5,1):
                    if (step == 60 and (rule.delay or rule.pullback or rule.hold)) or rule.delay % step:
                        continue
                    for scenario,options in [('normal',{}),('stress',dict(bps=5)),
                                              ('same',dict(pessimistic=True)),('reverse',dict(reverse=True)),('fund_open',dict(spot_funding=True))]:
                        trades = simulate(*args,step,rule,**options)
                        w.writerow([label,name,step,scenario,*metrics(trades)])
                        totals.setdefault((name,step,scenario),[]).extend(trades)
                        if scenario == 'normal' and step == 60 and name == 'base':
                            expected = replay(args[0],args[2],BASE,end)
                            assert len(trades)==len(expected)
                            assert all(a[:4]==b[:4] and abs(a[-1]-b[-1])<1e-7 for a,b in zip(trades,expected))
                        if scenario == 'normal' and step == 1:
                            for y in sorted({gmtime(t[0]/1000).tm_year for t in trades}):
                                w.writerow([y,name,step,'year',*metrics([t for t in trades if gmtime(t[0]/1000).tm_year==y])])
        del args
        print(label, 'checked', flush=True)
    if len(selected) == 3:
        with open('minute_total.csv','w',newline='') as f:
            w = csv.writer(f,lineterminator='\n')
            w.writerow(['rule','minutes','scenario','n','win_pct','net','pf','closed_dd','net_ex_top5'])
            for key, trades in totals.items():
                w.writerow([*key,*metrics(trades)])


if __name__ == '__main__':
    main()
