from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from copy import copy
from dataclasses import dataclass
from decimal import Decimal
from time import time

from .binance_service import BinanceService
from .early_exit_service import evaluate_early_exit_conditions
from .entry_quality_service import entry_quality_block_reason, target_r_multiple
from .market_feed_service import MarketDataUnavailable
from .market_snapshot_service import _closed_candles, evaluate_market_conditions
from .paper_trading_service import TAKER_FEE_RATE, _apply_profit_steps
from .risk_service import RiskLimitExceeded, calculate_risk_plan
from .signal_service import (
    MA_STACK_REVERSAL_REASON_PREFIX,
    two_candle_entry_context,
    two_candle_filter_block_reason,
)


@dataclass
class SimTrade:
    side: str
    entry_price: Decimal
    quantity: Decimal
    remaining_quantity: Decimal
    leverage: int
    stop_loss: Decimal
    initial_stop_loss: Decimal
    take_profit_1: Decimal
    take_profit_2: Decimal
    take_profit_3: Decimal
    realized_pnl: Decimal
    fees: Decimal
    tp1_hit: bool
    tp2_hit: bool
    breakeven_moved: bool
    opened_at_ms: int
    setup_tags: list[str]
    open_reason: str
    early_breakeven_moved: bool = False
    profit_lock_moved: bool = False
    tp3_trail_price: Decimal | None = None
    funding_pnl: Decimal = Decimal("0")
    initial_risk: Decimal = Decimal("0")
    entry_context: dict | None = None


EXECUTION_INTERVAL = {
    "1m": "1m", "3m": "1m", "5m": "1m", "15m": "1m",
    "30m": "3m", "1h": "5m", "4h": "30m",
}
REPLAY_WARMUP_CANDLES = 120
# Binance USDT-M VIP0 maker fee, used only by the replay's limit-order mode.
MAKER_FEE_RATE = Decimal("0.0002")
# Replay-only preset "flex_1h_limit" (see BacktestView). Chosen on 81 weekly
# windows (2025-04 -> 2026-12, no OI history): on SOLUSDT it was positive in both
# halves and with doubled slippage; on BTCUSDT it lost in the later half.
FLEX_1H_LIMIT_PRESET = {
    "timeframes": ("1h", "4h"),
    "replay": {"entry_mode": "limit", "limit_offset_atr": 0.25, "limit_wait_candles": 1, "limit_exits": True},
}
MAX_REPLAY_CANDLES = 792


def relaxed_replay_config(config, *, use_existing_signal: bool):
    profile = copy(config)
    profile.require_confirmed_higher_tf = False
    profile.require_ma7_slope_confirmation = False
    if use_existing_signal:
        profile.entry_score_threshold = 45
        profile.pullback_entry_enabled = False
    return profile


def _tf_minutes(value: str) -> int:
    mapping = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}
    return mapping[value]


def _period_for_oi(signal_timeframe: str) -> str:
    return {"1m": "5m", "3m": "5m", "4h": "1h"}.get(signal_timeframe, signal_timeframe)


def _execution_price(price: Decimal, side: str, cost: Decimal, *, entry: bool = False) -> Decimal:
    buy = (side == "LONG") == entry
    return price * (1 + cost if buy else 1 - cost)


def _partial_close(
    trade: SimTrade, price: Decimal, fraction_of_original: Decimal, fee_rate: Decimal = TAKER_FEE_RATE,
) -> None:
    requested = trade.quantity * fraction_of_original
    closing_quantity = min(trade.remaining_quantity, requested)
    if closing_quantity <= 0:
        return
    direction = Decimal("1") if trade.side == "LONG" else Decimal("-1")
    gross = (price - trade.entry_price) * closing_quantity * direction
    fee = price * closing_quantity * fee_rate
    trade.realized_pnl += gross - fee
    trade.fees += fee
    trade.remaining_quantity -= closing_quantity


