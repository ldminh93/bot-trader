import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from celery import shared_task
from django.conf import settings
from django.db import connections
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone
from redis import Redis

from .models import AutoScannerSettings, BotLog, MarketSnapshot, Trade, TradeSnapshot, TradingBotConfig
from .serializers import BotLogSerializer, MarketSnapshotSerializer, TradeSerializer
from .services.auto_scanner_service import log_scanner_event, sync_top_movers_to_scanner
from .services.paper_trading_service import PaperTradingService
from .services.live_trading_service import ExistingExchangePosition, LiveTradingService
from .services import trend_live_service
from .services.decision_ledger_service import GateCode, prune_old_decisions, record_rejection, record_taken
from .services.outcome_service import resolve_outcomes
from .services.excursion_service import update_excursion
from .services.early_exit_service import (
    evaluate_early_exit,
    opposite_entry_has_new_candle_confirmation,
)
from .services.market_snapshot_service import _closed_candles, collect_market_snapshot
from .services.market_feed_service import (
    MarketDataUnavailable,
    executable_entry_price,
    latest_mark_quote,
    paper_exit_price,
)
from .services.position_sync_service import (
    sync_master_close_to_followers,
    sync_master_sl_update_to_followers,
    sync_master_trade_to_followers,
)
from .services.risk_service import RiskLimitExceeded, calculate_risk_plan
from .services.signal_service import MA_STACK_REVERSAL_REASON_PREFIX
from .services.binance_service import BinanceService
from .services.trend_strategy_service import (
    SPECS as TREND_SPECS,
    TREND_KLINE_LIMIT,
    TREND_TAGS,
    btc_opposes,
    channel_states,
    entry_side as trend_entry_side,
    confirms_breakout,
    spec_for_trade,
    stop_hit as trend_stop_hit,
    target_hit as trend_target_hit,
    trade_adverse_funding_per_unit,
    trend_biases,
    strategy_plan,
    locked_stop,
)
from .services.entry_quality_service import entry_quality_block, target_r_multiple
from .services.websocket_service import broadcast_user_update
from .services.discord_alert_service import send_discord_alert

logger = logging.getLogger(__name__)
redis_client = Redis.from_url(settings.REDIS_URL)

# Each bot cycle is dominated by outbound Binance HTTP calls (I/O-bound), so
# running several concurrently keeps one full pass through every running
# config well under the beat schedule's interval as the scanner list grows —
# without this, a purely sequential loop over N configs takes roughly N times
# one config's latency, which past a few dozen configs exceeds the 10s cycle
# and backs up Celery's queue indefinitely (every other task included).
MAX_CONCURRENT_BOT_CYCLES = 10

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


def _timeframe_minutes(tf: str) -> int:
    return {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
            "1h": 60, "2h": 120, "4h": 240, "1d": 1440}.get(tf, 15)


def _consecutive_losses(config: TradingBotConfig) -> int:
    """Count the most-recent consecutive losing trades for this symbol."""
    recent = list(
        Trade.objects.filter(
            user=config.user,
            symbol=config.symbol,
            status=Trade.Status.CLOSED,
        )
        .order_by("-closed_at")
        .values_list("realized_pnl", flat=True)[:10]
    )
    count = 0
    for pnl in recent:
        if float(pnl) < 0:
            count += 1
        else:
            break
    return count


def _suppressed_tags(config: TradingBotConfig, setup_tags: list[str], side: str, is_paper: bool) -> list[str]:
    """Return tags with negative net PnL over 20 comparable closed trades."""
    pending = {tag: [] for tag in setup_tags}
    if not pending:
        return []
    history = Trade.objects.filter(
        user=config.user, symbol=config.symbol, side=side, is_paper=is_paper,
        status=Trade.Status.CLOSED,
    ).order_by("-closed_at").values_list("setup_tags", "realized_pnl")
    suppressed = []
    for trade_tags, pnl in history.iterator(chunk_size=100):
        for tag in pending.keys() & set(trade_tags or []):
            values = pending[tag]
            values.append(pnl)
            if len(values) == 20:
                if sum(values) < 0:
                    suppressed.append(tag)
                del pending[tag]
        if not pending:
            break
    return suppressed


def _is_symbol_losing(config: TradingBotConfig, is_paper: bool) -> bool:
    """True when the symbol has negative net PnL over 20 trades in this mode."""
    MIN_TRADES = 20
    pnl_values = list(
        Trade.objects.filter(
            user=config.user,
            symbol=config.symbol,
            is_paper=is_paper,
            status=Trade.Status.CLOSED,
        )
        .order_by("-closed_at")
        .values_list("realized_pnl", flat=True)[:MIN_TRADES]
    )
    return len(pnl_values) == MIN_TRADES and sum(pnl_values) < 0


