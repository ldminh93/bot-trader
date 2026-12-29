"""Channel-breakout trend modes (paper, or live via trend_live_service).

Both modes act on closed candles only, risk a fixed % of the paper balance
from an ATR stop and exit when a close breaks the opposite, shorter channel.

breakout_1h (1h signals, 5m confirmation)
  LONG when a closed 1h candle closes at least 0.15 ATR20 above the highest high of the previous
  24 candles, both final 5m closes clear that high and BTC's 4h trend is not opposing (close < EMA50 < EMA200);
  SHORT mirrored. The coin's own 4h trend is not checked, except for BTC, where it is the BTC trend. Skipped when ATR20 is below 0.85 x its
  200-candle mean (quiet market), on Saturday/Sunday UTC and between 00:00 and 07:59 UTC.
  A uses 1.6 times the distance from fill to the original 2.5 ATR stop (minimum 2.2% of entry), sized
  to constant dollar risk (3.4% of base notional, capped at 1.5x base notional).
  At 0.65 of that original distance (minimum 0.35%, capped at 3.5%), protect 0.30% plus accrued adverse
  funding (up to +0.20%) once without taking a partial. There is no same-side limit; only the
  account's max open positions setting applies. Exit on the opposite 72-hour channel.

donchian_4h (4h signals, win rate ~25-33%)
  55-candle breakout, 27-candle exit channel, fixed 2 x ATR20 stop, no take
  profit and no trend filter.

Validated on Binance Futures 1h data 2020-2026 for six coins with taker fee 5
bps + 2 bps slippage per side and funding: parameters chosen on BTC/ETH
2020-2023, then checked on 2024-2026 and on SOL/BNB/XRP/DOGE.
Trades carry the mode's tag, so the 1s price task only applies these rules.
"""
import time
from dataclasses import dataclass, replace
from decimal import Decimal

HOUR_MS = 3_600_000
ATR_PERIOD = 20
ATR_MEAN_PERIOD = 200
VOLUME_MEAN_PERIOD = 168  # candles, signal candle included
TAKER_FEE = 0.0005
MAX_BACKTEST_DAYS = 1095
TREND_KLINE_LIMIT = 400
# Trade.take_profit_* are non-null; unused targets get an unreachable sentinel.
FAR_TARGET_MULTIPLIER = 10.0


@dataclass(frozen=True)
class TrendSpec:
    mode: str
    tag: str
    label: str
    interval: str
    interval_ms: int
    entry_channel: int
    exit_channel: int
    stop_atr: float
    trend_filter: bool
    partial_r: float | None
    partial_fraction: float
    entry_max_delay_ms: int
    # Skip breakouts when ATR20 is below this multiple of its own 200-candle mean.
    min_atr_ratio: float | None = None
    # Skip breakouts whose signal-candle volume is below this multiple of its recent mean.
    min_volume_ratio: float | None = None
    # Skip entries whose fill (the candle after the signal) starts on a Saturday or
    # Sunday UTC, or in one of these UTC hours: thin-liquidity false breakouts.
    skip_weekend: bool = False
    skip_utc_hours: tuple[int, ...] = ()
    buffer_atr: float = 0.0
    confirm_5m: int = 0
    stop_multiplier: float = 1.0
    min_stop_pct: float = 0.0
    arm_r: float = 0.0
    max_arm_pct: float = 0.0
    lock_pct: float = 0.0
    btc_non_opposition: bool = False
    funding_lock_cap_pct: float = 0.0
    risk_of_notional: float = 0.0
    max_notional_multiple: float = 1.5
    max_same_side_unprotected: int = 0

    @property
    def kline_limit(self) -> int:
        return max(300, self.entry_channel + 200, ATR_MEAN_PERIOD + 300 if self.min_atr_ratio else 0)


