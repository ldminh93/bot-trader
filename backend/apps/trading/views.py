import logging
import re
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    BotLog,
    CoinCatalog,
    Trade,
    TradingBotConfig,
    UserBinanceCredential,
    UserDiscordAlertConfig,
)
from .serializers import (
    BotLogSerializer,
    CoinCatalogSerializer,
    CredentialSerializer,
    DiscordAlertConfigSerializer,
    TradeSerializer,
    TradingBotConfigSerializer,
)
from .services import trend_live_service
from .services.analytics_service import build_trade_analytics
from .services.binance_service import BinanceService
from .services.coin_mirror_service import mirror_admin_coins_to_regular_users
from .services.credential_service import decrypt_secret, encrypt_secret
from .services.discord_alert_service import send_discord_alert, send_trade_replay_export
from .services.health_service import build_live_sync_health
from .services.live_trading_service import ExistingExchangePosition, LiveTradingDisabled, LiveTradingService
from .services.market_feed_service import MarketDataUnavailable, executable_entry_price, latest_mark_quote, paper_exit_price
from .services.paper_trading_service import PaperTradingService
from .services.trend_strategy_service import (
    BREAKOUT_1H_MODE,
    MAX_BACKTEST_DAYS as MAX_TREND_BACKTEST_DAYS,
    SPECS as TREND_SPECS,
    TREND_KLINE_LIMIT,
    channel_states,
    closed_candles,
    run_trend_backtest,
    strategy_plan,
    trend_biases,
)

logger = logging.getLogger(__name__)


def create_bot_log(
    user,
    symbol: str,
    level: str,
    message: str,
    category: str = BotLog.Category.SYSTEM,
) -> BotLog:
    log = BotLog.objects.create(user=user, symbol=symbol, level=level, category=category, message=message)
    send_discord_alert(user, symbol, level, message)
    return log


def get_config(user, symbol: str | None = None) -> TradingBotConfig:
    requested = (symbol or "BTCUSDT").upper()
    config, _ = TradingBotConfig.objects.get_or_create(user=user, symbol=requested)
    return config


def require_existing_config(user, symbol: str | None) -> TradingBotConfig | None:
    """Like get_config, but never silently creates a row for an explicit symbol.

    Editing/starting/stopping a coin should only work on a coin the user already
    added via BotConfigView.post (which enforces the coin-catalog gate) — otherwise
    a PUT/start/stop with an arbitrary symbol would bypass that gate.
    """
    if not symbol:
        return get_config(user)
    return TradingBotConfig.objects.filter(user=user, symbol=str(symbol).strip().upper()).first()


class IsAdminOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view) -> bool:
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(request.user and request.user.is_staff)


class IsAdminForCoinMembership(permissions.BasePermission):
    """A regular user's coin list is mirrored from admins (coin_mirror_service)
    and must not drift from it, so only GET (view) and PUT (edit strategy) are
    open to any authenticated user — POST (add) and DELETE (remove), which
    change which coins exist, are admin-only."""

    def has_permission(self, request, view) -> bool:
        if request.method in ("POST", "DELETE"):
            return bool(request.user and request.user.is_staff)
        return True


