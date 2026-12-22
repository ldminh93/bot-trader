from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.trading.models import Trade, TradingBotConfig
from apps.trading.services.trend_strategy_service import BREAKOUT_1H_MODE, SPECS

H1 = 3_600_000


def _fake_candles(count=100, price=100.0):
    return [
        {
            "timestamp": i * H1,
            "close_timestamp": (i + 1) * H1 - 1,
            "open": price,
            "high": price + 1.0,
            "low": price - 1.0,
            "close": price,
        }
        for i in range(count)
    ]


def _user_and_client():
    user = get_user_model().objects.create_user("manual-open@example.com", password="secure-pass")
    client = APIClient()
    client.force_authenticate(user)
    return user, client


@pytest.mark.django_db
def test_manual_open_creates_paper_trade_with_trend_atr_plan():
    user, client = _user_and_client()
    TradingBotConfig.objects.create(
        user=user, symbol="BTCUSDT", is_running=True, position_margin_usdt=Decimal("10"), leverage=10,
    )
    fake_client = SimpleNamespace(
        trading_klines=lambda sym, interval, limit: _fake_candles(100, 100.0),
        mark_price=lambda sym: Decimal("100.0"),
    )
    with patch("apps.trading.views.BinanceService", return_value=fake_client), patch(
        "apps.trading.views.executable_entry_price", side_effect=lambda s, side, p: p
    ):
        response = client.post("/api/bot/open-position", {"symbol": "BTCUSDT", "side": "LONG"}, format="json")

    assert response.status_code == 201
    trade = Trade.objects.get(symbol="BTCUSDT")
    assert trade.side == Trade.Side.LONG
    assert trade.is_paper is True
    assert trade.status == Trade.Status.OPEN
    assert trade.open_reason == "Manual entry"
    assert trade.setup_tags == [SPECS[BREAKOUT_1H_MODE].tag]
    # ATR = 2.0 -> reference stop = 100 - 2.5*2 = 95 -> 1.2x stop = 94.0
    assert trade.stop_loss == Decimal("94")
    assert trade.initial_stop_loss == trade.stop_loss


@pytest.mark.django_db
def test_manual_open_rejected_when_bot_not_running():
    user, client = _user_and_client()
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=False)

    response = client.post("/api/bot/open-position", {"symbol": "BTCUSDT", "side": "LONG"}, format="json")

    assert response.status_code == 400
    assert not Trade.objects.filter(symbol="BTCUSDT").exists()


@pytest.mark.django_db
def test_manual_open_rejected_when_position_already_open():
    user, client = _user_and_client()
    config = TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True)
    Trade.objects.create(
        user=user, symbol=config.symbol, side=Trade.Side.LONG, entry_price=Decimal("100"),
        quantity=Decimal("1"), remaining_quantity=Decimal("1"), leverage=10,
        stop_loss=Decimal("95"), initial_stop_loss=Decimal("95"),
        take_profit_1=Decimal("105"), take_profit_2=Decimal("110"), take_profit_3=Decimal("115"),
        open_reason="existing", is_paper=True,
    )

    response = client.post("/api/bot/open-position", {"symbol": "BTCUSDT", "side": "SHORT"}, format="json")

    assert response.status_code == 409
    assert Trade.objects.filter(symbol="BTCUSDT").count() == 1


@pytest.mark.django_db
def test_manual_open_rejected_for_invalid_side():
    user, client = _user_and_client()
    TradingBotConfig.objects.create(user=user, symbol="BTCUSDT", is_running=True)

    response = client.post("/api/bot/open-position", {"symbol": "BTCUSDT", "side": "UP"}, format="json")

    assert response.status_code == 400
    assert not Trade.objects.filter(symbol="BTCUSDT").exists()


@pytest.mark.django_db
def test_manual_open_places_live_trend_order(settings):
    settings.ENABLE_LIVE_TRADING = True
    user, client = _user_and_client()
    config = TradingBotConfig.objects.create(
        user=user, symbol="BTCUSDT", is_running=True, live_mode_requested=True,
        position_margin_usdt=Decimal("10"), leverage=10,
    )
    from apps.trading.tests.test_donchian_mode import FakeLiveClient, FakeLiveService

    live_client = FakeLiveClient()
    live_service = FakeLiveService(config, live_client)
    fake_public = SimpleNamespace(
        trading_klines=lambda sym, interval, limit: _fake_candles(100, 100.0),
        mark_price=lambda sym: Decimal("100.0"),
    )
    with patch("apps.trading.views.BinanceService", return_value=fake_public), patch(
        "apps.trading.views.executable_entry_price", side_effect=lambda s, side, p: p
    ), patch("apps.trading.services.trend_live_service.entry_service", return_value=live_service):
        response = client.post("/api/bot/open-position", {"symbol": "BTCUSDT", "side": "LONG"}, format="json")

    assert response.status_code == 201
    trade = Trade.objects.get(symbol="BTCUSDT")
    assert trade.is_paper is False
    assert trade.setup_tags == [SPECS[BREAKOUT_1H_MODE].tag]
    assert len(live_client.orders) == 1
    assert len(live_client.algo) == 1 and live_client.algo[0][0] == "STOP_MARKET"
