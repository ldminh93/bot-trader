import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from apps.trading.models import AutoScannerSettings, Trade, TradingBotConfig
from apps.trading.services.backtest_service import SimTrade, _update_trade, run_backtest
from apps.trading.services.binance_service import BinanceService
from apps.trading.services.market_feed_service import MarketDataUnavailable, executable_entry_price, latest_mark_quote
from apps.trading.services.signal_service import (
    SignalResult,
    ma25_direction,
    score_ma25_reclaim,
    score_two_candle_long,
    score_two_candle_short,
    two_candle_entry_context,
    two_candle_filter_block_reason,
)
from apps.trading.services.trend_service import TrendState
from apps.trading.tasks import process_config, update_streamed_paper_positions


def test_trading_candles_never_fall_back_to_mock():
    with patch("apps.trading.services.binance_service._with_singleflight_cache", return_value=None):
        with pytest.raises(MarketDataUnavailable):
            BinanceService().fetch_klines("BTCUSDT", "15m", require_real=True)


def test_old_mark_is_rejected(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    event_ms = int(time.time() * 1000) - 10_000
    raw = f'{{"price":100,"event_ms":{event_ms}}}'
    with patch("apps.trading.services.market_feed_service.redis_client.get", return_value=raw):
        assert latest_mark_quote("BTCUSDT") is None
        with pytest.raises(MarketDataUnavailable, match="stale"):
            executable_entry_price("BTCUSDT", "LONG", 100)


def test_entry_uses_executable_side_and_enforces_spread(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    settings.TRADING_MAX_SPREAD_BPS = 5
    mark = {"price": 100}
    book = {"bid": 99.99, "ask": 100.01}
    with patch("apps.trading.services.market_feed_service._read_quote", side_effect=[mark, book, mark, book]):
        assert executable_entry_price("BTCUSDT", "LONG", 100) == book["ask"]
        assert executable_entry_price("BTCUSDT", "SHORT", 100) == book["bid"]
    with patch(
        "apps.trading.services.market_feed_service._read_quote",
        side_effect=[mark, {"bid": 99.90, "ask": 100.10}],
    ):
        with pytest.raises(MarketDataUnavailable, match="spread"):
            executable_entry_price("BTCUSDT", "LONG", 100)


@pytest.mark.django_db
def test_fixed_scanner_replaces_top_movers_without_deleting_configs(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT", "SOLUSDT")
    user = get_user_model().objects.create_user("fixed-master", is_staff=True)
    old = TradingBotConfig.objects.create(user=user, symbol="ALTUSDT", is_running=True, auto_registered=True)
    AutoScannerSettings.objects.create(user=user, enabled=True)
    call_command("configure_fixed_scanner", user.get_username())
    call_command("configure_fixed_scanner", user.get_username())
    assert set(TradingBotConfig.objects.filter(user=user, is_running=True).values_list("symbol", flat=True)) == {
        "BTCUSDT", "SOLUSDT",
    }
    old.refresh_from_db()
    assert not old.is_running
    assert not AutoScannerSettings.objects.get(user=user).enabled


@pytest.mark.django_db
def test_mock_snapshot_cannot_generate_an_entry():
    user = get_user_model().objects.create_user("mock-guard", is_staff=True)
    config = TradingBotConfig.objects.create(user=user, is_running=True)
    evaluation = SimpleNamespace(
        snapshot=None, indicators=None, metrics={"source": "mock", "price": 100},
    )
    with patch("apps.trading.tasks.collect_market_snapshot", return_value=evaluation):
        process_config(config)
    assert not Trade.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_streamed_paper_stop_uses_mark_as_trigger_and_bid_as_fill(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT", "SOLUSDT")
    user = get_user_model().objects.create_user("fast-stop-master", is_staff=True)
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=False)
    trade = Trade.objects.create(
        user=user, symbol=config.symbol, side="LONG", entry_price=100,
        quantity=1, remaining_quantity=1, stop_loss=95, initial_stop_loss=95,
        take_profit_1=105, take_profit_2=110, take_profit_3=115, is_paper=True,
    )
    mark = {"event_ms": int(trade.opened_at.timestamp() * 1000) + 1000, "price": 94.9}
    with (
        patch("apps.trading.tasks.redis_client") as redis,
        patch("apps.trading.tasks.latest_mark_quote", return_value=mark),
        patch("apps.trading.tasks.paper_exit_price", return_value=94.8),
        patch("apps.trading.tasks.broadcast_user_update"),
        patch("apps.trading.services.paper_trading_service.refresh_replay_candles"),
        patch("apps.trading.services.paper_trading_service.send_trade_replay_export"),
    ):
        redis.set.return_value = True
        update_streamed_paper_positions()
    trade.refresh_from_db()
    assert trade.status == Trade.Status.CLOSED
    assert trade.exit_price == Decimal("94.8")


def test_backtest_stop_wins_when_both_target_and_stop_are_touched():
    trade = SimTrade(
        side="LONG", entry_price=Decimal("100"), quantity=Decimal("1"), remaining_quantity=Decimal("1"),
        leverage=1, stop_loss=Decimal("95"), initial_stop_loss=Decimal("95"), take_profit_1=Decimal("105"),
        take_profit_2=Decimal("110"), take_profit_3=Decimal("115"), realized_pnl=Decimal("0"),
        fees=Decimal("0"), tp1_hit=False, tp2_hit=False, breakeven_moved=False,
        opened_at_ms=1, setup_tags=[], open_reason="trend",
    )
    candle = {"open": 100, "high": 110, "low": 90, "close": 105}
    config = SimpleNamespace(tp3_trailing_percent=0)
    reason, price = _update_trade(trade, candle, 1, config, Decimal("0.0002"))
    assert reason == "Stop loss or trailing stop"
    assert price == Decimal("94.981")
    assert not trade.tp1_hit
    assert trade.remaining_quantity == 0


@pytest.mark.parametrize(("ma25_reclaim", "exit_index"), [(False, 121), (True, 122)])
def test_backtest_entry_uses_next_open_and_can_hit_intrabar_stop(ma25_reclaim, exit_index):
    candles = [
        {"timestamp": index * 60_000, "close_timestamp": (index + 1) * 60_000 - 1,
         "open": 100, "high": 102, "low": 100, "close": 100}
        for index in range(150)
    ]
    candles[120]["low"] = 97.5
    candles[121].update(open=101, low=97.8)
    candles[122]["low"] = 96
    indicators = SimpleNamespace(atr=2, ma7=99, ma25=98, ma99=95, adx=25)
    context = {
        "execution": {"effective_leverage": 3, "tp_r_multiple": 3, "confidence_score": 80, "regime": "TRENDING"},
        "tf_alignment_score": 2,
    }
    long = SignalResult("LONG", 80, 0, [], "CONFIRMED_UPTREND", 1.0)
    no_trade = SignalResult("NO_TRADE", 0, 0, [], "SIDEWAY", 0.0)

    def evaluate(config, signal_slice, *args, **kwargs):
        signal = long if len(signal_slice) == 121 else no_trade
        return indicators, signal, [], None, None, [], context

    config = TradingBotConfig(timeframe_signal="1m", timeframe_trend="1m", pullback_entry_enabled=False)
    with (
        patch("apps.trading.services.backtest_service.BinanceService") as binance,
        patch("apps.trading.services.backtest_service.evaluate_market_conditions", side_effect=evaluate),
    ):
        client = binance.return_value
        client.fetch_klines.return_value = candles
        client.funding_history.return_value = []
        client.open_interest_history.return_value = []
        client.top_position_ratio_history.return_value = []
        result = run_backtest(config, limit=len(candles), execution_cost_bps=Decimal("0"), ma25_reclaim=ma25_reclaim)

    assert result["summary"]["trades"] == 1
    trade = result["trades"][0]
    assert trade["entry_price"] == 101
    assert trade["opened_at_ms"] == candles[121]["timestamp"]
    assert trade["closed_at_ms"] == candles[exit_index]["close_timestamp"]
    assert trade["exit_price"] < candles[exit_index]["close"]
    assert trade["close_reason"] == "Stop loss or trailing stop"


@pytest.mark.parametrize(
    ("side", "state", "direction"),
    [("LONG", TrendState.EARLY_UPTREND, 1), ("SHORT", TrendState.EARLY_DOWNTREND, -1)],
)
def test_ma25_reclaim_requires_a_pullback_and_aligned_higher_trend(side, state, direction):
    config = TradingBotConfig()
    anchor = 100
    previous = {"close": anchor - direction, "ma25": anchor}
    current = {
        "close": anchor + direction, "open": anchor,
        "high": 102, "low": 98, "delta": direction,
    }
    indicators = SimpleNamespace(
        price=current["close"], ma7=anchor, ma25=anchor, ma99=anchor - 5 * direction,
        atr=2, atr_ma20=2, adx=23, volume=100, volume_ma20=100, candles=[previous, current],
    )
    assert ma25_direction(indicators, 20) == state
    assert score_ma25_reclaim(config, indicators, state, state).signal == side
    assert score_ma25_reclaim(config, indicators, state, TrendState.SIDEWAY).signal == "NO_TRADE"
    previous["close"] = anchor + direction / 2
    current["low" if side == "LONG" else "high"] = anchor + direction / 2
    assert score_ma25_reclaim(config, indicators, state, state).signal == "NO_TRADE"


def test_flexible_pullback_accepts_ma7_retake_without_an_ma25_touch():
    config = TradingBotConfig()
    candles = [
        {"close": 101.5, "ma25": 100, "ma7": 102},
        {"open": 101, "close": 103, "low": 101, "delta": 1},
    ]
    indicators = SimpleNamespace(
        price=103, ma7=102, ma25=100, ma99=98, atr=2, atr_ma20=2,
        adx=23, volume=100, volume_ma20=100, candles=candles,
    )
    state = TrendState.EARLY_UPTREND
    assert score_ma25_reclaim(config, indicators, state, state).signal == "NO_TRADE"
    assert score_ma25_reclaim(config, indicators, state, state, allow_ma7=True).signal == "LONG"


def test_long_statistics_history_paginates_backwards():
    client = BinanceService()
    newer = [{"timestamp": time, "sumOpenInterest": str(time)} for time in range(100, 600)]
    older = [{"timestamp": 98, "sumOpenInterest": "98"}, {"timestamp": 99, "sumOpenInterest": "99"}]
    with (
        patch.object(client, "_get", side_effect=[newer, older]) as get,
        patch("apps.trading.services.binance_service._with_singleflight_cache", side_effect=lambda key, ttl, fn: fn()),
    ):
        history = client.open_interest_history("BTCUSDT", "15m", limit=502, end_time=600)
    assert len(history) == 502
    assert history[0] == {"timestamp": 98, "open_interest": 98.0}
    assert get.call_args_list[0].args[1]["limit"] == 500
    assert get.call_args_list[1].args[1]["endTime"] == 99
    assert get.call_args_list[1].args[1]["limit"] == 2


@pytest.mark.parametrize(("close", "expected"), [(102, "LONG"), (101, "NO_TRADE"), (100, "NO_TRADE")])
def test_rebound_long_requires_green_close_strictly_above_red_high(close, expected):
    red = {"open": 100, "high": 101, "low": 95, "close": 97}
    green = {"open": 97, "high": 104, "low": 96, "close": close}
    assert score_two_candle_long([red, green], TrendState.CONFIRMED_DOWNTREND).signal == expected


def test_15m_rebound_replay_uses_the_two_candle_low_and_skips_higher_timeframes():
    candles = [
        {"timestamp": index * 900_000, "close_timestamp": (index + 1) * 900_000 - 1,
         "open": 100, "high": 103, "low": 99, "close": 100}
        for index in range(150)
    ]
    candles[119].update(open=101, high=101.5, low=96, close=99)
    candles[120].update(open=99, high=102.1, low=98.5, close=102)
    candles[121].update(open=102, low=94)
    context = {"execution": {"confidence_score": 0, "regime": "CHOPPY"}}

    def evaluate(config, signal_slice, trend_slice, *args, **kwargs):
        assert trend_slice is None and kwargs["two_candle_long"]
        assert not config.enable_short and not config.require_trend_alignment
        signal = score_two_candle_long(signal_slice, TrendState.SIDEWAY)
        indicators = SimpleNamespace(
            atr=3, atr_ma20=3, ma7=101, ma25=100, ma99=95, adx=25, volume=1, volume_ma20=1,
            candles=signal_slice[-30:],
        )
        return indicators, signal, [], None, None, [], context

    config = TradingBotConfig(timeframe_signal="15m", timeframe_trend="1h", leverage=1)
    with (
        patch("apps.trading.services.backtest_service.BinanceService") as binance,
        patch("apps.trading.services.backtest_service.evaluate_market_conditions", side_effect=evaluate),
        patch("apps.trading.services.backtest_service._execution_candles", return_value=iter(candles[120:])),
    ):
        client = binance.return_value
        client.fetch_klines.return_value = candles
        client.funding_history.return_value = []
        client.open_interest_history.return_value = []
        client.top_position_ratio_history.return_value = []
        result = run_backtest(
            config, limit=len(candles), long_15m_setup="rebound", execution_cost_bps=Decimal("0"),
        )
    assert client.fetch_klines.call_count == 1
    trade, = result["trades"]
    assert trade["opened_at_ms"] == candles[121]["timestamp"]
    assert trade["exit_price"] == 94.5  # Two-candle low 96 less 0.5×ATR.
    assert trade["side"] == "LONG"
    assert trade["entry_context"]["stop_atr"] == pytest.approx((102 - 94.5) / 3, abs=1e-3)
    assert trade["r_multiple"] == pytest.approx(-1.013, abs=0.005)  # full stop plus taker fees


def _rebound_indicators(ma25_now=100.0, ma25_before=99.0):
    rows = [{"open": 100, "high": 101, "low": 99, "close": 100, "ma25": ma25_before} for _ in range(28)]
    rows.append({"open": 101, "high": 101.5, "low": 98, "close": 99, "ma25": ma25_now})
    rows.append({"open": 99, "high": 102.5, "low": 98.5, "close": 102, "ma25": ma25_now})
    return SimpleNamespace(
        candles=rows, atr=2.0, atr_ma20=2.0, ma25=ma25_now, ma99=95.0, adx=30.0, volume=150.0, volume_ma20=100.0,
    )


def test_rebound_entry_context_measures_stop_cost_and_ma25_slope():
    context = two_candle_entry_context(_rebound_indicators(), stop_buffer_atr=0.5, round_trip_cost_pct=0.14)
    assert context["stop_atr"] == 2.5  # close 102, stop 98 - 0.5 * 2 = 97
    assert context["risk_percent"] == pytest.approx(5 / 102 * 100, abs=1e-3)
    assert context["cost_to_risk"] == pytest.approx(0.14 / (5 / 102 * 100), abs=1e-3)
    assert context["ma25_slope_pct"] == pytest.approx(1.0101, abs=1e-3)
    assert context["reclaimed_ma25"] and context["volume_ratio"] == 1.5


@pytest.mark.parametrize(("filters", "blocked"), [
    (None, False),
    ({"min_ma25_slope_pct": 0.3}, False),
    ({"min_ma25_slope_pct": 1.5}, True),
    ({"max_stop_atr": 2.0}, True),
    ({"min_risk_percent": 6.0}, True),
    ({"min_volume_ratio": 2.0}, True),
    ({"require_ma25_reclaim": True, "min_adx": 25}, False),
])
def test_rebound_filters_block_only_failing_conditions(filters, blocked):
    context = two_candle_entry_context(_rebound_indicators(), stop_buffer_atr=0.5, round_trip_cost_pct=0.14)
    assert (two_candle_filter_block_reason(context, filters) is not None) == blocked


@pytest.mark.django_db
@pytest.mark.parametrize(("payload", "expected_status", "expected_slope"), [
    ({}, 200, 0.3),
    ({"min_ma25_slope_pct": 0.5}, 200, 0.5),
    ({"min_ma25_slope_pct": 5}, 400, None),
])
def test_trend_rebound_backtest_strategy_passes_the_ma25_slope_filter(payload, expected_status, expected_slope):
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user("rebound@example.com", password="secure-pass")
    TradingBotConfig.objects.create(user=user, symbol="SOLUSDT", timeframe_signal="15m")
    client = APIClient()
    client.force_authenticate(user)
    with patch("apps.trading.views.run_backtest", return_value={"summary": {}}) as replay:
        response = client.post(
            "/api/bot/backtest", {"symbol": "SOLUSDT", "strategy": "two_candle_trend_long", **payload}, format="json",
        )
    assert response.status_code == expected_status
    if expected_slope is not None:
        kwargs = replay.call_args.kwargs
        assert kwargs["long_15m_setup"] == "rebound"
        assert kwargs["rebound_filters"] == {"min_ma25_slope_pct": expected_slope}


@pytest.mark.parametrize(("close", "expected"), [(94, "SHORT"), (95, "NO_TRADE"), (96, "NO_TRADE")])
def test_breakdown_short_requires_red_close_strictly_below_green_low(close, expected):
    green = {"open": 96, "high": 101, "low": 95, "close": 100}
    red = {"open": 100, "high": 100.5, "low": 93, "close": close}
    assert score_two_candle_short([green, red], TrendState.CONFIRMED_UPTREND).signal == expected


def test_short_entry_context_uses_the_cluster_high_and_directed_slope():
    rows = [{"open": 100, "high": 101, "low": 99, "close": 100, "ma25": 101.0} for _ in range(28)]
    rows.append({"open": 99, "high": 102, "low": 98.5, "close": 101, "ma25": 100.0})
    rows.append({"open": 101, "high": 101.5, "low": 97.5, "close": 98, "ma25": 100.0})
    indicators = SimpleNamespace(
        candles=rows, atr=2.0, atr_ma20=2.0, ma25=100.0, ma99=103.0, adx=30.0, volume=100.0, volume_ma20=100.0,
    )
    context = two_candle_entry_context(indicators, 0.5, 0.14, "SHORT")
    assert context["stop_atr"] == 2.5  # stop 102 + 0.5 * 2 = 103 above close 98
    assert context["ma25_slope_pct"] == pytest.approx(0.9901, abs=1e-3)  # MA25 fell ~0.99%
    assert context["reclaimed_ma25"] and context["close_vs_ma25_atr"] == 1.0 and context["ma25_above_ma99"]
    assert two_candle_filter_block_reason(context, {"min_ma25_slope_pct": 0.3}) is None


@pytest.mark.django_db
@pytest.mark.parametrize(("strategy", "filters"), [
    ("two_candle_short", None), ("two_candle_trend_short", {"min_ma25_slope_pct": 0.3}),
])
def test_short_breakdown_strategies_use_the_short_replay(strategy, filters):
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user("breakdown@example.com", password="secure-pass")
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", timeframe_signal="15m")
    client = APIClient()
    client.force_authenticate(user)
    with patch("apps.trading.views.run_backtest", return_value={"summary": {}}) as replay:
        response = client.post("/api/bot/backtest", {"symbol": "BTCUSDT", "strategy": strategy}, format="json")
    assert response.status_code == 200
    assert replay.call_args.kwargs["long_15m_setup"] == "rebound_short"
    assert replay.call_args.kwargs["rebound_filters"] == filters


def _limit_replay(candles):
    indicators = SimpleNamespace(atr=2, ma7=99, ma25=98, ma99=95, adx=25)
    context = {
        "execution": {"effective_leverage": 3, "tp_r_multiple": 3, "confidence_score": 80, "regime": "TRENDING"},
        "tf_alignment_score": 2,
    }
    long = SignalResult("LONG", 80, 0, [], "CONFIRMED_UPTREND", 1.0)
    no_trade = SignalResult("NO_TRADE", 0, 0, [], "SIDEWAY", 0.0)

    def evaluate(config, signal_slice, *args, **kwargs):
        return indicators, long if len(signal_slice) == 121 else no_trade, [], None, None, [], context

    config = TradingBotConfig(timeframe_signal="1m", timeframe_trend="1m", pullback_entry_enabled=False)
    with (
        patch("apps.trading.services.backtest_service.BinanceService") as binance,
        patch("apps.trading.services.backtest_service.evaluate_market_conditions", side_effect=evaluate),
    ):
        client = binance.return_value
        client.fetch_klines.return_value = candles
        client.funding_history.return_value = []
        client.open_interest_history.return_value = []
        client.top_position_ratio_history.return_value = []
        return run_backtest(
            config, limit=len(candles), execution_cost_bps=Decimal("0"), entry_mode="limit",
            limit_offset_atr=0.0, limit_exits=True,
        )


def _flat_candles():
    return [
        {"timestamp": index * 60_000, "close_timestamp": (index + 1) * 60_000 - 1,
         "open": 100, "high": 102, "low": 100, "close": 100}
        for index in range(150)
    ]


def test_limit_entry_fills_only_on_trade_through_with_maker_fee():
    candles = _flat_candles()
    candles[121]["low"] = 99.9  # trades through the 100 limit; the stop is checked on the fill bar
    candles[122]["low"] = 90
    result = _limit_replay(candles)
    trade, = result["trades"]
    assert trade["entry_price"] == 100
    assert trade["opened_at_ms"] == candles[121]["timestamp"]
    quantity = trade["initial_risk"] / (100 - 98)  # stop = MA7 99 - 0.5 x ATR 2
    assert quantity == pytest.approx(50)  # 1% of 10,000 over a 2.0 stop distance
    assert trade["fees"] == pytest.approx(100 * quantity * 0.0002 + 98 * quantity * 0.0005, rel=1e-6)
    assert result["assumptions"]["entry_mode"] == "limit"


def test_limit_entry_touching_the_level_is_cancelled_after_one_candle():
    result = _limit_replay(_flat_candles())  # lows only touch 100, never trade through
    assert result["summary"]["trades"] == 0
    assert {"reason": "Limit entry not filled", "candles": 1} in result["top_entry_blocks"]


@pytest.mark.parametrize(("high", "filled"), [(105, False), (105.01, True)])
def test_limit_take_profit_needs_trade_through_and_pays_maker_fee(high, filled):
    trade = SimTrade(
        side="LONG", entry_price=Decimal("100"), quantity=Decimal("1"), remaining_quantity=Decimal("1"),
        leverage=1, stop_loss=Decimal("95"), initial_stop_loss=Decimal("95"), take_profit_1=Decimal("105"),
        take_profit_2=Decimal("110"), take_profit_3=Decimal("115"), realized_pnl=Decimal("0"),
        fees=Decimal("0"), tp1_hit=False, tp2_hit=False, breakeven_moved=False,
        opened_at_ms=1, setup_tags=[], open_reason="trend",
    )
    config = SimpleNamespace(
        tp3_trailing_percent=0, trailing_atr_multiplier=0, use_trailing_stop=False, early_breakeven_r=0, lock_profit_r=0,
    )
    candle = {"open": 101, "high": high, "low": 100, "close": 101}
    assert _update_trade(trade, candle, 1, config, Decimal("0.0002"), limit_exits=True) is None
    assert trade.tp1_hit == filled
    if filled:
        assert trade.fees == Decimal("105") * Decimal("0.3") * Decimal("0.0002")
        assert trade.realized_pnl == Decimal("1.5") - trade.fees


@pytest.mark.django_db
def test_flex_1h_limit_preset_replays_on_1h_with_limit_orders():
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user("flexlimit@example.com", password="secure-pass")
    TradingBotConfig.objects.create(user=user, symbol="SOLUSDT", timeframe_signal="15m", timeframe_trend="1h")
    client = APIClient()
    client.force_authenticate(user)
    with patch("apps.trading.views.run_backtest", return_value={"summary": {}}) as replay:
        response = client.post(
            "/api/bot/backtest", {"symbol": "SOLUSDT", "strategy": "flex_1h_limit", "limit": 792}, format="json",
        )
    assert response.status_code == 200
    config = replay.call_args.args[0]
    kwargs = replay.call_args.kwargs
    assert (config.timeframe_signal, config.timeframe_trend) == ("1h", "4h")
    assert kwargs["limit"] == 288 and kwargs["flexible_pullback"] and kwargs["ma25_reclaim"]
    assert kwargs["entry_mode"] == "limit" and kwargs["limit_offset_atr"] == 0.25 and kwargs["limit_exits"]
    stored = TradingBotConfig.objects.get(user=user, symbol="SOLUSDT")
    assert (stored.timeframe_signal, stored.timeframe_trend) == ("15m", "1h")  # bot settings untouched
