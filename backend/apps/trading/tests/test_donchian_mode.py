from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model

from apps.trading.models import BotLog, Trade, TradingBotConfig
from apps.trading.services.trend_strategy_service import (
    DONCHIAN_INTERVAL_MS,
    DONCHIAN_TAG,
    LEGACY_BREAKOUT,
    PREVIOUS_BREAKOUT,
    strategy_plan,
    confirms_breakout,
    donchian_plan,
    donchian_state,
    simulate_donchian,
    simulate_trend,
)
from apps.trading.tasks import process_trend_config, run_active_bots, update_streamed_paper_positions

H4 = DONCHIAN_INTERVAL_MS
H1 = 3_600_000


def bar(i, high, low, close, open_=None, span=H4):
    return {"timestamp": i * span, "close_timestamp": (i + 1) * span - 1,
            "open": open_ if open_ is not None else close, "high": high, "low": low, "close": close}


def flat_then(last_close, count=60, last_high=None):
    candles = [bar(i, 101, 99, 100) for i in range(count - 1)]
    candles.append(bar(count - 1, last_high or max(last_close, 101), min(last_close, 99), last_close))
    return candles


def test_channels_exclude_the_signal_candle():
    state = donchian_state(flat_then(102))
    assert state.entry_high == 101 and state.long_breakout
    assert not donchian_state(flat_then(100.5)).long_breakout
    assert donchian_state(flat_then(98)).short_breakout
    assert state.initial_stop("LONG") == pytest.approx(102 - 2 * state.atr)


def test_plan_risks_one_percent_and_caps_notional():
    plan = donchian_plan("LONG", 100, 98, 10_000, 1, 10)
    assert plan.quantity == pytest.approx(50) and plan.risk_amount == pytest.approx(100)
    assert plan.take_profit_1 == 1000
    capped = donchian_plan("SHORT", 100, 100.01, 10_000, 1, 2)
    assert capped.quantity == pytest.approx(200)
    assert donchian_plan("LONG", 100, 101, 10_000, 1, 10) is None


def _hourly(bars_4h, path):
    """Four 1h bars per 4h bar; `path` maps 4h index -> (low, high) of those hours."""
    out = []
    for b in bars_4h:
        i = b["timestamp"] // H4
        low, high = path.get(i, (b["low"], b["high"]))
        for k in range(4):
            out.append({"timestamp": b["timestamp"] + k * H1, "close_timestamp": b["timestamp"] + (k + 1) * H1 - 1,
                        "open": b["open"], "high": high, "low": low, "close": b["close"]})
    return out


def test_replay_enters_next_open_and_exits_on_opposite_channel():
    bars = [bar(i, 101, 99, 100) for i in range(60)]
    bars.append(bar(60, 103, 99, 102))           # breakout close
    bars += [bar(61 + k, 106 + k, 101, 105 + k, open_=103 + k) for k in range(5)]
    bars.append(bar(66, 109, 98.4, 98.5, open_=108))  # close below the 27-bar low, above the stop
    bars.append(bar(67, 99, 98, 98.5, open_=98.6))
    trades = simulate_donchian(bars, _hourly(bars, {}), [], start_ms=0, balance=10_000,
                               risk_percent=1, leverage=10, cost_bps=0)
    t = trades[0]
    assert t["side"] == "LONG" and t["entry_price"] == 103 and t["exit_price"] == 98.6
    assert t["close_reason"] == "Channel exit"
    # the same close is below the 55-bar low too, so the position flips
    assert trades[1]["side"] == "SHORT" and trades[1]["entry_price"] == 98.6


def test_replay_stop_is_fixed_and_fills_at_stop():
    bars = [bar(i, 101, 99, 100) for i in range(60)]
    bars.append(bar(60, 103, 99, 102))
    bars += [bar(61, 102.5, 95, 100, open_=102), bar(62, 101, 99, 100)]
    trades = simulate_donchian(bars, _hourly(bars, {61: (90, 102.5)}), [], start_ms=0, balance=10_000,
                               risk_percent=1, leverage=10, cost_bps=0)
    assert trades[0]["close_reason"] == "Stop loss"
    state = donchian_state(bars[:61])
    assert trades[0]["exit_price"] == pytest.approx(state.initial_stop("LONG"))
    assert trades[0]["realized_pnl"] < -100  # 1R plus taker fees


def _redis():
    store = {}
    fake = SimpleNamespace(eval=lambda script, num, key, token: store.pop(key, None), get=lambda k: store.get(k), set=lambda k, v, **kw: store.__setitem__(k, v) or True)
    return fake, store


def _patches(candles, mark=100.0, fake_redis=None):
    client = SimpleNamespace(trading_klines=lambda *a, **k: candles)
    return (
        patch("apps.trading.tasks.BinanceService", return_value=client),
        patch("apps.trading.tasks._trend_mark", return_value=mark),
        patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, side, p: p),
        patch("apps.trading.tasks.paper_exit_price", side_effect=lambda s, side, p: p),
        patch("apps.trading.tasks.redis_client", fake_redis or _redis()[0]),
        patch("apps.trading.tasks.broadcast_user_update"),
        patch("apps.trading.services.paper_trading_service.refresh_replay_candles"),
        patch("apps.trading.services.paper_trading_service.send_trade_replay_export"),
    )


def _run(config, candles, mark=100.0, fake_redis=None, now_ms=None):
    ps = _patches(candles, mark, fake_redis)
    for p in ps:
        p.start()
    try:
        process_trend_config(config, now_ms=now_ms if now_ms is not None else candles[-1]["close_timestamp"] + 1)
    finally:
        for p in reversed(ps):
            p.stop()


@pytest.mark.django_db
def test_paper_entry_on_fresh_breakout_once_per_candle():
    user = get_user_model().objects.create_user("dc-user")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="donchian_4h")
    candles = flat_then(102)
    fake, _ = _redis()
    _run(config, candles, mark=102.2, fake_redis=fake)
    trade = Trade.objects.get(user=user)
    assert trade.side == "LONG" and trade.is_paper and trade.setup_tags == [DONCHIAN_TAG]
    assert trade.entry_price == Decimal("102.2")
    assert trade.quantity == pytest.approx(Decimal(100) / (trade.entry_price - trade.stop_loss), rel=Decimal("1e-6"))
    assert trade.take_profit_1 > trade.entry_price * 5
    trade.status = Trade.Status.CLOSED
    trade.save()
    _run(config, candles, mark=102.2, fake_redis=fake)  # same candle: no re-entry
    assert Trade.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_no_entry_for_stale_candle_or_classic_mode(settings):
    settings.ENABLE_LIVE_TRADING = False
    user = get_user_model().objects.create_user("dc-skip")
    candles = flat_then(102)
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="donchian_4h")
    _run(config, candles, now_ms=candles[-1]["close_timestamp"] + 2 * H1)
    config.strategy_mode = "classic"
    _run(config, candles)
    assert not Trade.objects.filter(user=user).exists()
    # Live requested while the server keeps live trading off: paper, like classic.
    config.strategy_mode, config.live_mode_requested = "donchian_4h", True
    config.save()
    _run(config, candles)
    assert Trade.objects.get(user=user).is_paper


