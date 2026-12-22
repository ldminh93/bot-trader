from dataclasses import dataclass

from .indicator_service import (
    EntryQualityResult,
    IndicatorResult,
    calculate_oi_acceleration,
    detect_long_entry_quality,
    detect_ma_stack_reversal,
    detect_short_entry_quality,
)
from .trend_service import (
    TrendState,
    calculate_cvd_slope,
    calculate_slope,
    is_bullish_reversal_pattern,
    is_cvd_falling,
    is_cvd_rising,
    risk_multiplier_for_state,
    trend_recently_confirmed,
)

SIDEWAY_REVERSAL_RISK_MULTIPLIER = 0.5

# ── Entry-distance gate ────────────────────────────────────────────────────────
# Maximum distance from the nearest MA expressed in ATR units.
# Prevents chasing price after it has already moved far from the MA zone.
MAX_ENTRY_DISTANCE_ATR = 1.0

# ── Extended-move gate ─────────────────────────────────────────────────────────
# The MA-distance gate above stops working once a fast move is followed by
# sideways chop: MA7/MA25 catch back down (or up) to meet price within a few
# candles, so "price is near MA25" no longer means "price recently pulled
# back" — it can just mean "the MAs finally caught up to an already-finished
# dump/pump". This gate looks further back than the MAs do: if price already
# moved at least EXTENDED_MOVE_MIN_PCT over the last EXTENDED_MOVE_LOOKBACK
# candles, a new same-direction entry is only allowed if the current candle
# is making a *fresh* extreme (i.e. the move is still actively happening).
# If it isn't — price is just basing near the extreme of a move that already
# played out — the entry is blocked as chasing a completed move.
EXTENDED_MOVE_LOOKBACK_CANDLES = 20
EXTENDED_MOVE_MIN_PCT = 0.10

# ── Late-entry gates ───────────────────────────────────────────────────────────
# The 20-candle extended-move window above only sees a pump/dump that finished
# within the last few hours. A move that completed 30+ candles ago has
# scrolled out of it, leaving only the flat consolidation — so price chopping
# near the top/bottom of a long run still passes as a "pullback to MA25".
# Two extra gates close that hole; both default to 0 (= disabled) here so
# direct score_signal callers are unaffected, real values come from the config.
#
# 1) Macro extension: price is already more than X% away from MA99 in the
#    trade's direction — the trend is mature, the entry is late.
# 2) Long-window move: the same fresh-extreme rule as extended_move_block_reason
#    but over a much longer lookback (e.g. 72 candles) and a lower threshold.
MACRO_EXTENSION_MAX_PCT = 0.0
LONG_WINDOW_MOVE_LOOKBACK_CANDLES = 0
LONG_WINDOW_MOVE_MIN_PCT = 0.0

# ── SHORT-only tuning ───────────────────────────────────────────────────────
# Crypto downtrends behave asymmetrically to uptrends: a dump is usually fast
# and then mean-reverts hard (bounce buyers / short squeeze), whereas an
# uptrend tends to grind for longer. Empirically this makes SHORT continuation
# entries far more likely to be "chasing a move that's about to snap back"
# than the mirrored LONG case. Every constant/param below is wired so its
# default reproduces the EXACT prior behaviour (0 / 0.0 = "no override") —
# real values are only supplied by the config layer for the SHORT call sites,
# so the LONG path is byte-for-byte unaffected.
#
# 1) A "fresh low" during an already-extended dump must clear the prior low
#    by a real margin, not a stop-hunt wick — see extended_move_block_reason.
# 2) SHORT gets its own (typically higher) score threshold — see
#    entry_score_threshold_for_state usage in score_signal below.
# 3) Only meaningfully positive funding (not just >0) counts as "crowded
#    long, favours short".
# 4) A hard gate blocking SHORT when RSI is already oversold — shorting into
#    an oversold reading is exactly the "dump already played out" case that
#    tends to bounce.
SHORT_EXTENDED_MOVE_FRESH_LOW_BUFFER_PCT = 0.0
SHORT_ENTRY_SCORE_THRESHOLD_OVERRIDE = 0
SHORT_FUNDING_MEANINGFUL_THRESHOLD = 0.0
SHORT_RSI_OVERSOLD_MAX = 0.0

# ── Score thresholds ───────────────────────────────────────────────────────────
# Rescaled from the old 0-137 scoring system (default 85) to the current
# 0-90 scale (see migration 0025_rescale_entry_score_threshold). Default is
# 55 (~61% of max 90) — a clean pullback+rejection setup with CVD and delta
# confirmation reaches this; a raw breakout without a retrace cannot.
DEFAULT_ENTRY_SCORE_THRESHOLD = 55
EARLY_ENTRY_SCORE_THRESHOLD = DEFAULT_ENTRY_SCORE_THRESHOLD
CONFIRMED_ENTRY_SCORE_THRESHOLD = DEFAULT_ENTRY_SCORE_THRESHOLD

# ── ATR regime gates ───────────────────────────────────────────────────────────
# Require ATR to be between 70 % and 250 % of its 20-period MA.
# Below 0.7 → volatility is contracting / market is asleep; risk of whipsaw.
# Above 2.5 → blow-off / news spike; spread costs and slippage are extreme.
ATR_REGIME_MIN_RATIO = 0.7
ATR_REGIME_MAX_RATIO = 2.5

# ── Minimum ADX gate ───────────────────────────────────────────────────────────
# Only enter when the market is genuinely trending.  ADX < MIN_ADX means the
# market is ranging and the trend-following logic has no edge.
MIN_ADX_FOR_ENTRY = 20.0

# ── Pullback recovery window ──────────────────────────────────────────────────
# How many recent candles to scan for a trend that was EARLY/CONFIRMED and
# hasn't structurally invalidated since (see trend_recently_confirmed). Lets a
# pullback fire even when the *current* candle's ADX/ATR cooled enough to
# reclassify the live trend state as SIDEWAY/WEAK.
PULLBACK_RECENT_CONFIRMATION_LOOKBACK = 10

# ── Funding-rate gate ──────────────────────────────────────────────────────────
# For SHORT: positive funding means longs are paying shorts → crowded long,
# favours shorting.  For LONG: negative funding means shorts are paying longs.
# Acceptable ranges kept for the non-directional path (sideway reversals).
LONG_FUNDING_ACCEPTABLE_RANGE = (-0.0003, 0.0005)
SHORT_FUNDING_ACCEPTABLE_RANGE = (-0.0005, 0.0003)