DONCHIAN_MODE = "donchian_4h"
BREAKOUT_1H_MODE = "breakout_1h"
SPECS = {
    BREAKOUT_1H_MODE: TrendSpec(
        BREAKOUT_1H_MODE, "strategy:breakout_1h_A", "Breakout A (24h, 2x5m, lock 0.30%)",
        "1h", HOUR_MS, 24, 72, 2.5, False, None, 0.0, 15 * 60_000, min_atr_ratio=0.85, min_volume_ratio=2.0,
        skip_weekend=True, skip_utc_hours=tuple(range(0, 8)), buffer_atr=0.15, confirm_5m=2,
        stop_multiplier=1.6, min_stop_pct=2.2, arm_r=0.65, max_arm_pct=3.5, lock_pct=0.30,
        btc_non_opposition=True, funding_lock_cap_pct=0.20,
        risk_of_notional=0.034, max_notional_multiple=1.5, max_same_side_unprotected=0,  # 0 = no same-side limit
    ),
    DONCHIAN_MODE: TrendSpec(
        DONCHIAN_MODE, "strategy:donchian_4h", "Donchian 4h",
        "4h", 4 * HOUR_MS, 55, 27, 2.0, False, None, 0.0, HOUR_MS,
    ),
}
# A position retains its original exit sizing through upgrades.
PREVIOUS_BREAKOUT = replace(
    SPECS[BREAKOUT_1H_MODE], tag="strategy:breakout_1h_v2", label="Breakout 1h (25% at 1R)",
    entry_channel=96, trend_filter=True, partial_r=1.0, partial_fraction=0.25, stop_multiplier=1, min_stop_pct=0.0,
    arm_r=0, max_arm_pct=0.0, lock_pct=0,
    btc_non_opposition=False, funding_lock_cap_pct=0, risk_of_notional=0, max_same_side_unprotected=0, min_volume_ratio=None,
)
LEGACY_BREAKOUT = replace(
    PREVIOUS_BREAKOUT, tag="strategy:breakout_1h", label="Breakout 1h (legacy, 30% at 1R)",
    partial_fraction=0.30, buffer_atr=0, confirm_5m=0,
)
FIVE_MIN_MS = 300_000
TREND_TAGS = {spec.tag for spec in SPECS.values()} | {LEGACY_BREAKOUT.tag, PREVIOUS_BREAKOUT.tag}
# Backwards-compatible names for the Donchian 4h mode.
DONCHIAN_TAG = SPECS[DONCHIAN_MODE].tag
DONCHIAN_INTERVAL_MS = SPECS[DONCHIAN_MODE].interval_ms


def spec_for_trade(trade) -> TrendSpec | None:
    tags = set(trade.setup_tags or [])
    if PREVIOUS_BREAKOUT.tag in tags:
        return PREVIOUS_BREAKOUT
    if LEGACY_BREAKOUT.tag in tags:
        return LEGACY_BREAKOUT
    return next((spec for spec in SPECS.values() if spec.tag in tags), None)


@dataclass(frozen=True)
class ChannelState:
    close: float
    close_timestamp: int
    atr: float
    entry_high: float
    entry_low: float
    exit_high: float
    exit_low: float
    stop_atr: float
    atr_ratio: float = 1.0
    volume: float | None = None
    volume_mean: float | None = None

    @property
    def long_breakout(self) -> bool:
        return self.close > self.entry_high

    @property
    def short_breakout(self) -> bool:
        return self.close < self.entry_low

    def exit_signal(self, side: str) -> bool:
        return self.close < self.exit_low if side == "LONG" else self.close > self.exit_high

    def initial_stop(self, side: str) -> float:
        offset = self.stop_atr * self.atr
        return self.close - offset if side == "LONG" else self.close + offset


def closed_candles(candles: list[dict]) -> list[dict]:
    """Drop the still-forming candle at the tail when its close_timestamp is in the future."""
    if not candles:
        return []
    now_ms = int(time.time() * 1000)
    if int(candles[-1].get("close_timestamp", 0)) > now_ms:
        return candles[:-1]
    return candles


def volume_note(state: ChannelState, symbol: str, interval: str) -> str:
    """Signal-candle volume against its recent mean, for entry reasons and skip logs."""
    if not state.volume_mean:
        return "volume average unavailable"
    coin = symbol.removesuffix("USDT")
    return (
        f"volume {state.volume:,.2f} {coin} vs {VOLUME_MEAN_PERIOD}x{interval} average "
        f"{state.volume_mean:,.2f} {coin} ({state.volume / state.volume_mean:.2f}x)"
    )


def low_volume(state: ChannelState, spec: TrendSpec) -> bool:
    """True when the volume filter rejects this signal; an unknown average is rejected too."""
    if not spec.min_volume_ratio:
        return False
    return not state.volume_mean or state.volume < spec.min_volume_ratio * state.volume_mean


