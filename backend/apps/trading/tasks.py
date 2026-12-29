import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal

from celery import shared_task
from django.conf import settings
from django.db import connections
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone
from redis import Redis

from .models import BotLog, Trade, TradingBotConfig
from .serializers import BotLogSerializer, TradeSerializer
from .services import trend_live_service
from .services.binance_service import BinanceService
from .services.discord_alert_service import send_discord_alert
from .services.live_trading_service import ExistingExchangePosition
from .services.market_feed_service import (
    MarketDataUnavailable,
    executable_entry_price,
    latest_mark_quote,
    paper_exit_price,
)
from .services.paper_trading_service import PaperTradingService
from .services.trend_strategy_service import (
    SPECS as TREND_SPECS,
    TREND_KLINE_LIMIT,
    TREND_TAGS,
    btc_opposes,
    channel_states,
    closed_candles,
    confirms_breakout,
    entry_side as trend_entry_side,
    locked_stop,
    spec_for_trade,
    stop_hit as trend_stop_hit,
    strategy_plan,
    target_hit as trend_target_hit,
    trade_adverse_funding_per_unit,
    trend_biases,
    low_volume,
    volume_note,
)
from .services.websocket_service import broadcast_user_update

logger = logging.getLogger(__name__)
redis_client = Redis.from_url(settings.REDIS_URL)

MAX_CONCURRENT_BOT_CYCLES = 10
SPEC_KEY_TTL = 3 * 24 * 3600


def create_log(
    config: TradingBotConfig,
    level: str,
    message: str,
    category: str = BotLog.Category.SYSTEM,
) -> BotLog:
    log = BotLog.objects.create(
        user=config.user,
        symbol=config.symbol,
        level=level,
        category=category,
        message=message,
    )
    broadcast_user_update(config.user_id, "log", BotLogSerializer(log).data)
    send_discord_alert(config.user, config.symbol, level, message)
    return log


def daily_loss_reached(config: TradingBotConfig) -> bool:
    if not config.daily_loss_limit_enabled or config.max_daily_loss_percent <= 0:
        return False
    today = timezone.now().date()
    is_paper = not (config.live_mode_requested and settings.ENABLE_LIVE_TRADING)
    realized = (
        Trade.objects.filter(
            user=config.user,
            is_paper=is_paper,
            closed_at__date=today,
            status=Trade.Status.CLOSED,
        ).aggregate(total=Sum("realized_pnl"))["total"]
        or Decimal("0")
    )
    limit = config.paper_balance * config.max_daily_loss_percent / Decimal("100")
    return realized <= -limit


@contextmanager
def bot_config_lock(config: TradingBotConfig, *, entry=False):
    lock_key = f"trading:entry:{config.user_id}" if entry else f"trading:cycle:{config.pk}"
    lock_token = uuid.uuid4().hex
    if not redis_client.set(lock_key, lock_token, nx=True, ex=180 if entry else 60):
        yield False
        return
    try:
        yield True
    finally:
        redis_client.eval(
            """
            if redis.call("get", KEYS[1]) == ARGV[1] then
                return redis.call("del", KEYS[1])
            end
            return 0
            """,
            1,
            lock_key,
            lock_token,
        )


def _run_bot_cycle(config: TradingBotConfig, handler=None) -> None:
    with bot_config_lock(config) as acquired:
        if not acquired:
            return
        try:
            (handler or _run_trend_cycle)(config)
        except Exception as exc:
            logger.exception("Bot cycle failed for config %s", config.pk)
            try:
                create_log(config, BotLog.Level.ERROR, f"Bot cycle failed: {exc}")
            except Exception:
                logger.exception("Failed to record bot-cycle failure log for config %s", config.pk)


def _trend_mark(config: TradingBotConfig) -> float | None:
    if config.symbol in settings.TRADING_FIXED_SYMBOLS:
        mark = latest_mark_quote(config.symbol)
        return float(mark["price"]) if mark else None
    candles = BinanceService().fetch_klines(config.symbol, "1m", 1, require_real=True)
    return float(candles[-1]["close"]) if candles else None