@pytest.mark.django_db
def test_exit_channel_closes_trade_even_after_switching_back_to_classic():
    user = get_user_model().objects.create_user("dc-exit")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="classic")
    trade = Trade.objects.create(
        user=user, symbol="BTCUSDT", side="LONG", entry_price=100, quantity=1, remaining_quantity=1,
        stop_loss=80, initial_stop_loss=80, take_profit_1=1000, take_profit_2=1000, take_profit_3=1000,
        is_paper=True, setup_tags=[DONCHIAN_TAG],
    )
    _run(config, flat_then(98), mark=98)
    trade.refresh_from_db()
    assert trade.status == Trade.Status.CLOSED and trade.close_reason == "27-candle channel exit"
    assert Trade.objects.filter(user=user).count() == 1  # classic mode: no flip entry


@pytest.mark.django_db
def test_classic_trade_is_left_alone():
    user = get_user_model().objects.create_user("dc-classic")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="donchian_4h")
    trade = Trade.objects.create(
        user=user, symbol="BTCUSDT", side="LONG", entry_price=100, quantity=1, remaining_quantity=1,
        stop_loss=99, initial_stop_loss=99, take_profit_1=101, take_profit_2=102, take_profit_3=103, is_paper=True,
    )
    _run(config, flat_then(90), mark=90)
    trade.refresh_from_db()
    assert trade.status == Trade.Status.OPEN


