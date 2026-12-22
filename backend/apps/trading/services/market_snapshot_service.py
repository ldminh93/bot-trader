import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from django.conf import settings

from apps.trading.models import MarketSnapshot, TradingBotConfig

from .binance_service import BinanceService
from .execution_profile_service import build_execution_profile
from .indicator_service import IndicatorResult, calculate_indicators
from .market_feed_service import MarketDataUnavailable
from .opportunity_service import grade_from_context, opportunity_score
from .signal_service import (
    LONG_FUNDING_ACCEPTABLE_RANGE,
    SHORT_FUNDING_ACCEPTABLE_RANGE,
    SignalResult,
    ma25_direction,
    score_ma25_reclaim,
    score_signal,
    score_two_candle_long,
    score_two_candle_short,
)
from .trend_service import TrendState, calculate_slope, detect_trend_state, explain_trend_state


@dataclass(frozen=True)
class MarketEvaluation:
    snapshot: MarketSnapshot
    indicators: IndicatorResult
    metrics: dict
    signal: SignalResult


def _flag(reasons: list[str], gates: list[str], gate: str, reason: str) -> None:
    """Record a confirmation-filter rejection reason together with its stable
    gate code (diagnostics ledger); reasons keep their existing text."""
    reasons.append(reason)
    gates.append(gate)


def _ma_slope_pct(candles: list, field: str, periods: int = 5) -> float:
    """Percent change of MA per candle over the last N periods (positive = rising)."""
    vals = [c[field] for c in candles[-periods:] if c.get(field) is not None]
    if len(vals) < 2 or vals[0] == 0:
        return 0.0
    return (vals[-1] - vals[0]) / vals[0] * 100 / (len(vals) - 1)


def _tf_alignment_score(signal_side: str, signal_state, trend_state, bias_4h_state) -> int:
    """Score 0-3: how many timeframes (signal TF, trend TF, 4H) align with the signal direction."""
    if signal_side == "NO_TRADE":
        return 0
    score = 0
    if signal_side == "LONG" and "UPTREND" in signal_state.value:
        score += 1
    elif signal_side == "SHORT" and "DOWNTREND" in signal_state.value:
        score += 1
    if _alignment_matches(signal_side, trend_state):
        score += 1
    if bias_4h_state is not None and _alignment_matches(signal_side, bias_4h_state):
        score += 1
    return score


def _alignment_matches(signal_side: str, higher_trend_state) -> bool:
    if signal_side == "LONG":
        return "UPTREND" in higher_trend_state.value
    if signal_side == "SHORT":
        return "DOWNTREND" in higher_trend_state.value
    return True


def _setup_tags(
    signal: SignalResult,
    trend_state,
    higher_trend_state,
    metrics: dict,
    indicators: IndicatorResult,
    config: TradingBotConfig,
) -> list[str]:
    oi_change = float(metrics.get("open_interest_change_percent", 0))
    oi_state = (
        "unavailable"
        if not metrics.get("open_interest_change_available", False)
        else "increasing" if oi_change > 0 else "decreasing" if oi_change < 0 else "flat"
    )
    volume_state = "above_ma20" if indicators.volume > indicators.volume_ma20 else "below_ma20"
    alignment_state = "aligned" if _alignment_matches(signal.signal, higher_trend_state) else "counter"
    tags = [
        f"state:{trend_state.value.lower()}",
        f"higher:{higher_trend_state.value.lower()}",
        f"signal:{signal.signal.lower()}",
        f"alignment:{alignment_state}",
        f"oi:{oi_state}",
        f"volume:{volume_state}",
        f"threshold:{int(config.entry_score_threshold)}",
    ]
    return list(dict.fromkeys(tags))