def _trend_exit_price(config: TradingBotConfig, side: str, mark: float) -> float:
    if config.symbol in settings.TRADING_FIXED_SYMBOLS:
        return float(paper_exit_price(config.symbol, side, mark))
    return mark


def _close_trend_trade(config: TradingBotConfig, trade: Trade, mark: float, reason: str) -> None:
    if trade.is_paper:
        PaperTradingService.close_trade(trade, Decimal(str(_trend_exit_price(config, trade.side, mark))), reason)
    else:
        service = trend_live_service.management_service(config)
        trend_live_service.close_live_trend_trade(service, trade, Decimal(str(mark)), reason)
    _log_trend_close(config, trade, reason)


def _log_trend_close(config: TradingBotConfig, trade: Trade, reason: str) -> None:
    create_log(
        config, BotLog.Level.INFO,
        f"{'Paper' if trade.is_paper else 'Live'} {trade.side} closed at {trade.exit_price} ({reason}). "
        f"Net PnL {trade.realized_pnl:+.4f} USDT.",
        category=BotLog.Category.TRADE,
    )
    broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)


def _manage_live_trend_trade(config: TradingBotConfig, trade: Trade, mark: float) -> bool:
    """Reconcile a live trend trade; its stop and partial rest on Binance. True if closed."""
    spec = spec_for_trade(trade)
    service = trend_live_service.management_service(config)
    result = trend_live_service.reconcile_live_trend_trade(service, trade, mark, spec)
    if result == "closed":
        _log_trend_close(config, trade, trade.close_reason)
        return True
    if result == "locked":
        create_log(config, BotLog.Level.INFO, f"Live {trade.side} moved exchange stop to {trade.stop_loss}.",
                   category=BotLog.Category.TRADE)
    if result == "partial":
        create_log(
            config, BotLog.Level.INFO,
            f"Live {trade.side} took {spec.partial_fraction:.0%} at {trade.take_profit_1} (+{spec.partial_r:g}R); "
            f"exchange stop moved to entry {trade.entry_price}.",
            category=BotLog.Category.TRADE,
        )
    broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)
    return False


def _manage_trend_trade(config: TradingBotConfig, trade: Trade, mark: float) -> bool:
    """Apply the fixed stop and the one-time profit lock or legacy partial. True if closed."""
    if not trade.is_paper:
        return _manage_live_trend_trade(config, trade, mark)
    spec = spec_for_trade(trade)
    if spec is None:
        return False
    if trend_stop_hit(trade.side, mark, float(trade.stop_loss)):
        reason = "Profit lock" if trade.profit_lock_moved else "Breakeven stop" if trade.tp1_hit else "Stop loss"
        _close_trend_trade(config, trade, mark, reason)
        return True
    if spec.arm_r and not trade.profit_lock_moved and trend_target_hit(trade.side, mark, float(trade.take_profit_1)):
        adverse_funding = (
            trade_adverse_funding_per_unit(BinanceService(), trade)
            if getattr(spec, "funding_lock_cap_pct", 0)
            else Decimal("0")
        )
        trade.stop_loss = locked_stop(
            spec,
            trade.side,
            trade.entry_price,
            adverse_funding_per_unit=adverse_funding,
            reference_price=mark,
        )
        trade.profit_lock_moved = True
        trade.save(update_fields=["profit_lock_moved", "stop_loss"])
        create_log(config, BotLog.Level.INFO, f"Paper {trade.side} moved stop to {trade.stop_loss}.",
                   category=BotLog.Category.TRADE)
        broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)
    if spec.partial_r and not trade.tp1_hit and trend_target_hit(trade.side, mark, float(trade.take_profit_1)):
        price = Decimal(str(_trend_exit_price(config, trade.side, mark)))
        PaperTradingService._partial_close(trade, price, Decimal(str(spec.partial_fraction)))
        trade.tp1_hit = True
        trade.breakeven_moved = True
        trade.stop_loss = trade.entry_price
        PaperTradingService.refresh_unrealized_pnl(trade, mark)
        trade.save()
        create_log(
            config, BotLog.Level.INFO,
            f"Paper {trade.side} took {spec.partial_fraction:.0%} at {price} (+{spec.partial_r:g}R); "
            f"stop moved to entry {trade.entry_price}.",
            category=BotLog.Category.TRADE,
        )
        broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)
        return False
    PaperTradingService.refresh_unrealized_pnl(trade, mark)
    return False


