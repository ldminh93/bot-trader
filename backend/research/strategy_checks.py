"""Stress checks for the shortlisted wider-stop variants."""
from strategy_screen import *
from fetch_minute import request, M, END
import random

SHORTLIST=[BASE,'48_wide65','48_wide70','48_wide75','72_wide65','72_wide70','72_wide75']


def minute_data(start,end):
    result={}
    for s in SYMBOLS:
        parts=[]
        for f in sorted(ROOT.glob(f'{s}-????-??.npy')):
            if not utc(start)[:7]<=f.stem[-7:]<=utc(end-1)[:7]:
                continue
            stamp=int(datetime.fromisoformat(f.stem[-7:]+'-01T00:00:00+00:00').timestamp()*1000)
            a=np.load(f)
            for patch in ROOT.glob(f'fix-{s}-*.npy'):
                i=(int(patch.stem.split('-')[-1])-stamp)//M
                if 0<=i<len(a):
                    a[i:i+60]=np.load(patch)
            parts.append(a[max(0,(start-stamp)//M):(end-stamp)//M])
        if end>END:
            f=ROOT/f'tail-{s}-{end}.npy'
            if not f.exists():
                rows=request('https://fapi.binance.com/fapi/v1/klines',params=dict(
                    symbol=s,interval='1m',startTime=END,endTime=end-1,limit=1000)).json()
                assert [t[0] for t in rows]==list(range(END,end,M))
                np.save(f,np.array([t[1:5] for t in rows],dtype=float))
            parts.append(np.load(f))
        result[s]=np.concatenate(parts)
    return result


from datetime import datetime


def main(matched=False):
    prefix="matched" if matched else "strategy"
    with open(prefix+'_checks.csv','w',newline='') as f, open(prefix+'_trades.csv','w',newline='') as l:
        w=csv.writer(f)
        log=csv.writer(l)
        w.writerow(['period','rule','scenario',*FIELDS])
        log.writerow(['period','rule','symbol','entry','exit','side','net','reason'])
        totals=defaultdict(list)
        for label,start,end in [('30d',0,0),*PERIODS]:
            start,end,data,five=recent() if not start else history(start,end)
            for minutes in [5,1]:
                micro=five if minutes==5 else minute_data(start,end)
                replay=engine(start,end,data,micro,minutes,widen=.10 if matched else .20)
                for rule in ([BASE,'72_wide75'] if matched else SHORTLIST):
                    cases=[('1m',{})] if minutes==1 else [('normal',{}),('stress',dict(bps=5)),('same',dict(same=True)),('risk',{})]
                    if matched:
                        cases=[(case,opts) for case,opts in cases if case!='risk']
                    if minutes==5:
                        for seed in range(50):
                            order=SYMBOLS.copy()
                            random.Random(seed).shuffle(order)
                            cases.append((f'seed{seed}',dict(order=order)))
                    for case,opts in cases:
                        rows=replay(rule,**opts)
                        if matched and rule!=BASE:
                            rows=[(*t[:4],t[4]/1.1,t[5]) for t in rows]
                        if case=='risk' and rule!=BASE:
                            rows=[(*t[:4],t[4]/1.2,t[5]) for t in rows]
                        if case=='normal':
                            for closed,s,at,side,pnl,reason in rows:
                                log.writerow([label,rule,s,utc(at),utc(closed),side,pnl,reason])
                            if label=='30d' and rule==BASE:
                                verify(rows)
                        w.writerow([label,rule,case,*stats(rows)])
                        if label!='30d':
                            totals[rule,case].extend(rows)
                del replay,micro
                print(label,minutes,flush=True)
                f.flush()
            del data,five
        for (rule,case),rows in totals.items():
            w.writerow(['history',rule,case,*stats(rows)])


if __name__=='__main__':
    main('--matched' in sys.argv)
