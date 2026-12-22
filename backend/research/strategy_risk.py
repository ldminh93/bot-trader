from strategy_screen import *
import random


def main():
    with open('strategy_risk.csv','w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['period','rule','stop_multiplier',*FIELDS])
        totals=defaultdict(list)
        for label,start,end in [('30d',0,0),*PERIODS]:
            args=recent() if not start else history(start,end)
            for widen in [.05,.10,.15,.20,.25]:
                replay=engine(*args,widen=widen)
                for length,style in product([48,72],['wide65','wide70','wide75']):
                    name=f'{length}_{style}'
                    rows=[(*t[:4],t[4]/(1+widen),t[5]) for t in replay(name)]
                    w.writerow([label,name,1+widen,*stats(rows)])
                    if label!='30d':
                        totals[name,1+widen].extend(rows)
                del replay
            del args
            print(label,flush=True)
        for (name,mult),rows in totals.items():
            w.writerow(['history',name,mult,*stats(rows)])


if __name__=='__main__':
    main()