@pytest.mark.django_db
def test_streamed_update_only_checks_the_fixed_stop(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    user = get_user_model().objects.create_user("dc-stream")  # not staff
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", strategy_mode="donchian_4h")
    trade = Trade.objects.create(
        user=user, symbol="BTCUSDT", side="LONG", entry_price=100, quantity=1, remaining_quantity=1,
        stop_loss=95, initial_stop_loss=95, take_profit_1=1000, take_profit_2=1000, take_profit_3=1000,
        is_paper=True, setup_tags=[DONCHIAN_TAG],
    )
    opened = int(trade.opened_at.timestamp() * 1000)
    common = (
        patch("apps.trading.tasks.redis_client") ,
        patch("apps.trading.tasks.paper_exit_price", return_value=94.8),
        patch("apps.trading.tasks.broadcast_user_update"),
        patch("apps.trading.services.paper_trading_service.refresh_replay_candles"),
        patch("apps.trading.services.paper_trading_service.send_trade_replay_export"),
    )
    for p in common:
        p.start().set.return_value = True
    try:
        with patch("apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 1000, "price": 103}):
            update_streamed_paper_positions()  # +3R would move a classic stop; this one must stay
        trade.refresh_from_db()
        assert trade.status == Trade.Status.OPEN and trade.stop_loss == 95 and trade.unrealized_pnl == 3
        with patch("apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 2000, "price": 94.9}):
            update_streamed_paper_positions()
    finally:
        for p in reversed(common):
            p.stop()
    trade.refresh_from_db()
    assert trade.status == Trade.Status.CLOSED and trade.exit_price == Decimal("94.8")


@pytest.mark.django_db
def test_run_active_bots_routes_trend_configs(settings):
    settings.TRADING_FIXED_SYMBOLS = ()
    user = get_user_model().objects.create_user("dc-route")
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="donchian_4h")
    TradingBotConfig.objects.create(user=user, symbol="SOLUSDT", is_running=True, strategy_mode="breakout_1h")
    with (
        patch("apps.trading.tasks.redis_client") as redis,
        patch("apps.trading.tasks.process_trend_config") as process_trend,
    ):
        redis.set.return_value = True
        run_active_bots()
    assert {c.args[0].symbol for c in process_trend.call_args_list} == {"BTCUSDT", "SOLUSDT"}


@pytest.mark.django_db
def test_backtest_view_runs_donchian_without_touching_config():
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user("dc-view")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT")
    api = APIClient()
    api.force_authenticate(user)
    fake = {"summary": {"trades": 0}, "by_year": [], "trades": [], "top_entry_blocks": [], "assumptions": {}}
    with patch("apps.trading.views.run_trend_backtest", return_value=fake) as run:
        response = api.post("/api/bot/backtest", {"symbol": "BTCUSDT", "strategy": "donchian_4h", "days": 730},
                            format="json")
        bad = api.post("/api/bot/backtest", {"symbol": "BTCUSDT", "strategy": "donchian_4h", "days": 5000},
                       format="json")
    assert response.status_code == 200 and run.call_args.kwargs["days"] == 730
    assert bad.status_code == 400
    config.refresh_from_db()
    assert config.strategy_mode == "breakout_1h"


# --- breakout_1h -------------------------------------------------------------

from apps.trading.services.trend_strategy_service import SPECS, entry_side, trend_biases, trend_plan  # noqa: E402

import dataclasses  # noqa: E402

LIVE_SPEC_1H = SPECS["breakout_1h"]
# Synthetic candles start at the epoch (a Thursday 00:00 UTC); the time-of-week
# and volume filters have their own tests, so the other tests use the spec without them.
SPEC_1H = dataclasses.replace(LIVE_SPEC_1H, skip_weekend=False, skip_utc_hours=(), min_volume_ratio=None)


def _trend_4h(direction, count=260):
    step = 1 if direction == "LONG" else -1
    return [bar(i, 1000 + step * i + 1, 1000 + step * i - 1, 1000 + step * i) for i in range(count)]


def test_only_btc_4h_trend_gates_1h_breakouts():
    up, down = _trend_4h("LONG"), _trend_4h("SHORT")
    at = up[-1]["close_timestamp"]
    assert trend_biases(up, [at]) == ["LONG"] and trend_biases(down, [at]) == ["SHORT"]
    assert trend_biases(up[:150], [at]) == [None]  # not enough history for EMA200
    state = donchian_state(flat_then(102, count=120, last_high=102), SPEC_1H)
    assert entry_side(state, SPEC_1H, "LONG") == "LONG"
    # The coin's own 4h trend no longer matters; an opposing BTC trend still blocks.
    assert entry_side(state, SPEC_1H, "SHORT") == "LONG" and entry_side(state, SPEC_1H, None) == "LONG"
    assert entry_side(state, SPEC_1H, btc_bias="SHORT") is None
    assert not LIVE_SPEC_1H.trend_filter and PREVIOUS_BREAKOUT.trend_filter and LEGACY_BREAKOUT.trend_filter
    assert state.initial_stop("LONG") == pytest.approx(102 - 2.5 * state.atr)


@pytest.mark.parametrize("side,level,sign", [("LONG", 101, 1), ("SHORT", 99, -1)])
def test_breakout_buffer_and_exact_five_minute_closes(side, level, sign):
    state = dataclasses.replace(donchian_state(flat_then(102, count=120), SPEC_1H),
                                atr=2, close=level + sign * 0.30)
    assert entry_side(state, SPEC_1H, side) == side
    assert entry_side(dataclasses.replace(state, close=level + sign * 0.29), SPEC_1H, side) is None
    end = state.close_timestamp
    closes = {end: state.close, end + 300_000: state.close}
    assert confirms_breakout(state, side, SPEC_1H, closes) is None
    closes[end - 300_000] = level
    assert confirms_breakout(state, side, SPEC_1H, closes) is False
    closes[end - 300_000] = level + sign * 0.01
    assert confirms_breakout(state, side, SPEC_1H, closes) is True


def test_plan_puts_first_target_at_one_r():
    plan = trend_plan("SHORT", 100, 102, 10_000, 1, 10, partial_r=1.0)
    assert plan.take_profit_1 == pytest.approx(98) and plan.take_profit_2 == pytest.approx(10)


def _hour_bars(closes_and_ranges, start=0):
    return [bar(start + i, h, lo, c, open_=o, span=H1) for i, (o, h, lo, c) in enumerate(closes_and_ranges)]


def test_replay_takes_partial_then_breakeven_stop_is_a_small_win():
    base = [(100, 101, 99, 100)] * 100
    path = base + [(100, 103, 99, 102), (102, 102.5, 101.8, 102.2)]
    bars = _hour_bars(path)
    state = donchian_state(bars[:101], SPEC_1H)
    risk = 102.0 - state.initial_stop("LONG")
    up = 102 + risk * 1.1
    bars += _hour_bars([(102.2, up, 102.1, up - 0.1), (up - 0.1, up, 101.5, 101.6), (101.6, 101.7, 101.5, 101.6)], 102)
    biases = ["LONG"] * len(bars)
    five = [bar(i*12+k, b["high"], b["low"], b["close"], open_=b["open"], span=300_000)
            for i,b in enumerate(bars) for k in range(12)]
    trades = simulate_trend(dataclasses.replace(PREVIOUS_BREAKOUT, skip_weekend=False, skip_utc_hours=()), bars, five, [], start_ms=0, balance=10_000, risk_percent=1, leverage=10,
                            cost_bps=0, biases=biases)
    t = trades[0]
    assert t["entry_price"] == 102 and t["partial_taken"] and t["close_reason"] == "Breakeven stop"
    assert t["realized_pnl"] == pytest.approx(0.25 * 100 - t["fees"], rel=1e-3)
    current = simulate_trend(SPEC_1H, bars, five, [], start_ms=0, balance=10_000, risk_percent=1,
                             leverage=10, cost_bps=0, biases=biases)[0]
    assert current["profit_lock_moved"] and not current["partial_taken"]
    assert current["close_reason"] == "Profit lock"


@pytest.mark.django_db
@pytest.mark.parametrize("spec,remaining", [(PREVIOUS_BREAKOUT, Decimal("7.5")), (LEGACY_BREAKOUT, Decimal("7"))])
def test_paper_partial_moves_stop_to_entry_then_closes_at_breakeven(settings, spec, remaining):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    user = get_user_model().objects.create_user("bo-partial")
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", strategy_mode="breakout_1h")
    trade = Trade.objects.create(
        user=user, symbol="BTCUSDT", side="LONG", entry_price=100, quantity=10, remaining_quantity=10,
        stop_loss=95, initial_stop_loss=95, take_profit_1=105, take_profit_2=1000, take_profit_3=1000,
        is_paper=True, setup_tags=[spec.tag],
    )
    opened = int(trade.opened_at.timestamp() * 1000)
    common = (
        patch("apps.trading.tasks.redis_client"),
        patch("apps.trading.tasks.paper_exit_price", side_effect=lambda s, side, p: p),
        patch("apps.trading.tasks.broadcast_user_update"),
        patch("apps.trading.services.paper_trading_service.refresh_replay_candles"),
        patch("apps.trading.services.paper_trading_service.send_trade_replay_export"),
    )
    for p in common:
        p.start().set.return_value = True
    try:
        with patch("apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 1000, "price": 105.5}):
            update_streamed_paper_positions()
        trade.refresh_from_db()
        assert trade.tp1_hit and trade.stop_loss == 100 and trade.remaining_quantity == remaining
        assert trade.status == Trade.Status.OPEN
        with patch("apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 2000, "price": 99.9}):
            update_streamed_paper_positions()
    finally:
        for p in reversed(common):
            p.stop()
    trade.refresh_from_db()
    assert trade.status == Trade.Status.CLOSED and trade.close_reason == "Breakeven stop"
    assert trade.realized_pnl > 0


@pytest.mark.django_db
@pytest.mark.parametrize("trend", ["flat", "up"])
def test_breakout_1h_btc_entry_only_needs_a_non_opposing_4h_trend(trend):
    user = get_user_model().objects.create_user("bo-entry")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True, strategy_mode="breakout_1h")
    hours = flat_then(102, count=120)
    hours = [dict(c, timestamp=i * H1, close_timestamp=(i + 1) * H1 - 1) for i, c in enumerate(hours)]
    end = hours[-1]["close_timestamp"]
    flat_4h = [bar(i, 101, 99, 100) for i in range(260)]
    allowed_4h = flat_4h if trend == "flat" else _trend_4h("LONG")
    down_4h = _trend_4h("SHORT")
    five = [bar(k, 102, 101, 102, span=300_000) for k in (1438, 1439, 1440)]
    for candles_4h, confirmation, expected in (
        (down_4h, five, 0), (allowed_4h, five[1:], 0),
        (allowed_4h, [dict(five[0], close=101), *five[1:]], 0), (allowed_4h, five, 1)
    ):
        # align the 4h history so it ends with the 1h signal candle
        shift = end - candles_4h[-1]["close_timestamp"]
        aligned = [dict(c, timestamp=c["timestamp"] + shift, close_timestamp=c["close_timestamp"] + shift) for c in candles_4h]
        client = SimpleNamespace(trading_klines=lambda s, interval, limit, a=aligned: {"4h": a, "1h": hours, "5m": confirmation}[interval])
        with (
            patch.dict("apps.trading.tasks.TREND_SPECS", {"breakout_1h": SPEC_1H}),
            patch("apps.trading.tasks.BinanceService", return_value=client),
            patch("apps.trading.tasks._trend_mark", return_value=102.1),
            patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, side, p: p),
            patch("apps.trading.tasks.redis_client", _redis()[0]),
            patch("apps.trading.tasks.broadcast_user_update"),
        ):
            process_trend_config(config, now_ms=end + 60_000)
        assert Trade.objects.filter(user=user).count() == expected
    trade = Trade.objects.get(user=user)
    assert trade.setup_tags == [SPEC_1H.tag]
    assert trade.take_profit_1 == pytest.approx(trade.entry_price + (trade.entry_price - trade.stop_loss) * Decimal("0.65") / Decimal("1.6"), rel=Decimal("1e-6"))


def test_quiet_market_breakouts_are_skipped():
    loud = [bar(i, 102, 98, 100) for i in range(300)] + [bar(300, 103, 99, 102.7)]
    quiet = [bar(i, 102, 98, 100) for i in range(200)] + [bar(200 + i, 100.2, 99.8, 100) for i in range(100)]
    quiet.append(bar(300, 102.6, 100, 102.5))
    loud_state, quiet_state = donchian_state(loud, SPEC_1H), donchian_state(quiet, SPEC_1H)
    assert loud_state.atr_ratio >= 0.85 and entry_side(loud_state, SPEC_1H, "LONG") == "LONG"
    assert quiet_state.atr_ratio < 0.85 and entry_side(quiet_state, SPEC_1H, "LONG") is None
    assert LIVE_SPEC_1H.exit_channel == 72 and LIVE_SPEC_1H.kline_limit >= 500


def test_weekend_and_asia_session_entries_are_skipped():
    import calendar

    state = donchian_state(flat_then(102, count=120, last_high=102), SPEC_1H)
    def at(y, m, d, hour):  # state whose next candle (the fill) opens at this UTC time
        return dataclasses.replace(state, close_timestamp=calendar.timegm((y, m, d, hour, 0, 0)) * 1000 - 1)
    assert entry_side(at(2026, 12, 23, 12), LIVE_SPEC_1H, "LONG") == "LONG"   # Wednesday 12:00
    assert entry_side(at(2026, 12, 23, 8), LIVE_SPEC_1H, "LONG") == "LONG"    # Wednesday 08:00
    assert entry_side(at(2026, 12, 23, 7), LIVE_SPEC_1H, "LONG") is None      # Asia session
    assert entry_side(at(2026, 12, 26, 15), LIVE_SPEC_1H, "LONG") is None     # Saturday
    assert entry_side(at(2026, 12, 27, 15), LIVE_SPEC_1H, "LONG") is None     # Sunday
    assert entry_side(at(2026, 12, 26, 15), SPECS["donchian_4h"]) == "LONG"   # 4h mode unchanged


def test_fixed_margin_sizes_by_notional():
    plan = trend_plan("LONG", 100, 97.5, 10_000, 0.5, 10, partial_r=1.0, position_margin=10)
    assert plan.quantity == pytest.approx(1.0)  # 10 USDT x10 = 100 USDT notional
    assert plan.risk_amount == pytest.approx(2.5) and plan.take_profit_1 == pytest.approx(102.5)


@pytest.mark.django_db
def test_startup_command_only_seeds_missing_margin(settings):
    from django.core.management import call_command

    user = get_user_model().objects.create_user("defaults-user")
    unset = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", leverage=3, position_margin_usdt=None)
    chosen = TradingBotConfig.objects.create(user=user, symbol="ETHUSDT", leverage=5, position_margin_usdt=Decimal("25"))
    settings.TRADING_DEFAULT_POSITION_MARGIN_USDT = Decimal("10")
    call_command("apply_trading_defaults")
    unset.refresh_from_db(); chosen.refresh_from_db()
    assert unset.position_margin_usdt == Decimal("10") and unset.leverage == 3
    assert chosen.position_margin_usdt == Decimal("25") and chosen.leverage == 5  # Settings value kept
    fresh = TradingBotConfig.objects.create(user=user, symbol="SOLUSDT")
    assert fresh.position_margin_usdt == Decimal("10")


# ── Live execution ────────────────────────────────────────────────────────────


class FakeLiveClient:
    def __init__(self, position=Decimal("0")):
        self.position = position
        self.orders = []
        self.algo = []
        self.cancelled = 0

    def position_amount(self, symbol):
        return self.position

    def cancel_all_algo_orders(self, symbol):
        self.cancelled += 1
        self.algo = []

    def symbol_rules(self, symbol):
        return SimpleNamespace(tick_size=Decimal("0.1"), step_size=Decimal("0.001"), min_notional=Decimal("5"))

    def normalize_order(self, price, quantity, rules, skip_min_notional=False):
        from apps.trading.services.binance_service import BinanceService
        return BinanceService.normalize_order(price, quantity, rules, skip_min_notional)

    def set_margin_type(self, symbol, margin_type):
        pass

    def set_leverage(self, symbol, leverage):
        self.leverage = leverage

    def account_balance(self):
        return Decimal("500")

    def mark_price(self, symbol):
        return Decimal("102.2")

    def place_market_order(self, symbol, side, quantity, reduce_only=False):
        self.orders.append((side, quantity, reduce_only))
        self.position = Decimal("0") if reduce_only else quantity
        return {"executedQty": str(quantity), "avgPrice": "102.3"}

    def place_close_algo_order(self, symbol, side, order_type, trigger, client_id, quantity=None, close_position=False, callback_rate=None):
        self.algo.append((order_type, side, trigger, quantity, close_position))
        return {"algoId": len(self.algo)}


class FakeLiveService:
    def __init__(self, config, client):
        self.config, self.client = config, client
        self.moved_stops = []

    def close_position(self, side, quantity, price):
        return self.client.place_market_order(self.config.symbol, "SELL" if side == "LONG" else "BUY", quantity, True)

    def close_trade(self, trade, price, reason):
        from apps.trading.services.paper_trading_service import PaperTradingService
        self.close_position(trade.side, trade.remaining_quantity, price)
        self.client.cancel_all_algo_orders(self.config.symbol)
        return PaperTradingService.close_trade(trade, price, reason)

    def _move_stop_loss(self, trade):
        self.moved_stops.append(trade.stop_loss)

    def _sync_close_from_fills(self, trade):
        return None, None, None


def _live_config(user_name, settings):
    settings.ENABLE_LIVE_TRADING = True
    user = get_user_model().objects.create_user(user_name, is_staff=True)
    return TradingBotConfig.objects.create(
        user=user, symbol="BTCUSDT", is_running=True, strategy_mode="donchian_4h",
        live_mode_requested=True, position_margin_usdt=Decimal("10"), leverage=10,
    )


def _with_live(client, fn):
    holder = {}

    def service(config):
        holder.setdefault("service", FakeLiveService(config, client))
        return holder["service"]

    with patch("apps.trading.services.trend_live_service.entry_service", side_effect=service), patch(
        "apps.trading.services.trend_live_service.management_service", side_effect=service,
    ):
        fn()
    return holder.get("service")


@pytest.mark.django_db
def test_live_entry_places_market_order_and_exchange_stop(settings):
    config = _live_config("live-entry", settings)
    client = FakeLiveClient()
    _with_live(client, lambda: _run(config, flat_then(102), mark=102.2))
    trade = Trade.objects.get(user=config.user)
    assert not trade.is_paper and trade.setup_tags == [DONCHIAN_TAG]
    assert trade.entry_price == Decimal("102.3")  # the exchange fill, not the estimate
    # 10 USDT margin x 10 leverage -> ~100 USDT notional, floored to the lot step.
    assert client.orders == [("BUY", Decimal("0.978"), False)]
    assert client.leverage == 10
    (order_type, side, trigger, _, close_position), = client.algo  # Donchian: stop only, no partial
    assert (order_type, side, close_position) == ("STOP_MARKET", "SELL", True)
    assert trigger <= trade.stop_loss


@pytest.mark.django_db
def test_live_breakout_1h_places_partial_take_profit(settings):
    config = _live_config("live-1h", settings)
    config.strategy_mode = "breakout_1h"
    trade_state = SimpleNamespace(initial_stop=lambda side: 97.0, entry_high=101.0, entry_low=90.0, close=102.0, atr=2.0, volume=20.0, volume_mean=10.0)
    client = FakeLiveClient()
    from apps.trading.tasks import _open_trend_trade

    with patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, side, p: p), patch(
        "apps.trading.tasks.broadcast_user_update"
    ):
        _with_live(client, lambda: _open_trend_trade(config, PREVIOUS_BREAKOUT, "LONG", trade_state, 102.2))
    trade = Trade.objects.get(user=config.user)
    stop, partial = client.algo
    assert stop[0] == "STOP_MARKET" and stop[4] is True
    assert partial[0] == "TAKE_PROFIT_MARKET" and partial[3] == Decimal("0.244")  # 25% of 0.978, rounded down
    assert float(partial[2]) == pytest.approx(float(trade.take_profit_1), abs=0.1)


@pytest.mark.django_db
def test_live_trade_reconciles_partial_then_exchange_stop(settings):
    config = _live_config("live-sync", settings)
    config.strategy_mode = "breakout_1h"
    config.save()
    trade = Trade.objects.create(
        user=config.user, symbol="BTCUSDT", side="LONG", entry_price=100, quantity=1, remaining_quantity=1,
        stop_loss=95, initial_stop_loss=95, take_profit_1=105, take_profit_2=1000, take_profit_3=1000,
        open_reason="x", setup_tags=[PREVIOUS_BREAKOUT.tag], is_paper=False, leverage=10,
    )
    client = FakeLiveClient(position=Decimal("0.7"))
    from apps.trading.tasks import _manage_trend_trade

    with patch("apps.trading.tasks.broadcast_user_update"):
        service = _with_live(client, lambda: _manage_trend_trade(config, trade, 105.5))
    trade.refresh_from_db()
    assert trade.tp1_hit and trade.stop_loss == trade.entry_price and trade.remaining_quantity == Decimal("0.7")
    assert service.moved_stops == [Decimal("100")]
    assert trade.realized_pnl > 0

    client.position = Decimal("0")  # the exchange stop at entry closed the rest
    with patch("apps.trading.tasks.broadcast_user_update"), patch(
        "apps.trading.services.paper_trading_service.refresh_replay_candles"
    ), patch("apps.trading.services.paper_trading_service.send_trade_replay_export"):
        _with_live(client, lambda: _manage_trend_trade(config, trade, 100.0))
    trade.refresh_from_db()
    assert trade.status == Trade.Status.CLOSED and trade.close_reason == "Breakeven stop"


@pytest.mark.django_db
def test_live_management_never_flips_the_callers_live_switch(settings):
    settings.ENABLE_LIVE_TRADING = True
    from apps.trading.services import trend_live_service

    config = SimpleNamespace(live_mode_requested=False, user=SimpleNamespace(binance_credential=None))
    with patch.object(trend_live_service, "LiveTradingService", side_effect=lambda cred, cfg: cfg):
        managed = trend_live_service.management_service(config)
    assert managed.live_mode_requested is True and config.live_mode_requested is False


@pytest.mark.parametrize("side,sign", [("LONG", 1), ("SHORT", -1)])
@pytest.mark.django_db
def test_a_paper_stop_and_trigger_leave_quantity_untouched(side, sign):
    from apps.trading.tasks import _manage_trend_trade
    from apps.trading.services.paper_trading_service import PaperTradingService
    user = get_user_model().objects.create_user("paper-a")
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", strategy_mode="breakout_1h")
    plan = strategy_plan(SPEC_1H, side, 100, 100-sign*2.5, 10000, .5, 10, 10)
    assert SPEC_1H.entry_channel == 24 and SPEC_1H.exit_channel == 72
    assert plan.stop_loss == 100-sign*4 and plan.take_profit_1 == pytest.approx(100+sign*1.625)
    tight = strategy_plan(SPEC_1H, side, 100, 100-sign*.1, 10000, .5, 10, 10)
    assert tight.take_profit_1 == pytest.approx(100+sign*.35)
    t = PaperTradingService.open_trade(user, config, side, 100, plan, "test", [SPEC_1H.tag], 10)
    with patch("apps.trading.tasks.broadcast_user_update"):
        _manage_trend_trade(config, t, 100+sign*1.60)
        assert not t.profit_lock_moved
        _manage_trend_trade(config, t, plan.take_profit_1)
        t.refresh_from_db()
        assert t.profit_lock_moved and not t.tp1_hit and t.remaining_quantity == t.quantity
        assert t.stop_loss == Decimal("100")+sign*Decimal("0.30")


@pytest.mark.django_db
def test_a_live_uses_actual_fill_and_moves_stop_once(settings):
    from apps.trading.tasks import _open_trend_trade, _manage_trend_trade
    config = _live_config("live-a", settings)
    config.strategy_mode = "breakout_1h"
    config.save()
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    state = SimpleNamespace(initial_stop=lambda side: 97.3, entry_high=101, entry_low=90, close=102, atr=2, volume=20.0, volume_mean=10.0)
    client = FakeLiveClient()
    with patch("apps.trading.tasks.executable_entry_price", return_value=102.2), patch("apps.trading.tasks.broadcast_user_update"):
        _with_live(client, lambda: _open_trend_trade(config, SPEC_1H, "LONG", state, 102.2))
        trade = Trade.objects.get(user=config.user)
        assert not trade.is_paper and len(client.algo) == 1 and client.algo[0][0] == "STOP_MARKET"
        assert trade.stop_loss == Decimal("94.3") and trade.take_profit_1 == Decimal("105.55")
        config.live_mode_requested = False
        service = _with_live(client, lambda: [_manage_trend_trade(config,trade,106) for _ in range(2)])
        trade.refresh_from_db()
        assert service.moved_stops == [Decimal("102.6069")]
        assert trade.profit_lock_moved and trade.remaining_quantity == trade.quantity


@pytest.mark.django_db
def test_a_failed_live_stop_replacement_restores_initial_stop(settings):
    from apps.trading.services.trend_live_service import reconcile_live_trend_trade
    config = _live_config("live-a-restore", settings)
    client = FakeLiveClient(position=Decimal("1"))
    client.get_open_algo_orders = lambda symbol: []
    service = FakeLiveService(config, client)
    trade = Trade.objects.create(user=config.user, symbol=config.symbol, side="LONG", entry_price=100,
                                 quantity=1, remaining_quantity=1, stop_loss=97, initial_stop_loss=97,
                                 take_profit_1=102, take_profit_2=1000, take_profit_3=1000,
                                 setup_tags=[SPEC_1H.tag], is_paper=False)
    trade.refresh_from_db()
    with patch.object(service, "_move_stop_loss", side_effect=RuntimeError("order rejected")), pytest.raises(RuntimeError):
        reconcile_live_trend_trade(service, trade, 103, SPEC_1H)
    trade.refresh_from_db()
    assert not trade.profit_lock_moved and trade.stop_loss == 97
    assert len(client.algo) == 1 and client.algo[0][2] == Decimal("97")


@pytest.mark.django_db
def test_busy_account_entry_retries_without_consuming_bar():
    config = TradingBotConfig.objects.create(user=get_user_model().objects.create_user("busy-entry"),
                                            symbol="BTCUSDT", strategy_mode="donchian_4h", is_running=True)
    redis, store = _redis()
    redis.set = lambda *args, **kwargs: False
    _run(config, flat_then(102), fake_redis=redis)
    assert not store and not Trade.objects.filter(user=config.user).exists()
    _run(config, flat_then(102))
    assert Trade.objects.filter(user=config.user).count() == 1


def test_breakout_a_constant_risk_sizing_scales_and_caps_notional():
    # Base notional = 10 USDT margin x 10 leverage = 100 USDT -> 3.40 USDT stop risk, 150 USDT notional cap.
    # Wide stop: ref_stop 93.75 -> 1.6x stop at 90.0 (10% distance) -> notional scales down to 34 USDT.
    wide = strategy_plan(SPEC_1H, "LONG", 100.0, 100.0 - 10.0 / 1.6, 1_000, 1.0, 10, 10.0)
    assert wide.stop_loss == pytest.approx(90.0)
    assert wide.quantity == pytest.approx(0.34)
    assert wide.risk_amount == pytest.approx(3.40)

    # Median stop: 3.4% actual distance -> exact 100 USDT notional.
    median = strategy_plan(SPEC_1H, "LONG", 100.0, 100.0 - 3.4 / 1.6, 1_000, 1.0, 10, 10.0)
    assert median.quantity == pytest.approx(1.0)
    assert median.risk_amount == pytest.approx(3.40)

    # Tight stop: 1.6% raw distance is floored to 2.2% min_stop_pct -> still capped at 1.5x base notional = 150 USDT.
    tight = strategy_plan(SPEC_1H, "SHORT", 100.0, 100.0 + 1.0, 1_000, 1.0, 10, 10.0)
    assert tight.stop_loss == pytest.approx(102.2)
    assert tight.quantity == pytest.approx(1.50)
    assert tight.risk_amount == pytest.approx(3.30)

    # Small balance cap: balance=12 x10 = 120 USDT account max overrides the 150 USDT cap.
    low_bal = strategy_plan(SPEC_1H, "LONG", 100.0, 99.0, 12.0, 1.0, 10, 10.0)
    assert low_bal.quantity == pytest.approx(1.20)


@pytest.mark.django_db
def test_one_time_funding_covered_lock_offsets_adverse_funding_only():
    from datetime import timedelta
    from django.utils import timezone
    from apps.trading.services.trend_strategy_service import locked_stop, trade_adverse_funding_per_unit
    from apps.trading.tasks import _manage_trend_trade

    # Direct unit math: +0.05 USDT adverse funding per unit shifts LONG lock from 100.30 to 100.35, capped at +0.20%.
    assert locked_stop(SPEC_1H, "LONG", Decimal("100"), adverse_funding_per_unit=Decimal("0.05"),
                       reference_price=Decimal("102")) == Decimal("100.35")
    assert locked_stop(SPEC_1H, "LONG", Decimal("100"), adverse_funding_per_unit=Decimal("0.50"),
                       reference_price=Decimal("102")) == Decimal("100.50")
    assert locked_stop(SPEC_1H, "SHORT", Decimal("100"), adverse_funding_per_unit=Decimal("0.04"),
                       reference_price=Decimal("98")) == Decimal("99.66")
    # Guard: if mark is within 2 bps of the wanted stop, keep base 0.30% lock.
    assert locked_stop(SPEC_1H, "LONG", Decimal("100"), adverse_funding_per_unit=Decimal("0.08"),
                       reference_price=Decimal("100.39")) == Decimal("100.30")

    user = get_user_model().objects.create_user("fund-lock")
    config = TradingBotConfig.objects.create(user=user, symbol="ETHUSDT", strategy_mode="breakout_1h")
    trade = Trade.objects.create(
        user=user, symbol="ETHUSDT", side="LONG", entry_price=Decimal("100"),
        quantity=Decimal("1"), remaining_quantity=Decimal("1"),
        stop_loss=Decimal("97"), initial_stop_loss=Decimal("97"),
        take_profit_1=Decimal("101.625"), take_profit_2=Decimal("1000"), take_profit_3=Decimal("1000"),
        is_paper=True, setup_tags=[SPEC_1H.tag],
    )
    # Backdate across a UTC hour boundary so post-entry funding settlement is eligible.
    past = timezone.now() - timedelta(hours=9)
    Trade.objects.filter(pk=trade.pk).update(opened_at=past)
    trade.refresh_from_db()
    settle_ms = (int(past.timestamp() * 1000) // H1 + 1) * H1
    fake_client = SimpleNamespace(
        funding_history=lambda sym, s_ms, e_ms: [
            {"fundingTime": settle_ms, "fundingRate": "0.0006", "markPrice": "100.0"},
        ]
    )
    assert trade_adverse_funding_per_unit(fake_client, trade) == Decimal("0.06")
    with patch("apps.trading.tasks.BinanceService", return_value=fake_client), patch(
        "apps.trading.tasks.broadcast_user_update"
    ):
        _manage_trend_trade(config, trade, 102.0)
    trade.refresh_from_db()
    assert trade.profit_lock_moved and trade.stop_loss == Decimal("100.36")


@pytest.mark.django_db
def test_btc_4h_non_opposition_blocks_opposing_altcoin_but_allows_neutral_btc():
    user = get_user_model().objects.create_user("btc-filter")
    config = TradingBotConfig.objects.create(user=user, symbol="ETHUSDT", is_running=True, strategy_mode="breakout_1h")
    hours = [dict(c, timestamp=i * H1, close_timestamp=(i + 1) * H1 - 1) for i, c in enumerate(flat_then(102, count=120))]
    end = hours[-1]["close_timestamp"]
    five = [bar(k, 102, 101, 102, span=300_000) for k in (1438, 1439, 1440)]

    def align_4h(candles_4h):
        shift = end - candles_4h[-1]["close_timestamp"]
        return [dict(c, timestamp=c["timestamp"] + shift, close_timestamp=c["close_timestamp"] + shift) for c in candles_4h]

    eth_down = align_4h(_trend_4h("SHORT"))  # own trend against the breakout: not checked
    btc_down = align_4h(_trend_4h("SHORT"))
    btc_flat = align_4h([bar(i, 101, 99, 100) for i in range(260)])

    for btc_candles, expected_count in ((btc_down, 0), (btc_flat, 1)):
        client = SimpleNamespace(
            trading_klines=lambda sym, interval, limit, b=btc_candles: (
                b if (sym == "BTCUSDT" and interval == "4h")
                else {"4h": eth_down, "1h": hours, "5m": five}[interval]
            )
        )
        with (
            patch.dict("apps.trading.tasks.TREND_SPECS", {"breakout_1h": SPEC_1H}),
            patch("apps.trading.tasks.BinanceService", return_value=client),
            patch("apps.trading.tasks._trend_mark", return_value=102.1),
            patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, side, p: p),
            patch("apps.trading.tasks.redis_client", _redis()[0]),
            patch("apps.trading.tasks.broadcast_user_update"),
        ):
            process_trend_config(config, now_ms=end + 60_000)
        assert Trade.objects.filter(user=user).count() == expected_count


@pytest.mark.django_db
def test_streamed_1s_loop_arms_live_breakout_a_without_polling_rest_before_trigger(settings):
    settings.TRADING_FIXED_SYMBOLS = ("BTCUSDT",)
    config = _live_config("live-1s-arm", settings)
    config.strategy_mode = "breakout_1h"
    config.save()
    trade = Trade.objects.create(
        user=config.user, symbol="BTCUSDT", side="LONG", entry_price=Decimal("100"),
        quantity=Decimal("1"), remaining_quantity=Decimal("1"),
        stop_loss=Decimal("97"), initial_stop_loss=Decimal("97"),
        take_profit_1=Decimal("102"), take_profit_2=Decimal("1000"), take_profit_3=Decimal("1000"),
        is_paper=False, setup_tags=[SPEC_1H.tag], leverage=10,
    )
    opened = int(trade.opened_at.timestamp() * 1000)
    fake_redis, store = _redis()
    client = FakeLiveClient(position=Decimal("1"))

    with patch("apps.trading.tasks.redis_client", fake_redis), patch("apps.trading.tasks.broadcast_user_update"):
        # Below trigger: 1s loop must NOT instantiate live service or hit Binance REST.
        with patch("apps.trading.services.trend_live_service.management_service") as mgmt, patch(
            "apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 1000, "price": 101.5}
        ):
            update_streamed_paper_positions()
            assert not mgmt.called

        # At trigger: 1s loop moves exchange stop immediately and marks profit_lock_moved=True.
        with patch("apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 2000, "price": 102.2}):
            service = _with_live(client, update_streamed_paper_positions)
        trade.refresh_from_db()
        assert trade.profit_lock_moved and trade.stop_loss == Decimal("100.30")
        assert service.moved_stops == [Decimal("100.30")]

        # Subsequent 1s ticks after lock: skipped at query level, zero REST calls.
        with patch("apps.trading.services.trend_live_service.management_service") as mgmt2, patch(
            "apps.trading.tasks.latest_mark_quote", return_value={"event_ms": opened + 3000, "price": 103.0}
        ):
            update_streamed_paper_positions()
            assert not mgmt2.called


def test_breakout_a_arm_cap_limits_wide_trigger_distance_to_3_5_percent():
    from apps.trading.services.trend_strategy_service import protection_levels

    # Wide stop (D = 8%): uncapped 0.65 * 8% = 5.2% -> capped at 3.5%.
    stop_l, trig_l = protection_levels(SPEC_1H, "LONG", 100.0, 92.0)
    assert stop_l == pytest.approx(87.2)
    assert trig_l == pytest.approx(103.5)

    stop_s, trig_s = protection_levels(SPEC_1H, "SHORT", 100.0, 108.0)
    assert stop_s == pytest.approx(112.8)
    assert trig_s == pytest.approx(96.5)

    # Normal stop (D = 3%): 0.65 * 3% = 1.95% < 3.5% -> unchanged.
    _, trig_norm = protection_levels(SPEC_1H, "LONG", 100.0, 97.0)
    assert trig_norm == pytest.approx(101.95)

    # Very tight stop (D = 0.2%): 1.6 * 0.2% = 0.32% -> 2.2% stop floor applies; 0.65 * 0.2% -> 0.35% arm floor applies.
    stop_tight, trig_tight = protection_levels(SPEC_1H, "LONG", 100.0, 99.8)
    assert stop_tight == pytest.approx(97.8)
    assert trig_tight == pytest.approx(100.35)


@pytest.mark.django_db
def test_breakout_a_has_no_same_side_cap_only_max_open_positions():
    from apps.trading.services.trend_strategy_service import ChannelState
    from apps.trading.tasks import _open_trend_trade

    user = get_user_model().objects.create_user("no-same-side-cap")
    config = TradingBotConfig.objects.create(
        user=user, symbol="AVAXUSDT", strategy_mode="breakout_1h", max_open_positions=5,
    )
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"):
        Trade.objects.create(
            user=user, symbol=sym, side="LONG", entry_price=Decimal("100"),
            quantity=Decimal("1"), remaining_quantity=Decimal("1"),
            stop_loss=Decimal("97"), initial_stop_loss=Decimal("97"),
            take_profit_1=Decimal("102"), take_profit_2=Decimal("1000"), take_profit_3=Decimal("1000"),
            is_paper=True, setup_tags=[SPEC_1H.tag],
        )
    state = ChannelState(
        close=102.0, close_timestamp=1_700_000_000_000, atr=1.0,
        entry_high=101.0, entry_low=95.0, exit_high=101.0, exit_low=95.0, stop_atr=2.5,
    )
    with patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, sd, p: p), patch(
        "apps.trading.tasks.broadcast_user_update"
    ):
        # A 5th unprotected LONG opens.
        _open_trend_trade(config, SPEC_1H, "LONG", state, 102.0)
        assert Trade.objects.filter(user=user, symbol="AVAXUSDT", side="LONG").count() == 1

        # The account's max open positions (5) still blocks a 6th.
        config.symbol = "LINKUSDT"
        _open_trend_trade(config, SPEC_1H, "LONG", state, 102.0)
        assert Trade.objects.filter(user=user, symbol="LINKUSDT").count() == 0


@pytest.mark.django_db
def test_same_side_cap_blocks_the_fifth_unprotected_position_when_enabled():
    from apps.trading.services.trend_strategy_service import ChannelState
    from apps.trading.tasks import _open_trend_trade

    capped = replace(SPEC_1H, max_same_side_unprotected=4)
    user = get_user_model().objects.create_user("same-side-cap")
    config = TradingBotConfig.objects.create(
        user=user, symbol="AVAXUSDT", strategy_mode="breakout_1h", max_open_positions=5,
    )
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"):
        Trade.objects.create(
            user=user, symbol=sym, side="LONG", entry_price=Decimal("100"),
            quantity=Decimal("1"), remaining_quantity=Decimal("1"),
            stop_loss=Decimal("97"), initial_stop_loss=Decimal("97"),
            take_profit_1=Decimal("102"), take_profit_2=Decimal("1000"), take_profit_3=Decimal("1000"),
            is_paper=True, setup_tags=[SPEC_1H.tag],
        )
    state = ChannelState(
        close=102.0, close_timestamp=1_700_000_000_000, atr=1.0,
        entry_high=101.0, entry_low=95.0, exit_high=101.0, exit_low=95.0, stop_atr=2.5,
    )
    with patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, sd, p: p), patch(
        "apps.trading.tasks.broadcast_user_update"
    ):
        # 5th unprotected LONG is blocked.
        _open_trend_trade(config, capped, "LONG", state, 102.0)
        assert Trade.objects.filter(user=user, symbol="AVAXUSDT").count() == 0

        # Opposite side (SHORT) is still allowed into slot 5.
        _open_trend_trade(config, capped, "SHORT", state, 94.0)
        assert Trade.objects.filter(user=user, symbol="AVAXUSDT", side="SHORT").count() == 1
        Trade.objects.filter(user=user, symbol="AVAXUSDT").delete()

        # Once one existing LONG locks profit, a 5th LONG is allowed.
        Trade.objects.filter(user=user, symbol="BTCUSDT").update(profit_lock_moved=True)
        _open_trend_trade(config, capped, "LONG", state, 102.0)
        assert Trade.objects.filter(user=user, symbol="AVAXUSDT", side="LONG").count() == 1