def _open_trend_trade(config: TradingBotConfig, spec, side: str, state, mark: float) -> None:
    live = trend_live_service.wants_live(config)
    if (side == "LONG" and not config.enable_long) or (side == "SHORT" and not config.enable_short):
        return
    if daily_loss_reached(config):
        create_log(config, BotLog.Level.WARNING, "Daily loss limit reached. New entries are blocked.")
        return
    open_trades = Trade.objects.filter(user=config.user, status=Trade.Status.OPEN)
    open_count = open_trades.count()
    if open_count >= config.max_open_positions:
        create_log(
            config, BotLog.Level.INFO,
            f"Maximum open positions reached ({open_count}/{config.max_open_positions}).",
        )
        return
    max_same_side = getattr(spec, "max_same_side_unprotected", 0)
    if max_same_side > 0:
        same_side_at_risk = open_trades.filter(
            side=side, profit_lock_moved=False, breakeven_moved=False,
        ).count()
        if same_side_at_risk >= max_same_side:
            create_log(
                config, BotLog.Level.INFO,
                f"Maximum unprotected {side} positions reached ({same_side_at_risk}/{max_same_side}).",
            )
            return
    price = float(executable_entry_price(config.symbol, side, mark))
    stop = state.initial_stop(side)
    service = None
    balance = float(config.paper_balance)
    if live:
        try:
            service = trend_live_service.entry_service(config)
        except trend_live_service.LiveTradingDisabled as exc:
            create_log(config, BotLog.Level.WARNING, f"{spec.label} live {side} skipped: {exc}.")
            return
        balance = float(service.client.account_balance())
    plan = strategy_plan(
        spec, side, price, stop, balance, float(config.risk_per_trade_percent),
        int(config.leverage),
        float(config.position_margin_usdt) if config.position_margin_usdt else None,
    )
    if plan is None:
        create_log(config, BotLog.Level.INFO, f"{spec.label} {side} skipped: price already beyond the stop.")
        return
    channel = state.entry_high if side == "LONG" else state.entry_low
    reason = (
        f"{spec.label} {side}: {spec.interval} close {state.close:.6f} broke the {spec.entry_channel}-candle "
        f"{'high' if side == 'LONG' else 'low'} {channel:.6f}; reference {spec.stop_atr:g} ATR ({state.atr:.6f}); "
        f"{volume_note(state, config.symbol, spec.interval)}"
    )
    if service is not None:
        try:
            trade = trend_live_service.open_live_trend_trade(service, side, price, plan, spec, reason, reference_stop=stop)
        except (ExistingExchangePosition, ValueError) as exc:
            create_log(config, BotLog.Level.INFO, f"{spec.label} live {side} skipped: {exc}")
            return
        price = float(trade.entry_price)
    else:
        trade = PaperTradingService.open_trade(
            config.user, config, side, price, plan, reason, [spec.tag], int(config.leverage),
        )
    target_note = (
        f"take {spec.partial_fraction:.0%} at {plan.take_profit_1:.6f} (+{spec.partial_r:g}R) then stop to entry"
        if spec.partial_r else "no take profit"
    )
    if spec.arm_r:
        target_note = f"move stop at {trade.take_profit_1} to lock {spec.lock_pct}% before costs, no partial"
    create_log(
        config, BotLog.Level.INFO,
        f"{'Live' if service is not None else 'Paper'} {side} opened at {price:.6f} ({spec.label}), stop {trade.stop_loss:.6f}, risk {abs(trade.entry_price-trade.stop_loss)*trade.quantity:.2f} USDT, "
        f"{target_note}; exit on the {spec.exit_channel}-candle channel.",
        category=BotLog.Category.TRADE,
    )
    broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)


