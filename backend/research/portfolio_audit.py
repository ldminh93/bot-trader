"""Offline, capacity-aware comparison. Read the app export and cached historical OHLC."""
import csv
import gzip
import json
import random
from collections import defaultdict
from datetime import datetime, UTC
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from tempfile import gettempdir
import numpy as np

from audit_breakout import SYMBOLS, H, trend, load, candidates, START, SPLIT, END
from fetch_validation import OLD, WARM, FIRST
from fetch_minute import ROOT

SPEC = trend.PREVIOUS_BREAKOUT
STEP = H//12
CORE = ['rank','corr','btc','lock']
RULES = [x for n in range(5) for x in combinations(CORE,n)]
RULES.extend([(x,) for x in ('momentum','corr1','btc_soft','lock25')])
RULES.extend([('momentum','lock'),('momentum','corr')])
PERIODS = [('early', FIRST, START), ('train', START, SPLIT), ('recent', SPLIT, END)]


def utc(t):
    return datetime.fromtimestamp(t/1000, UTC).isoformat()


def recent():
    with gzip.open(Path(gettempdir())/'portfolio30.json.gz','rt') as f:
        start,end,raw = json.load(f)
    assert sorted(raw) == SYMBOLS
    data, five = {}, {}
    for s,(one,small,bias,funding) in raw.items():
        data[s] = one,funding,bias
        five[s] = np.array([[r[k] for k in ('open','high','low','close')] for r in small])
    return start,end,data,five


def history(start,end):
    data, five = {}, {}
    for s in SYMBOLS:
        data[s] = load(s,OLD,WARM,FIRST,START) if start==FIRST else load(s)
        paths = sorted(p for p in (ROOT/'5m').glob(s+'-????-??.npy')
                       if utc(start)[:7] <= p.stem[-7:] <= utc(end-1)[:7])
        five[s] = np.concatenate([np.load(p) for p in paths])
        assert len(five[s]) == (end-start)//STEP
    return start,end,data,five