# ── MA-stack reversal entry ────────────────────────────────────────────────────
# A separate, early-reversal entry (see detect_ma_stack_reversal): price
# crosses back through whichever MA is currently most extreme against the
# prior move, well before the normal trend-confirmation gates (G1-G3) would
# fire. It bypasses those gates entirely, so it gets a fixed, conservative
# risk multiplier and a fixed % stop instead of the usual ATR/MA-based one.
MA_STACK_REVERSAL_RISK_MULTIPLIER = 0.5
MA_STACK_REVERSAL_STOP_LOSS_PERCENT = 10.0
# Prefix of the reason string below — used at close-time (see tasks.py) to
# recognize a trade opened via this path, since Trade has no dedicated flag.
MA_STACK_REVERSAL_REASON_PREFIX = "MA stack reversal"


@dataclass(frozen=True)
class SignalResult:
    signal: str
    long_score: int
    short_score: int
    reasons: list[str]
    trend_state: str
    risk_multiplier: float
    forced_stop_loss_percent: float | None = None
    forced_take_profit_1: float | None = None
    forced_take_profit_2: float | None = None
    # Set on NO_TRADE results produced by a named hard gate; used only by the
    # decision ledger (diagnostics) and never read by trading logic.
    blocked_gate: str | None = None


def score_two_candle_long(candles: list[dict], trend_state: TrendState) -> SignalResult:
    red, green = candles[-2:]
    if red["close"] < red["open"] and green["close"] > max(green["open"], red["high"]):
        return SignalResult(
            "LONG", 0, 0, ["Green candle closed above the preceding red candle's high"],
            trend_state.value, 1.0,
        )
    return SignalResult("NO_TRADE", 0, 0, ["No red-to-green high breakout"], trend_state.value, 0)


# ── Two-candle rebound filters (15m LONG-only replay) ─────────────────────────
# Optional gates layered on top of score_two_candle_long. Every key defaults to
# "off" so the plain rebound baseline stays reproducible. They only read the
# closed signal candles, so they can be evaluated at the signal candle close.
# Supported keys (all optional):
#   require_ma25_reclaim: green closes above MA25 and the two-candle cluster traded at/below it
#   require_above_ma25: green closes above MA25
#   min_ma25_slope_pct: MA25 change over five candles must be at least N percent
#   min_volume_ratio: confirmation-candle volume must be at least N x its MA20
#   min_adx: 15m ADX must be at least N
#   max_stop_atr: skip when close-to-stop distance exceeds N ATR
#   min_risk_percent: skip when the stop is so tight that costs dominate
#   max_body_atr: skip oversized confirmation candles
#   disable_early_exit: management option read by the backtest, not an entry gate

# Replay-only presets "two_candle_trend_long"/"two_candle_trend_short": keep the
# setup only while MA25 has moved at least this much over five 15m candles (up
# for LONG, down for SHORT). Chosen for LONG on 17 weekly BTCUSDT/SOLUSDT windows
# (Aug-Dec 2026). Both sides FAILED the earlier Apr-Aug 2026 holdout, so these
# are research replays only. Not used by the live/paper bot.
TREND_REBOUND_MIN_MA25_SLOPE_PCT = 0.3


def two_candle_entry_context(
    indicators: IndicatorResult, stop_buffer_atr: float, round_trip_cost_pct: float, side: str = "LONG",
) -> dict:
    """Describe the closed two-candle setup. Directional fields are measured in
    the trade direction (sign-flipped for SHORT), so a positive slope or MA25
    distance always favours the trade and the same filters work for both sides."""
    candles = indicators.candles
    setup, confirm = candles[-2:]
    direction = 1 if side == "LONG" else -1
    atr = indicators.atr or 0.0
    close = float(confirm["close"])
    ma25 = indicators.ma25
    if direction == 1:
        stop = min(setup["low"], confirm["low"]) - atr * stop_buffer_atr
        crossed_ma25 = close > ma25 and min(setup["low"], confirm["low"]) <= ma25
    else:
        stop = max(setup["high"], confirm["high"]) + atr * stop_buffer_atr
        crossed_ma25 = close < ma25 and max(setup["high"], confirm["high"]) >= ma25
    risk_percent = direction * (close - stop) / close * 100 if close else 0.0
    prior_ma25 = candles[-6].get("ma25") if len(candles) >= 6 else None
    ma25_slope = (ma25 / prior_ma25 - 1) * 100 if prior_ma25 else 0.0
    lookback = candles[-21:-1]
    return {
        "side": side,
        "body_atr": round(direction * (confirm["close"] - confirm["open"]) / atr, 3) if atr else 0.0,
        "red_body_atr": round(direction * (setup["open"] - setup["close"]) / atr, 3) if atr else 0.0,
        "close_vs_ma25_atr": round(direction * (close - ma25) / atr, 3) if atr else 0.0,
        "close_vs_ma99_atr": round(direction * (close - indicators.ma99) / atr, 3) if atr else 0.0,
        "reclaimed_ma25": bool(crossed_ma25),
        "ma25_slope_pct": round(direction * ma25_slope, 4),
        "ma25_above_ma99": bool(direction * (ma25 - indicators.ma99) > 0),
        "stop_atr": round(direction * (close - stop) / atr, 3) if atr else 0.0,
        "risk_percent": round(risk_percent, 4),
        "cost_to_risk": round(round_trip_cost_pct / risk_percent, 3) if risk_percent > 0 else None,
        "return_20_pct": round(direction * (close / lookback[0]["close"] - 1) * 100, 3) if lookback else 0.0,
        "atr_ratio": round(atr / indicators.atr_ma20, 3) if indicators.atr_ma20 else None,
        "volume_ratio": round(indicators.volume / indicators.volume_ma20, 3) if indicators.volume_ma20 else None,
        "adx": round(indicators.adx, 2),
    }


def two_candle_filter_block_reason(context: dict, filters: dict | None) -> str | None:
    if not filters:
        return None
    if filters.get("require_ma25_reclaim") and not context["reclaimed_ma25"]:
        return "Setup did not cross MA25 in the trade direction"
    if filters.get("require_above_ma25") and context["close_vs_ma25_atr"] <= 0:
        return "Setup closed on the wrong side of MA25"
    min_slope = filters.get("min_ma25_slope_pct")
    if min_slope is not None and context["ma25_slope_pct"] < float(min_slope):
        return f"MA25 slope in the trade direction is below {float(min_slope):g}% over five candles"
    min_volume = filters.get("min_volume_ratio")
    if min_volume is not None and (context["volume_ratio"] or 0) < float(min_volume):
        return f"Confirmation volume is below {float(min_volume):g}x MA20"
    min_adx = filters.get("min_adx")
    if min_adx is not None and context["adx"] < float(min_adx):
        return f"ADX is below {float(min_adx):g}"
    max_stop = filters.get("max_stop_atr")
    if max_stop is not None and context["stop_atr"] > float(max_stop):
        return f"Rebound stop is wider than {float(max_stop):g} ATR"
    min_risk = filters.get("min_risk_percent")
    if min_risk is not None and context["risk_percent"] < float(min_risk):
        return f"Rebound stop is tighter than {float(min_risk):g}% (costs dominate)"
    max_body = filters.get("max_body_atr")
    if max_body is not None and context["body_atr"] > float(max_body):
        return f"Confirmation candle body exceeds {float(max_body):g} ATR"
    return None