def _volume_candles(count, last_volume):
    return [
        {"high": 101.0, "low": 99.0, "close": 100.0, "close_timestamp": i * 3_600_000 - 1,
         "volume": last_volume if i == count else 10.0}
        for i in range(1, count + 1)
    ]


def test_state_records_signal_volume_and_its_168_candle_mean():
    from apps.trading.services.trend_strategy_service import channel_states, volume_note

    state = channel_states(_volume_candles(300, 178.0), SPEC_1H)[-1]
    assert state.volume == 178.0
    assert state.volume_mean == pytest.approx((167 * 10 + 178) / 168)  # 11.0
    assert volume_note(state, "BCHUSDT", "1h") == "volume 178.00 BCH vs 168x1h average 11.00 BCH (16.18x)"
    short = channel_states(_volume_candles(100, 178.0), SPEC_1H)[-1]
    assert volume_note(short, "BCHUSDT", "1h") == "volume average unavailable"


@pytest.mark.django_db
def test_entry_stores_the_volume_in_its_reason():
    from apps.trading.services.trend_strategy_service import ChannelState
    from apps.trading.tasks import _open_trend_trade

    user = get_user_model().objects.create_user("volume-note")
    config = TradingBotConfig.objects.create(user=user, symbol="BCHUSDT", strategy_mode="breakout_1h")
    state = ChannelState(
        close=102.0, close_timestamp=1_700_000_000_000, atr=1.0, entry_high=101.0, entry_low=95.0,
        exit_high=101.0, exit_low=95.0, stop_atr=2.5, volume=500.0, volume_mean=1000.0,
    )
    with patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, sd, p: p), patch(
        "apps.trading.tasks.broadcast_user_update"
    ):
        _open_trend_trade(config, SPEC_1H, "LONG", state, 102.0)
    trade = Trade.objects.get(user=user)
    assert "volume 500.00 BCH vs 168x1h average 1,000.00 BCH (0.50x)" in trade.open_reason


