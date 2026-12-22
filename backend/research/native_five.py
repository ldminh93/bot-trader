"""Replay native Binance 5m bars separately, preserving the 1h signals."""
import csv
from collections import defaultdict
from time import gmtime
import numpy as np

from minute_audit import PERIODS, dataset, RULES, simulate, ROOT, SYMBOLS, H, metrics


def run(writer):
    totals = defaultdict(list)
    for label,start,end in PERIODS:
        args = dataset(start,end)
        data,series = args[:2]
        first = '%04d-%02d' % gmtime(start/1000)[:2]
        last = '%04d-%02d' % gmtime((end-1)/1000)[:2]
        mismatch = 0
        for s in SYMBOLS:
            paths = [p for p in sorted((ROOT/'5m').glob(f'{s}-????-??.npy')) if first <= p.stem[-7:] <= last]
            native = np.concatenate([np.load(p) for p in paths]).reshape(-1,12,4)
            assert native.shape == series[s][5].shape and native.min() > 0
            delta = (native != series[s][5]).any(2)
            mismatch += int(delta.sum())
            for i in np.flatnonzero(delta.any(1)):
                bars = data[s][0]
                b = bars[(start-bars[0]['timestamp'])//H + i]
                b['exec_high'] = native[i,:,1].max()
                b['exec_low'] = native[i,:,2].min()
            series[s][5] = native
        print(label, '5m bars differing from rolled 1m:', mismatch, flush=True)
        for key,rule in RULES.items():
            if rule.delay % 5:
                continue
            trades = simulate(*args,5,rule)
            totals[key].extend(trades)
            writer.writerow([label,key,*metrics(trades)])
        del args, data, series
    for key,trades in totals.items():
        writer.writerow(['all',key,*metrics(trades)])


if __name__ == '__main__':
    with open('native_five.csv','w',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(['period','rule','n','win_pct','net','pf','closed_dd','net_ex_top5'])
        run(writer)