def channel_states(candles: list[dict], spec: TrendSpec = SPECS[DONCHIAN_MODE]) -> list[ChannelState | None]:
    """State at every candle (all must be closed); None until enough history.

    Channels use the candles before each one, so its close is compared with a
    level that was known before that candle opened. ATR is Wilder's ATR20.
    """
    states: list[ChannelState | None] = []
    atr, previous_close = None, None
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c.get("volume") or 0) for c in candles]
    n, m = spec.entry_channel, spec.exit_channel
    atr_total, atr_values = 0.0, []
    for i, candle in enumerate(candles):
        high, low, close = highs[i], lows[i], float(candle["close"])
        tr = high - low if previous_close is None else max(
            high - low, abs(high - previous_close), abs(low - previous_close),
        )
        atr = tr if atr is None else atr + (tr - atr) / ATR_PERIOD
        previous_close = close
        atr_values.append(atr)
        atr_total += atr
        if i >= ATR_MEAN_PERIOD:
            atr_total -= atr_values[i - ATR_MEAN_PERIOD]
        atr_mean = atr_total / min(i + 1, ATR_MEAN_PERIOD)
        if i < max(n, m):
            states.append(None)
            continue
        volume_mean = (
            sum(volumes[i + 1 - VOLUME_MEAN_PERIOD:i + 1]) / VOLUME_MEAN_PERIOD if i + 1 >= VOLUME_MEAN_PERIOD else None
        )
        states.append(ChannelState(
            close=close, close_timestamp=int(candle["close_timestamp"]), atr=atr,
            entry_high=max(highs[i - n:i]), entry_low=min(lows[i - n:i]),
            exit_high=max(highs[i - m:i]), exit_low=min(lows[i - m:i]),
            stop_atr=spec.stop_atr, atr_ratio=atr / atr_mean if atr_mean else 1.0,
            volume=volumes[i], volume_mean=volume_mean,
        ))
    return states


def donchian_states(candles: list[dict]) -> list[ChannelState | None]:
    return channel_states(candles, SPECS[DONCHIAN_MODE])


def donchian_state(candles: list[dict], spec: TrendSpec = SPECS[DONCHIAN_MODE]) -> ChannelState | None:
    return channel_states(candles, spec)[-1] if candles else None


def _ema(values: list[float], period: int) -> list[float]:
    out, k, current = [], 2 / (period + 1), None
    for value in values:
        current = value if current is None else current + k * (value - current)
        out.append(current)
    return out


def trend_biases(candles_4h: list[dict], close_times: list[int]) -> list[str | None]:
    """4h trend known at each close time: LONG if close > EMA50 > EMA200 on the
    last 4h candle closed by then, SHORT if close < EMA50 < EMA200, else None."""
    closes = [float(c["close"]) for c in candles_4h]
    fast, slow = _ema(closes, 50), _ema(closes, 200)
    out, k = [], -1
    for at in close_times:
        while k + 1 < len(candles_4h) and int(candles_4h[k + 1]["close_timestamp"]) <= at:
            k += 1
        if k < 200:
            out.append(None)
        elif closes[k] > fast[k] > slow[k]:
            out.append("LONG")
        elif closes[k] < fast[k] < slow[k]:
            out.append("SHORT")
        else:
            out.append(None)
    return out


def btc_opposes(side: str | None, btc_bias: str | None) -> bool:
    """True when BTC's 4h trend actively points against `side` (neutral BTC is allowed)."""
    return bool(side and btc_bias and btc_bias != side)


def entry_side(
    state: ChannelState,
    spec: TrendSpec = SPECS[DONCHIAN_MODE],
    bias: str | None = None,
    *,
    btc_bias: str | None = None,
) -> str | None:
    side = "LONG" if state.long_breakout else "SHORT" if state.short_breakout else None
    if side and spec.buffer_atr:
        buffer = spec.buffer_atr * state.atr
        if ((side == "LONG" and state.close < state.entry_high + buffer)
                or (side == "SHORT" and state.close > state.entry_low - buffer)):
            return None
    if side and spec.trend_filter and bias != side:
        return None
    if side and spec.btc_non_opposition and btc_opposes(side, btc_bias):
        return None
    if side and spec.min_atr_ratio and state.atr_ratio < spec.min_atr_ratio:
        return None
    if side and (spec.skip_weekend or spec.skip_utc_hours):
        entry_time = time.gmtime((state.close_timestamp + 1) / 1000)
        if (spec.skip_weekend and entry_time.tm_wday >= 5) or entry_time.tm_hour in spec.skip_utc_hours:
            return None
    return side