def score_two_candle_short(candles: list[dict], trend_state: TrendState) -> SignalResult:
    """Mirror of score_two_candle_long: a red candle closes below the preceding green candle's low."""
    green, red = candles[-2:]
    if green["close"] > green["open"] and red["close"] < min(red["open"], green["low"]):
        return SignalResult(
            "SHORT", 0, 0, ["Red candle closed below the preceding green candle's low"],
            trend_state.value, 1.0,
        )
    return SignalResult("NO_TRADE", 0, 0, ["No green-to-red low breakdown"], trend_state.value, 0)


def ma25_direction(indicators: IndicatorResult, adx_min: float) -> TrendState:
    if indicators.adx < adx_min:
        return TrendState.SIDEWAY
    if indicators.price > indicators.ma25 > indicators.ma99:
        if indicators.price > indicators.ma7 > indicators.ma25 and indicators.adx >= adx_min * 1.2:
            return TrendState.CONFIRMED_UPTREND
        return TrendState.EARLY_UPTREND
    if indicators.price < indicators.ma25 < indicators.ma99:
        if indicators.price < indicators.ma7 < indicators.ma25 and indicators.adx >= adx_min * 1.2:
            return TrendState.CONFIRMED_DOWNTREND
        return TrendState.EARLY_DOWNTREND
    return TrendState.SIDEWAY


def score_ma25_reclaim(
    config, indicators: IndicatorResult, state: TrendState, higher_state: TrendState, *,
    allow_ma7: bool = False,
) -> SignalResult:
    """Score a close back through MA25 in the direction of the higher timeframe."""
    if state == TrendState.SIDEWAY:
        return SignalResult("NO_TRADE", 0, 0, ["MA25 trend or ADX is unconfirmed"], state.value, 0)
    is_long = state in {TrendState.EARLY_UPTREND, TrendState.CONFIRMED_UPTREND}
    side = "LONG" if is_long else "SHORT"
    trend_suffix = "UPTREND" if is_long else "DOWNTREND"
    if not higher_state.value.endswith(trend_suffix) or not (config.enable_long if is_long else config.enable_short):
        return SignalResult("NO_TRADE", 0, 0, [f"{side} requires aligned MA25 trends and an enabled side"], state.value, 0)

    if indicators.atr <= 0 or (
        indicators.atr_ma20 > 0
        and not ATR_REGIME_MIN_RATIO <= indicators.atr / indicators.atr_ma20 <= ATR_REGIME_MAX_RATIO
    ):
        return SignalResult("NO_TRADE", 0, 0, ["ATR is outside the entry range"], state.value, 0)
    previous, current = indicators.candles[-2:]
    levels = [(previous["ma25"], indicators.ma25)]
    fast_aligned = indicators.ma7 > indicators.ma25 if is_long else indicators.ma7 < indicators.ma25
    if allow_ma7 and fast_aligned and previous["ma7"] is not None:
        levels.append((previous["ma7"], indicators.ma7))
    if is_long:
        touched = any(
            current["close"] > level and (previous["close"] <= prior or current["low"] <= level)
            for prior, level in levels
        )
        resumed = current["close"] > max(current["open"], previous["close"])
    else:
        touched = any(
            current["close"] < level and (previous["close"] >= prior or current["high"] >= level)
            for prior, level in levels
        )
        resumed = current["close"] < min(current["open"], previous["close"])
    if not (touched and resumed):
        return SignalResult("NO_TRADE", 0, 0, [f"{side} has no confirmed MA25 pullback"], state.value, 0)

    extended = extended_move_block_reason(
        side, indicators.candles, config.extended_move_lookback_candles, float(config.extended_move_min_pct) / 100,
    )
    if extended:
        return SignalResult("NO_TRADE", 0, 0, [extended], state.value, 0)

    score = 55  # Aligned timeframes, pullback touch and directional close.
    if indicators.volume > indicators.volume_ma20:
        score += 4
    if (current["delta"] > 0 if is_long else current["delta"] < 0):
        score += 8
    long_score, short_score = (score, 0) if is_long else (0, score)
    if score < config.entry_score_threshold:
        return SignalResult("NO_TRADE", long_score, short_score, [f"{side} score below threshold"], state.value, 0)
    return SignalResult(
        side, long_score, short_score, [f"{side} moving-average pullback with aligned trend"],
        state.value, risk_multiplier_for_state(state),
    )


def entry_location_block_reason(
    side: str,
    price: float,
    ma7: float,
    ma25: float,
    atr: float,
    max_distance_atr: float = MAX_ENTRY_DISTANCE_ATR,
) -> str | None:
    if atr <= 0:
        return "ATR is unavailable for the entry-location check"
    moving_averages = [("MA7", ma7), ("MA25", ma25)]
    if side == "LONG":
        supports = [(name, value) for name, value in moving_averages if value < price]
        if not supports:
            return "LONG entry has no MA7/MA25 support below price"
        name, nearest_support = max(supports, key=lambda item: item[1])
        distance_atr = (price - nearest_support) / atr
        if distance_atr > max_distance_atr:
            return (
                f"LONG entry is overextended: price is {distance_atr:.2f} ATR "
                f"above {name} (maximum {max_distance_atr:.2f} ATR)"
            )
        return None
    if side == "SHORT":
        resistances = [(name, value) for name, value in moving_averages if value > price]
        if not resistances:
            return "SHORT entry has no MA7/MA25 resistance above price"
        name, nearest_resistance = min(resistances, key=lambda item: item[1])
        distance_atr = (nearest_resistance - price) / atr
        if distance_atr > max_distance_atr:
            return (
                f"SHORT entry is overextended: price is {distance_atr:.2f} ATR "
                f"below {name} (maximum {max_distance_atr:.2f} ATR)"
            )
        return None
    return f"Unsupported entry side: {side}"


