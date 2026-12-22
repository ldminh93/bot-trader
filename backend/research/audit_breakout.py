"""Offline portfolio audit. Run with Python 3.11+ from backend/research."""
import csv
import json
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from tempfile import gettempdir
from time import gmtime

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps.trading.services import trend_strategy_service as trend

CACHE = Path(gettempdir()) / "trend-cache"
BASE = trend.LEGACY_BREAKOUT  # freeze the comparison baseline across strategy upgrades
SYMBOLS = sorted(x + "USDT" for x in "BTC ETH SOL XRP BNB DOGE TRX DOT AVAX BCH LTC LINK".split())
H = trend.HOUR_MS
START, END = 1672531200000, 1797897600000
SPLIT = 1735689600000  # 2025-01-01 UTC


def load(symbol, cache=CACHE, warm=1669852800000, start=START, end=END):
    def rows(kind):
        for path in sorted(cache.glob(f"{symbol}-{kind}-*.json")):
            yield from json.loads(path.read_text())

    bars = [dict(timestamp=r[0], open=float(r[1]), high=float(r[2]), low=float(r[3]),
                 close=float(r[4]), close_timestamp=r[6]) for r in rows("klines")]
    assert [b["timestamp"] for b in bars] == list(range(warm, end, H)), symbol
    funding = [(r["fundingTime"], float(r["fundingRate"])) for r in rows("fundingRate")]
    # SOL also had 2h/4h settlements in 2021-22. Retain every settlement.
    hours = [t // H for t, _ in funding]
    assert hours == sorted(set(hours)) and all(start <= t < end for t, _ in funding)
    assert set(range(start // H, end // H, 8)) <= set(hours), symbol
    four = bars[3::4]  # trend_biases needs only the last close and its timestamp
    biases = trend.trend_biases(four, [b["close_timestamp"] for b in bars])
    return bars, funding, biases


def candidates(data, spec, start, end, cache):
    signals = []
    for symbol, (bars, funding, biases) in data.items():
        rates = {t // H: (t, rate) for t, rate in funding}
        key = (spec.entry_channel, spec.exit_channel, spec.stop_atr)
        if cache.get("key") != key:
            cache.clear()
            cache["key"] = key
        if symbol not in cache:
            cache[symbol] = trend.channel_states(bars, spec)
        states = cache[symbol]
        for i, state in enumerate(states[:-1]):
            if state is None or not start <= state.close_timestamp < end - H:
                continue
            side = trend.entry_side(state, spec, biases[i])
            if side:
                signals.append((i + 1, symbol, side, state.initial_stop(side), states, rates))
    return sorted(signals)


def replay(data, signals, spec, end, bps=2, cap=5, reverse=False, *,
           lock_r=0, trail_atr=0, timeout=0, confirm_stop=False, conservative=False):
    # Calculate each accepted position through exit, reserving its slot until then.
    # Signals rejected for capacity do not prevent later entries on that symbol.
    occupied, trades = {}, []
    cost = bps / 10000
    if reverse:
        signals = sorted(signals, key=lambda s: (s[0], -SYMBOLS.index(s[1])))
    for i, symbol, side, stop, states, rates in signals:
        bars = data[symbol][0]
        at = bars[i]["timestamp"]
        occupied = {k: v for k, v in occupied.items() if v > at}
        if symbol in occupied or len(occupied) >= cap:
            continue
        sign = 1 if side == "LONG" else -1
        entry = bars[i]["open"] * (1 + sign * cost)
        plan = trend.trend_plan(side, entry, stop, 10000, 0.5, 10, spec.partial_r, 10)
        if not plan:
            continue
        qty = plan.quantity
        pnl = -entry * qty * trend.TAKER_FEE
        partial = False
        risk = abs(entry - stop)
        extreme = entry

        def proceeds(price, size):
            fill = price * (1 - sign * cost)
            return size * (sign * (fill - entry) - fill * trend.TAKER_FEE)

        for j in range(i, len(bars)):
            bar = bars[j]
            if j > i and (states[j - 1].exit_signal(side) or
                          (timeout and j - i >= timeout and not partial)):
                exit_px, closed = bar["open"], bar["timestamp"]
                break
            closed = bar["close_timestamp"]
            t, rate = rates.get(bar["timestamp"] // H, (0, 0))
            if t > at:
                pnl -= sign * qty * rate * bar["close"]
            if (bar["low"] <= stop if sign == 1 else bar["high"] >= stop):
                exit_px = (min if sign == 1 else max)(bar["open"], stop)
                break
            target = plan.take_profit_1
            if not partial and (bar["high"] >= target if sign == 1 else bar["low"] <= target):
                amount = plan.quantity * spec.partial_fraction
                pnl += proceeds((max if sign == 1 else min)(bar["open"], target), amount)
                qty -= amount
                partial = True
                if not confirm_stop:
                    stop = entry + sign * risk * lock_r
                    if conservative and (bar["low"] <= stop if sign == 1 else bar["high"] >= stop):
                        exit_px = stop
                        break
            if partial:
                better = max if sign == 1 else min
                extreme = better(extreme, bar["high"] if sign == 1 else bar["low"])
                if confirm_stop and sign * (bar["close"] - entry) >= risk * spec.partial_r:
                    stop = better(stop, entry + sign * risk * lock_r)
                if trail_atr:
                    stop = better(stop, extreme - sign * trail_atr * states[j].atr)
                if sign * (bar["close"] - stop) <= 0 and (trail_atr or lock_r > 0) and closed + 1 < end:
                    exit_px, closed = bars[j + 1]["open"], bars[j + 1]["timestamp"]
                    break
            if closed + 1 >= end:
                exit_px = bar["close"]
                break
        occupied[symbol] = closed
        trades.append((closed, symbol, at, side, pnl + proceeds(exit_px, qty)))
    return sorted(trades)


def metrics(trades):
    net = peak = dd = gains = 0
    daily = defaultdict(float)
    for closed, _, _, _, pnl in trades:
        net += pnl
        gains += max(0, pnl)
        peak = max(peak, net)
        dd = max(dd, peak - net)
        daily[closed // (24 * H)] += pnl
        assert daily[closed // (24 * H)] > -300, "daily gate requires explicit simulation"
    values = [t[-1] for t in trades]
    return [len(values), round(100 * sum(p > 0 for p in values) / len(values), 2),
            round(net, 2), round(gains / (gains - net), 3), round(dd, 2),
            round(net - sum(sorted(values)[-5:]), 2)]


def main():
    data = {s: load(s) for s in SYMBOLS}
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["period", "variant", "scenario", "n", "win_pct", "net", "pf", "closed_dd", "net_ex_top5"])
    for period, start, end in [("train", START, SPLIT), ("test", SPLIT, END)]:
        cache = {}
        for label, changes in [
            ("base", {}), ("tp075", dict(partial_r=0.75)), ("tp05", dict(partial_r=0.5)),
            ("take50", dict(partial_fraction=0.5)), ("take15", dict(partial_fraction=0.15)),
            ("atr1_take20", dict(min_atr_ratio=1, partial_fraction=0.2)),
            ("tp075_take20", dict(partial_r=0.75, partial_fraction=0.2)),
            ("take20", dict(partial_fraction=0.2)),
            ("stop3", dict(stop_atr=3)), ("stop2", dict(stop_atr=2)),
            ("exit36", dict(exit_channel=36)), ("exit96", dict(exit_channel=96)),
            ("atr1", dict(min_atr_ratio=1)), ("all_hours", dict(skip_utc_hours=(), skip_weekend=False)),
        ]:
            spec = replace(BASE, **changes)
            signals = candidates(data, spec, start, end, cache)
            for scenario, options in [("default", {}), ("stress", dict(bps=5)),
                                      ("reverse", dict(reverse=True)), ("uncapped", dict(cap=12))]:
                trades = replay(data, signals, spec, end, **options)
                writer.writerow([period, label, scenario, *metrics(trades)])
                if scenario == "default":
                    for year in range(2023, 2027):
                        subset = [t for t in trades if gmtime(t[0] / 1000).tm_year == year]
                        if subset:
                            writer.writerow([year, label, "by_close", *metrics(subset)])
                if label == "base" and scenario == "uncapped":
                    for s, (bars, funding, biases) in data.items():
                        series = [b for b in bars if b["timestamp"] < end]
                        expected = trend.simulate_trend(spec, series, series, funding, start_ms=start,
                            balance=10000, risk_percent=0.5, leverage=10, cost_bps=2, biases=biases, position_margin=10)
                        actual = [t for t in trades if t[1] == s]
                        assert len(actual) == len(expected)
                        for t, ref in zip(actual, expected):
                            assert t[2] == ref["opened_at_ms"] and abs(t[-1] - ref["realized_pnl"]) < 1e-7
            sys.stdout.flush()


if __name__ == "__main__":
    main()