def confirms_breakout(state: ChannelState, side: str, spec: TrendSpec, closes: dict[int, float]) -> bool | None:
    """Index by exact close time, so a delayed cycle never uses the next hour.
    Missing data is distinct from rejection and may be retried while fresh.
    """
    values = [closes.get(state.close_timestamp - i * FIVE_MIN_MS) for i in range(spec.confirm_5m)]
    if any(v is None for v in values):
        return None
    if side == "LONG":
        return all(v > state.entry_high for v in values)
    return all(v < state.entry_low for v in values)


@dataclass(frozen=True)
class TrendPlan:
    quantity: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    take_profit_3: float
    risk_amount: float


def trend_plan(side: str, entry_price: float, stop: float, balance: float, risk_percent: float,
               leverage: int, partial_r: float | None = None,
               position_margin: float | None = None) -> TrendPlan | None:
    """Size from `position_margin` x leverage (fixed notional) when given, else
    from risk_percent of the balance at the stop, capped at balance x leverage."""
    distance = entry_price - stop if side == "LONG" else stop - entry_price
    if distance <= 0 or entry_price <= 0:
        return None
    sign = 1 if side == "LONG" else -1
    if position_margin:
        quantity = min(position_margin, balance) * max(leverage, 1) / entry_price
    else:
        quantity = min(balance * risk_percent / 100 / distance, balance * max(leverage, 1) / entry_price)
    far = entry_price * FAR_TARGET_MULTIPLIER if side == "LONG" else entry_price / FAR_TARGET_MULTIPLIER
    tp1 = entry_price + sign * partial_r * distance if partial_r else far
    return TrendPlan(quantity, stop, tp1, far, far, quantity * distance)


def protection_levels(spec, side, entry, reference_stop):
    sign = 1 if side == "LONG" else -1
    distance = sign * (entry - reference_stop)
    if distance <= 0:
        raise ValueError("Entry crossed the reference stop")
    stop_distance = spec.stop_multiplier * distance
    min_stop_pct = getattr(spec, "min_stop_pct", 0.0)
    if min_stop_pct > 0:
        stop_distance = max(stop_distance, entry * min_stop_pct / 100.0)
    stop = entry - sign * stop_distance
    arm_distance = spec.arm_r * distance
    max_arm_pct = getattr(spec, "max_arm_pct", 0.0)
    if max_arm_pct > 0:
        arm_distance = min(arm_distance, entry * max_arm_pct / 100.0)
    trigger = entry + sign * max(arm_distance, entry * 0.0035)
    return stop, trigger


def locked_stop(spec, side, entry, *, adverse_funding_per_unit=0, reference_price=None):
    entry_dec = entry if isinstance(entry, Decimal) else Decimal(str(entry))
    sign = Decimal("1") if side == "LONG" else Decimal("-1")
    offset = Decimal(str(spec.lock_pct)) / Decimal("100")
    base = entry_dec * (Decimal("1") + sign * offset)
    cap_pct = getattr(spec, "funding_lock_cap_pct", 0)
    if not cap_pct or not adverse_funding_per_unit:
        return base
    adverse = (
        adverse_funding_per_unit
        if isinstance(adverse_funding_per_unit, Decimal)
        else Decimal(str(adverse_funding_per_unit))
    )
    if adverse <= 0:
        return base
    cap = entry_dec * Decimal(str(cap_pct)) / Decimal("100")
    wanted = base + sign * min(adverse, cap)
    if reference_price is not None:
        ref = reference_price if isinstance(reference_price, Decimal) else Decimal(str(reference_price))
        if sign * (ref - wanted) <= entry_dec * Decimal("0.0002"):
            return base
    return wanted