def entry_score_threshold_for_state(state: TrendState) -> int:
    return DEFAULT_ENTRY_SCORE_THRESHOLD


def extended_move_block_reason(
    side: str,
    candles: list[dict],
    lookback: int = EXTENDED_MOVE_LOOKBACK_CANDLES,
    min_move_pct: float = EXTENDED_MOVE_MIN_PCT,
    fresh_extreme_buffer_pct: float = 0.0,
) -> str | None:
    """
    Block chasing a move that already happened.

    Looks at the ``lookback`` candles before the current one: if price already
    moved by ``min_move_pct`` or more in the trade's direction, the entry is
    only allowed when the current candle extends that move to a fresh extreme
    (new low for SHORT, new high for LONG). Otherwise price is just chopping
    near the extreme of a finished move, which is exactly the setup where
    MA7/MA25 have caught back up to price and would otherwise look like a
    fresh pullback.

    ``fresh_extreme_buffer_pct`` (default 0.0, i.e. no change from the
    original behaviour) requires the fresh extreme to clear the prior one by
    at least this fraction, instead of accepting any undercut/overshoot no
    matter how small. Without it, a single stop-hunt wick that pokes a
    fraction of a tick past the prior extreme during an otherwise finished
    move is enough to pass as "the move is still happening" — exactly the
    false negative that let a SHORT chase a completed dump right before it
    bounced.
    """
    if lookback <= 0 or min_move_pct <= 0:
        return None
    if len(candles) < lookback + 1:
        return None
    window = candles[-(lookback + 1):]
    prior, current = window[:-1], window[-1]
    if side == "SHORT":
        prior_high = max(float(c["high"]) for c in prior)
        prior_low = min(float(c["low"]) for c in prior)
        current_low = float(current["low"])
        if prior_high <= 0:
            return None
        move_pct = (prior_high - current_low) / prior_high
        fresh_low_required = prior_low * (1 - fresh_extreme_buffer_pct)
        if move_pct >= min_move_pct and current_low >= fresh_low_required:
            return (
                f"SHORT entry blocked: price already fell {move_pct:.1%} over the last "
                f"{lookback} candles without making a fresh low; avoid chasing a "
                f"move that has already played out"
            )
        return None
    if side == "LONG":
        prior_low = min(float(c["low"]) for c in prior)
        prior_high = max(float(c["high"]) for c in prior)
        current_high = float(current["high"])
        if prior_low <= 0:
            return None
        move_pct = (current_high - prior_low) / prior_low
        fresh_high_required = prior_high * (1 + fresh_extreme_buffer_pct)
        if move_pct >= min_move_pct and current_high <= fresh_high_required:
            return (
                f"LONG entry blocked: price already rose {move_pct:.1%} over the last "
                f"{lookback} candles without making a fresh high; avoid chasing a "
                f"move that has already played out"
            )
        return None
    return f"Unsupported entry side: {side}"


def macro_extension_block_reason(
    side: str,
    price: float,
    ma99: float,
    max_extension_pct: float = MACRO_EXTENSION_MAX_PCT,
) -> str | None:
    """
    Block entries when price is already stretched far from MA99 in the trade's
    direction (LONG: far above, SHORT: far below) — a mature trend, so the
    entry is chasing rather than catching a fresh move.
    """
    if max_extension_pct <= 0 or ma99 <= 0:
        return None
    if side == "LONG":
        extension = (price - ma99) / ma99
        if extension > max_extension_pct:
            return (
                f"LONG entry blocked: price is {extension:.1%} above MA99 "
                f"(max {max_extension_pct:.1%}); trend already extended"
            )
        return None
    if side == "SHORT":
        extension = (ma99 - price) / ma99
        if extension > max_extension_pct:
            return (
                f"SHORT entry blocked: price is {extension:.1%} below MA99 "
                f"(max {max_extension_pct:.1%}); trend already extended"
            )
        return None
    return f"Unsupported entry side: {side}"


def _pre_pullback_series(series: list[float], pullback_candles: int) -> list[float]:
    """
    Slice a series to end right before the pullback bounce began.

    The last ``pullback_candles + 1`` bars (the bounce itself, plus the
    rejection candle) necessarily move counter to the prevailing trend —
    that's what makes it a pullback. Measuring a slope-based confirmation
    (e.g. CVD) across that same window will tend to show the bounce's
    direction rather than the sustained flow that justifies the trade, so
    the window must end before the bounce starts.
    """
    if pullback_candles <= 0:
        return series
    cutoff = len(series) - pullback_candles - 1
    if cutoff < 2:
        return series
    return series[:cutoff]