def daily_loss_reached(config: TradingBotConfig) -> bool:
    if not config.daily_loss_limit_enabled or config.max_daily_loss_percent <= 0:
        return False
    today = timezone.now().date()
    is_paper = not (
        config.live_mode_requested and settings.ENABLE_LIVE_TRADING
        and (config.strategy_mode in TREND_SPECS or not settings.TRADING_FIXED_SYMBOLS)
    )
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


def process_config(config: TradingBotConfig, evaluation=None) -> None:
    if evaluation is None:
        evaluation = collect_market_snapshot(config)
    snapshot = evaluation.snapshot
    signal_indicators = evaluation.indicators
    metrics = evaluation.metrics
    if metrics.get("source") == "mock" or metrics["price"] <= 0:
        return
    fixed_symbols = settings.TRADING_FIXED_SYMBOLS
    streamed_symbol = config.symbol in fixed_symbols
    if streamed_symbol:
        mark = latest_mark_quote(config.symbol)
        if mark is None:
            return
        metrics = {**metrics, **mark}
    signal = evaluation.signal
    broadcast_user_update(config.user_id, "snapshot", MarketSnapshotSerializer(snapshot).data)

    open_trade = Trade.objects.filter(
        user=config.user,
        symbol=config.symbol,
        status=Trade.Status.OPEN,
    ).first()
    if open_trade:
        # One order-flow/positioning reading per bot cycle for the life of this
        # trade, so Trade History can chart how delta/CVD/open interest/L-S
        # ratios evolved — this cycle's snapshot was built for config.symbol,
        # which open_trade is guaranteed to match via the filter above.
        TradeSnapshot.objects.create(
            trade=open_trade,
            price=snapshot.price,
            delta=snapshot.delta,
            cvd=snapshot.cvd,
            open_interest=snapshot.open_interest,
            open_interest_change_percent=snapshot.open_interest_change_percent,
            funding_rate=snapshot.funding_rate,
            top_trader_account_ratio=snapshot.top_trader_account_ratio,
            top_trader_position_ratio=snapshot.top_trader_position_ratio,
            volume=snapshot.volume,
            volume_ma20=snapshot.volume_ma20,
        )

        # Partial entry scale-in: add remaining quantity when price confirms above/below MA7
        if not fixed_symbols and config.partial_entry_enabled and not open_trade.partial_entry_filled:
            price_f = float(metrics["price"])
            ma7_f = float(signal_indicators.ma7)
            pct = Decimal(str(config.partial_entry_size_pct))
            remaining_qty = open_trade.quantity * (Decimal("100") - pct) / pct
            confirmed = (
                (open_trade.side == Trade.Side.LONG and price_f > ma7_f) or
                (open_trade.side == Trade.Side.SHORT and price_f < ma7_f)
            )
            if confirmed and remaining_qty > Decimal("0"):
                if open_trade.is_paper:
                    PaperTradingService.scale_in_entry(open_trade, price_f, remaining_qty)
                else:
                    credential = getattr(config.user, "binance_credential", None)
                    live_svc = LiveTradingService(credential, config)
                    try:
                        rules = live_svc.client.symbol_rules(config.symbol)
                        _, norm_qty = live_svc.client.normalize_order(
                            Decimal(str(price_f)), remaining_qty, rules
                        )
                        exchange_side = "BUY" if open_trade.side == Trade.Side.LONG else "SELL"
                        live_svc.client.place_market_order(
                            config.symbol, exchange_side, norm_qty, reduce_only=False
                        )
                        open_trade.quantity += remaining_qty
                        open_trade.remaining_quantity += remaining_qty
                        open_trade.partial_entry_filled = True
                        open_trade.save()
                        live_svc._resize_protective_orders(
                            open_trade, float(config.tp3_trailing_percent)
                        )
                    except Exception as exc:
                        create_log(config, BotLog.Level.ERROR,
                            f"Scale-in failed: {exc}. Continuing with partial position.",
                            category=BotLog.Category.TRADE)
                if open_trade.partial_entry_filled:
                    create_log(config, BotLog.Level.INFO,
                        f"Scale-in: added {float(remaining_qty):.5f} at {price_f:.6f} "
                        f"(price confirmed {'above' if open_trade.side == Trade.Side.LONG else 'below'} MA7).",
                        category=BotLog.Category.TRADE)

        tp3_trail = float(config.tp3_trailing_percent)
        early_be = float(config.early_breakeven_r)
        lock_pr = float(config.lock_profit_r)
        # Snapshot flags before update to detect SL step transitions
        _was_early_be = open_trade.early_breakeven_moved
        _was_be = open_trade.breakeven_moved
        _was_lock = open_trade.profit_lock_moved
        _old_sl = open_trade.stop_loss
        # Neither a follower's paper nor live trade runs its own trailing-
        # stop/TP decisions — each config has its own trailing_atr_multiplier/
        # early_breakeven_r/lock_profit_r, and letting that run would drift
        # the follower's SL/close away from the admin's over time, which is
        # the exact per-user divergence position syncing exists to remove.
        # A paper follower's SL/close instead arrives via
        # sync_master_sl_update_to_followers/sync_master_close_to_followers
        # below, fired from the admin's own trade. A live follower's real
        # exchange-side protective orders are moved by that same SL sync
        # (LiveTradingService.update_trade(follow_master=True) below only
        # reconciles exchange fills for it, it doesn't decide a new SL step).
        is_follower = not config.user.is_staff
        passive_follower = (
            open_trade.is_paper and is_follower
            and (not streamed_symbol or open_trade.open_reason != "Manual entry")
        )
        if passive_follower:
            PaperTradingService.refresh_unrealized_pnl(open_trade, metrics["price"])
        elif open_trade.is_paper and not streamed_symbol:
            PaperTradingService.update_trade(
                open_trade,
                metrics["price"],
                signal_indicators.atr,
                float(config.trailing_atr_multiplier) if config.use_trailing_stop else 0,
                tp3_trailing_percent=tp3_trail,
                early_breakeven_r=early_be,
                lock_profit_r=lock_pr,
            )
        elif not open_trade.is_paper:
            credential = getattr(config.user, "binance_credential", None)
            LiveTradingService(credential, config).update_trade(
                open_trade,
                metrics["price"],
                signal_indicators.atr,
                float(config.trailing_atr_multiplier) if config.use_trailing_stop else 0,
                follow_master=is_follower,
            )
        # Diagnostics: extend the trade's best/worst excursion with this cycle's price.
        update_excursion(open_trade, metrics["price"])
        # Log SL step events
        if open_trade.status == Trade.Status.OPEN and not passive_follower:
            price_now = float(metrics["price"])
            new_sl = float(open_trade.stop_loss)
            if not _was_early_be and open_trade.early_breakeven_moved:
                create_log(config, BotLog.Level.INFO,
                    f"SL moved to {new_sl:.6f} (early risk reduction at {early_be}R). "
                    f"Price {price_now:.6f}.",
                    category=BotLog.Category.TRADE)
            elif not _was_be and open_trade.breakeven_moved:
                create_log(config, BotLog.Level.INFO,
                    f"SL moved to breakeven {new_sl:.6f} (1R reached). "
                    f"Price {price_now:.6f}.",
                    category=BotLog.Category.TRADE)
            elif not _was_lock and open_trade.profit_lock_moved:
                locked_r = lock_pr - 1
                create_log(config, BotLog.Level.INFO,
                    f"SL moved to {new_sl:.6f} ({locked_r:.2f}R locked in at {lock_pr}R). "
                    f"Price {price_now:.6f}.",
                    category=BotLog.Category.TRADE)
            if config.user.is_staff and open_trade.stop_loss != _old_sl:
                sync_master_sl_update_to_followers(config, open_trade)
        if open_trade.status == Trade.Status.CLOSED:
            mode = "Paper" if open_trade.is_paper else "Live"
            pnl = float(open_trade.realized_pnl)
            roi = float(open_trade.pnl_percent)
            create_log(
                config,
                BotLog.Level.INFO,
                f"{mode} {open_trade.side} closed at {float(open_trade.exit_price):.6f} — "
                f"PnL {pnl:+.4f} USDT ({roi:+.2f}%). "
                f"Reason: {open_trade.close_reason}",
                category=BotLog.Category.TRADE,
            )
            if config.user.is_staff:
                sync_master_close_to_followers(config, open_trade)
            broadcast_user_update(config.user_id, "position", TradeSerializer(open_trade).data)
            return
        # MA-stack-reversal entries are taken deliberately before the normal
        # trend-confirmation indicators (ADX, CVD, 15m trend state) have
        # confirmed the new direction — that's the point of catching the
        # reversal early. evaluate_early_exit's conditions check for exactly
        # that confirmation, so applying them here would tend to close these
        # trades almost immediately, before the reversal has had room to
        # play out. They already carry their own forced SL/TP, so skip early
        # exit for them instead.
        opened_via_ma_stack_reversal = open_trade.open_reason.startswith(
            MA_STACK_REVERSAL_REASON_PREFIX
        )
        if (
            open_trade.status == Trade.Status.OPEN
            and not opened_via_ma_stack_reversal
            and not passive_follower
        ):
            early_exit = evaluate_early_exit(
                open_trade,
                config,
                signal.long_score,
                signal.short_score,
            )
            if early_exit.should_close:
                price_for_exit = metrics["price"]
                if streamed_symbol and open_trade.is_paper:
                    price_for_exit = paper_exit_price(config.symbol, open_trade.side, price_for_exit)
                close_price = Decimal(str(price_for_exit))
                if open_trade.is_paper:
                    PaperTradingService.close_trade(
                        open_trade,
                        close_price,
                        early_exit.reason,
                    )
                else:
                    credential = getattr(config.user, "binance_credential", None)
                    LiveTradingService(credential, config).close_trade(
                        open_trade,
                        close_price,
                        early_exit.reason,
                    )
                create_log(
                    config,
                    BotLog.Level.WARNING,
                    early_exit.reason,
                    category=BotLog.Category.TRADE,
                )
                if config.user.is_staff:
                    sync_master_close_to_followers(config, open_trade)
        broadcast_user_update(config.user_id, "position", TradeSerializer(open_trade).data)
        return

    if signal.signal == "NO_TRADE":
        if signal.blocked_gate:
            record_rejection(config, evaluation, signal.blocked_gate)
        return
    if not config.is_running or (fixed_symbols and not streamed_symbol):
        return

    if not config.user.is_staff:
        # Regular users no longer independently decide entries off their own
        # thresholds — that's what let one user open a position while
        # another, with slightly different settings, didn't. Every account
        # now mirrors whatever the admin (master) account opens for this
        # symbol via sync_master_trade_to_followers below.
        return

    # Consecutive-loss circuit breaker
    if config.max_consecutive_losses > 0:
        losses = _consecutive_losses(config)
        if losses >= config.max_consecutive_losses:
            last_loss = (
                Trade.objects.filter(
                    user=config.user,
                    symbol=config.symbol,
                    status=Trade.Status.CLOSED,
                    realized_pnl__lt=0,
                )
                .order_by("-closed_at")
                .first()
            )
            if last_loss and last_loss.closed_at:
                elapsed_h = (timezone.now() - last_loss.closed_at).total_seconds() / 3600
                cooldown_h = float(config.circuit_breaker_hours)
                if elapsed_h < cooldown_h:
                    remaining_h = cooldown_h - elapsed_h
                    create_log(config, BotLog.Level.WARNING,
                        f"Circuit breaker: {losses} consecutive losses on {config.symbol}. "
                        f"New entries blocked for {remaining_h:.1f}h more.")
                    record_rejection(config, evaluation, GateCode.CIRCUIT_BREAKER)
                    return

    if not opposite_entry_has_new_candle_confirmation(
        config.user,
        config.symbol,
        signal.signal,
        signal_indicators.candles,
    ):
        create_log(
            config,
            BotLog.Level.INFO,
            "Opposite entry blocked until one newly closed signal candle confirms.",
        )
        record_rejection(config, evaluation, GateCode.OPPOSITE_UNCONFIRMED)
        return
    if daily_loss_reached(config):
        create_log(config, BotLog.Level.WARNING, "Daily loss limit reached. New entries are blocked.")
        record_rejection(config, evaluation, GateCode.DAILY_LOSS)
        return
    open_count = Trade.objects.filter(user=config.user, status=Trade.Status.OPEN).count()
    if open_count >= config.max_open_positions:
        create_log(
            config,
            BotLog.Level.INFO,
            f"Maximum open positions reached ({open_count}/{config.max_open_positions}).",
        )
        record_rejection(config, evaluation, GateCode.MAX_POSITIONS)
        return

    use_live = bool(config.live_mode_requested and settings.ENABLE_LIVE_TRADING and not fixed_symbols)
    if streamed_symbol:
        last_close_ms = signal_indicators.candles[-1]["close_timestamp"]
        candle_close = datetime.fromtimestamp(last_close_ms / 1000, tz=UTC)
        if timezone.now() - candle_close > timedelta(seconds=45):
            return
        if Trade.objects.filter(
            user=config.user, symbol=config.symbol, is_paper=True, opened_at__gte=candle_close,
        ).exists():
            return
    try:
        price = executable_entry_price(config.symbol, signal.signal, metrics["price"])
    except MarketDataUnavailable as exc:
        create_log(config, BotLog.Level.INFO, f"Entry skipped: {exc}")
        return

    quality_block = entry_quality_block(config, signal, signal_indicators, metrics, snapshot.payload, price)
    if quality_block:
        gate, block_reason = quality_block
        create_log(config, BotLog.Level.INFO, f"Entry skipped: {block_reason}")
        record_rejection(config, evaluation, gate)
        return
    if not config.allow_grade_d_entries and str(snapshot.payload.get("trade_grade", "D")).upper() == "D":
        create_log(config, BotLog.Level.INFO, "Entry skipped: setup is grade D and grade D entries are disabled.")
        record_rejection(config, evaluation, GateCode.GRADE_D)
        return

    # Auto-suppress setup tags with poor historical win rate
    if config.auto_suppress_losing_tags:
        snapshot_tags = snapshot.payload.get("setup_tags", [])
        bad_tags = _suppressed_tags(config, snapshot_tags, signal.signal, not use_live)
        if bad_tags:
            create_log(
                config,
                BotLog.Level.INFO,
                f"Entry skipped: setup tag(s) {', '.join(bad_tags)} have negative net PnL "
                f"over the last 20 comparable trades.",
            )
            record_rejection(config, evaluation, GateCode.SUPPRESSED_TAG)
            return

    # Auto-suppress symbols with poor historical win rate
    if config.auto_suppress_losing_symbols and _is_symbol_losing(config, not use_live):
        create_log(
            config,
            BotLog.Level.INFO,
            f"Entry skipped: {config.symbol} has negative net PnL over its last 20 trades in this mode.",
        )
        record_rejection(config, evaluation, GateCode.SUPPRESSED_SYMBOL)
        return

    # Re-entry cooldown after stop loss
    if config.sl_cooldown_candles > 0:
        last_sl = (
            Trade.objects.filter(
                user=config.user,
                symbol=config.symbol,
                status=Trade.Status.CLOSED,
                close_reason__icontains="stop",
            )
            .order_by("-closed_at")
            .first()
        )
        if last_sl and last_sl.closed_at:
            tf_min = _timeframe_minutes(config.timeframe_signal)
            elapsed_candles = (timezone.now() - last_sl.closed_at).total_seconds() / 60 / tf_min
            if elapsed_candles < config.sl_cooldown_candles:
                remaining = int(config.sl_cooldown_candles - elapsed_candles) + 1
                create_log(config, BotLog.Level.INFO,
                    f"Entry skipped: re-entry cooldown active after stop loss "
                    f"({remaining} candle(s) remaining).")
                record_rejection(config, evaluation, GateCode.SL_COOLDOWN)
                return

    execution_payload = snapshot.payload
    effective_leverage = int(execution_payload.get("effective_leverage") or config.leverage)
    tp_r_multiple = target_r_multiple(
        config, signal_indicators.adx, float(execution_payload.get("tp_r_multiple") or config.atr_multiplier_tp),
    )

    account_balance = float(config.paper_balance)
    live_service = None
    if use_live:
        credential = getattr(config.user, "binance_credential", None)
        live_service = LiveTradingService(credential, config)
        existing_quantity = live_service.client.position_amount(config.symbol)
        if existing_quantity > 0:
            create_log(
                config,
                BotLog.Level.INFO,
                f"Entry skipped: {config.symbol} already has an open Binance "
                f"position ({existing_quantity}).",
            )
            record_rejection(config, evaluation, GateCode.EXCHANGE_POSITION)
            return
        account_balance = live_service.client.account_balance()
    position_margin = (
        float(config.position_margin_usdt) * signal.risk_multiplier
        if config.position_margin_usdt is not None
        else None
    )
    if position_margin is not None and position_margin > account_balance:
        create_log(
            config,
            BotLog.Level.WARNING,
            f"Position margin {position_margin:.2f} USDT exceeds available balance "
            f"{account_balance:.2f} USDT.",
        )
        record_rejection(config, evaluation, GateCode.MARGIN_INSUFFICIENT)
        return

    try:
        plan = calculate_risk_plan(
            signal.signal,
            price,
            account_balance,
            float(config.risk_per_trade_percent) * signal.risk_multiplier,
            signal_indicators.atr,
            signal_indicators.ma7,
            signal_indicators.ma25,
            signal_indicators.ma99,
            position_margin,
            effective_leverage,
            float(config.atr_multiplier_sl),
            tp_r_multiple,
            float(config.max_margin_loss_percent),
            forced_stop_loss_percent=signal.forced_stop_loss_percent,
            forced_take_profit_1=signal.forced_take_profit_1,
            forced_take_profit_2=signal.forced_take_profit_2,
        )
    except RiskLimitExceeded as exc:
        create_log(config, BotLog.Level.INFO, f"Entry skipped: {exc}")
        record_rejection(config, evaluation, GateCode.RISK_LIMIT)
        return
    replay_payload = {
        "entry_timeframe": config.timeframe_signal,
        "trend_timeframe": config.timeframe_trend,
        "candles": signal_indicators.candles,
        "signal": snapshot.payload.get("signal", signal.signal),
        "trend_state": snapshot.payload.get("trend_state"),
        "higher_timeframe_bias": snapshot.payload.get("higher_timeframe_bias", {}),
        "reasons": snapshot.payload.get("reasons", signal.reasons),
        "trend_reasons": snapshot.payload.get("trend_reasons", []),
        "regime": snapshot.payload.get("regime"),
        "regime_label": snapshot.payload.get("regime_label"),
        "regime_notes": snapshot.payload.get("regime_notes", []),
        "confidence_score": snapshot.payload.get("confidence_score", 0),
        "trade_grade": snapshot.payload.get("trade_grade", "D"),
        "opportunity_score": snapshot.payload.get("opportunity_score", 0),
        "effective_leverage": effective_leverage,
        "tp_r_multiple": tp_r_multiple,
        "metrics": {
            "price": metrics["price"],
            "adx": signal_indicators.adx,
            "atr": signal_indicators.atr,
            "volume": signal_indicators.volume,
            "volume_ma20": signal_indicators.volume_ma20,
            "open_interest": metrics["open_interest"],
            "open_interest_change_percent": metrics["open_interest_change_percent"],
            "funding_rate": metrics["funding_rate"],
        },
    }
    trade_setup_tags = list(
        dict.fromkeys(
            [
                *snapshot.payload.get("setup_tags", []),
                f"regime:{str(snapshot.payload.get('regime', 'manual')).lower()}",
                f"confidence:{snapshot.payload.get('confidence_score', 0)}",
                f"grade:{snapshot.payload.get('trade_grade', 'D')}",
            ]
        )
    )
    # Compute initial entry quantity (partial entry scaling)
    initial_quantity = Decimal(str(plan.quantity))
    is_partial = config.partial_entry_enabled and not fixed_symbols
    if is_partial:
        pct = float(config.partial_entry_size_pct)
        initial_quantity = plan.quantity * Decimal(str(pct / 100))

    if live_service:
        try:
            order = live_service.place_entry(
                signal.signal,
                initial_quantity,
                Decimal(str(price)),
                plan.stop_loss,
                (
                    plan.take_profit_1,
                    plan.take_profit_2,
                    plan.take_profit_3,
                ),
                effective_leverage,
            )
        except ExistingExchangePosition as exc:
            create_log(config, BotLog.Level.INFO, f"Entry skipped: {exc}")
            record_rejection(config, evaluation, GateCode.EXISTING_POSITION)
            return
        executed_price = float(order.get("avgPrice") or price)
        executed_quantity = Decimal(str(order.get("executedQty") or initial_quantity))
        trade = Trade.objects.create(
            user=config.user,
            symbol=config.symbol,
            side=signal.signal,
            entry_price=executed_price,
            quantity=executed_quantity,
            remaining_quantity=executed_quantity,
            leverage=effective_leverage,
            stop_loss=plan.stop_loss,
            initial_stop_loss=plan.stop_loss,
            take_profit_1=plan.take_profit_1,
            take_profit_2=plan.take_profit_2,
            take_profit_3=plan.take_profit_3,
            open_reason=", ".join(signal.reasons),
            setup_tags=trade_setup_tags,
            replay_payload=replay_payload,
            is_paper=False,
            partial_entry_filled=not is_partial,
        )
    else:
        trade = PaperTradingService.open_trade(
            config.user,
            config,
            signal.signal,
            price,
            plan,
            ", ".join(signal.reasons),
            trade_setup_tags,
            effective_leverage,
            replay_payload,
            quantity_override=initial_quantity if is_partial else None,
        )

    sync_master_trade_to_followers(
        config,
        signal.signal,
        price,
        plan,
        ", ".join(signal.reasons),
        trade_setup_tags,
        replay_payload,
    )

    record_taken(config, evaluation, trade, plan)

    sizing_message = (
        f"{position_margin:.2f} USDT margin "
        f"({plan.risk_amount:.2f} USDT at stop)"
        if position_margin is not None
        else f"{signal.risk_multiplier:.0%} risk ({plan.risk_amount:.2f} USDT)"
    )
    partial_note = f" [{float(config.partial_entry_size_pct):.0f}% partial — waiting for MA7 confirm]" if is_partial else ""
    create_log(
        config,
        BotLog.Level.INFO,
        f"{'Live' if use_live else 'Paper'} {signal.signal} opened at {price:.6f} "
        f"with {sizing_message}, x{effective_leverage}, {snapshot.payload.get('regime_label', 'Manual')} regime, "
        f"TP {tp_r_multiple:.2f}R, grade {snapshot.payload.get('trade_grade', 'D')}, "
        f"confidence {snapshot.payload.get('confidence_score', 0)}{partial_note}.",
        category=BotLog.Category.TRADE,
    )
    broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)