def trade_adverse_funding_per_unit(client, trade, now_ms: int | None = None) -> Decimal:
    """Net adverse funding accrued per 1 unit of position between trade open and `now_ms`.

    Returns 0 when net funding was neutral/favorable or when history cannot be fetched,
    so a transient public-endpoint hiccup never blocks moving the protective stop.
    """
    if client is None or not hasattr(client, "funding_history") or getattr(trade, "opened_at", None) is None:
        return Decimal("0")
    opened_ms = int(trade.opened_at.timestamp() * 1000)
    end_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    # Binance USD-M funding settles on UTC hour boundaries; within the opening hour no post-entry settlement exists.
    if end_ms <= opened_ms or end_ms // HOUR_MS <= opened_ms // HOUR_MS:
        return Decimal("0")
    try:
        rows = client.funding_history(trade.symbol, opened_ms + 1, end_ms)
    except Exception:
        return Decimal("0")
    sign = Decimal("1") if trade.side == "LONG" else Decimal("-1")
    fallback_px = Decimal(str(trade.entry_price))
    adverse = Decimal("0")
    for row in rows or ():
        try:
            f_time = int(row["fundingTime"])
            if not (opened_ms < f_time <= end_ms):
                continue
            rate = Decimal(str(row["fundingRate"]))
            raw_mark = row.get("markPrice")
            mark_px = Decimal(str(raw_mark)) if raw_mark not in (None, "", "0", 0) else fallback_px
            if mark_px <= 0:
                mark_px = fallback_px
            adverse += sign * rate * mark_px
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
    return adverse if adverse > 0 else Decimal("0")


def strategy_plan(spec, side, entry, reference_stop, balance, risk_percent, leverage, margin):
    if not spec.arm_r:
        return trend_plan(side, entry, reference_stop, balance, risk_percent, leverage, spec.partial_r, margin)
    try:
        stop, trigger = protection_levels(spec, side, entry, reference_stop)
    except ValueError:
        return None
    if stop <= 0:
        return None
    if getattr(spec, "risk_of_notional", 0) > 0:
        distance = entry - stop if side == "LONG" else stop - entry
        if distance <= 0 or entry <= 0:
            return None
        eff_leverage = max(leverage, 1)
        account_max_notional = balance * eff_leverage
        if margin:
            base_notional = min(margin, balance) * eff_leverage
            risk_budget = base_notional * spec.risk_of_notional
        else:
            risk_budget = balance * risk_percent / 100
            base_notional = risk_budget / spec.risk_of_notional
        max_notional = min(base_notional * spec.max_notional_multiple, account_max_notional)
        if max_notional <= 0 or risk_budget <= 0:
            return None
        notional = min(risk_budget * entry / distance, max_notional)
        quantity = notional / entry
        far = entry * FAR_TARGET_MULTIPLIER if side == "LONG" else entry / FAR_TARGET_MULTIPLIER
        return TrendPlan(quantity, stop, trigger, far, far, quantity * distance)
    plan = trend_plan(side, entry, stop, balance, risk_percent, leverage, None, margin)
    # For A the first target stores a software trigger, never a TP order.
    return replace(plan, take_profit_1=trigger) if plan else None


def donchian_plan(side, entry_price, stop, balance, risk_percent, leverage):
    return trend_plan(side, entry_price, stop, balance, risk_percent, leverage)


def is_donchian_trade(trade) -> bool:
    return spec_for_trade(trade) is not None


def stop_hit(side: str, price: float, stop: float) -> bool:
    return price <= stop if side == "LONG" else price >= stop


def target_hit(side: str, price: float, target: float) -> bool:
    return price >= target if side == "LONG" else price <= target


# --- Replay -----------------------------------------------------------------

def _paged_klines(client, symbol: str, interval: str, start_ms: int, end_ms: int) -> list[dict]:
    rows, cursor = [], start_ms
    while cursor <= end_ms:
        try:
            page = client.fetch_klines(symbol, interval, 1500, require_real=True, start_time=cursor, end_time=end_ms)
        except Exception:
            if not rows:
                raise
            break
        page = [c for c in page if int(c["timestamp"]) >= cursor]
        if not page:
            break
        rows.extend(page)
        cursor = int(page[-1]["close_timestamp"]) + 1
        if len(page) < 1500:
            break
    return rows