@pytest.mark.django_db
@pytest.mark.parametrize(("volume", "expected"), [(14.9, 0), (15.2, 1), (0.0, 0)])
def test_breakout_needs_1_5x_average_volume_and_logs_the_skip(volume, expected):
    assert LIVE_SPEC_1H.min_volume_ratio == 1.5
    spec = dataclasses.replace(SPEC_1H, min_volume_ratio=1.5)
    user = get_user_model().objects.create_user("volume-filter")
    config = TradingBotConfig.objects.create(user=user, symbol="BCHUSDT", is_running=True, strategy_mode="breakout_1h")
    hours = [dict(c, timestamp=i * H1, close_timestamp=(i + 1) * H1 - 1, volume=10.0)
             for i, c in enumerate(flat_then(102, count=300))]
    hours[-1]["volume"] = volume
    end = hours[-1]["close_timestamp"]
    five = [bar(k, 102, 101, 102, span=300_000) for k in (3598, 3599)]
    flat_4h = [bar(i, 101, 99, 100) for i in range(75)]
    client = SimpleNamespace(trading_klines=lambda s, interval, limit: {"4h": flat_4h, "1h": hours, "5m": five}[interval])
    with (
        patch.dict("apps.trading.tasks.TREND_SPECS", {"breakout_1h": spec}),
        patch("apps.trading.tasks.BinanceService", return_value=client),
        patch("apps.trading.tasks._trend_mark", return_value=102.1),
        patch("apps.trading.tasks.executable_entry_price", side_effect=lambda s, side, p: p),
        patch("apps.trading.tasks.redis_client", _redis()[0]),
        patch("apps.trading.tasks.broadcast_user_update"),
    ):
        process_trend_config(config, now_ms=end + 60_000)
    assert Trade.objects.filter(user=user).count() == expected
    skips = BotLog.objects.filter(user=user, message__contains="minimum 1.5x")
    assert skips.count() == 1 - expected


def test_replay_applies_the_volume_filter():
    bars = [dict(c, timestamp=i * H1, close_timestamp=(i + 1) * H1 - 1, volume=10.0)
            for i, c in enumerate(flat_then(102, count=300))]
    bars.append(dict(bar(300, 103, 101, 102, span=H1), volume=10.0))
    five = [bar(k, 102, 101, 102, span=300_000) for k in range(301 * 12)]
    spec = dataclasses.replace(SPEC_1H, min_volume_ratio=1.5, exit_channel=72)
    for volume, count in ((14.9, 0), (15.2, 1)):
        bars[299]["volume"] = volume
        trades = simulate_trend(spec, bars, five, [], start_ms=0, balance=10_000, risk_percent=1, leverage=10, cost_bps=2)
        assert len(trades) == count
