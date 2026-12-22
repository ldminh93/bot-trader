"""Paired quarterly bootstrap, keeping the three replay periods separate."""
from contextlib import redirect_stdout
from ablation import paired_interval
from minute_audit import PERIODS, dataset, RULES, simulate


def main():
    trades = {k: [] for k in ('base','base15','take20','hold10','hold10_take25','hold10_take20')}
    for _,start,end in PERIODS:
        args = dataset(start,end)
        for k in trades:
            trades[k].extend(simulate(*args,1,RULES[k]))
        del args
    with open('minute_intervals.txt','w') as f, redirect_stdout(f):
        for ref in ['base','base15']:
            for variant in trades:
                if variant not in (ref,'base'):
                    paired_interval(trades[ref],trades[variant],(ref,variant))


if __name__ == '__main__':
    main()