def simulate_trend(spec: TrendSpec, bars: list[dict], execution_bars: list[dict], funding: list[tuple[int, float]], *,
                   start_ms: int, balance: float, risk_percent: float, leverage: int, cost_bps: float,
                   biases: list[str | None] | None = None, btc_biases: list[str | None] | None = None,
                   position_margin: float | None = None) -> list[dict]:
    """Signals on closed `bars`, fills at the next candle's open (taker fee plus
    `cost_bps` slippage per side), stops/partials checked on execution candles with the
    stop first, funding charged at the execution bar close. Fixed risk on `balance`."""
    cost = cost_bps / 10_000
    execution_by_open = {int(b["timestamp"]): i for i, b in enumerate(execution_bars)}
    closes = {int(b["close_timestamp"]): float(b["close"]) for b in execution_bars
              if int(b["close_timestamp"]) + 1 - int(b["timestamp"]) == FIVE_MIN_MS} if spec.confirm_5m else {}
    funding = sorted(funding)
    trades, pos, f_index = [], None, 0
    states = channel_states(bars, spec)

    def fill(price: float, side: str, opening: bool) -> float:
        sign = 1 if side == "LONG" else -1
        return price * (1 + cost * sign) if opening else price * (1 - cost * sign)

    def realize(price: float, quantity: float) -> None:
        sign = 1 if pos["side"] == "LONG" else -1
        px = fill(price, pos["side"], False)
        fee = px * quantity * TAKER_FEE
        pos["pnl"] += (px - pos["entry"]) * quantity * sign - fee
        pos["fees"] += fee
        pos["qty"] -= quantity
        pos["exit"] = px

    def close(price: float, ts: int, reason: str) -> None:
        nonlocal pos
        realize(price, pos["qty"])
        trades.append({
            "side": pos["side"], "entry_price": pos["entry"], "exit_price": pos["exit"], "realized_pnl": pos["pnl"],
            "fees": pos["fees"], "funding_pnl": pos["funding"], "opened_at_ms": pos["opened_ms"],
            "closed_at_ms": ts, "close_reason": reason, "setup_tags": [spec.tag],
            "initial_risk": pos["risk"], "r_multiple": pos["pnl"] / pos["risk"] if pos["risk"] else None,
            "pnl_percent": pos["pnl"] / (pos["entry"] * pos["qty0"] / leverage) * 100,
            "partial_taken": pos["partial_done"], "profit_lock_moved": pos["locked"],
        })
        pos = None

    def open_(side: str, bar: dict, stop: float) -> None:
        nonlocal pos
        entry = fill(float(bar["open"]), side, True)
        plan = strategy_plan(spec, side, entry, stop, balance, risk_percent, leverage, position_margin)
        if plan is None:
            return
        fee = entry * plan.quantity * TAKER_FEE
        pos = {"side": side, "entry": entry, "qty": plan.quantity, "qty0": plan.quantity, "stop": plan.stop_loss,
               "tp1": plan.take_profit_1 if spec.partial_r or spec.arm_r else None, "partial_done": False, "locked": False,
               "opened_ms": int(bar["timestamp"]), "risk": plan.risk_amount, "pnl": -fee, "fees": fee,
               "funding": 0.0, "exit": entry}

    for i in range(max(spec.entry_channel, spec.exit_channel), len(bars) - 1):
        state = states[i]
        next_open = int(bars[i + 1]["timestamp"])
        j = execution_by_open.get(next_open)
        if j is None or state is None:
            continue
        if state.close_timestamp >= start_ms:
            if pos is not None and state.exit_signal(pos["side"]):
                close(float(execution_bars[j]["open"]), next_open, "Channel exit")
            side = entry_side(
                state,
                spec,
                biases[i] if biases else None,
                btc_bias=btc_biases[i] if btc_biases else None,
            )
            if pos is None and side and not low_volume(state, spec) and confirms_breakout(state, side, spec, closes):
                open_(side, execution_bars[j], state.initial_stop(side))
        block_end = int(bars[i + 1]["close_timestamp"])
        while j < len(execution_bars) and int(execution_bars[j]["timestamp"]) <= block_end and pos is not None:
            bar = execution_bars[j]
            bar_close_ms = int(bar["close_timestamp"])
            while f_index < len(funding) and funding[f_index][0] <= bar_close_ms:
                f_time, rate = funding[f_index]
                if f_time > pos["opened_ms"]:
                    amount = -(1 if pos["side"] == "LONG" else -1) * pos["qty"] * rate * float(bar["close"])
                    pos["funding"] += amount
                    pos["pnl"] += amount
                f_index += 1
            low, high, open_px = float(bar["low"]), float(bar["high"]), float(bar["open"])
            long = pos["side"] == "LONG"
            if (low <= pos["stop"]) if long else (high >= pos["stop"]):
                close(min(open_px, pos["stop"]) if long else max(open_px, pos["stop"]), bar_close_ms,
                      "Profit lock" if pos["locked"] else "Breakeven stop" if pos["partial_done"] else "Stop loss")
            elif spec.arm_r and not pos["locked"] and target_hit(pos["side"], high if long else low, pos["tp1"]):
                adverse_unit = max(0.0, -pos["funding"]) / pos["qty0"] if pos["qty0"] else 0.0
                pos["stop"] = float(
                    locked_stop(
                        spec,
                        pos["side"],
                        Decimal(str(pos["entry"])),
                        adverse_funding_per_unit=adverse_unit,
                        reference_price=float(bar["close"]),
                    )
                )
                pos["locked"] = True
            elif spec.partial_r and pos["tp1"] is not None and ((high >= pos["tp1"]) if long else (low <= pos["tp1"])):
                level = max(open_px, pos["tp1"]) if long else min(open_px, pos["tp1"])
                realize(level, pos["qty0"] * spec.partial_fraction)
                pos["tp1"], pos["partial_done"] = None, True
                pos["stop"] = max(pos["stop"], pos["entry"]) if long else min(pos["stop"], pos["entry"])
            j += 1
        if pos is None:
            while f_index < len(funding) and funding[f_index][0] <= block_end:
                f_index += 1
    if pos is not None:
        last = bars[-1]
        close(float(last["close"]), int(last["close_timestamp"]), "End of replay")
    return trades