# ─────────────────────────────────────────────────────────────────────────────
# score_signal — redesigned entry logic
# ─────────────────────────────────────────────────────────────────────────────
#
# ARCHITECTURE: Two-layer filter
# ─────────────────────────────────────────────────────────────────────────────
# Layer 1 — Hard gates (mandatory; any failure → NO_TRADE immediately)
#   These are structural requirements that define *whether* an entry is valid.
#   They do not score — they either pass or fail.
#
#   [G1] Trend state — must be downtrend/uptrend (not sideway / weak)
#   [G2] MA alignment — MA7 < MA25 for SHORT; MA7 > MA25 for LONG
#   [G3] Price < MA99 for SHORT; price > MA99 for LONG (macro direction)
#   [G4] ADX regime — ADX must exceed MIN_ADX_FOR_ENTRY to confirm a trend
#        is actually present (prevents ranging-market entries)
#   [G5] ATR regime — ATR must be between ATR_REGIME_MIN_RATIO and
#        ATR_REGIME_MAX_RATIO × ATR_MA20.  Too low = dead market; too high =
#        blow-off spike where spread cost and slippage destroy edge.
#   [G6] Pullback detected — price must be within the MA25 zone, OR have
#        just dipped through and reclaimed MA7 (see _ma7_cross_recovery in
#        indicator_service) for trends that never retrace as far as MA25.
#        (enabled by pullback_entry_enabled).  This is the *single biggest
#        source of improvement*: stops the bot from entering mid-impulse
#        after the move has already occurred.
#   [G7] Rejection candle — current candle must show directional wick
#        rejection at the MA zone, OR satisfy the MA7 cross-recovery above
#        (the reclaim itself is the rejection signal).  Confirms that
#        counter-trend participants are being absorbed.
#
# Layer 2 — Quality score (scored; must reach entry_score_threshold)
#   These measure the *quality* of the setup's flow confirmation.
#   They are only evaluated after all hard gates have passed.
#
#   Conditions REMOVED from the original scoring and why:
#   ┌─────────────────────────────────────────────────────────────────────────┐
#   │  REMOVED          │ REASON                                              │
#   ├─────────────────────────────────────────────────────────────────────────┤
#   │  MA7 slope        │ Redundant: trend state detection already uses MA    │
#   │  MA25 slope       │ slopes as input.  Double-counting inflates score of │
#   │                   │ setups that have strong trend but weak entry.        │
#   ├─────────────────────────────────────────────────────────────────────────┤
#   │  Price < MA25     │ Redundant: MA7 < MA25 (G2) and confirmed downtrend  │
#   │  Price > MA25     │ already encodes this relationship.                  │
#   ├─────────────────────────────────────────────────────────────────────────┤
#   │  Raw OI increase  │ Direction-neutral (scored +15 to BOTH LONG and      │
#   │                   │ SHORT).  Replaced by OI acceleration, which measures│
#   │                   │ whether new positions are *actively entering* rather │
#   │                   │ than stale positions holding.                        │
#   ├─────────────────────────────────────────────────────────────────────────┤
#   │  Volume > MA20    │ Conflates impulse breakout volume (bad for pullback  │
#   │                   │ entries) with rejection volume (good).  Replaced by  │
#   │                   │ directional volume pattern: low on pullback + high  │
#   │                   │ on rejection = textbook absorption signal.           │
#   └─────────────────────────────────────────────────────────────────────────┘
#
#   Score weights (SHORT mirror is identical with reversed polarity):
#
#   Rank │ Condition                    │ Pts │ Why
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     1  │ CVD slope falling (5-bar)    │  20 │ Sustained distribution across
#        │                              │     │ multiple candles is far more
#        │                              │     │ signal than a 3-candle check.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     2  │ Rejection candle delta < 0   │  15 │ Immediate selling pressure on
#        │ (+8 if prior candle already │     │ the rejection candle itself.
#        │ weakening)                   │     │ Checked on a single bar, not a
#        │                              │     │ 2-3 candle run, since the prior
#        │                              │     │ bounce candles necessarily have
#        │                              │     │ the opposite-sign delta.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     3  │ Rejection volume > 1.2×      │  10 │ Sellers showing up with size
#        │ vol_ma20                     │     │ confirms conviction, not noise.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     4  │ Pullback volume < 0.85×      │  10 │ Low-volume retrace = no genuine
#        │ vol_ma20                     │     │ buying conviction; smart money
#        │                              │     │ is not accumulating into bounce.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     5  │ OI acceleration > 0          │  12 │ New shorts (not old longs
#        │                              │     │ holding) are the fuel for the
#        │                              │     │ next leg down.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     6  │ Funding rate > 0 for SHORT   │   8 │ Positive funding = crowded long;
#        │ (< 0 for LONG)               │     │ structurally favours the short.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     7  │ Top trader ratio falling     │   7 │ Large traders net short = smart
#        │                              │     │ money alignment.
#   ─────┼──────────────────────────────┼─────┼────────────────────────────────
#     8  │ Confirmed (vs Early) trend   │   8 │ Small bonus for higher-quality
#        │                              │     │ trend context.
#   ─────┴──────────────────────────────┴─────┴────────────────────────────────
#   Maximum possible score: 98   Default threshold: 55
#   Minimum viable setup: CVD(20) + delta(15) + vol_pullback(10) = 45 → must
#   add at least OI acceleration or rejection volume to clear 55.
# ─────────────────────────────────────────────────────────────────────────────
def score_signal(
    signal_data: IndicatorResult,
    trend_state: TrendState | str,
    open_interest_change_percent: float,
    funding_rate: float,
    top_ratio_direction: float,
    enable_long: bool = True,
    enable_short: bool = True,
    entry_score_threshold: int = DEFAULT_ENTRY_SCORE_THRESHOLD,
    pullback_entry_enabled: bool = True,
    max_entry_distance_atr: float = MAX_ENTRY_DISTANCE_ATR,
    oi_history: list[float] | None = None,
    extended_move_lookback_candles: int = EXTENDED_MOVE_LOOKBACK_CANDLES,
    extended_move_min_pct: float = EXTENDED_MOVE_MIN_PCT,
    macro_extension_max_pct: float = MACRO_EXTENSION_MAX_PCT,
    long_window_move_lookback_candles: int = LONG_WINDOW_MOVE_LOOKBACK_CANDLES,
    long_window_move_min_pct: float = LONG_WINDOW_MOVE_MIN_PCT,
    # ── SHORT-only overrides (see "SHORT-only tuning" block above) ───────────
    # Every default below reproduces the pre-existing behaviour exactly (0 /
    # 0.0 = "no override"). Real, nonzero values are only ever supplied by
    # the config layer for the SHORT branch — the LONG branch never reads
    # these params, so LONG is unaffected regardless of what a caller passes.
    short_extended_move_lookback_candles: int = 0,
    short_extended_move_fresh_extreme_buffer_pct: float = SHORT_EXTENDED_MOVE_FRESH_LOW_BUFFER_PCT,
    short_entry_score_threshold: int = SHORT_ENTRY_SCORE_THRESHOLD_OVERRIDE,
    short_funding_meaningful_threshold: float = SHORT_FUNDING_MEANINGFUL_THRESHOLD,
    short_rsi_oversold_max: float = SHORT_RSI_OVERSOLD_MAX,
    allow_reversals: bool = True,
) -> SignalResult:
    state = TrendState(trend_state)
    candles = signal_data.candles
    deltas = [float(row["delta"]) for row in candles]
    cvds = [float(row["cvd"]) for row in candles]
    multiplier = risk_multiplier_for_state(state)

    # ── MA-stack reversal: independent of trend-confirmation gates ───────────
    # Checked first and returned immediately — this pattern is meant to catch
    # a reversal before G1-G3 would ever confirm a new trend, so it can't be
    # gated behind them. See detect_ma_stack_reversal for the pattern itself.
    if allow_reversals and enable_long:
        long_reversal = detect_ma_stack_reversal(
            candles, signal_data.ma7, signal_data.ma25, signal_data.ma99, "LONG", signal_data.volume_ma20
        )
        if long_reversal.detected:
            return SignalResult(
                "LONG", 0, 0,
                [
                    f"{MA_STACK_REVERSAL_REASON_PREFIX}: price reclaimed the lowest MA "
                    f"({long_reversal.bottom_ma:.4f}) and sits below the middle MA "
                    f"({long_reversal.middle_ma:.4f})"
                ],
                state.value,
                MA_STACK_REVERSAL_RISK_MULTIPLIER,
                forced_stop_loss_percent=MA_STACK_REVERSAL_STOP_LOSS_PERCENT,
                forced_take_profit_1=long_reversal.middle_ma,
                forced_take_profit_2=long_reversal.top_ma,
            )
    if allow_reversals and enable_short:
        short_reversal = detect_ma_stack_reversal(
            candles, signal_data.ma7, signal_data.ma25, signal_data.ma99, "SHORT", signal_data.volume_ma20
        )
        if short_reversal.detected:
            return SignalResult(
                "SHORT", 0, 0,
                [
                    f"{MA_STACK_REVERSAL_REASON_PREFIX}: price rejected off the highest MA "
                    f"({short_reversal.top_ma:.4f}) and sits above the middle MA "
                    f"({short_reversal.middle_ma:.4f})"
                ],
                state.value,
                MA_STACK_REVERSAL_RISK_MULTIPLIER,
                forced_stop_loss_percent=MA_STACK_REVERSAL_STOP_LOSS_PERCENT,
                forced_take_profit_1=short_reversal.middle_ma,
                forced_take_profit_2=short_reversal.bottom_ma,
            )

    # ── Pullback recovery: trend confirmed recently, not yet invalidated ─────
    long_recently_confirmed = pullback_entry_enabled and trend_recently_confirmed(
        candles, "LONG", PULLBACK_RECENT_CONFIRMATION_LOOKBACK
    )
    short_recently_confirmed = pullback_entry_enabled and trend_recently_confirmed(
        candles, "SHORT", PULLBACK_RECENT_CONFIRMATION_LOOKBACK
    )
    long_pullback_recovery = long_recently_confirmed and state in {
        TrendState.SIDEWAY, TrendState.WEAK_UPTREND,
    }
    short_pullback_recovery = short_recently_confirmed and state in {
        TrendState.SIDEWAY, TrendState.WEAK_DOWNTREND,
    }
    if long_pullback_recovery or short_pullback_recovery:
        multiplier = max(multiplier, 0.5)

    # ── Sideway: special reversal pattern (unchanged logic) ──────────────────
    if state == TrendState.SIDEWAY and not long_pullback_recovery and not short_pullback_recovery:
        if (
            allow_reversals
            and enable_long
            and is_bullish_reversal_pattern(candles)
            and signal_data.volume > signal_data.volume_ma20
            and deltas[-1] > 0
        ):
            location_reason = (
                entry_location_block_reason(
                    "LONG",
                    signal_data.price,
                    signal_data.ma7,
                    signal_data.ma25,
                    signal_data.atr,
                    max_entry_distance_atr,
                )
                if pullback_entry_enabled
                else None
            )
            if location_reason:
                return SignalResult("NO_TRADE", 0, 0, [location_reason], state.value, 0.0, blocked_gate="entry_location")
            return SignalResult(
                "LONG", 0, 0,
                ["bullish reversal: 3 red candles then 2 green candles "
                 "with rising volume and positive delta"],
                state.value,
                SIDEWAY_REVERSAL_RISK_MULTIPLIER,
            )
        return SignalResult("NO_TRADE", 0, 0, ["trend state is SIDEWAY"], state.value, 0.0)

    if state == TrendState.WEAK_DOWNTREND and not short_pullback_recovery:
        return SignalResult(
            "NO_TRADE", 0, 0, ["weak downtrend blocks new SHORT entries"], state.value, 0.0
        )

    # ── Shared pre-computation ────────────────────────────────────────────────
    atr = signal_data.atr
    atr_ma20 = signal_data.atr_ma20

    # ── Hard Gate G4: ADX regime ──────────────────────────────────────────────
    if signal_data.adx < MIN_ADX_FOR_ENTRY:
        reason = (
            f"ADX {signal_data.adx:.1f} is below the minimum {MIN_ADX_FOR_ENTRY:.0f} "
            f"required for trend entries"
        )
        return SignalResult("NO_TRADE", 0, 0, [reason], state.value, multiplier)

    # ── Hard Gate G5: ATR volatility regime ───────────────────────────────────
    if atr_ma20 > 0:
        atr_ratio = atr / atr_ma20
        if atr_ratio < ATR_REGIME_MIN_RATIO:
            return SignalResult(
                "NO_TRADE", 0, 0,
                [f"ATR is contracting ({atr_ratio:.2f}× ATR_MA20); market lacks momentum"],
                state.value, multiplier,
            )
        if atr_ratio > ATR_REGIME_MAX_RATIO:
            return SignalResult(
                "NO_TRADE", 0, 0,
                [f"ATR is excessive ({atr_ratio:.2f}× ATR_MA20); avoid blow-off entry"],
                state.value, multiplier,
            )

    # ── OI acceleration (shared) ──────────────────────────────────────────────
    oi_accel = calculate_oi_acceleration(oi_history) if oi_history else 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # SHORT path
    # ─────────────────────────────────────────────────────────────────────────
    if enable_short and (
        state in {TrendState.EARLY_DOWNTREND, TrendState.CONFIRMED_DOWNTREND}
        or short_pullback_recovery
    ):

        # ── Compute base quality score FIRST (pre-gate) ──────────────────────
        # These conditions can be evaluated regardless of whether the pullback
        # gate passes.  Carrying this score through NO_TRADE returns ensures the
        # scoreboard always shows a meaningful relative ranking — "how close is
        # this symbol to a qualifying SHORT?" — rather than a flat zero.
        short_score = 0
        short_reasons: list[str] = []

        short_eq = (
            detect_short_entry_quality(candles, atr, signal_data.ma25, signal_data.volume_ma20)
            if pullback_entry_enabled
            else None
        )
        pre_pullback_cvds = _pre_pullback_series(
            cvds, short_eq.pullback_candles if short_eq else 0
        )
        cvd_slope = calculate_cvd_slope(pre_pullback_cvds, lookback=5)
        if cvd_slope < 0:
            short_score += 20
            short_reasons.append("CVD slope is falling (sustained selling flow)")

        # NOTE: the rejection candle is a single bar (candles[-1]) preceded by
        # a bounce with *positive* delta (that's what makes it a pullback).
        # Checking 2-3 consecutive negative deltas here is therefore
        # unreachable on a valid setup — only the rejection candle itself can
        # be negative. Score that bar directly, with a small bonus if the
        # candle immediately before it was already weakening.
        if deltas[-1] < 0:
            short_score += 15
            short_reasons.append("rejection candle shows negative delta (active selling)")
            if len(deltas) >= 2 and deltas[-2] <= 0:
                short_score += 8
                short_reasons.append("delta was already weakening into the rejection")

        if oi_accel > 0:
            short_score += 12
            short_reasons.append(f"open interest is accelerating (+{oi_accel:.6f})")

        # short_funding_meaningful_threshold defaults to 0.0, so this is
        # `funding_rate > 0` unless the config layer raises the bar — a
        # barely-positive funding rate (e.g. +0.02%) is normal baseline
        # funding, not the "crowded long, ripe for a squeeze" signal this
        # score is meant to reward.
        if funding_rate > short_funding_meaningful_threshold:
            short_score += 8
            short_reasons.append(f"funding rate is positive ({funding_rate:.4%}); longs paying")
        elif SHORT_FUNDING_ACCEPTABLE_RANGE[0] <= funding_rate <= SHORT_FUNDING_ACCEPTABLE_RANGE[1]:
            short_score += 4
            short_reasons.append("funding rate is in acceptable range")

        if top_ratio_direction < 0:
            short_score += 7
            short_reasons.append("top trader position ratio is falling")

        if state == TrendState.CONFIRMED_DOWNTREND:
            short_score += 8
            short_reasons.append("confirmed downtrend")
        elif short_pullback_recovery:
            short_reasons.append(
                f"downtrend was confirmed within the last {PULLBACK_RECENT_CONFIRMATION_LOOKBACK} "
                f"candles and hasn't invalidated (current state: {state.value.lower()})"
            )

        # ── Hard Gate G2: MA alignment ────────────────────────────────────────
        if signal_data.ma7 >= signal_data.ma25:
            return SignalResult(
                "NO_TRADE", 0, short_score,
                ["SHORT requires MA7 < MA25"],
                state.value, multiplier,
                blocked_gate="ma_alignment")

        # ── Hard Gate G3: macro direction ─────────────────────────────────────
        if signal_data.price >= signal_data.ma99:
            return SignalResult(
                "NO_TRADE", 0, short_score,
                ["SHORT requires price below MA99"],
                state.value, multiplier,
                blocked_gate="macro_direction")

        # ── Hard Gate G3.5: extended-move gate ────────────────────────────────
        # short_extended_move_lookback_candles (0 = no override) lets the
        # config layer give SHORT a longer lookback than LONG's shared
        # default — crypto dumps often take longer to finish than the shared
        # 20-candle window catches, so a same-direction chase further back
        # would otherwise slip through unnoticed on the SHORT side only.
        effective_short_lookback = short_extended_move_lookback_candles or extended_move_lookback_candles
        extended_reason = extended_move_block_reason(
            "SHORT", candles, effective_short_lookback, extended_move_min_pct,
            fresh_extreme_buffer_pct=short_extended_move_fresh_extreme_buffer_pct,
        )
        if extended_reason:
            return SignalResult(
                "NO_TRADE", 0, short_score, [extended_reason], state.value, multiplier
            , blocked_gate="extended_move")

        # ── Hard Gate G3.55: late-entry gates (macro extension, long window) ──
        late_reason = macro_extension_block_reason(
            "SHORT", signal_data.price, signal_data.ma99, macro_extension_max_pct
        )
        if late_reason:
            return SignalResult(
                "NO_TRADE", 0, short_score, [late_reason], state.value, multiplier,
                blocked_gate="macro_extension")
        late_reason = extended_move_block_reason(
            "SHORT", candles, long_window_move_lookback_candles, long_window_move_min_pct,
            fresh_extreme_buffer_pct=short_extended_move_fresh_extreme_buffer_pct,
        )
        if late_reason:
            return SignalResult(
                "NO_TRADE", 0, short_score, [late_reason], state.value, multiplier,
                blocked_gate="long_window_move")

        # ── Hard Gate G3.6: SHORT-only oversold-exhaustion gate ───────────────
        # short_rsi_oversold_max defaults to 0.0 (disabled). When the config
        # layer enables it, a SHORT into an already-oversold RSI reading is
        # blocked outright: that reading itself means the down move has
        # likely already run its course, which is exactly the setup that
        # tends to snap back into a losing bounce rather than continue.
        if short_rsi_oversold_max > 0 and signal_data.rsi > 0 and signal_data.rsi <= short_rsi_oversold_max:
            return SignalResult(
                "NO_TRADE", 0, short_score,
                [
                    f"SHORT entry blocked: RSI {signal_data.rsi:.1f} is already oversold "
                    f"(<= {short_rsi_oversold_max:.0f}); bounce risk is high"
                ],
                state.value, multiplier,
                blocked_gate="rsi_oversold")

        if pullback_entry_enabled:
            eq = short_eq

            # Hard Gate G6: pullback zone
            if not eq.has_pullback:
                return SignalResult(
                    "NO_TRADE", 0, short_score,
                    [
                        f"SHORT entry blocked: price is not in the MA25 pullback zone "
                        f"(price {signal_data.price:.4f}, MA25 {signal_data.ma25:.4f})"
                    ],
                    state.value, multiplier,
                    blocked_gate="pullback_zone")

            # Hard Gate G7: rejection candle
            if not eq.has_rejection_candle:
                return SignalResult(
                    "NO_TRADE", 0, short_score,
                    [
                        f"SHORT entry blocked: no bearish rejection candle at MA25 "
                        f"(upper wick ratio {eq.rejection_wick_ratio:.2f})"
                    ],
                    state.value, multiplier,
                    blocked_gate="rejection_candle")

            # Score: volume pattern (only meaningful after pullback confirmed)
            if eq.vol_pullback_ratio < 0.85:
                short_score += 10
                short_reasons.append(
                    f"low pullback volume ({eq.vol_pullback_ratio:.2f}× vol_ma20)"
                )
            if eq.vol_rejection_ratio > 1.2:
                short_score += 10
                short_reasons.append(
                    f"high rejection volume ({eq.vol_rejection_ratio:.2f}× vol_ma20)"
                )
        else:
            # Legacy path: use distance-based location check only
            location_reason = entry_location_block_reason(
                "SHORT",
                signal_data.price,
                signal_data.ma7,
                signal_data.ma25,
                atr,
                max_entry_distance_atr,
            )
            if location_reason:
                return SignalResult("NO_TRADE", 0, short_score, [location_reason], state.value, multiplier, blocked_gate="entry_location")

        # short_entry_score_threshold (0 = no override) lets SHORT require a
        # higher bar than LONG's entry_score_threshold to compensate for its
        # structurally worse risk/reward (crypto downtrends mean-revert far
        # more violently than uptrends grind), without touching the LONG
        # threshold at all.
        effective_short_threshold = short_entry_score_threshold or entry_score_threshold
        if short_score >= effective_short_threshold:
            return SignalResult(
                "SHORT", 0, short_score, short_reasons, state.value, multiplier
            )
        return SignalResult(
            "NO_TRADE", 0, short_score,
            [f"SHORT score {short_score} is below the {effective_short_threshold} entry threshold"],
            state.value, multiplier,
            blocked_gate="below_score_threshold")

    # ─────────────────────────────────────────────────────────────────────────
    # LONG path
    # ─────────────────────────────────────────────────────────────────────────
    if enable_long and (
        state in {TrendState.EARLY_UPTREND, TrendState.CONFIRMED_UPTREND}
        or long_pullback_recovery
    ):

        # ── Compute base quality score FIRST (pre-gate) ──────────────────────
        long_score = 0
        long_reasons: list[str] = []

        long_eq = (
            detect_long_entry_quality(candles, atr, signal_data.ma25, signal_data.volume_ma20)
            if pullback_entry_enabled
            else None
        )
        pre_pullback_cvds = _pre_pullback_series(
            cvds, long_eq.pullback_candles if long_eq else 0
        )
        cvd_slope = calculate_cvd_slope(pre_pullback_cvds, lookback=5)
        if cvd_slope > 0:
            long_score += 20
            long_reasons.append("CVD slope is rising (sustained buying flow)")

        # Mirror of the SHORT-path note above: the rejection candle is a
        # single bar preceded by a bounce with *negative* delta, so checking
        # 2-3 consecutive positive deltas is unreachable on a valid setup.
        if deltas[-1] > 0:
            long_score += 15
            long_reasons.append("rejection candle shows positive delta (active buying)")
            if len(deltas) >= 2 and deltas[-2] >= 0:
                long_score += 8
                long_reasons.append("delta was already strengthening into the rejection")

        if oi_accel > 0:
            long_score += 12
            long_reasons.append(f"open interest is accelerating (+{oi_accel:.6f})")

        if funding_rate < 0:
            long_score += 8
            long_reasons.append(f"funding rate is negative ({funding_rate:.4%}); shorts paying")
        elif LONG_FUNDING_ACCEPTABLE_RANGE[0] <= funding_rate <= LONG_FUNDING_ACCEPTABLE_RANGE[1]:
            long_score += 4
            long_reasons.append("funding rate is in acceptable range")

        if top_ratio_direction > 0:
            long_score += 7
            long_reasons.append("top trader position ratio is rising")

        if state == TrendState.CONFIRMED_UPTREND:
            long_score += 8
            long_reasons.append("confirmed uptrend")
        elif long_pullback_recovery:
            long_reasons.append(
                f"uptrend was confirmed within the last {PULLBACK_RECENT_CONFIRMATION_LOOKBACK} "
                f"candles and hasn't invalidated (current state: {state.value.lower()})"
            )

        # ── Hard Gate G2: MA alignment ────────────────────────────────────────
        if signal_data.ma7 <= signal_data.ma25:
            return SignalResult(
                "NO_TRADE", long_score, 0,
                ["LONG requires MA7 > MA25"],
                state.value, multiplier,
                blocked_gate="ma_alignment")

        # ── Hard Gate G3: macro direction ─────────────────────────────────────
        if signal_data.price <= signal_data.ma99:
            return SignalResult(
                "NO_TRADE", long_score, 0,
                ["LONG requires price above MA99"],
                state.value, multiplier,
                blocked_gate="macro_direction")

        # ── Hard Gate G3.5: extended-move gate ────────────────────────────────
        extended_reason = extended_move_block_reason(
            "LONG", candles, extended_move_lookback_candles, extended_move_min_pct
        )
        if extended_reason:
            return SignalResult(
                "NO_TRADE", long_score, 0, [extended_reason], state.value, multiplier
            , blocked_gate="extended_move")

        # ── Hard Gate G3.55: late-entry gates (macro extension, long window) ──
        late_reason = macro_extension_block_reason(
            "LONG", signal_data.price, signal_data.ma99, macro_extension_max_pct
        )
        if late_reason:
            return SignalResult(
                "NO_TRADE", long_score, 0, [late_reason], state.value, multiplier,
                blocked_gate="macro_extension")
        late_reason = extended_move_block_reason(
            "LONG", candles, long_window_move_lookback_candles, long_window_move_min_pct
        )
        if late_reason:
            return SignalResult(
                "NO_TRADE", long_score, 0, [late_reason], state.value, multiplier,
                blocked_gate="long_window_move")

        if pullback_entry_enabled:
            eq = long_eq

            if not eq.has_pullback:
                return SignalResult(
                    "NO_TRADE", long_score, 0,
                    [
                        f"LONG entry blocked: price is not in the MA25 pullback zone "
                        f"(price {signal_data.price:.4f}, MA25 {signal_data.ma25:.4f})"
                    ],
                    state.value, multiplier,
                    blocked_gate="pullback_zone")

            if not eq.has_rejection_candle:
                return SignalResult(
                    "NO_TRADE", long_score, 0,
                    [
                        f"LONG entry blocked: no bullish rejection candle at MA25 "
                        f"(lower wick ratio {eq.rejection_wick_ratio:.2f})"
                    ],
                    state.value, multiplier,
                    blocked_gate="rejection_candle")

            # Score: volume pattern (only meaningful after pullback confirmed)
            if eq.vol_pullback_ratio < 0.85:
                long_score += 10
                long_reasons.append(
                    f"low pullback volume ({eq.vol_pullback_ratio:.2f}× vol_ma20)"
                )
            if eq.vol_rejection_ratio > 1.2:
                long_score += 10
                long_reasons.append(
                    f"high rejection volume ({eq.vol_rejection_ratio:.2f}× vol_ma20)"
                )
        else:
            location_reason = entry_location_block_reason(
                "LONG",
                signal_data.price,
                signal_data.ma7,
                signal_data.ma25,
                atr,
                max_entry_distance_atr,
            )
            if location_reason:
                return SignalResult("NO_TRADE", long_score, 0, [location_reason], state.value, multiplier, blocked_gate="entry_location")

        if long_score >= entry_score_threshold:
            return SignalResult(
                "LONG", long_score, 0, long_reasons, state.value, multiplier
            )
        return SignalResult(
            "NO_TRADE", long_score, 0,
            [f"LONG score {long_score} is below the {entry_score_threshold} entry threshold"],
            state.value, multiplier,
            blocked_gate="below_score_threshold")

    return SignalResult(
        "NO_TRADE", 0, 0,
        [f"no enabled signal direction matches trend state {state.value}"],
        state.value, multiplier,
    )