def process_trend_config(config: TradingBotConfig, now_ms: int | None = None) -> None:
    """One bot cycle for a channel-breakout mode (see trend_strategy_service).

    An open trend trade is managed by the rules of the mode that opened it, also
    after the config was switched to another mode; new entries only come from
    the config's current mode.
    """
    open_trade = Trade.objects.filter(user=config.user, symbol=config.symbol, status=Trade.Status.OPEN).first()
    if open_trade is not None and spec_for_trade(open_trade) is None:
        return
    spec = spec_for_trade(open_trade) if open_trade is not None else TREND_SPECS.get(config.strategy_mode)
    if spec is None:
        return
    mark = _trend_mark(config)
    if mark is None:
        return
    if open_trade is not None and _manage_trend_trade(config, open_trade, mark):
        open_trade = None

    client = BinanceService()
    candles = closed_candles(client.trading_klines(config.symbol, spec.interval, spec.kline_limit))
    states = channel_states(candles, spec)
    state = states[-1] if states else None
    if state is None:
        return
    bar_key = f"trend:{spec.mode}:bar:{config.pk}"
    last_seen = redis_client.get(bar_key)
    if last_seen is not None and int(last_seen) >= state.close_timestamp:
        return
    if open_trade is not None and state.exit_signal(open_trade.side):
        _close_trend_trade(config, open_trade, mark, f"{spec.exit_channel}-candle channel exit")
        open_trade = None
    if open_trade is None and spec != TREND_SPECS.get(config.strategy_mode):
        spec = TREND_SPECS.get(config.strategy_mode)
        if spec is None:
            redis_client.set(bar_key, state.close_timestamp, ex=SPEC_KEY_TTL)
            return
        candles = closed_candles(client.trading_klines(config.symbol, spec.interval, spec.kline_limit))
        state = channel_states(candles, spec)[-1]
        if state is None:
            return
    bias = None
    if spec.trend_filter:
        candles_4h = closed_candles(client.trading_klines(config.symbol, "4h", TREND_KLINE_LIMIT))
        bias = trend_biases(candles_4h, [state.close_timestamp])[0]
    now_ms = now_ms if now_ms is not None else int(timezone.now().timestamp() * 1000)
    fresh = now_ms - state.close_timestamp <= spec.entry_max_delay_ms
    side = trend_entry_side(state, spec, bias)
    if open_trade is None and side and fresh and config.is_running:
        if spec.btc_non_opposition:
            btc_4h = closed_candles(client.trading_klines("BTCUSDT", "4h", TREND_KLINE_LIMIT))
            if btc_opposes(side, trend_biases(btc_4h, [state.close_timestamp])[0]):
                side = None
        if side and spec.confirm_5m:
            # Include the final two candles even when this cycle is 15 minutes late.
            five = client.trading_klines(config.symbol, "5m", 8)
            closes = {int(c["close_timestamp"]): float(c["close"]) for c in five
                      if int(c["close_timestamp"]) <= state.close_timestamp}
            confirmed = confirms_breakout(state, side, spec, closes)
            if confirmed is None:
                return  # leave this hour eligible for a retry
            if not confirmed:
                side = None
        if side and low_volume(state, spec):
            create_log(
                config, BotLog.Level.INFO,
                f"{spec.label} {side} skipped at {state.close:.6f}: {volume_note(state, config.symbol, spec.interval)}, "
                f"minimum {spec.min_volume_ratio:g}x.",
            )
            side = None
        if side:
            # Serialize the count and admission across symbols. A busy slot
            # must not consume this candle. Retry it on the next cycle.
            with bot_config_lock(config, entry=True) as acquired:
                if not acquired:
                    return
                if not TradingBotConfig.objects.filter(
                    pk=config.pk, is_running=True, live_mode_requested=config.live_mode_requested,
                    strategy_mode=config.strategy_mode,
                ).exists():
                    return
                _open_trend_trade(config, spec, side, state, mark)
    redis_client.set(bar_key, state.close_timestamp, ex=SPEC_KEY_TTL)
    redis_client.set(f"trend:{spec.mode}:bar:{config.pk}", state.close_timestamp, ex=SPEC_KEY_TTL)