def simulate_donchian(bars_4h, bars_1h, funding, **kwargs) -> list[dict]:
    return simulate_trend(SPECS[DONCHIAN_MODE], bars_4h, bars_1h, funding, **kwargs)


def run_trend_backtest(config, mode: str, *, days: int = 365, end_time: int | None = None,
                       execution_cost_bps: float = 2.0, client=None) -> dict:
    from .binance_service import BinanceService

    spec = SPECS[mode]
    client = client or BinanceService()
    now_ms = int(time.time() * 1000)
    end_ms = min(end_time or now_ms, now_ms)
    end_ms = (end_ms + 1) // spec.interval_ms * spec.interval_ms - 1
    start_ms = end_ms + 1 - days * 24 * HOUR_MS
    warm = max(spec.entry_channel, spec.exit_channel) + 120 + (ATR_MEAN_PERIOD if spec.min_atr_ratio else 0)
    bars = [b for b in _paged_klines(client, config.symbol, spec.interval, start_ms - warm * spec.interval_ms, end_ms)
            if int(b["close_timestamp"]) <= end_ms]
    execution_bars = bars if spec.interval == "1h" else [
        b for b in _paged_klines(client, config.symbol, "1h", start_ms, end_ms) if int(b["close_timestamp"]) <= end_ms
    ]
    if spec.confirm_5m:
        first = start_ms
        execution_bars = _paged_klines(client, config.symbol, "5m", first, end_ms)
        if (len(execution_bars) != (end_ms + 1 - first) // FIVE_MIN_MS or
                any(int(b["timestamp"]) != first + i * FIVE_MIN_MS or
                    int(b["close_timestamp"]) != first + (i + 1) * FIVE_MIN_MS - 1
                    for i, b in enumerate(execution_bars))):
            from .market_feed_service import MarketDataUnavailable
            raise MarketDataUnavailable("Incomplete 5m history for breakout replay.")
    biases = None
    if spec.trend_filter:
        bars_4h = [b for b in _paged_klines(client, config.symbol, "4h", start_ms - 400 * 4 * HOUR_MS, end_ms)
                   if int(b["close_timestamp"]) <= end_ms]
        biases = trend_biases(bars_4h, [int(b["close_timestamp"]) for b in bars])
    btc_biases = None
    if spec.btc_non_opposition:
        if config.symbol == "BTCUSDT" and biases is not None:
            btc_biases = biases
        else:
            btc_4h = [b for b in _paged_klines(client, "BTCUSDT", "4h", start_ms - 400 * 4 * HOUR_MS, end_ms)
                      if int(b["close_timestamp"]) <= end_ms]
            btc_biases = trend_biases(btc_4h, [int(b["close_timestamp"]) for b in bars])
    funding = [(int(r["fundingTime"]), float(r["fundingRate"]))
               for r in client.funding_history(config.symbol, start_ms, end_ms)]
    balance = float(config.paper_balance)
    trades = simulate_trend(
        spec, bars, execution_bars, funding, start_ms=start_ms, balance=balance,
        risk_percent=float(config.risk_per_trade_percent), leverage=int(config.leverage),
        cost_bps=execution_cost_bps, biases=biases, btc_biases=btc_biases,
        position_margin=float(config.position_margin_usdt) if getattr(config, "position_margin_usdt", None) else None,
    )
    return {**summarize_trades(trades, balance), "assumptions": {
        "symbol": config.symbol, "start_ms": start_ms, "end_ms": end_ms, "strategy": mode,
        "signal_timeframe": spec.interval, "execution_interval": "5m" if spec.confirm_5m else "1h",
        "entry_channel": spec.entry_channel, "buffer_atr": spec.buffer_atr, "confirm_5m": spec.confirm_5m,
        "exit_channel": spec.exit_channel, "stop_atr": spec.stop_atr, "trend_filter": spec.trend_filter,
        "btc_non_opposition": spec.btc_non_opposition,
        "stop_multiplier": spec.stop_multiplier, "arm_r": spec.arm_r, "lock_pct": spec.lock_pct,
        "funding_lock_cap_pct": spec.funding_lock_cap_pct,
        "risk_of_notional": spec.risk_of_notional, "max_notional_multiple": spec.max_notional_multiple,
        "partial_r": spec.partial_r, "partial_fraction": spec.partial_fraction, "min_atr_ratio": spec.min_atr_ratio,
        "min_volume_ratio": spec.min_volume_ratio,
        "skip_weekend": spec.skip_weekend, "skip_utc_hours": list(spec.skip_utc_hours),
        "execution_cost_bps_per_side": execution_cost_bps, "taker_fee_bps_per_side": TAKER_FEE * 10_000,
        "stop_first_on_ambiguous_candle": True,
        "sizing": (
            f"constant {spec.risk_of_notional * 100:g}% risk of {config.position_margin_usdt} USDT x{config.leverage} base notional (max {spec.max_notional_multiple:g}x)"
            if spec.risk_of_notional and getattr(config, "position_margin_usdt", None)
            else f"fixed {config.position_margin_usdt} USDT margin x{config.leverage}"
            if getattr(config, "position_margin_usdt", None)
            else "fixed risk on paper balance, no compounding"
        ),
        "funding_events": len(funding), "signal_candles": len(bars), "execution_candles": len(execution_bars),
    }}


