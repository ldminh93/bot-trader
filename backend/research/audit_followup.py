"""Second audit. Screen on recent data before opening the earlier sample."""
import csv
import random
import sys
from dataclasses import replace
from time import gmtime

from audit_breakout import BASE, START, SPLIT, END, SYMBOLS, load, replay, metrics, candidates
from fetch_validation import WARM, FIRST, OLD

PREV = replace(BASE, min_atr_ratio=1, partial_fraction=0.2)
RULES = {
    "base": {}, "prev": {},
    "lock10": dict(lock_r=0.1), "lock25": dict(lock_r=0.25),
    "room10": dict(lock_r=-0.1), "confirm": dict(confirm_stop=True),
    "trail4": dict(trail_atr=4), "trail6": dict(trail_atr=6),
    "time12": dict(timeout=12), "time24": dict(timeout=24),
    "time48": dict(timeout=48), "clean": {}, "no_spike": {},
    "no_chase": {}, "strong": {}, "btc_bias": {}, "breadth": {}, "rank": {},
    "strong_lock": dict(lock_r=0.1), "strong15": {}, "base15": {}, "take20_15": {}, "strong35": {},
}


def select(data, signals, rule):
    def score(t):
        i, symbol, side, _, states, _ = t
        state = states[i-1]
        bar = data[symbol][0][i-1]
        long = side == "LONG"
        breakout = state.close - state.entry_high if long else state.entry_low - state.close
        if rule == "rank":
            return breakout / state.atr
        if rule == "clean":
            wick = bar["high"] - state.close if long else state.close - bar["low"]
            return wick <= 0.25 * (bar["high"] - bar["low"])
        if rule == "no_spike":
            return bar["high"] - bar["low"] <= 2.5 * state.atr
        if rule == "no_chase":
            return breakout <= state.atr
        if rule in ("base15", "take20_15"):
            return breakout >= 0.15 * state.atr
        if rule.startswith("strong"):
            threshold = {"strong15": 0.15, "strong35": 0.35}.get(rule, 0.25)
            return breakout >= threshold * state.atr
        if rule == "btc_bias":
            return data["BTCUSDT"][2][i-1] == side
        if rule == "breadth":
            return sum(d[2][i-1] == side for d in data.values()) >= 6
        return True

    if rule == "rank":
        return sorted(signals, key=lambda t: (t[0], -score(t)))
    return list(filter(score, signals))


def run(mode, rules):
    if mode == "old":
        data = {s: load(s, OLD, WARM, FIRST, START) for s in SYMBOLS}
        periods = [("early", FIRST, START)]
    else:
        data = {s: load(s) for s in SYMBOLS}
        periods = [("train", START, SPLIT), ("test", SPLIT, END)]
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["period", "variant", "scenario", "n", "win_pct", "net", "pf", "closed_dd", "net_ex_top5"])
    cache = {}
    for label, start, end in periods:
        normal = candidates(data, BASE, start, end, cache)
        previous = candidates(data, PREV, start, end, cache)
        for rule in rules:
            spec = BASE if rule in ("base", "base15", "take20_15") else PREV
            raw = normal if spec is BASE else previous
            if rule == "take20_15":
                spec = replace(BASE, partial_fraction=0.2)
            scenarios = [("default", {}), ("stress", dict(bps=5)), ("same_bar", dict(conservative=True))]
            if mode != "screen":
                scenarios.extend((f"seed{k}", {}) for k in range(50))
            for name, options in scenarios:
                source = raw
                if name.startswith("seed"):
                    order = SYMBOLS.copy()
                    random.Random(int(name[4:])).shuffle(order)
                    source = sorted(raw, key=lambda t: (t[0], order.index(t[1])))
                trades = replay(data, select(data, source, rule), spec, end, **options, **RULES[rule])
                writer.writerow([label, rule, name, *metrics(trades)])
                if name == "default":
                    for y in sorted({gmtime(t[0]/1000).tm_year for t in trades}):
                        yearly = [t for t in trades if gmtime(t[0]/1000).tm_year == y]
                        writer.writerow([y, rule, "year", *metrics(yearly)])


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2:] or [k for k in RULES if k not in ("base15", "take20_15")])
