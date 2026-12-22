from .gate_codes import GateCode
from .signal_service import entry_location_block_reason


def entry_quality_block_reason(config, signal, indicators, metrics, payload, price) -> str | None:
    block = entry_quality_block(config, signal, indicators, metrics, payload, price)
    return block[1] if block else None


def entry_quality_block(config, signal, indicators, metrics, payload, price) -> tuple[str, str] | None:
    """First failing entry-quality filter as (gate code, reason), or None."""
    side = signal.signal
    reversal = signal.forced_stop_loss_percent is not None
    min_atr = float(config.atr_min_percent)
    atr_percent = indicators.atr / price * 100
    if min_atr > 0 and atr_percent < min_atr:
        return GateCode.ATR_MIN, f"ATR ({atr_percent:.3f}% of price) is below the {min_atr:.2f}% minimum."

    regime = payload.get("regime")
    if config.block_choppy_entries and not reversal and regime in {"CHOPPY", "PULLBACK"}:
        return GateCode.REGIME_CHOPPY, f"Regime is {regime.lower()}."
    if reversal and regime == "HIGH_VOLATILITY":
        return GateCode.REVERSAL_HIGH_VOL, "MA-stack reversal during HIGH_VOLATILITY regime."

    confidence = payload.get("confidence_score", 0)
    if confidence < config.min_confidence_to_trade:
        return GateCode.MIN_CONFIDENCE, f"Confidence score {confidence} is below minimum {config.min_confidence_to_trade}."
    if config.atr_spike_max_ratio > 0 and indicators.atr_ma20 > 0:
        ratio = indicators.atr / indicators.atr_ma20
        if ratio > float(config.atr_spike_max_ratio):
            return GateCode.ATR_SPIKE, f"ATR spike ({ratio:.2f}× ATR MA20) exceeds the maximum."

    funding = float(metrics["funding_rate"])
    if config.funding_rate_threshold > 0:
        against_side = funding if side == "LONG" else -funding
        if against_side > float(config.funding_rate_threshold):
            return GateCode.FUNDING, f"Funding rate {funding:.6f} is outside the entry limit for {side}."

    alignment = payload.get("tf_alignment_score", 0)
    if not reversal and alignment < config.min_tf_alignment_score:
        return GateCode.TF_ALIGNMENT, f"Timeframe alignment {alignment}/3 is below minimum {config.min_tf_alignment_score}."
    if config.volume_spike_multiplier > 0 and indicators.volume_ma20 > 0:
        volume_ratio = indicators.volume / indicators.volume_ma20
        if volume_ratio < float(config.volume_spike_multiplier):
            return GateCode.VOLUME_SPIKE, f"Signal candle volume ({volume_ratio:.2f}× MA20) is below the required multiple."
    if config.ma_slope_min_pct > 0 and not reversal:
        slope = payload.get("ma7_slope_pct", 0)
        directed_slope = slope if side == "LONG" else -slope
        if directed_slope < float(config.ma_slope_min_pct):
            return GateCode.MA7_SLOPE, f"MA7 slope ({slope:+.4f}%/candle) is too flat for {side}."
    if config.pullback_entry_enabled and not reversal:
        location = entry_location_block_reason(
            side, price, indicators.ma7, indicators.ma25, indicators.atr,
            float(config.max_entry_distance_atr),
        )
        if location:
            return GateCode.ENTRY_LOCATION, location
    return None


def target_r_multiple(config, adx: float, base_multiple: float) -> float:
    if config.adx_tp_high_threshold > 0 and adx >= config.adx_tp_high_threshold:
        return min(round(base_multiple * 1.33, 2), 6.0)
    if config.adx_tp_low_threshold > 0 and adx <= config.adx_tp_low_threshold:
        return max(round(base_multiple * 0.67, 2), 1.5)
    return base_multiple