def run_donchian_backtest(config, **kwargs) -> dict:
    return run_trend_backtest(config, DONCHIAN_MODE, **kwargs)


def summarize_trades(trades: list[dict], balance: float) -> dict:
    wins = [t["realized_pnl"] for t in trades if t["realized_pnl"] > 0]
    losses = [-t["realized_pnl"] for t in trades if t["realized_pnl"] < 0]
    total = sum(wins) - sum(losses)
    equity, peak, max_dd = balance, balance, 0.0
    for t in trades:
        equity += t["realized_pnl"]
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100 if peak else 0)
    count = len(trades)
    by_year: dict[str, dict] = {}
    for t in trades:
        year = time.strftime("%Y", time.gmtime(t["closed_at_ms"] / 1000))
        row = by_year.setdefault(year, {"year": year, "trades": 0, "wins": 0, "pnl": 0.0})
        row["trades"] += 1
        row["wins"] += t["realized_pnl"] > 0
        row["pnl"] += t["realized_pnl"]
    top5 = sum(sorted((t["realized_pnl"] for t in trades), reverse=True)[:5])
    return {
        "summary": {
            "trades": count, "wins": len(wins),
            "win_rate": len(wins) / count * 100 if count else 0,
            "realized_pnl": total, "total_profit": total,
            "profit_factor": sum(wins) / sum(losses) if losses else None,
            "expectancy": total / count if count else 0,
            "max_closed_trade_drawdown_percent": max_dd,
            "funding_pnl": sum(t["funding_pnl"] for t in trades),
            "fees": sum(t["fees"] for t in trades),
            "pnl_without_top5": total - top5,
        },
        "by_year": list(by_year.values()),
        "trades": trades[-50:],
        "top_entry_blocks": [],
    }
