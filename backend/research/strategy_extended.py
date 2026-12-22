from strategy_screen import *


def main():
    with open('strategy_extended.csv','w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['period','rule','exit_hours',*FIELDS])
        totals=defaultdict(list)
        for label,start,end in [('30d',0,0),*PERIODS]:
            args=recent() if not start else history(start,end)
            for channel in [72,96,120]:
                replay=engine(*args,exit_hours=channel)
                for length,style in product([48,72,96],EXTRA):
                    name=f'{length}_{style}'
                    rows=replay(name)
                    w.writerow([label,name,channel,*stats(rows)])
                    if label!='30d':
                        totals[name,channel].extend(rows)
                del replay
            del args
            print(label,flush=True)
        for (name,channel),rows in totals.items():
            w.writerow(['history',name,channel,*stats(rows)])


if __name__=='__main__':
    main()