def _open_trades_for_config():
    return Trade.objects.filter(
        user_id=OuterRef("user_id"), symbol=OuterRef("symbol"), status=Trade.Status.OPEN,
    )


def _run_trend_cycle(config: TradingBotConfig) -> None:
    try:
        process_trend_config(config)
    except MarketDataUnavailable as exc:
        logger.warning("Trend-mode data unavailable for %s: %s", config.symbol, exc)


def _run_signal_cycle_in_thread(config: TradingBotConfig) -> None:
    try:
        _run_bot_cycle(config, _run_trend_cycle)
    finally:
        connections.close_all()


@shared_task
def run_active_bots() -> None:
    configs = TradingBotConfig.objects.select_related("user")
    if settings.TRADING_FIXED_SYMBOLS:
        configs = configs.alias(has_open=Exists(_open_trades_for_config())).filter(
            Q(is_running=True, symbol__in=settings.TRADING_FIXED_SYMBOLS) | Q(has_open=True),
        )
    else:
        configs = configs.filter(is_running=True)
    configs = list(configs)
    if not configs:
        return
    with ThreadPoolExecutor(max_workers=min(len(configs), MAX_CONCURRENT_BOT_CYCLES)) as pool:
        list(pool.map(_run_signal_cycle_in_thread, configs))


def _update_streamed_position(config: TradingBotConfig) -> None:
    trade = Trade.objects.filter(
        user_id=config.user_id, symbol=config.symbol, status=Trade.Status.OPEN,
    ).first()
    mark = latest_mark_quote(config.symbol)
    if trade is None or mark is None or mark["event_ms"] <= trade.opened_at.timestamp() * 1000:
        return
    spec = spec_for_trade(trade)
    if spec is None:
        return
    if not trade.is_paper:
        # Zero-REST check on the 1s stream; only hits Binance once when the profit-lock trigger fires.
        if (
            spec.arm_r
            and not trade.profit_lock_moved
            and trend_target_hit(trade.side, float(mark["price"]), float(trade.take_profit_1))
        ):
            backoff_key = f"trading:live_lock_backoff:{trade.pk}"
            if redis_client.get(backoff_key) in (b"1", "1"):
                return
            try:
                _manage_live_trend_trade(config, trade, float(mark["price"]))
            except Exception:
                redis_client.set(backoff_key, "1", ex=15)
                raise
        return
    _manage_trend_trade(config, trade, float(mark["price"]))


@shared_task
def update_streamed_paper_positions() -> None:
    symbols = settings.TRADING_FIXED_SYMBOLS
    if not symbols:
        return
    open_paper_trades = _open_trades_for_config().filter(is_paper=True)
    armable_live_tags = sorted(sp.tag for sp in TREND_SPECS.values() if sp.arm_r)
    open_armable_live_trades = _open_trades_for_config().filter(
        is_paper=False,
        profit_lock_moved=False,
    )
    live_arm_filter = (
        Q(*[Exists(open_armable_live_trades.filter(setup_tags__contains=[tag])) for tag in armable_live_tags], _connector=Q.OR)
        if armable_live_tags
        else Q(pk__in=[])
    )
    paper_filter = (
        Q(*[Exists(open_paper_trades.filter(setup_tags__contains=[tag])) for tag in sorted(TREND_TAGS)], _connector=Q.OR)
        & Exists(open_paper_trades)
    )
    configs = TradingBotConfig.objects.filter(
        symbol__in=symbols,
    ).filter(paper_filter | live_arm_filter).select_related("user")
    for config in configs:
        _run_bot_cycle(config, _update_streamed_position)