def _oi_series(config: TradingBotConfig, metrics: dict) -> list[float]:
    current = float(metrics["open_interest"])
    history = metrics.get("open_interest_history")
    if history is not None:
        return history or [current]
    history = list(
        MarketSnapshot.objects.filter(
            symbol=config.symbol,
            timeframe=config.timeframe_signal,
        )
        .order_by("-created_at")
        .values_list("open_interest", flat=True)[:4]
    )
    values = [float(value) for value in reversed(history)]
    if not values and metrics.get("open_interest_change_available") and current > 0:
        change = float(metrics["open_interest_change_percent"]) / 100
        previous = current / (1 + change) if 1 + change else current
        values.append(previous)
    values.append(current)
    return values


def evaluate_market_conditions(
    config: TradingBotConfig,
    signal_candles: list[dict],
    trend_candles: list[dict] | None,
    metrics: dict,
    oi_series: list[float] | None = None,
    bias_candles: list[dict] | None = None,
    allow_reversals: bool | None = None,
    ma25_reclaim: bool = False,
    flexible_pullback: bool = False,
    two_candle_long: bool = False,
    two_candle_short: bool = False,
) -> tuple[IndicatorResult, SignalResult, list[str], object, object, list[str], dict]:
    adx_period = int(config.adx_period)
    signal_indicators = calculate_indicators(signal_candles, period=adx_period)
    trend_indicators = calculate_indicators(trend_candles, period=adx_period) if trend_candles is not None else None
    oi_values = _oi_series(config, metrics) if oi_series is None else oi_series
    adx_min = float(config.adx_min)
    if ma25_reclaim and trend_indicators is not None:
        trend_state = ma25_direction(signal_indicators, adx_min)
        higher_trend_state = ma25_direction(trend_indicators, adx_min)
        signal = score_ma25_reclaim(
            config, signal_indicators, trend_state, higher_trend_state, allow_ma7=flexible_pullback,
        )
    else:
        trend_state = detect_trend_state(signal_indicators, adx_min, oi_values)
        higher_trend_state = (
            detect_trend_state(trend_indicators, adx_min, oi_values) if trend_indicators is not None else TrendState.SIDEWAY
        )
        if two_candle_long:
            signal = score_two_candle_long(signal_indicators.candles, trend_state)
        elif two_candle_short:
            signal = score_two_candle_short(signal_indicators.candles, trend_state)
        else:
            signal = score_signal(
                signal_indicators,
                trend_state,
                metrics["open_interest_change_percent"],
                metrics["funding_rate"],
                metrics["top_ratio_direction"],
                config.enable_long,
                config.enable_short,
                int(config.entry_score_threshold),
                config.pullback_entry_enabled,
                float(config.max_entry_distance_atr),
                oi_values,
                extended_move_lookback_candles=config.extended_move_lookback_candles,
                extended_move_min_pct=float(config.extended_move_min_pct) / 100,
                macro_extension_max_pct=float(config.macro_extension_max_pct) / 100,
                long_window_move_lookback_candles=config.long_window_move_lookback_candles,
                long_window_move_min_pct=float(config.long_window_move_min_pct) / 100,
                short_extended_move_lookback_candles=config.short_extended_move_lookback_candles,
                short_extended_move_fresh_extreme_buffer_pct=(
                    float(config.short_extended_move_fresh_extreme_buffer_pct) / 100
                ),
                short_entry_score_threshold=config.short_entry_score_threshold,
                short_funding_meaningful_threshold=float(config.short_funding_meaningful_threshold),
                short_rsi_oversold_max=float(config.short_rsi_oversold_max),
                allow_reversals=(
                    config.symbol not in settings.TRADING_FIXED_SYMBOLS
                    if allow_reversals is None else allow_reversals
                ),
            )
    bias_4h_state = None
    if bias_candles:
        bias_indicators = calculate_indicators(bias_candles, period=adx_period)
        bias_4h_state = detect_trend_state(bias_indicators, float(config.adx_min), oi_values)
    trend_reasons = explain_trend_state(
        signal_indicators,
        float(config.adx_min),
        oi_values,
        trend_state,
    )

    if signal.signal != "NO_TRADE":
        # The MA-stack reversal pattern (see score_signal) is designed to fire
        # *before* the higher-timeframe / 4H / MA7-slope checks below would
        # confirm a new trend — that's the whole point of catching it early —
        # so those specific checks don't apply to it. Quality filters (OI,
        # volume, funding) still do; they're not about pre-existing trend
        # confirmation.
        is_ma_stack_reversal = signal.forced_stop_loss_percent is not None
        extra_reasons: list[str] = []
        extra_gates: list[str] = []
        if (
            config.block_sideway_entries
            and not is_ma_stack_reversal
            and trend_state == TrendState.SIDEWAY
        ):
            _flag(extra_reasons, extra_gates, "sideway_block",
                f"{signal.signal} entry blocked: signal timeframe trend state is SIDEWAY"
            )
        if (
            config.require_trend_alignment
            and not is_ma_stack_reversal
            and not _alignment_matches(signal.signal, higher_trend_state)
        ):
            _flag(extra_reasons, extra_gates, "trend_alignment",
                f"{signal.signal} requires {config.timeframe_trend} trend alignment"
            )
        if getattr(config, "require_confirmed_higher_tf", False) and not is_ma_stack_reversal:
            htf_val = higher_trend_state.value
            if signal.signal == "LONG" and htf_val != "CONFIRMED_UPTREND":
                _flag(extra_reasons, extra_gates, "htf_confirm",
                    f"LONG requires confirmed {config.timeframe_trend} uptrend (current: {htf_val.replace('_', ' ').lower()})"
                )
            elif signal.signal == "SHORT" and htf_val != "CONFIRMED_DOWNTREND":
                _flag(extra_reasons, extra_gates, "htf_confirm",
                    f"SHORT requires confirmed {config.timeframe_trend} downtrend (current: {htf_val.replace('_', ' ').lower()})"
                )
        if (
            bias_4h_state is not None
            and not is_ma_stack_reversal
            and not _alignment_matches(signal.signal, bias_4h_state)
        ):
            _flag(extra_reasons, extra_gates, "bias_4h",
                f"{signal.signal} requires 4H trend alignment (4H state: {bias_4h_state.value})"
            )
        if config.require_open_interest_confirmation:
            if not metrics["open_interest_change_available"]:
                _flag(extra_reasons, extra_gates, "oi_confirm", "open interest confirmation is unavailable")
            elif metrics["open_interest_change_percent"] <= 0:
                _flag(extra_reasons, extra_gates, "oi_confirm", "open interest is not increasing")
        if config.require_volume_confirmation and signal_indicators.volume <= signal_indicators.volume_ma20:
            _flag(extra_reasons, extra_gates, "volume_confirm", "volume is not above volume MA20")
        if getattr(config, "require_ma7_slope_confirmation", False) and not is_ma_stack_reversal:
            ma7_series = [
                row["ma7"] for row in signal_indicators.candles if row.get("ma7") is not None
            ]
            ma7_slope = calculate_slope(ma7_series)
            if signal.signal == "LONG" and ma7_slope <= 0:
                _flag(extra_reasons, extra_gates, "ma7_slope_confirm", "LONG requires MA7 slope to be positive")
            elif signal.signal == "SHORT" and ma7_slope >= 0:
                _flag(extra_reasons, extra_gates, "ma7_slope_confirm", "SHORT requires MA7 slope to be negative")
        if getattr(config, "require_funding_confirmation", False):
            funding_rate = metrics["funding_rate"]
            if signal.signal == "LONG" and not (
                LONG_FUNDING_ACCEPTABLE_RANGE[0] <= funding_rate <= LONG_FUNDING_ACCEPTABLE_RANGE[1]
            ):
                _flag(extra_reasons, extra_gates, "funding_confirm", "LONG requires funding to be within the acceptable band")
            elif signal.signal == "SHORT" and not (
                SHORT_FUNDING_ACCEPTABLE_RANGE[0] <= funding_rate <= SHORT_FUNDING_ACCEPTABLE_RANGE[1]
            ):
                _flag(extra_reasons, extra_gates, "funding_confirm", "SHORT requires funding to be within the acceptable band")
        if extra_reasons:
            signal = replace(
                signal,
                signal="NO_TRADE",
                reasons=extra_reasons,
                blocked_gate=extra_gates[0],
            )

    decision_reasons = signal.reasons
    if signal.signal == "NO_TRADE":
        decision_reasons = list(dict.fromkeys([*trend_reasons, *signal.reasons]))

    tags = _setup_tags(
        signal,
        trend_state,
        higher_trend_state,
        metrics,
        signal_indicators,
        config,
    )
    if trend_indicators is None:
        tags = [tag for tag in tags if not tag.startswith(("higher:", "alignment:"))]
    higher_trend_reasons = (
        explain_trend_state(trend_indicators, adx_min, oi_values, higher_trend_state)
        if trend_indicators is not None else []
    )
    execution = build_execution_profile(
        config,
        signal,
        signal_indicators,
        metrics,
        trend_state,
        higher_trend_state,
    )
    context = {
        "trend_reasons": trend_reasons,
        "higher_trend_reasons": higher_trend_reasons,
        "execution": {
            "regime": execution.regime,
            "regime_label": execution.regime_label,
            "regime_notes": execution.regime_notes,
            "confidence_score": execution.confidence_score,
            "leverage_factor": execution.leverage_factor,
            "effective_leverage": execution.effective_leverage,
            "tp_r_multiple": execution.tp_r_multiple,
            "alignment_score": execution.alignment_score,
        },
        "alignment": execution.alignment_score,
    }
    context["trade_grade"] = grade_from_context(
        execution.confidence_score,
        execution.alignment_score,
        signal.signal,
        execution.regime,
        int(config.entry_score_threshold),
    )
    context["trend_4h"] = bias_4h_state.value if bias_4h_state is not None else None
    context["ma7_slope_pct"] = _ma_slope_pct(signal_indicators.candles, "ma7", 5)
    context["ma25_slope_pct"] = _ma_slope_pct(signal_indicators.candles, "ma25", 5)
    context["tf_alignment_score"] = _tf_alignment_score(
        signal.signal, trend_state, higher_trend_state, bias_4h_state
    )
    return signal_indicators, signal, decision_reasons, trend_state, higher_trend_state, tags, context