@shared_task
def cleanup_old_snapshots() -> None:
    """Delete MarketSnapshot rows older than SNAPSHOT_RETENTION_DAYS (default 7)."""
    retention_days = getattr(settings, "SNAPSHOT_RETENTION_DAYS", 7)
    cutoff = timezone.now() - timedelta(days=retention_days)
    deleted, _ = MarketSnapshot.objects.filter(created_at__lt=cutoff).delete()
    logger.info("Deleted %d stale MarketSnapshot rows (older than %d days)", deleted, retention_days)


@shared_task
def resolve_decision_outcomes() -> None:
    """Fill 1h/4h/24h forward outcomes for signal-ledger rows (diagnostics only)."""
    counts = resolve_outcomes()
    logger.info("Signal decision outcomes: %s", counts)


@shared_task
def prune_signal_decisions() -> None:
    deleted = prune_old_decisions()
    logger.info("Pruned %d signal decisions past retention", deleted)


@shared_task
def auto_register_top_movers() -> None:
    if settings.TRADING_FIXED_SYMBOLS:
        return
    for settings_obj in AutoScannerSettings.objects.filter(enabled=True).select_related("user"):
        try:
            sync_top_movers_to_scanner(settings_obj.user, settings_obj.top_n, settings_obj.quote_asset)
        except Exception as exc:
            logger.exception("Failed to sync top movers for user %s", settings_obj.user_id)
            try:
                log_scanner_event(
                    settings_obj.user,
                    "SCANNER",
                    f"Automatic top-movers sync failed: {exc}",
                    level=BotLog.Level.ERROR,
                )
            except Exception:
                # Recording the failure must never itself block remaining users'
                # scheduled syncs (e.g. if the WebSocket broadcast or Discord
                # alert backends are unreachable) — the server-side log above
                # already captured the original failure.
                logger.exception(
                    "Failed to record scanner-sync failure log for user %s", settings_obj.user_id
                )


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
            if handler is None:
                process_config(config)
            else:
                handler(config)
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
    """Apply the fixed stop and the one-time partial take profit. True if closed."""
    if not trade.is_paper:
        return _manage_live_trend_trade(config, trade, mark)
    spec = spec_for_trade(trade)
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
    open_count = Trade.objects.filter(user=config.user, status=Trade.Status.OPEN).count()
    if open_count >= config.max_open_positions:
        create_log(
            config, BotLog.Level.INFO,
            f"Maximum open positions reached ({open_count}/{config.max_open_positions}).",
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
        f"{'high' if side == 'LONG' else 'low'} {channel:.6f}; reference {spec.stop_atr:g} ATR ({state.atr:.6f})"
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
        return  # a classic trade keeps its own management
    spec = spec_for_trade(open_trade) if open_trade is not None else TREND_SPECS.get(config.strategy_mode)
    if spec is None:
        return
    mark = _trend_mark(config)
    if mark is None:
        return
    if open_trade is not None and _manage_trend_trade(config, open_trade, mark):
        open_trade = None

    client = BinanceService()
    candles = _closed_candles(client.trading_klines(config.symbol, spec.interval, spec.kline_limit))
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
        candles = _closed_candles(client.trading_klines(config.symbol, spec.interval, spec.kline_limit))
        state = channel_states(candles, spec)[-1]
        if state is None:
            return
    bias = None
    if spec.trend_filter:
        candles_4h = _closed_candles(client.trading_klines(config.symbol, "4h", TREND_KLINE_LIMIT))
        bias = trend_biases(candles_4h, [state.close_timestamp])[0]
    now_ms = now_ms if now_ms is not None else int(timezone.now().timestamp() * 1000)
    fresh = now_ms - state.close_timestamp <= spec.entry_max_delay_ms
    side = trend_entry_side(state, spec, bias)
    if open_trade is None and side and fresh and config.is_running:
        if spec.btc_non_opposition and config.symbol != "BTCUSDT":
            btc_4h = _closed_candles(client.trading_klines("BTCUSDT", "4h", TREND_KLINE_LIMIT))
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


SPEC_KEY_TTL = 3 * 24 * 3600


def _uses_trend_mode(config: TradingBotConfig) -> bool:
    if config.strategy_mode in TREND_SPECS:
        return True
    open_trade = Trade.objects.filter(user=config.user, symbol=config.symbol, status=Trade.Status.OPEN).first()
    return open_trade is not None and spec_for_trade(open_trade) is not None


def _run_signal_cycle(config: TradingBotConfig) -> None:
    if _uses_trend_mode(config):
        _run_bot_cycle(config, _run_trend_cycle)
        return
    if config.symbol not in settings.TRADING_FIXED_SYMBOLS:
        _run_bot_cycle(config)
        return
    # Slow REST reads should not hold the position lock needed by the price task.
    try:
        evaluation = collect_market_snapshot(config)
    except MarketDataUnavailable as exc:
        logger.warning("Market data unavailable for %s: %s", config.symbol, exc)
        return
    except Exception:
        logger.exception("Failed to evaluate %s", config.symbol)
        return

    def process_evaluation(current_config):
        current_config.refresh_from_db(fields=["is_running"])
        process_config(current_config, evaluation)

    _run_bot_cycle(config, process_evaluation)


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
        # list(...) forces every submitted cycle to complete (and any exception
        # from outside _run_bot_cycle's own try/except, e.g. a Redis connection
        # error, to surface) before this task returns.
        list(pool.map(_run_signal_cycle_in_thread, configs))


def _run_signal_cycle_in_thread(config: TradingBotConfig) -> None:
    # Each pool thread opens its own Django DB connection; close it when the
    # cycle ends, or every run leaks connections until Postgres refuses more.
    try:
        _run_signal_cycle(config)
    finally:
        connections.close_all()


def _open_trades_for_config():
    return Trade.objects.filter(
        user_id=OuterRef("user_id"), symbol=OuterRef("symbol"), status=Trade.Status.OPEN,
    )


def _run_trend_cycle(config: TradingBotConfig) -> None:
    try:
        process_trend_config(config)
    except MarketDataUnavailable as exc:
        logger.warning("Trend-mode data unavailable for %s: %s", config.symbol, exc)


def _update_streamed_position(config: TradingBotConfig) -> None:
    trade = Trade.objects.filter(
        user_id=config.user_id, symbol=config.symbol, status=Trade.Status.OPEN,
    ).first()
    mark = latest_mark_quote(config.symbol)
    if trade is None or mark is None or mark["event_ms"] <= trade.opened_at.timestamp() * 1000:
        return
    spec = spec_for_trade(trade)
    if not trade.is_paper:
        # Zero-REST check on the 1s stream; only hits Binance once when the profit-lock trigger fires.
        if (
            spec is not None
            and spec.arm_r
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
    if spec is not None:
        # Trend trades: fixed stop and one partial take profit, no trailing.
        _manage_trend_trade(config, trade, float(mark["price"]))
        return
    snapshot = MarketSnapshot.objects.filter(
        symbol=config.symbol, timeframe=config.timeframe_signal,
        created_at__gte=timezone.now() - timedelta(minutes=2),
    ).only("atr").first()
    atr = float(snapshot.atr or 0) if snapshot else 0
    PaperTradingService.update_trade(
        trade, mark["price"], atr,
        float(config.trailing_atr_multiplier) if config.use_trailing_stop else 0,
        tp3_trailing_percent=float(config.tp3_trailing_percent),
        early_breakeven_r=float(config.early_breakeven_r),
        lock_profit_r=float(config.lock_profit_r),
        execution_price=paper_exit_price(config.symbol, trade.side, mark["price"]),
    )
    if trade.status == Trade.Status.CLOSED:
        if config.user.is_staff:
            sync_master_close_to_followers(config, trade)
        create_log(
            config, BotLog.Level.INFO,
            f"Paper {trade.side} closed at {trade.exit_price} ({trade.close_reason}). "
            f"Net PnL {trade.realized_pnl:+.4f} USDT.",
            category=BotLog.Category.TRADE,
        )
        broadcast_user_update(config.user_id, "position", TradeSerializer(trade).data)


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
        (
            Q(user__is_staff=True)
            | Q(Exists(open_paper_trades.filter(open_reason="Manual entry")))
            | Q(*[Exists(open_paper_trades.filter(setup_tags__contains=[tag])) for tag in sorted(TREND_TAGS)], _connector=Q.OR)
        )
        & Exists(open_paper_trades)
    )
    configs = TradingBotConfig.objects.filter(
        symbol__in=symbols,
    ).filter(paper_filter | live_arm_filter).select_related("user")
    for config in configs:
        _run_bot_cycle(config, _update_streamed_position)
