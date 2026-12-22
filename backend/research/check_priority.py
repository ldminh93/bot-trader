"""Sensitivity to simultaneous entries. Use identical tie breaks for both strategies."""
import csv
import random
import sys
from dataclasses import replace

from audit_breakout import BASE, START, SPLIT, END, SYMBOLS, candidates, load, metrics, replay


def main():
    data = {s: load(s) for s in SYMBOLS}
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["period", "seed", "base_win", "base_net", "candidate_win", "candidate_net"])
    for period, start, end in [("train", START, SPLIT), ("test", SPLIT, END)]:
        cache = {}
        results = []
        for spec in [BASE, replace(BASE, min_atr_ratio=1, partial_fraction=0.2)]:
            signals = candidates(data, spec, start, end, cache)
            runs = []
            for seed in range(50):
                order = SYMBOLS.copy()
                random.Random(seed).shuffle(order)
                ranked = sorted(signals, key=lambda t: (t[0], order.index(t[1])))
                runs.append(metrics(replay(data, ranked, spec, end))[1:3])
            results.append(runs)
        for seed, (base, candidate) in enumerate(zip(*results)):
            writer.writerow([period, seed, *base, *candidate])


if __name__ == "__main__":
    main()
