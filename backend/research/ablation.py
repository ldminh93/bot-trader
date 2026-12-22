"""Isolate the three rule changes and resample paired calendar quarters."""
import csv
import random
from collections import defaultdict
from dataclasses import replace
from statistics import quantiles
from time import gmtime

from audit_breakout import BASE, START, SPLIT, END, SYMBOLS, load, replay, metrics, candidates
from audit_followup import select
from fetch_validation import WARM, FIRST, OLD


def collect():
    results = defaultdict(list)
    cache = {}
    for period, start, end in [("early", FIRST, START), ("train", START, SPLIT), ("test", SPLIT, END)]:
        if start == FIRST:
            data = {s: load(s, OLD, WARM, FIRST, START) for s in SYMBOLS}
        if start == START:
            cache.clear()
            data = {s: load(s) for s in SYMBOLS}
        for atr in [0.85, 1.0]:
            spec = replace(BASE, min_atr_ratio=atr)
            signals = candidates(data, spec, start, end, cache)
            for buffer in [0, 0.15]:
                chosen = select(data, signals, "strong15") if buffer else signals
                for fraction in [0.3, 0.2]:
                    key = (atr, buffer, fraction)
                    trades = replay(data, chosen, replace(spec, partial_fraction=fraction), end)
                    results[key].extend(trades)
                    yield (period, *key, *metrics(trades))
    for key, trades in results.items():
        yield ("all", *key, *metrics(trades))
    for key in [(0.85, 0, 0.3), (1, 0, 0.2)]:
        for choice in [(1, 0.15, 0.2), (0.85, 0.15, 0.3), (0.85, 0.15, 0.2)]:
            paired_interval(results[key], results[choice], (key, choice))


def paired_interval(reference, candidate, key):
    def blocks(trades):
        groups = defaultdict(list)
        for closed, _, _, _, pnl in trades:
            t = gmtime(closed / 1000)
            groups[t.tm_year, (t.tm_mon - 1) // 3].append(pnl)
        return {k: (sum(v), sum(x > 0 for x in v), len(v)) for k, v in groups.items()}

    a, b = blocks(reference), blocks(candidate)
    keys = sorted(a.keys() | b.keys())
    rng = random.Random(42)
    net, win = [], []
    for _ in range(10000):
        sample = rng.choices(keys, k=len(keys))
        def resample(groups):
            pnl, wins, n = map(sum, zip(*(groups.get(k, (0, 0, 0)) for k in sample)))
            return pnl, 100 * wins / n
        x, y = resample(a), resample(b)
        net.append(y[0] - x[0])
        win.append(y[1] - x[1])
    for name, values in [("net", net), ("win_pp", win)]:
        cuts = quantiles(values, n=40)
        print(key, name, round(cuts[0], 2), round(cuts[-1], 2))


if __name__ == "__main__":
    with open("ablation.csv", "w", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["period", "min_atr", "breakout_atr", "partial", "n", "win_pct", "net", "pf", "closed_dd", "net_ex_top5"])
        writer.writerows(collect())