def _update_trade(
    trade, candle, atr, config, cost, *, limit_exits: bool = False, stop_only: bool = False,
) -> tuple[str, Decimal] | None:
    """Advance one execution bar. limit_exits fills TP1/TP2/fixed TP3 as resting
    maker orders: only when price trades *through* the target, at the target,
    with the maker fee. stop_only is used on the bar a limit entry fills, when
    the order of events inside the bar is unknown: only the stop is checked."""
    opened, high, low, close = (Decimal(str(candle[key])) for key in ("open", "high", "low", "close"))
    is_long = trade.side == "LONG"
    adverse, favorable = (low, high) if is_long else (high, low)
    stop = trade.stop_loss
    reason = "Stop loss or trailing stop"
    trail_percent = Decimal(str(config.tp3_trailing_percent)) / 100
    if trade.tp3_trail_price is not None:
        runner_stop = trade.tp3_trail_price * (1 - trail_percent if is_long else 1 + trail_percent)
        if (is_long and runner_stop > stop) or (not is_long and runner_stop < stop):
            stop, reason = runner_stop, "TP3 trailing stop"
    # If both a stop and a target lie inside the candle, assume the stop triggered first.
    if (adverse <= stop if is_long else adverse >= stop):
        raw_exit = min(opened, stop) if is_long else max(opened, stop)
        price = _execution_price(raw_exit, trade.side, cost)
        _partial_close(trade, price, Decimal("1"))
        return reason, price
    if stop_only:
        return None

    def target_hit(target):
        if limit_exits:
            return favorable > target if is_long else favorable < target
        return favorable >= target if is_long else favorable <= target

    def close_at_target(target, fraction):
        if limit_exits:
            _partial_close(trade, target, fraction, MAKER_FEE_RATE)
            return target
        price = _execution_price(target, trade.side, cost)
        _partial_close(trade, price, fraction)
        return price

    for flag, target, fraction in (
        ("tp1_hit", trade.take_profit_1, Decimal("0.30")),
        ("tp2_hit", trade.take_profit_2, Decimal("0.40")),
    ):
        if not getattr(trade, flag) and target_hit(target):
            close_at_target(target, fraction)
            setattr(trade, flag, True)
    if target_hit(trade.take_profit_3):
        if trail_percent <= 0:
            return "Take profit 3", close_at_target(trade.take_profit_3, Decimal("1"))
        if trade.tp3_trail_price is None:
            trade.tp3_trail_price = trade.take_profit_3
    if trade.tp3_trail_price is not None:
        adjust = max if is_long else min
        trade.tp3_trail_price = adjust(trade.tp3_trail_price, close)
    _apply_profit_steps(
        trade, close, atr, float(config.trailing_atr_multiplier) if config.use_trailing_stop else 0,
        float(config.early_breakeven_r), float(config.lock_profit_r),
    )
    return None