def run(start,end,data,five):
    # Each outcome is computed independently. Admission can see only closed bars
    # and which existing slots are still occupied at this signal's open time.
    signals = {}
    rates = {}
    states = {}
    for i,s,side,stop,series,funds in candidates(data,SPEC,start,end,{}):
        state = series[i-1]
        at = data[s][0][i]['timestamp']
        k = (at-start)//STEP
        closes = {at-1-j*STEP:five[s][k-1-j,3] for j in range(2)}
        if not trend.confirms_breakout(state,side,SPEC,closes):
            continue
        sign = 1 if side=='LONG' else -1
        level = state.entry_high if sign==1 else state.entry_low
        strength = sign*(state.close-level)/state.atr
        mom = sign*(state.close-data[s][0][i-25]['close'])/state.atr
        signals[at,s] = (i,side,sign,stop,strength,mom,data['BTCUSDT'][2][i-1])
        states[s],rates[s] = series,funds
    returns = np.diff(np.log([[b['close'] for b in data[s][0]] for s in SYMBOLS]),axis=1)

    @lru_cache(None)
    def correlation(i):
        return np.corrcoef(returns[:,i-169:i-1])

    @lru_cache(None)
    def outcome(at,s,lock,bps):
        i,side,sign,stop,*_ = signals[at,s]
        cost = bps/10000
        k = (at-start)//STEP
        bars = five[s]
        entry = float(bars[k,0])*(1+cost*sign)
        plan = trend.trend_plan(side,entry,stop,10000,.5,10,SPEC.partial_r,10)
        if not plan:
            return None
        qty = plan.quantity
        net = -qty*entry*trend.TAKER_FEE
        target = plan.take_profit_1
        new_stop = entry+sign*abs(entry-stop)*lock
        partial = False

        def proceeds(price,size):
            px = price*(1-sign*cost)
            return size*(sign*(px-entry)-px*trend.TAKER_FEE)

        for n in range(k,len(bars)):
            ts = start+n*STEP
            h = (n-k)//12
            o,high,low,close = bars[n]
            if n%12==0:
                if n>k and states[s][i+h-1].exit_signal(side):
                    px,closed,reason = o,ts,'channel'
                    break
                t,rate = rates[s].get(ts//H,(0,0))
                if t>at:
                    assert t<ts+STEP
                    net -= sign*qty*rate*close
            if (low<=stop if sign==1 else high>=stop):
                px = min(o,stop) if sign==1 else max(o,stop)
                closed,reason = ts+STEP-1,'protected' if partial else 'stop'
                break
            if not partial and (high>=target if sign==1 else low<=target):
                amount = qty*SPEC.partial_fraction
                net += proceeds(max(o,target) if sign==1 else min(o,target),amount)
                qty -= amount
                stop,partial = new_stop,True
        else:
            px,closed,reason = data[s][0][i+h]['close'],end-1,'end'
        return closed,s,at,side,float(net+proceeds(px,qty)),reason

    def replay(rule,order=SYMBOLS,bps=2):
        def priority(key):
            at,s = key
            score = signals[key][4] if 'rank' in rule else signals[key][5] if 'momentum' in rule else 0
            return at,-score,order.index(s)
        active,trades = {},[]
        for at,s in sorted(signals,key=priority):
            active = {a:r for a,r in active.items() if r[0]>at}
            if len(active)>=5 or s in active:
                continue
            i,side,sign,_,_,_,bias = signals[at,s]
            if 'btc' in rule and bias!=side or 'btc_soft' in rule and bias not in (None,side):
                continue
            if 'corr' in rule or 'corr1' in rule:
                corr = correlation(i)[SYMBOLS.index(s)]
                count = sum(corr[SYMBOLS.index(a)]*(1 if r[3]==side else -1)>=.8 for a,r in active.items())
                if count >= (1 if 'corr1' in rule else 2):
                    continue
            trade = outcome(at,s,.1 if 'lock' in rule else .25 if 'lock25' in rule else 0,bps)
            if trade:
                active[s] = trade
                trades.append(trade)
                assert len(active)<=5
        return sorted(trades)
    return replay


def stats(rows):
    net=peak=dd=gains=0
    for t in rows:
        net+=t[4]
        gains+=max(t[4],0)
        peak=max(net,peak)
        dd=max(dd,peak-net)
    n=len(rows)
    wins=sum(t[4]>0 for t in rows)
    return [n,wins,round(wins*100/n,2) if n else '',round(net,4),round(dd,4),
            round(gains/(gains-net),3) if gains>net else '',round(net-max((t[4] for t in rows),default=0),4)]


def verify(rows):
    with open('trades_30d.csv') as f:
        expected={(t['symbol'],t['open_utc']):t for t in csv.DictReader(f)
                  if t['scope']=='cap5' and t['strategy']=='new'}
    assert len(expected)==len(rows)
    for closed,s,at,side,pnl,_ in rows:
        t=expected[s,utc(at)]
        assert (t['close_utc'],t['side'])==(utc(closed),side) and abs(float(t['net_usdt'])-pnl)<1e-7


def main():
    totals=defaultdict(list)
    with open('portfolio_results.csv','w',newline='') as f, open('portfolio_coins.csv','w',newline='') as g, open('portfolio_ledger.csv','w',newline='') as l:
        w,c,log=map(csv.writer,(f,g,l))
        cols=['n','wins','win_pct','net','closed_dd','pf','net_ex_best']
        w.writerow(['period','rule','scenario',*cols])
        c.writerow(['period','rule','symbol',*cols])
        log.writerow(['rule','symbol','open_utc','close_utc','side','net','exit'])
        for period,start,end in [('30d',0,0),*PERIODS]:
            replay=run(*(recent() if period=='30d' else history(start,end)))
            for rule in RULES:
                name='+'.join(rule) or 'current'
                for case,order,bps in [('normal',SYMBOLS,2),('reverse',SYMBOLS[::-1],2),('stress',SYMBOLS,5)]:
                    rows=replay(rule,order,bps)
                    if period=='30d' and not rule and case=='normal':
                        verify(rows)
                    w.writerow([period,name,case,*stats(rows)])
                    if period!='30d':
                        totals[name,case].extend(rows)
                    if case=='normal':
                        for s in SYMBOLS:
                            c.writerow([period,name,s,*stats([t for t in rows if t[1]==s])])
                        if period=='30d':
                            for closed,s,at,side,pnl,reason in rows:
                                log.writerow([name,s,utc(at),utc(closed),side,pnl,reason])
            if period=='30d':
                with open('portfolio_priority.csv','w',newline='') as dest:
                    writer=csv.writer(dest)
                    writer.writerow(['seed','rule',*cols])
                    for seed in range(500):
                        order=SYMBOLS.copy()
                        random.Random(seed).shuffle(order)
                        for alt in RULES:
                            writer.writerow([seed,'+'.join(alt) or 'current',*stats(replay(alt,order))])
            f.flush()
            print(period, 'done',flush=True)
            del replay
        for (name,case),rows in totals.items():
            w.writerow(['history',name,case,*stats(rows)])


if __name__=='__main__':
    main()