class CoinCatalogView(APIView):
    permission_classes = [IsAdminOrReadOnly]

    def get(self, request):
        catalog = CoinCatalog.objects.all()
        return Response(CoinCatalogSerializer(catalog, many=True).data)

    def post(self, request):
        serializer = CoinCatalogSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        symbol = serializer.validated_data["symbol"]
        entry, created = CoinCatalog.objects.get_or_create(
            symbol=symbol, defaults={"added_by": request.user}
        )
        return Response(
            CoinCatalogSerializer(entry).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def delete(self, request):
        symbol = str(request.query_params.get("symbol") or request.data.get("symbol") or "").strip().upper()
        entry = CoinCatalog.objects.filter(symbol=symbol).first()
        if not entry:
            return Response({"detail": "Symbol not found in catalog."}, status=status.HTTP_404_NOT_FOUND)
        entry.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class BotConfigView(APIView):
    permission_classes = [IsAdminForCoinMembership]

    def get(self, request):
        symbol = request.query_params.get("symbol")
        if symbol:
            return Response(TradingBotConfigSerializer(get_config(request.user, symbol)).data)
        configs = TradingBotConfig.objects.filter(user=request.user).order_by("symbol")
        return Response(TradingBotConfigSerializer(configs, many=True).data)

    def post(self, request):
        symbol = str(request.data.get("symbol", "")).strip().upper()
        symbol_serializer = TradingBotConfigSerializer(data={"symbol": symbol})
        symbol_serializer.is_valid(raise_exception=True)
        symbol = symbol_serializer.validated_data["symbol"]

        existing = TradingBotConfig.objects.filter(user=request.user, symbol=symbol).first()
        if existing:
            return Response(TradingBotConfigSerializer(existing).data)

        if not CoinCatalog.objects.filter(symbol=symbol).exists():
            return Response(
                {"detail": f"{symbol} is not in the coin catalog yet. Ask an admin to add it."},
                status=status.HTTP_403_FORBIDDEN,
            )

        source_symbol = str(request.data.get("copy_from_symbol", "")).strip().upper()
        source = TradingBotConfig.objects.filter(
            user=request.user,
            symbol=source_symbol,
        ).first()
        defaults = {}
        if source:
            copy_fields = (
                "strategy_mode",
                "margin_type",
                "risk_per_trade_percent",
                "daily_loss_limit_enabled",
                "max_daily_loss_percent",
                "max_open_positions",
                "enable_long",
                "enable_short",
                "paper_balance",
            )
            defaults = {field: getattr(source, field) for field in copy_fields}
        # ACCOUNT_WIDE_FIELDS (position margin, leverage, confidence leverage,
        # auto-suppress tags/symbols, live mode, max open positions) are shared
        # account-wide, so a newly added coin always inherits the account's current
        # value for these — not the value on whichever coin was picked as
        # copy_from_symbol, and not this model's per-field default.
        defaults.update(TradingBotConfig.account_wide_defaults(request.user))
        account_live_mode = TradingBotConfig.objects.filter(
            user=request.user,
            live_mode_requested=True,
        ).exists()
        defaults["live_mode_requested"] = account_live_mode
        defaults["is_running"] = bool(request.data.get("start_scanning", False))
        config = TradingBotConfig.objects.create(
            user=request.user,
            symbol=symbol,
            **defaults,
        )
        create_bot_log(
            user=request.user,
            symbol=symbol,
            level=BotLog.Level.INFO,
            category=BotLog.Category.SCANNER,
            message="Coin added to scanner." if config.is_running else "Coin configuration added.",
        )
        if request.user.is_staff:
            mirror_admin_coins_to_regular_users()
        return Response(
            TradingBotConfigSerializer(config).data,
            status=status.HTTP_201_CREATED,
        )

    def put(self, request):
        config = require_existing_config(request.user, request.data.get("symbol"))
        if not config:
            return Response(
                {"detail": "Coin configuration not found. Add it first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        previous_values = {
            field: getattr(config, field) for field in TradingBotConfig.ACCOUNT_WIDE_FIELDS
        }
        serializer = TradingBotConfigSerializer(config, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        if serializer.validated_data.get("live_mode_requested") and not settings.ENABLE_LIVE_TRADING:
            return Response(
                {"detail": "Live trading is disabled by the server environment."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if serializer.validated_data.get("live_mode_requested") and not config.live_mode_requested:
            if not serializer.get_live_trading_available(config):
                return Response({"detail": serializer.get_live_trading_message(config)},
                                status=status.HTTP_400_BAD_REQUEST)
        saved_config = serializer.save()
        # ACCOUNT_WIDE_FIELDS are account-wide: changing any of them for one coin
        # is meant to apply to every scanner coin. But the settings UI always PUTs
        # the full config object (not just the edited field), so each key is
        # present on every save regardless of whether the user touched it — only
        # propagate fields whose value actually changed, or saving an unrelated
        # field on one coin would silently overwrite these account-wide settings
        # on every other coin.
        changed = {
            field: getattr(saved_config, field)
            for field in TradingBotConfig.ACCOUNT_WIDE_FIELDS
            if field in serializer.validated_data
            and getattr(saved_config, field) != previous_values[field]
        }
        if changed:
            TradingBotConfig.objects.filter(user=request.user).exclude(
                pk=saved_config.pk
            ).update(**changed)
        return Response(serializer.data)

    def delete(self, request):
        symbol = str(
            request.query_params.get("symbol") or request.data.get("symbol") or ""
        ).strip().upper()
        config = TradingBotConfig.objects.filter(user=request.user, symbol=symbol).first()
        if not config:
            return Response(
                {"detail": "Coin configuration not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        config.delete()
        create_bot_log(
            user=request.user,
            symbol=symbol,
            level=BotLog.Level.INFO,
            category=BotLog.Category.SCANNER,
            message="Coin removed from scanner.",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class BotConfigPauseAllView(APIView):
    def post(self, request):
        symbols = list(
            TradingBotConfig.objects.filter(user=request.user, is_running=True).values_list("symbol", flat=True)
        )
        TradingBotConfig.objects.filter(user=request.user, is_running=True).update(is_running=False)
        create_bot_log(
            request.user, "ALL", BotLog.Level.INFO, f"Paused all scanner coins ({len(symbols)}).",
            category=BotLog.Category.SCANNER,
        )
        return Response({"paused": symbols})


class BotConfigScanAllView(APIView):
    def post(self, request):
        configs = TradingBotConfig.objects.filter(user=request.user, is_running=False)
        if settings.TRADING_FIXED_SYMBOLS:
            configs = configs.filter(symbol__in=settings.TRADING_FIXED_SYMBOLS)
        symbols = list(configs.values_list("symbol", flat=True))
        configs.update(is_running=True)
        create_bot_log(
            request.user, "ALL", BotLog.Level.INFO, f"Started scanning all coins ({len(symbols)}).",
            category=BotLog.Category.SCANNER,
        )
        return Response({"started": symbols})


class BotConfigRemoveAllView(APIView):
    permission_classes = [permissions.IsAdminUser]

    def post(self, request):
        removed = []
        skipped = []
        for config in TradingBotConfig.objects.filter(user=request.user):
            has_open_position = Trade.objects.filter(
                user=request.user, symbol=config.symbol, status=Trade.Status.OPEN
            ).exists()
            if has_open_position:
                skipped.append(config.symbol)
                continue
            symbol = config.symbol
            config.delete()
            removed.append(symbol)
        create_bot_log(
            request.user,
            "ALL",
            BotLog.Level.WARNING,
            f"Removed all scanner coins ({len(removed)}). Kept {len(skipped)} with open positions.",
            category=BotLog.Category.SCANNER,
        )
        return Response({"removed": removed, "skipped": skipped})


class BotStartView(APIView):
    def post(self, request):
        config = require_existing_config(request.user, request.data.get("symbol"))
        if not config:
            return Response(
                {"detail": "Coin configuration not found. Add it first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if settings.TRADING_FIXED_SYMBOLS and config.symbol not in settings.TRADING_FIXED_SYMBOLS:
            return Response(
                {"detail": "This symbol is outside the fixed trading universe."},
                status=status.HTTP_409_CONFLICT,
            )
        config.is_running = True
        config.save(update_fields=["is_running", "updated_at"])
        create_bot_log(request.user, config.symbol, BotLog.Level.INFO, "Bot started.")
        return Response(TradingBotConfigSerializer(config).data)


class BotStopView(APIView):
    def post(self, request):
        config = require_existing_config(request.user, request.data.get("symbol"))
        if not config:
            return Response(
                {"detail": "Coin configuration not found. Add it first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        config.is_running = False
        config.save(update_fields=["is_running", "updated_at"])
        create_bot_log(request.user, config.symbol, BotLog.Level.INFO, "Bot stopped.")
        return Response(TradingBotConfigSerializer(config).data)


class BotClosePositionView(APIView):
    def post(self, request):
        config = get_config(request.user, request.data.get("symbol"))
        with _position_lock(config) as acquired:
            if not acquired:
                return _position_busy()
            return self.close_position(request, config)

    def close_position(self, request, config):
        trade = Trade.objects.filter(
            user=request.user,
            symbol=config.symbol,
            status=Trade.Status.OPEN,
        ).first()
        if not trade:
            return Response({"detail": "No open position found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            price = _dashboard_exit_price(trade, config)
        except MarketDataUnavailable as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if trade.is_paper:
            PaperTradingService.close_trade(
                trade,
                Decimal(str(price)),
                "Position closed from dashboard",
            )
        else:
            credential = getattr(config.user, "binance_credential", None)
            service = LiveTradingService(credential, config)
            if service.client.position_amount(config.symbol) > 0:
                service.close_trade(
                    trade,
                    Decimal(str(price)),
                    "Position closed from dashboard",
                )
            else:
                service.client.cancel_all_algo_orders(config.symbol)
                PaperTradingService.close_trade(
                    trade,
                    Decimal(str(price)),
                    "Position synced closed from dashboard",
                )
        create_bot_log(
            user=request.user,
            symbol=config.symbol,
            level=BotLog.Level.WARNING,
            category=BotLog.Category.TRADE,
            message="Position close requested from dashboard.",
        )
        return Response(TradeSerializer(trade).data)


def _position_lock(config):
    if not settings.TRADING_FIXED_SYMBOLS:
        return nullcontext(True)
    from .tasks import bot_config_lock
    return bot_config_lock(config)


def _position_busy():
    return Response(
        {"detail": "The bot is updating this position. Retry in a moment."},
        status=status.HTTP_409_CONFLICT,
    )


def _dashboard_exit_price(trade, config):
    mark = latest_mark_quote(trade.symbol) if trade.symbol in settings.TRADING_FIXED_SYMBOLS else None
    if mark:
        return paper_exit_price(trade.symbol, trade.side, mark["price"]) if trade.is_paper else mark["price"]
    # A manual close can use one real REST quote if streaming is interrupted.
    try:
        price = BinanceService().mark_price(config.symbol)
        if price.is_finite() and price > 0:
            return price
    except Exception as exc:
        raise MarketDataUnavailable(f"{config.symbol} Binance mark price is unavailable.") from exc
    raise MarketDataUnavailable(f"{config.symbol} Binance mark price is unavailable.")


class BotManualOpenView(APIView):
    def post(self, request):
        side = str(request.data.get("side", "")).strip().upper()
        if side not in (Trade.Side.LONG, Trade.Side.SHORT):
            return Response({"detail": "side must be LONG or SHORT."}, status=status.HTTP_400_BAD_REQUEST)

        fixed_symbols = settings.TRADING_FIXED_SYMBOLS
        symbol = str(request.data.get("symbol") or "BTCUSDT").strip().upper()
        if fixed_symbols and symbol not in fixed_symbols:
            return Response(
                {"detail": "This symbol is outside the fixed trading universe."},
                status=status.HTTP_409_CONFLICT,
            )
        config = get_config(request.user, symbol)
        with _position_lock(config) as acquired:
            if not acquired:
                return _position_busy()
            config.refresh_from_db(fields=["is_running"])
            return self.open_position(request, config, side, fixed_symbols)

    def open_position(self, request, config, side, fixed_symbols):
        if not config.is_running:
            return Response(
                {"detail": "Start the bot for this symbol first — an unstarted config won't manage a position after it opens."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if Trade.objects.filter(user=request.user, symbol=config.symbol, status=Trade.Status.OPEN).exists():
            return Response({"detail": "A position is already open for this symbol."}, status=status.HTTP_409_CONFLICT)
        open_count = Trade.objects.filter(user=request.user, status=Trade.Status.OPEN).count()
        if open_count >= config.max_open_positions:
            return Response(
                {"detail": f"Maximum open positions reached ({open_count}/{config.max_open_positions})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        spec = TREND_SPECS.get(config.strategy_mode) or TREND_SPECS[BREAKOUT_1H_MODE]
        client = BinanceService()
        try:
            candles = closed_candles(client.trading_klines(config.symbol, spec.interval, spec.kline_limit))
            state = channel_states(candles, spec)[-1] if candles else None
            if state is None:
                raise MarketDataUnavailable(f"Insufficient {spec.interval} candles for {config.symbol}.")
            mark_quote = latest_mark_quote(config.symbol) if config.symbol in fixed_symbols else None
            mark = float(mark_quote["price"]) if mark_quote else float(client.mark_price(config.symbol))
            if mark <= 0:
                raise MarketDataUnavailable("Binance market price is unavailable.")
            price = float(executable_entry_price(config.symbol, side, mark))
        except MarketDataUnavailable as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            return Response({"detail": f"Binance market data unavailable: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        use_live = trend_live_service.wants_live(config)
        live_service = None
        account_balance = float(config.paper_balance)
        if use_live:
            try:
                live_service = trend_live_service.entry_service(config)
            except LiveTradingDisabled as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            existing_quantity = live_service.client.position_amount(config.symbol)
            if existing_quantity > 0:
                return Response(
                    {"detail": f"{config.symbol} already has an open Binance position ({existing_quantity})."},
                    status=status.HTTP_409_CONFLICT,
                )
            account_balance = float(live_service.client.account_balance())

        position_margin = float(config.position_margin_usdt) if config.position_margin_usdt is not None else None
        if position_margin is not None and position_margin > account_balance:
            return Response(
                {"detail": f"Position margin {position_margin:.2f} USDT exceeds available balance {account_balance:.2f} USDT."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reference_stop = price - spec.stop_atr * state.atr if side == Trade.Side.LONG else price + spec.stop_atr * state.atr
        plan = strategy_plan(
            spec,
            side,
            price,
            reference_stop,
            account_balance,
            float(config.risk_per_trade_percent),
            int(config.leverage),
            position_margin,
        )
        if plan is None:
            return Response({"detail": "Could not compute a valid ATR stop plan for this entry."}, status=status.HTTP_400_BAD_REQUEST)

        if live_service is not None:
            try:
                trade = trend_live_service.open_live_trend_trade(
                    live_service,
                    side,
                    price,
                    plan,
                    spec,
                    "Manual entry",
                    reference_stop=reference_stop,
                )
            except ExistingExchangePosition as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
            except Exception as exc:
                return Response({"detail": f"Live entry failed: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        else:
            trade = PaperTradingService.open_trade(
                config.user,
                config,
                side,
                price,
                plan,
                "Manual entry",
                [spec.tag],
                leverage=config.leverage,
            )

        create_bot_log(
            request.user,
            config.symbol,
            BotLog.Level.INFO,
            f"{'Live' if use_live else 'Paper'} {side} opened manually from dashboard at {price:.6f} ({spec.label}).",
            category=BotLog.Category.TRADE,
        )
        return Response(TradeSerializer(trade).data, status=status.HTTP_201_CREATED)


class BotLiveSyncView(APIView):
    def get(self, request):
        return Response(build_live_sync_health(request.user))


class BotKillSwitchView(APIView):
    def post(self, request):
        configs = list(TradingBotConfig.objects.filter(user=request.user))
        TradingBotConfig.objects.filter(user=request.user).update(is_running=False)
        closed = []
        errors = []
        for trade in Trade.objects.filter(user=request.user, status=Trade.Status.OPEN):
            config = next((item for item in configs if item.symbol == trade.symbol), None) or get_config(request.user, trade.symbol)
            try:
                with _position_lock(config) as acquired:
                    if not acquired:
                        raise RuntimeError("The bot is updating this position. Retry the kill switch in a moment.")
                    trade.refresh_from_db()
                    if trade.status == Trade.Status.CLOSED:
                        closed.append(trade.symbol)
                        continue
                    price = Decimal(str(_dashboard_exit_price(trade, config)))
                    if trade.is_paper:
                        PaperTradingService.close_trade(trade, price, "Kill switch closed paper position")
                    else:
                        credential = getattr(request.user, "binance_credential", None)
                        config.live_mode_requested = True
                        service = LiveTradingService(credential, config)
                        if service.client.position_amount(trade.symbol) > 0:
                            service.close_trade(trade, price, "Kill switch closed live position")
                        else:
                            service.client.cancel_all_algo_orders(trade.symbol)
                            PaperTradingService.close_trade(trade, price, "Kill switch synced already-closed live position")
                closed.append(trade.symbol)
            except Exception as exc:
                errors.append({"symbol": trade.symbol, "detail": str(exc)})
                create_bot_log(
                    request.user, trade.symbol, BotLog.Level.ERROR, f"Kill switch failed to close position: {exc}",
                    category=BotLog.Category.TRADE,
                )
        create_bot_log(
            request.user,
            "ALL",
            BotLog.Level.WARNING,
            f"Kill switch executed. Stopped {len(configs)} bots and closed {len(closed)} open positions.",
            category=BotLog.Category.TRADE,
        )
        return Response({"stopped": len(configs), "closed": closed, "errors": errors})


class MarketSnapshotView(APIView):
    def get(self, request):
        symbol = request.query_params.get("symbol", "BTCUSDT").upper()
        config = get_config(request.user, symbol)
        spec = TREND_SPECS.get(config.strategy_mode) or TREND_SPECS[BREAKOUT_1H_MODE]
        client = BinanceService()
        try:
            raw_candles = client.fetch_klines(symbol, spec.interval, limit=spec.kline_limit, require_real=True)
            closed = closed_candles(raw_candles)
            state = channel_states(closed, spec)[-1] if closed else None
            bias_4h = None
            btc_bias_4h = None
            if spec.trend_filter and state is not None:
                c4 = closed_candles(client.fetch_klines(symbol, "4h", limit=TREND_KLINE_LIMIT, require_real=True))
                bias_4h = trend_biases(c4, [state.close_timestamp])[0]
            if spec.btc_non_opposition and state is not None:
                if symbol == "BTCUSDT" and spec.trend_filter:
                    btc_bias_4h = bias_4h
                else:
                    btc_c4 = closed_candles(client.fetch_klines("BTCUSDT", "4h", limit=TREND_KLINE_LIMIT, require_real=True))
                    btc_bias_4h = trend_biases(btc_c4, [state.close_timestamp])[0]
        except MarketDataUnavailable as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        mark_quote = latest_mark_quote(symbol) if symbol in settings.TRADING_FIXED_SYMBOLS else None
        price = float(mark_quote["price"]) if mark_quote else (float(raw_candles[-1]["close"]) if raw_candles else 0.0)
        funding_rate = float(mark_quote.get("funding_rate", 0.0)) if mark_quote else 0.0
        chart_candles = [
            {
                "timestamp": c["timestamp"],
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
                "volume": float(c.get("volume", 0.0)),
            }
            for c in raw_candles[-200:]
        ]
        return Response({
            "symbol": symbol,
            "timeframe": spec.interval,
            "strategy_mode": spec.mode,
            "strategy_label": spec.label,
            "price": str(price),
            "atr": str(state.atr) if state else None,
            "atr_ratio": round(state.atr_ratio, 3) if state else None,
            "entry_high": state.entry_high if state else None,
            "entry_low": state.entry_low if state else None,
            "exit_high": state.exit_high if state else None,
            "exit_low": state.exit_low if state else None,
            "entry_channel": spec.entry_channel,
            "exit_channel": spec.exit_channel,
            "bias_4h": bias_4h,
            "btc_bias_4h": btc_bias_4h,
            "funding_rate": str(funding_rate),
            "created_at": timezone.now().isoformat(),
            "candles": chart_candles,
        })


def resolve_target_user(request):
    """Resolve the user whose data should be returned: request.user, unless a
    staff caller passes ?user_id= to view another user's calendar/trades from
    the Users page. Returns (user, None) or (None, error_response)."""
    user_id = request.query_params.get("user_id")
    if not user_id:
        return request.user, None
    if not request.user.is_staff:
        return None, Response({"detail": "Not authorized."}, status=status.HTTP_403_FORBIDDEN)
    target_user = get_user_model().objects.filter(id=user_id).first()
    if not target_user:
        return None, Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)
    return target_user, None


class TradesView(APIView):
    DEFAULT_PAGE_SIZE = 25
    MAX_PAGE_SIZE = 200

    def get(self, request):
        target_user, error = resolve_target_user(request)
        if error:
            return error
        trades = Trade.objects.filter(user=target_user)
        symbol = request.query_params.get("symbol")
        if symbol:
            trades = trades.filter(symbol=symbol.upper())

        date_re = r"\d{4}-\d{2}-\d{2}"
        date = request.query_params.get("date")
        date_from = request.query_params.get("from")
        date_to = request.query_params.get("to")
        is_date_scoped = bool(date and re.fullmatch(date_re, date))
        is_range_scoped = bool(
            date_from and date_to and re.fullmatch(date_re, date_from) and re.fullmatch(date_re, date_to)
        )

        if is_date_scoped:
            # Bucket the same way the Calendar does: closed trades by their
            # close date (when their PnL actually landed), everything else by
            # open date. Using opened_at for every status here made the
            # Trades page disagree with the Calendar's daily counts.
            #
            # Filtering with gte/lt on the raw datetime (rather than __date,
            # which casts the column) lets Postgres actually use a plain
            # index on closed_at/opened_at — a cast on the column defeats a
            # btree index and forces a full scan.
            day_start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=dt_timezone.utc)
            day_end = day_start + timedelta(days=1)
            trades = trades.filter(
                Q(status=Trade.Status.CLOSED, closed_at__gte=day_start, closed_at__lt=day_end)
                | (~Q(status=Trade.Status.CLOSED) & Q(opened_at__gte=day_start, opened_at__lt=day_end))
            )
        elif is_range_scoped:
            # A range-scoped request (e.g. the Calendar page's currently-viewed
            # month) wants every trade relevant to that period, not just the
            # 200 most recent overall — the flat cap below silently dropped
            # older months' trades once an account had more than 200 total.
            # Bucket the same way the Calendar does: closed trades by their
            # close date (when their PnL actually landed), everything else by
            # open date.
            range_start = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=dt_timezone.utc)
            range_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=dt_timezone.utc) + timedelta(days=1)
            trades = trades.filter(
                Q(status=Trade.Status.CLOSED, closed_at__gte=range_start, closed_at__lt=range_end)
                | (~Q(status=Trade.Status.CLOSED) & Q(opened_at__gte=range_start, opened_at__lt=range_end))
            )

        page_param = request.query_params.get("page")
        if page_param is None:
            # Legacy shape (plain array) for callers that haven't opted into
            # pagination yet: date/range-scoped requests still get every
            # matching row, the fully unscoped "recent trades" request keeps
            # the historical 200-row cap.
            if is_date_scoped or is_range_scoped:
                return Response(TradeSerializer(trades, many=True).data)
            return Response(TradeSerializer(trades[:200], many=True).data)

        try:
            page = max(1, int(page_param))
        except ValueError:
            page = 1
        try:
            page_size = int(request.query_params.get("page_size", self.DEFAULT_PAGE_SIZE))
        except ValueError:
            page_size = self.DEFAULT_PAGE_SIZE
        page_size = max(1, min(page_size, self.MAX_PAGE_SIZE))

        count = trades.count()
        start = (page - 1) * page_size
        page_rows = trades[start : start + page_size]
        total_pages = (count + page_size - 1) // page_size if count else 1
        return Response(
            {
                "results": TradeSerializer(page_rows, many=True).data,
                "count": count,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
            }
        )


class TradeReplayExportView(APIView):
    def post(self, request):
        trade_id = request.data.get("trade_id")
        trade = Trade.objects.filter(user=request.user, id=trade_id).first()
        if not trade:
            return Response({"detail": "Trade not found."}, status=status.HTTP_404_NOT_FOUND)
        if trade.status != Trade.Status.CLOSED:
            return Response({"detail": "Only closed trades can be exported."}, status=status.HTTP_400_BAD_REQUEST)
        sent = send_trade_replay_export(trade, force=True)
        if not sent:
            return Response({"detail": "Discord webhook is not configured or export failed."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"message": "Trade replay exported to Discord."})


class TradeStatsView(APIView):
    def get(self, request):
        target_user, error = resolve_target_user(request)
        if error:
            return error
        mode = request.query_params.get("mode", "all")
        if mode not in {"all", "paper", "live"}:
            return Response({"detail": "Mode must be all, paper or live."}, status=status.HTTP_400_BAD_REQUEST)
        trades = Trade.objects.filter(user=target_user)
        if mode != "all":
            trades = trades.filter(is_paper=mode == "paper")
        symbol = request.query_params.get("symbol")
        if symbol:
            trades = trades.filter(symbol=symbol.strip().upper())
        closed = trades.filter(status=Trade.Status.CLOSED)
        totals = closed.aggregate(
            realized_pnl=Sum("realized_pnl"),
            trades=Count("id"),
            average_pnl_percent=Avg("pnl_percent"),
        )
        wins = closed.filter(realized_pnl__gt=0).count()
        total = totals["trades"] or 0
        daily = list(
            closed.annotate(day=TruncDate("closed_at"))
            .values("day")
            .annotate(pnl=Sum("realized_pnl"))
            .order_by("day")
        )
        open_pnl = (
            trades.filter(status=Trade.Status.OPEN).aggregate(
                value=Sum("unrealized_pnl")
            )["value"]
            or 0
        )
        # Drawdown from peak balance
        config = TradingBotConfig.objects.filter(user=target_user).first()
        starting_balance = float(config.paper_balance) if config else 10000.0
        current_balance = starting_balance + float(totals["realized_pnl"] or 0) + float(open_pnl)
        running = starting_balance
        peak_balance = running
        for day_item in daily:
            running += float(day_item["pnl"])
            if running > peak_balance:
                peak_balance = running
        peak_balance = max(peak_balance, current_balance)
        drawdown_pct = max(0.0, (peak_balance - current_balance) / peak_balance * 100) if peak_balance > 0 else 0.0
        return Response(
            {
                "realized_pnl": totals["realized_pnl"] or 0,
                "unrealized_pnl": open_pnl,
                "total_profit": (totals["realized_pnl"] or 0) + open_pnl,
                "trades": total,
                "win_rate": (wins / total * 100) if total else 0,
                "average_pnl_percent": totals["average_pnl_percent"] or 0,
                "current_balance": current_balance,
                "peak_balance": peak_balance,
                "drawdown_pct": drawdown_pct,
                "daily": daily,
                "analytics": build_trade_analytics(target_user, trades=trades),
                "block_reasons": [],
            }
        )


class UserPerformanceListView(APIView):
    permission_classes = [permissions.IsAdminUser]

    ORDERING_FIELDS = {"total_profit", "win_rate", "username"}

    def get(self, request):
        User = get_user_model()
        users = User.objects.annotate(
            total_trades=Count("trades", filter=Q(trades__status=Trade.Status.CLOSED)),
            wins=Count(
                "trades",
                filter=Q(trades__status=Trade.Status.CLOSED, trades__realized_pnl__gt=0),
            ),
            realized_pnl_sum=Sum("trades__realized_pnl", filter=Q(trades__status=Trade.Status.CLOSED)),
            unrealized_pnl_sum=Sum("trades__unrealized_pnl", filter=Q(trades__status=Trade.Status.OPEN)),
        )

        search = request.query_params.get("search", "").strip()
        if search:
            users = users.filter(Q(username__icontains=search) | Q(email__icontains=search))

        entries = []
        for user in users:
            total_trades = user.total_trades or 0
            win_rate = (user.wins / total_trades * 100) if total_trades else None
            total_profit = float(user.realized_pnl_sum or 0) + float(user.unrealized_pnl_sum or 0)
            entries.append(
                {
                    "id": user.id,
                    "username": user.username,
                    "email": user.email,
                    "is_active": user.is_active,
                    "total_trades": total_trades,
                    "win_rate": win_rate,
                    "total_profit": total_profit,
                }
            )

        self._sort(entries, request.query_params.get("ordering", "-total_profit"))
        return Response({"results": entries})

    def _sort(self, entries, ordering):
        reverse = ordering.startswith("-")
        field = ordering[1:] if reverse else ordering
        if field not in self.ORDERING_FIELDS:
            field, reverse = "total_profit", True

        # Stable sort by username first so ties on the primary field always
        # break by username ascending, independent of the primary direction.
        entries.sort(key=lambda entry: entry["username"])
        if field == "username":
            if reverse:
                entries.reverse()
        else:
            entries.sort(
                key=lambda entry: entry[field] if entry[field] is not None else float("-inf"),
                reverse=reverse,
            )


class BacktestView(APIView):
    def post(self, request):
        config = get_config(request.user, request.data.get("symbol"))
        strategy = request.data.get("strategy", config.strategy_mode or BREAKOUT_1H_MODE)
        if strategy not in TREND_SPECS:
            return Response(
                {"detail": f"Strategy must be one of: {', '.join(sorted(TREND_SPECS))}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            days = int(request.data.get("days", 365))
            cost_bps = float(Decimal(str(request.data.get("execution_cost_bps", 2))))
            requested_end = request.data.get("end_ms")
            end_time = int(requested_end) if requested_end is not None else None
            if not 30 <= days <= MAX_TREND_BACKTEST_DAYS or not 0 <= cost_bps <= 100:
                raise ValueError
            if end_time is not None and not 0 < end_time <= int(timezone.now().timestamp() * 1000):
                raise ValueError
        except (ValueError, TypeError, InvalidOperation):
            return Response(
                {"detail": f"Check days (30–{MAX_TREND_BACKTEST_DAYS}), historical end_ms and execution cost (0–100 bps)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = run_trend_backtest(config, strategy, days=days, end_time=end_time, execution_cost_bps=cost_bps)
        except MarketDataUnavailable as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(result)


class LogsView(APIView):
    def get(self, request):
        logs = BotLog.objects.filter(user=request.user)
        params = request.query_params
        # Filter in the DB so TRADE logs aren't pushed out of the newest-N
        # window by high-volume SCANNER/SYSTEM rows.
        category = params.get("category", "").upper()
        if category in BotLog.Category.values:
            logs = logs.filter(category=category)
        level = params.get("level", "").upper()
        if level in BotLog.Level.values:
            logs = logs.filter(level=level)
        if params.get("symbol"):
            logs = logs.filter(symbol=params["symbol"].upper())
        # ISO timestamps (the client sends its local day boundaries).
        start = parse_datetime(params.get("from", ""))
        if start:
            logs = logs.filter(created_at__gte=start if timezone.is_aware(start) else timezone.make_aware(start))
        end = parse_datetime(params.get("to", ""))
        if end:
            logs = logs.filter(created_at__lt=end if timezone.is_aware(end) else timezone.make_aware(end))
        if params.get("before_id", "").isdigit():
            logs = logs.filter(id__lt=int(params["before_id"]))
        try:
            limit = int(params.get("limit", 200))
        except ValueError:
            limit = 200
        limit = max(1, min(limit, 1000))
        return Response(BotLogSerializer(logs.order_by("-id")[:limit], many=True).data)


class DiscordAlertConfigView(APIView):
    def get(self, request):
        config, _ = UserDiscordAlertConfig.objects.get_or_create(user=request.user)
        return Response(DiscordAlertConfigSerializer(config).data)

    def put(self, request):
        config, _ = UserDiscordAlertConfig.objects.get_or_create(user=request.user)
        serializer = DiscordAlertConfigSerializer(config, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        webhook_url = serializer.validated_data.pop("webhook_url", None)
        saved = serializer.save()
        if webhook_url is not None:
            had_webhook = bool(saved.webhook_url_encrypted)
            saved.webhook_url_encrypted = encrypt_secret(webhook_url.strip()) if webhook_url.strip() else ""
            update_fields = ["webhook_url_encrypted", "updated_at"]
            # Auto-enable alerts when a webhook URL is configured for the first time
            if not had_webhook and saved.webhook_url_encrypted and not saved.is_enabled:
                saved.is_enabled = True
                update_fields.append("is_enabled")
            saved.save(update_fields=update_fields)
        return Response(DiscordAlertConfigSerializer(saved).data)

    def post(self, request):
        config, _ = UserDiscordAlertConfig.objects.get_or_create(user=request.user)
        if not config.webhook_url_encrypted:
            return Response({"detail": "Discord webhook is not configured."}, status=status.HTTP_400_BAD_REQUEST)
        send_discord_alert(request.user, "SYSTEM", BotLog.Level.INFO, "Discord alert test from Bot Trader.", force=True)
        return Response({"message": "Discord test alert sent."})


class CredentialView(APIView):
    def post(self, request):
        serializer = CredentialSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        credential, _ = UserBinanceCredential.objects.update_or_create(
            user=request.user,
            defaults={
                "api_key": data["api_key"],
                "api_secret_encrypted": encrypt_secret(data["api_secret"]),
                "is_active": data["is_active"],
            },
        )
        return Response(
            {
                "id": credential.id,
                "api_key_masked": f"{credential.api_key[:4]}...{credential.api_key[-4:]}",
                "is_active": credential.is_active,
            },
            status=status.HTTP_201_CREATED,
        )


class ConnectionTestView(APIView):
    def get(self, request):
        credential = UserBinanceCredential.objects.filter(user=request.user, is_active=True).first()
        if not credential:
            return Response({"connected": False, "message": "No active credential"}, status=404)
        try:
            secret = decrypt_secret(credential.api_secret_encrypted)
        except ValueError:
            return Response(
                {
                    "connected": False,
                    "message": (
                        "Stored Binance credential was encrypted with a different key. "
                        "Save the API key and secret again."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        service = BinanceService(credential.api_key, secret)
        return Response(service.test_connection())


class BinanceBalanceView(APIView):
    def get(self, request):
        credential = UserBinanceCredential.objects.filter(user=request.user, is_active=True).first()
        if not credential:
            return Response({"detail": "No active Binance credential"}, status=status.HTTP_404_NOT_FOUND)
        try:
            secret = decrypt_secret(credential.api_secret_encrypted)
        except ValueError:
            return Response(
                {
                    "detail": (
                        "Stored Binance credential was encrypted with a different key. "
                        "Save the API key and secret again."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        service = BinanceService(credential.api_key, secret)
        try:
            balance = service.account_balance()
        except Exception:
            return Response(
                {"detail": "Could not fetch balance from Binance."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response({"balance": balance})


class SystemStatusView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response(
            {
                "status": "ok",
                "paper_trading": True,
                "live_trading_enabled": settings.ENABLE_LIVE_TRADING,
                "binance_testnet": settings.BINANCE_TESTNET,
            }
        )