def _execution_candles(client, symbol, interval, first_ms, last_ms) -> Iterator[dict]:
    step = _tf_minutes(interval) * 60_000
    cursor = first_ms
    while cursor <= last_ms:
        count = min(499, (last_ms - cursor) // step + 1)
        page = client.fetch_klines(
            symbol, interval, count, require_real=True, start_time=cursor, end_time=cursor + count * step - 1,
        )
        for candle in page:
            if candle["timestamp"] != cursor or candle["close_timestamp"] != cursor + step - 1:
                raise MarketDataUnavailable(f"{symbol} {interval} replay candles have a gap.")
            yield candle
            cursor += step
        if len(page) != count:
            raise MarketDataUnavailable(f"{symbol} {interval} replay candles are incomplete.")


def _trade_result(trade, price, closed_ms, reason) -> dict:
    margin = trade.entry_price * trade.quantity / Decimal(trade.leverage)
    return {
        "side": trade.side,
        "entry_price": float(trade.entry_price),
        "exit_price": float(price),
        "realized_pnl": float(trade.realized_pnl),
        "pnl_percent": float(trade.realized_pnl / margin * 100) if margin else 0,
        "fees": float(trade.fees),
        "funding_pnl": float(trade.funding_pnl),
        "opened_at_ms": trade.opened_at_ms,
        "closed_at_ms": closed_ms,
        "close_reason": reason,
        "setup_tags": trade.setup_tags,
        "initial_risk": float(trade.initial_risk),
        "r_multiple": float(trade.realized_pnl / trade.initial_risk) if trade.initial_risk > 0 else None,
        "entry_context": trade.entry_context,
    }


def _open_sim_trade(order: dict, opened_at_ms: int, fee_rate: Decimal) -> SimTrade:
    entry, quantity, stop = order["entry"], order["quantity"], order["stop"]
    fee = entry * quantity * fee_rate
    return SimTrade(
        side=order["side"], entry_price=entry, quantity=quantity, remaining_quantity=quantity,
        leverage=order["leverage"], stop_loss=stop, initial_stop_loss=stop,
        take_profit_1=order["tp1"], take_profit_2=order["tp2"], take_profit_3=order["tp3"],
        realized_pnl=-fee, fees=fee, tp1_hit=False, tp2_hit=False, breakeven_moved=False,
        opened_at_ms=opened_at_ms, setup_tags=order["tags"], open_reason=order["reason"],
        initial_risk=abs(entry - stop) * quantity, entry_context=order["entry_context"],
    )


def run_backtest(
    config, limit: int = 320, *, allow_reversals: bool | None = None,
    execution_cost_bps: Decimal = Decimal("2"), end_time: int | None = None,
    ma25_reclaim: bool = False,
    flexible_pullback: bool = False,
    long_15m_setup: str | None = None,
    rebound_filters: dict | None = None,
    trade_history_limit: int = 25,
    entry_mode: str = "market",
    limit_offset_atr: float = 0.0,
    limit_wait_candles: int = 1,
    limit_exits: bool = False,
) -> dict:
    """entry_mode="limit" rests a maker order at the signal close minus
    limit_offset_atr x ATR (plus for SHORT) for limit_wait_candles signal
    candles. It fills only when price trades through the level, so missed
    entries on runaway moves are modelled; unfilled orders are cancelled."""
    if entry_mode not in {"market", "limit"} or limit_offset_atr < 0 or limit_wait_candles < 1:
        raise ValueError("Unsupported replay entry mode.")
    client = BinanceService()
    signal_tf = config.timeframe_signal
    trend_tf = config.timeframe_trend
    single_timeframe = long_15m_setup is not None
    two_candle_long = long_15m_setup == "rebound"
    two_candle_short = long_15m_setup == "rebound_short"
    two_candle = two_candle_long or two_candle_short
    if single_timeframe:
        if signal_tf != "15m" or long_15m_setup not in {"standard", "rebound", "rebound_short"}:
            raise ValueError("The single-side replay requires a 15m signal timeframe.")
        config = copy(config)
        config.enable_long = not two_candle_short
        config.enable_short = two_candle_short
        config.require_trend_alignment = False
        config.require_confirmed_higher_tf = False
        config.require_4h_alignment = False
        config.min_tf_alignment_score = 0
        allow_reversals = False
        if two_candle:
            config.block_sideway_entries = False
            config.block_choppy_entries = False
            config.require_ma7_slope_confirmation = False
            config.ma_slope_min_pct = 0
            config.min_confidence_to_trade = 0
            config.pullback_entry_enabled = False
    # Management option for the rebound replay; entry filters live in signal_service.
    early_exit_enabled = not (two_candle and (rebound_filters or {}).get("disable_early_exit"))
    signal_minutes = _tf_minutes(signal_tf)
    signal_ms = signal_minutes * 60_000
    oi_period = _period_for_oi(signal_tf)
    if end_time is None:
        end_time = int(time() * 1000) // signal_ms * signal_ms - 1
    else:
        # Snap a caller-supplied end to the last closed signal-candle boundary
        # (e.g. 09:30 is not a 1h close), so the window is always complete.
        end_time = (end_time + 1) // signal_ms * signal_ms - 1
    signal_candles = _closed_candles(client.fetch_klines(
        config.symbol, signal_tf, limit, require_real=True, end_time=end_time,
    ))
    if end_time is not None:
        signal_candles = [row for row in signal_candles if row["close_timestamp"] <= end_time]
    trend_candles = None
    if not single_timeframe:
        trend_limit = min(1500, 105 + limit * signal_minutes // _tf_minutes(trend_tf))
        trend_candles = _closed_candles(client.fetch_klines(
            config.symbol, trend_tf, trend_limit, require_real=True, end_time=end_time,
        ))
    bias_candles = None
    if config.require_4h_alignment or config.min_tf_alignment_score > 0:
        bias_candles = _closed_candles(client.fetch_klines(
            config.symbol, "4h", 105 + limit * signal_minutes // 240, require_real=True, end_time=end_time,
        ))
    if (
        len(signal_candles) < 140
        or (trend_candles is not None and len(trend_candles) < 100)
        or (bias_candles is not None and len(bias_candles) < 100)
    ):
        raise MarketDataUnavailable(f"{config.symbol} has insufficient Binance candles for the replay.")

    start_ms = signal_candles[REPLAY_WARMUP_CANDLES]["timestamp"]
    end_ms = signal_candles[-1]["close_timestamp"]
    if len(signal_candles) != limit or end_ms - start_ms + 1 != (limit - REPLAY_WARMUP_CANDLES) * signal_ms:
        raise MarketDataUnavailable(f"{config.symbol} does not have complete closed candles for the requested replay window.")
    execution_interval = EXECUTION_INTERVAL[signal_tf]
    execution_candles = iter(signal_candles[REPLAY_WARMUP_CANDLES:]) if signal_tf == execution_interval else _execution_candles(
        client, config.symbol, execution_interval, start_ms, end_ms,
    )
    funding = client.funding_history(config.symbol, start_ms - 86_400_000, end_ms)
    funding_times = [int(row["fundingTime"]) for row in funding]
    funding_index = bisect_right(funding_times, start_ms - 1)
    oi_history = client.open_interest_history(config.symbol, oi_period, limit=limit, end_time=end_time)
    position_ratios = client.top_position_ratio_history(config.symbol, oi_period, limit, end_ms)
    position_ratio_times = [row["timestamp"] for row in position_ratios]
    default_cost = execution_cost_bps / 10_000
    starting_balance = float(config.paper_balance)
    account_balance = starting_balance
    peak_balance = starting_balance
    max_drawdown = 0.0
    closed_trades: list[dict] = []
    skipped_entries: Counter[str] = Counter()
    current_trade: SimTrade | None = None
    pending_order: dict | None = None
    entry_atr = 0.0
    last_stop_ms = None

    daily_pnl = {}
    consecutive_losses = 0
    last_loss_ms = None
    for index in range(REPLAY_WARMUP_CANDLES, len(signal_candles)):
        candle = signal_candles[index]
        current_ts = int(candle["close_timestamp"])
        exit_event = None
        for execution_candle in execution_candles:
            bar_end = execution_candle["close_timestamp"]
            while funding_index < len(funding) and funding_times[funding_index] <= bar_end:
                funding_row = funding[funding_index]
                if current_trade and current_trade.opened_at_ms < funding_times[funding_index]:
                    direction = 1 if current_trade.side == "LONG" else -1
                    transfer = (
                        -direction * current_trade.remaining_quantity
                        * Decimal(str(funding_row["fundingRate"])) * Decimal(str(funding_row["markPrice"]))
                    )
                    current_trade.funding_pnl += transfer
                    current_trade.realized_pnl += transfer
                funding_index += 1
            fill_bar = False
            if pending_order is not None and current_trade is None and bar_end <= pending_order["expires_ms"]:
                level = pending_order["entry"]
                if (Decimal(str(execution_candle["low"])) < level if pending_order["side"] == "LONG"
                        else Decimal(str(execution_candle["high"])) > level):
                    current_trade = _open_sim_trade(pending_order, execution_candle["timestamp"], MAKER_FEE_RATE)
                    entry_atr = pending_order["atr"]
                    pending_order = None
                    fill_bar = True
            if current_trade is not None:
                exit_result = _update_trade(
                    current_trade, execution_candle, entry_atr, config, default_cost,
                    limit_exits=limit_exits, stop_only=fill_bar,
                )
                if exit_result:
                    exit_reason, exit_price = exit_result
                    if "stop" in exit_reason.lower():
                        last_stop_ms = bar_end
                    exit_event = _trade_result(current_trade, exit_price, execution_candle["close_timestamp"], exit_reason)
                    current_trade = None
            if execution_candle["close_timestamp"] >= current_ts:
                break
        if pending_order is not None and current_ts >= pending_order["expires_ms"]:
            skipped_entries["Limit entry not filled"] += 1
            pending_order = None

        trend_slice = None if trend_candles is None else [row for row in trend_candles if row["close_timestamp"] <= current_ts]
        bias_slice = None if bias_candles is None else [row for row in bias_candles if row["close_timestamp"] <= current_ts]
        if (trend_slice is not None and len(trend_slice) < 100) or (bias_slice is not None and len(bias_slice) < 100):
            continue
        oi_slice = [row["open_interest"] for row in oi_history if row["timestamp"] <= current_ts][-5:]
        oi_available = len(oi_slice) >= 2 and oi_slice[-2] > 0
        latest_funding = bisect_right(funding_times, current_ts) - 1
        latest_ratio = bisect_right(position_ratio_times, current_ts) - 1
        position_ratio = position_ratios[latest_ratio]["ratio"] if latest_ratio >= 0 else 1.0
        metrics = {
            "price": float(candle["close"]),
            "funding_rate": float(funding[latest_funding]["fundingRate"]) if latest_funding >= 0 else 0.0,
            "open_interest": oi_slice[-1] if oi_slice else 0.0,
            "open_interest_change_percent": (oi_slice[-1] / oi_slice[-2] - 1) * 100 if oi_available else 0.0,
            "open_interest_change_available": oi_available,
            "open_interest_history": oi_slice,
            "statistics_period": oi_period,
            "top_trader_account_ratio": 1.0,
            "top_trader_position_ratio": position_ratio,
            "top_ratio_direction": position_ratio - position_ratios[latest_ratio - 1]["ratio"] if latest_ratio >= 1 else 0.0,
            "source": "backtest",
        }
        indicators, signal, reasons, _, _, tags, context = evaluate_market_conditions(
            config, signal_candles[: index + 1], trend_slice, metrics,
            oi_series=oi_slice or [0.0], bias_candles=bias_slice, allow_reversals=allow_reversals,
            ma25_reclaim=ma25_reclaim,
            flexible_pullback=flexible_pullback,
            two_candle_long=two_candle_long,
            two_candle_short=two_candle_short,
        )
        prior_atr = indicators.atr
        current_price = Decimal(str(metrics["price"]))
        last_candle = index + 1 == len(signal_candles)
        if current_trade is not None:
            # RoI-based early exits require completed 15m candles. Only model
            # this path directly when the signal timeframe provides those bars.
            grace_ms = int(config.early_exit_grace_candles) * 15 * 60_000
            exit_reason = None
            if (
                early_exit_enabled
                and signal_tf == "15m" and current_ts > current_trade.opened_at_ms
                and current_ts + 1 - current_trade.opened_at_ms >= grace_ms
                and not current_trade.open_reason.startswith(MA_STACK_REVERSAL_REASON_PREFIX)
            ):
                direction = 1 if current_trade.side == "LONG" else -1
                unrealized = float(
                    (current_price - current_trade.entry_price) * current_trade.remaining_quantity * direction,
                )
                decision = evaluate_early_exit_conditions(
                    current_trade, config, indicators, metrics, signal.long_score, signal.short_score, unrealized,
                )
                if decision.should_close:
                    exit_reason = decision.reason
            if exit_reason or last_candle:
                price = _execution_price(current_price, current_trade.side, default_cost)
                _partial_close(current_trade, price, Decimal("1"))
                exit_event = _trade_result(current_trade, price, current_ts, exit_reason or "End of sample")
                current_trade = None
            else:
                entry_atr = prior_atr
        if exit_event:
            account_balance += exit_event["realized_pnl"]
            exit_day = exit_event["closed_at_ms"] // 86_400_000
            daily_pnl[exit_day] = daily_pnl.get(exit_day, 0) + exit_event["realized_pnl"]
            if exit_event["realized_pnl"] < 0:
                consecutive_losses += 1
                last_loss_ms = exit_event["closed_at_ms"]
            else:
                consecutive_losses = 0
            peak_balance = max(peak_balance, account_balance)
            if peak_balance:
                max_drawdown = max(max_drawdown, (peak_balance - account_balance) / peak_balance * 100)
            closed_trades.append(exit_event)
        if current_trade is not None or pending_order is not None or exit_event or last_candle:
            continue
        if signal.signal == "NO_TRADE":
            # The first signal reason is the actual entry gate; general trend
            # explanations in reasons are useful only when no gate was reported.
            skipped_entries[(signal.reasons or reasons or ["No signal"])[0]] += 1
            continue
        entry_context = None
        if two_candle:
            round_trip_cost_pct = float(2 * (TAKER_FEE_RATE + default_cost) * 100)
            entry_context = two_candle_entry_context(
                indicators, float(config.atr_multiplier_sl), round_trip_cost_pct, signal.signal,
            )
            filter_reason = two_candle_filter_block_reason(entry_context, rebound_filters)
            if filter_reason:
                skipped_entries[filter_reason] += 1
                continue

        cooldown_ms = int(config.sl_cooldown_candles) * signal_minutes * 60_000
        if last_stop_ms is not None and current_ts - last_stop_ms < cooldown_ms:
            skipped_entries["Re-entry cooldown after stop loss"] += 1
            continue
        if config.max_consecutive_losses > 0 and consecutive_losses >= config.max_consecutive_losses:
            if current_ts - last_loss_ms < float(config.circuit_breaker_hours) * 3_600_000:
                skipped_entries["Consecutive-loss circuit breaker"] += 1
                continue
        loss_limit = starting_balance * float(config.max_daily_loss_percent) / 100
        if config.daily_loss_limit_enabled and loss_limit > 0 and daily_pnl.get((current_ts + 1) // 86_400_000, 0) <= -loss_limit:
            skipped_entries["Daily loss limit"] += 1
            continue
        next_candle = signal_candles[index + 1]
        if entry_mode == "limit":
            offset = Decimal(str(prior_atr * limit_offset_atr))
            entry = Decimal(str(candle["close"])) + (-offset if signal.signal == "LONG" else offset)
        else:
            entry = _execution_price(Decimal(str(next_candle["open"])), signal.signal, default_cost, entry=True)
        execution = context["execution"]
        block_reason = entry_quality_block_reason(config, signal, indicators, metrics, {**context, **execution}, float(entry))
        if block_reason:
            skipped_entries[block_reason] += 1
            continue
        risk_multiplier = 1.0 if single_timeframe else signal.risk_multiplier
        position_margin = (
            float(config.position_margin_usdt) * risk_multiplier
            if config.position_margin_usdt is not None else None
        )
        if position_margin is not None and position_margin > account_balance:
            skipped_entries["Position margin exceeds available balance"] += 1
            continue
        leverage = int(config.leverage if single_timeframe else execution["effective_leverage"])
        tp_multiple = (
            float(config.atr_multiplier_tp) if single_timeframe
            else target_r_multiple(config, indicators.adx, float(execution["tp_r_multiple"]))
        )
        stop_reference = (indicators.ma7, indicators.ma25, indicators.ma99)
        if ma25_reclaim or two_candle:
            # The setup fails when price breaks the pullback itself. Keep the
            # common ATR buffer, margin-loss cap and risk-based position sizing.
            previous = signal_candles[index - 1]
            if signal.signal == "LONG":
                swing = min(previous["low"], candle["low"])
            else:
                swing = max(previous["high"], candle["high"])
            stop_reference = (None, float(swing), None)
        try:
            plan = calculate_risk_plan(
                signal.signal, float(entry), account_balance,
                float(config.risk_per_trade_percent) * risk_multiplier,
                indicators.atr, *stop_reference,
                position_margin, leverage, float(config.atr_multiplier_sl),
                tp_multiple,
                float(config.max_margin_loss_percent),
                forced_stop_loss_percent=signal.forced_stop_loss_percent,
                forced_take_profit_1=signal.forced_take_profit_1,
                forced_take_profit_2=signal.forced_take_profit_2,
            )
        except (RiskLimitExceeded, ValueError) as exc:
            skipped_entries[str(exc)] += 1
            continue
        quantity = Decimal(str(plan.quantity))
        if single_timeframe:
            max_quantity = Decimal(str(account_balance)) * leverage / entry
            quantity = min(quantity, max_quantity)
        if quantity <= 0:
            continue
        order = {
            "side": signal.signal, "entry": entry, "quantity": quantity, "leverage": leverage,
            "stop": Decimal(str(plan.stop_loss)), "tp1": Decimal(str(plan.take_profit_1)),
            "tp2": Decimal(str(plan.take_profit_2)), "tp3": Decimal(str(plan.take_profit_3)),
            "tags": tags + [f"regime:{execution['regime'].lower()}", f"confidence:{execution['confidence_score']}"],
            "reason": ", ".join(signal.reasons), "entry_context": entry_context, "atr": prior_atr,
            "expires_ms": current_ts + limit_wait_candles * signal_ms,
        }
        if entry_mode == "limit":
            pending_order = order
            continue
        current_trade = _open_sim_trade(order, next_candle["timestamp"], TAKER_FEE_RATE)
        entry_atr = prior_atr

    wins = [trade["realized_pnl"] for trade in closed_trades if trade["realized_pnl"] > 0]
    losses = [-trade["realized_pnl"] for trade in closed_trades if trade["realized_pnl"] < 0]
    total_profit = sum(wins) - sum(losses)
    trade_count = len(closed_trades)
    return {
        "summary": {
            "trades": trade_count,
            "win_rate": len(wins) / trade_count * 100 if trade_count else 0,
            "realized_pnl": total_profit,
            "total_profit": total_profit,
            "profit_factor": sum(wins) / sum(losses) if losses else None,
            "expectancy": total_profit / trade_count if trade_count else 0,
            "max_closed_trade_drawdown_percent": max_drawdown,
            "funding_pnl": sum(trade["funding_pnl"] for trade in closed_trades),
            "fees": sum(trade["fees"] for trade in closed_trades),
        },
        "assumptions": {
            "symbol": config.symbol, "start_ms": start_ms, "end_ms": end_ms, "execution_interval": execution_interval,
            "trend_timeframe": None if single_timeframe else trend_tf,
            "long_15m_setup": long_15m_setup,
            "execution_cost_bps_per_side": float(execution_cost_bps),
            "entry_mode": entry_mode,
            "limit_offset_atr": limit_offset_atr if entry_mode == "limit" else None,
            "limit_exits": limit_exits,
            "maker_fee_bps": float(MAKER_FEE_RATE * 10_000),
            "taker_fee_bps_per_side": float(TAKER_FEE_RATE * 10_000),
            "stop_first_on_ambiguous_candle": True,
            "execution_price_basis": "contract_ohlc",
            "open_interest_available": bool(oi_history),
            "top_trader_position_ratio_available": bool(position_ratios),
            "open_interest_samples": len(oi_history),
            "top_position_ratio_samples": len(position_ratios),
        },
        "trades": closed_trades[-trade_history_limit:] if trade_history_limit > 0 else [],
        "top_entry_blocks": [
            {"reason": reason, "candles": count} for reason, count in skipped_entries.most_common(5)
        ],
    }