def collect_market_snapshot(config: TradingBotConfig) -> MarketEvaluation:
    client = BinanceService()
    needs_bias = config.require_4h_alignment or config.min_tf_alignment_score > 0

    # These are independent Binance reads (2-4 calls, one of which itself makes
    # 5 more internal calls — see market_metrics) — fetching them concurrently
    # instead of one after another turns that chain of round-trips into the
    # time of the slowest single branch, which is most of the wall-clock cost
    # of building a snapshot.
    with ThreadPoolExecutor(max_workers=4) as pool:
        signal_future = pool.submit(client.trading_klines, config.symbol, config.timeframe_signal, 300)
        trend_future = pool.submit(client.trading_klines, config.symbol, config.timeframe_trend, 200)
        # Fetch one extra candle beyond the calculate_indicators() minimum of 100
        # (see indicator_service.calculate_indicators) — when
        # use_closed_candle_confirmation is on, _closed_candles() below drops the
        # still-forming last candle, which would otherwise leave exactly 99 and
        # raise "At least 100 candles are required" on every cycle.
        bias_future = (
            pool.submit(client.trading_klines, config.symbol, "4h", 101) if needs_bias else None
        )
        metrics_future = pool.submit(client.market_metrics, config.symbol, config.timeframe_signal)

        signal_candles = signal_future.result()
        trend_candles = trend_future.result()
        bias_candles = bias_future.result() if bias_future else None
        metrics = metrics_future.result()

    if metrics.get("source") == "mock" or metrics["price"] <= 0:
        raise MarketDataUnavailable(f"{config.symbol} Binance market metrics are unavailable.")
    use_closed_candles = config.use_closed_candle_confirmation or config.symbol in settings.TRADING_FIXED_SYMBOLS
    if bias_candles is not None and use_closed_candles:
        bias_candles = _closed_candles(bias_candles)
    if use_closed_candles:
        signal_candles = _closed_candles(signal_candles)
        trend_candles = _closed_candles(trend_candles)
    for interval, candles in (
        (config.timeframe_signal, signal_candles),
        (config.timeframe_trend, trend_candles),
        ("4h", bias_candles),
    ):
        if candles is None:
            continue
        unit_ms = 3_600_000 if interval.endswith("h") else 60_000
        max_age_ms = int(interval[:-1]) * unit_ms + 25_000
        if len(candles) < 100 or int(time.time() * 1000) - candles[-1]["close_timestamp"] > max_age_ms:
            raise MarketDataUnavailable(f"{config.symbol} {interval} Binance candles are missing or stale.")
    signal_indicators, signal, decision_reasons, trend_state, higher_trend_state, tags, context = evaluate_market_conditions(
        config,
        signal_candles,
        trend_candles,
        metrics,
        bias_candles=bias_candles,
    )
    snapshot = MarketSnapshot.objects.create(
        symbol=config.symbol,
        timeframe=config.timeframe_signal,
        price=metrics["price"],
        ma7=signal_indicators.ma7,
        ma25=signal_indicators.ma25,
        ma99=signal_indicators.ma99,
        delta=signal_indicators.delta,
        cvd=signal_indicators.cvd,
        open_interest=metrics["open_interest"],
        open_interest_change_percent=metrics["open_interest_change_percent"],
        funding_rate=metrics["funding_rate"],
        top_trader_account_ratio=metrics["top_trader_account_ratio"],
        top_trader_position_ratio=metrics["top_trader_position_ratio"],
        adx=signal_indicators.adx,
        atr=signal_indicators.atr,
        volume=signal_indicators.volume,
        volume_ma20=signal_indicators.volume_ma20,
        trend=trend_state.value,
        payload={
            "source": metrics.get("source", "unknown"),
            "trend_state": trend_state.value,
            "trend_1h": higher_trend_state.value,
            "trend_4h": context["trend_4h"],
            "signal": signal.signal,
            "long_score": signal.long_score,
            "short_score": signal.short_score,
            "risk_multiplier": signal.risk_multiplier,
            "reasons": decision_reasons,
            "trend_reasons": context["trend_reasons"],
            "higher_timeframe_bias": {
                "signal_state": trend_state.value,
                "higher_state": higher_trend_state.value,
                "alignment": context["alignment"],
                "reasons": context["higher_trend_reasons"],
            },
            "regime": context["execution"]["regime"],
            "regime_label": context["execution"]["regime_label"],
            "regime_notes": context["execution"]["regime_notes"],
            "confidence_score": context["execution"]["confidence_score"],
            "trade_grade": context["trade_grade"],
            "ma7_slope_pct": context["ma7_slope_pct"],
            "ma25_slope_pct": context["ma25_slope_pct"],
            "tf_alignment_score": context["tf_alignment_score"],
            "opportunity_score": opportunity_score(
                {
                    "signal": signal.signal,
                    "confidence_score": context["execution"]["confidence_score"],
                    "higher_timeframe_bias": {"alignment": context["alignment"]},
                    "regime": context["execution"]["regime"],
                }
            ),
            "effective_leverage": context["execution"]["effective_leverage"],
            "leverage_factor": context["execution"]["leverage_factor"],
            "tp_r_multiple": context["execution"]["tp_r_multiple"],
            "setup_tags": tags,
            "open_interest_change_available": metrics["open_interest_change_available"],
            "statistics_period": metrics["statistics_period"],
        },
    )
    return MarketEvaluation(snapshot, signal_indicators, metrics, signal)


def _closed_candles(candles: list[dict]) -> list[dict]:
    if not candles:
        return candles
    now_ms = int(time.time() * 1000)
    if int(candles[-1].get("close_timestamp", 0)) > now_ms:
        return candles[:-1]
    return candles
