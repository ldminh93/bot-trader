"""Alternative breakout and stop management, offline replay only."""
import csv
import sys
from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace
from functools import lru_cache
from itertools import product
from pathlib import Path

import numpy as np
from portfolio_audit import (H, STEP, SPEC, PERIODS, SYMBOLS, history, recent, stats,
                             trend, utc, verify)
from fetch_minute import ROOT

# The first number is the trigger in initial risk units. Lock refers to
# the new stop relative to entry, not a guaranteed return after costs.
EXITS = {'standard':(1,.25,0), 'early':(.65,.25,0), 'partial':(.5,.35,0)}
for trigger in (.35,.5,.65,.8,1):
    EXITS[f'run{int(trigger*100)}'] = (trigger,0,.15)
    EXITS[f'split{int(trigger*100)}'] = (trigger,.15,.1)
for trigger in (.35,.5,.65,.75,.8,.85,.9,1):
    for floor in (20,30):
        EXITS[f'fee{floor}t{int(trigger*100)}'] = (trigger,0,-floor)
EXTRA = []
for arm in (.65,.70,.75):
    for variant in ('wide','floor','light','fixed'):
        name = f'{variant}{int(arm*100)}'
        EXITS[name] = (arm,.10 if variant=='light' else 0,
                       {'wide':-30,'floor':-40,'light':-20,'fixed':-30}[variant])
        EXTRA.append(name)
ENTRIES = [24,48,72,96,144,168]
BASE = '96_standard'
FIELDS = ['n','wins','win_pct','net','closed_dd','pf','net_ex_best']


def first(mask):
    return int(mask.argmax()) if mask.any() else len(mask)


def engine(start,end,data,five,resolution=5,exit_hours=72,widen=.20):
    step = resolution*60000
    factor = H//step
    candidates = defaultdict(list)
    exits, funds = {}, {}
    for s in SYMBOLS:
        bars,rates,bias=data[s]
        spec = replace(SPEC,entry_channel=24,exit_channel=exit_hours)
        states = trend.channel_states(bars,spec)
        o = (start-bars[0]['timestamp'])//H
        hours = (end-start)//H
        assert o>=168 and len(five[s]) == hours*factor
        for sign,side in [(1,'LONG'),(-1,'SHORT')]:
            exits[s,sign] = np.array([j*factor for j in range(1,hours)
                                      if states[o+j-1].exit_signal(side)]+[hours*factor])
        funds[s] = [(int(t),float(rate)) for t,rate in rates if start<=t<end]
        high = np.array([b['high'] for b in bars])
        low = np.array([b['low'] for b in bars])
        for j in range(1,hours):
            i=o+j-1
            state = states[i]
            side = trend.entry_side(state,spec,bias[i])
            if not side:
                continue
            sign = 1 if side=='LONG' else -1
            k=j*factor
            a,b = five[s][k-5//resolution-1,3],five[s][k-1,3]
            for length in ENTRIES:
                level = high[i-length:i].max() if sign==1 else low[i-length:i].min()
                if sign*(state.close-level)<.15*state.atr or min(sign*(a-level),sign*(b-level))<=0:
                    break
                candidates[length].append((k,s,sign,state.initial_stop(side)))
    for seq in candidates.values():
        seq.sort()

    @lru_cache(None)
    def trade(k,s,sign,sl,style,bps,same):
        bars=five[s]
        at=start+k*step
        cost=bps/10000
        entry=bars[k,0]*(1+sign*cost)
        risk=sign*(entry-sl)
        if risk<=0:
            return None
        trigger,fraction,lock=EXITS[style]
        if style.startswith('wide'):
            # Keep protection trigger based on the original 2.5 ATR risk.
            sl -= sign*risk*widen
        target=entry+sign*risk*trigger
        protect=entry+sign*(risk*lock if lock>=0 else entry*(-lock)/10000)
        if sign*(target-protect)<=0:
            # Do not move a stop beyond the market.
            target=protect+sign*.0005*entry
        times=exits[s,sign]
        limit=int(times[times.searchsorted(k,side='right')])
        adverse,favorable = (2,1) if sign==1 else (1,2)
        segment=bars[k:limit]
        lo,hi=segment[:,adverse],segment[:,favorable]
        hit=k+first(hi>=target if sign==1 else hi<=target)
        stop=k+first(lo<=sl if sign==1 else lo>=sl)
        adjusted=hit<stop
        qty=100/entry
        net=-100*trend.TAKER_FEE

        def proceeds(px,amount):
            fill=px*(1-sign*cost)
            return amount*(sign*(fill-entry)-fill*trend.TAKER_FEE)

        if adjusted:
            px=(max if sign==1 else min)(bars[hit,0],target)
            net+=proceeds(px,qty*fraction)
            sl=protect
            idx=hit+int(not same)
            lows=bars[idx:limit,adverse]
            stop=idx+first(lows<=sl if sign==1 else lows>=sl)
        if stop<limit:
            px=(min if sign==1 else max)(bars[stop,0],sl) if stop!=hit or not adjusted else sl
            closed=start+(stop+1)*step-1
            reason='protected' if adjusted else 'stop'
        elif limit<len(bars):
            px=bars[limit,0]
            closed=start+limit*step
            reason='channel'
        else:
            px=data[s][0][(end-data[s][0][0]['timestamp'])//H-1]['close']
            closed=end-1
            reason='end'
        size=qty*(1-fraction if adjusted else 1)
        net+=proceeds(px,size)
        # Funding is applied before an intrabar fill, after any channel exit.
        rates=funds[s]
        for m in range(bisect_right(rates,(at,float('inf'))),len(rates)):
            t,rate=rates[m]
            if t>closed or (t==closed and reason=='channel'):
                break
            n=(t-start)//step
            net-=sign*(size if adjusted and n>hit else qty)*rate*bars[n,3]
        return closed,s,at,'LONG' if sign==1 else 'SHORT',float(net),reason

    def replay(label,bps=2,same=False,order=SYMBOLS):
        length,style=label.split('_')
        active,rows={},[]
        seq=candidates[int(length)]
        if order!=SYMBOLS:
            seq=sorted(seq,key=lambda r:(r[0],order.index(r[1])))
        for k,s,sign,sl in seq:
            active={a:t for a,t in active.items() if t>start+k*step}
            if s in active or len(active)>=5:
                continue
            row=trade(k,s,sign,sl,style,bps,same)
            if row:
                active[s]=row[0]
                rows.append(row)
            assert len(active)<=5
        return sorted(rows)
    return replay



def main():
    with open('strategy_screen.csv','w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['period','rule',*FIELDS])
        totals=defaultdict(list)
        replay=engine(*recent())
        verify(replay(BASE))
        for length,style in product(ENTRIES,list(EXITS)[:29]):
            name=f'{length}_{style}'
            w.writerow(['30d',name,*stats(replay(name))])
        del replay
        for label,start,end in PERIODS:
            replay=engine(*history(start,end))
            for length,style in product(ENTRIES,list(EXITS)[:29]):
                name=f'{length}_{style}'
                rows=replay(name)
                w.writerow([label,name,*stats(rows)])
                totals[name].extend(rows)
            del replay
            f.flush()
            print(label,flush=True)
        for name,rows in totals.items():
            w.writerow(['history',name,*stats(rows)])


if __name__=='__main__':
    main()
