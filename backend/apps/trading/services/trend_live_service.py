"""Live (Binance) execution for the channel-breakout trend modes.

Breakout A keeps a full-position stop on the exchange and moves it once
when the running bot observes the trigger. Older modes use a partial take
profit in software. A live trade instead keeps both on the exchange, so they
still fire while the bot is down:

- a STOP_MARKET closePosition order at the trade's stop;
- for legacy modes with a partial, a TAKE_PROFIT_MARKET order for
  ``partial_fraction`` of the quantity at take_profit_1.

Each bot cycle reconciles the trade with the exchange position: a smaller
position means the partial filled (the stop then moves to entry on the
exchange), no position means the stop closed it. The channel exit is the only
close the bot sends itself.
"""

import copy
import time
from decimal import ROUND_DOWN, Decimal

from django.conf import settings

from apps.trading.models import Trade

from .live_trading_service import (
    ExistingExchangePosition,
    LiveTradingDisabled,
    LiveTradingService,
    _safe_stop_price,
    _safe_take_profit_price,
)
from .trend_strategy_service import (
    locked_stop,
    protection_levels,
    target_hit,
    trade_adverse_funding_per_unit,
)
from .paper_trading_service import TAKER_FEE_RATE, PaperTradingService


def wants_live(config) -> bool:
    """New trend entries follow the account's live switch, like classic mode."""
    return bool(config.live_mode_requested and settings.ENABLE_LIVE_TRADING)


def entry_service(config) -> LiveTradingService:
    return LiveTradingService(getattr(config.user, "binance_credential", None), config)


def management_service(config) -> LiveTradingService:
    """Service for managing an already-open live trade.

    A live position must keep being managed after the user turns the live
    switch off (only new entries follow the switch), so the opt-in check is
    satisfied on an in-memory copy (never on the caller's config, whose switch
    still decides new entries). ENABLE_LIVE_TRADING and an active credential
    are still required.
    """
    managed = copy.copy(config)
    managed.live_mode_requested = True
    return LiveTradingService(getattr(config.user, "binance_credential", None), managed)


def _floor(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def open_live_trend_trade(service: LiveTradingService, side: str, price: float, plan, spec, reason: str, *, reference_stop=None) -> Trade:
    config = service.config
    client = service.client
    symbol = config.symbol
    if spec.arm_r and reference_stop is None:
        raise ValueError("A reference stop is required for Breakout A")
    existing = client.position_amount(symbol)
    if existing > 0:
        raise ExistingExchangePosition(f"{symbol} already has an open Binance position ({existing}).")
    # A stale closePosition stop from an earlier position would collide with
    # this entry's stop (Binance -4130).
    client.cancel_all_algo_orders(symbol)
    rules = client.symbol_rules(symbol)
    _, quantity = client.normalize_order(Decimal(str(price)), Decimal(str(plan.quantity)), rules)
    client.set_margin_type(symbol, config.margin_type)
    client.set_leverage(symbol, int(config.leverage))
    order = client.place_market_order(symbol, "BUY" if side == "LONG" else "SELL", quantity, reduce_only=False)
    executed_quantity = Decimal(str(order.get("executedQty") or quantity)) or quantity
    executed_price = Decimal(str(order.get("avgPrice") or price)) or Decimal(str(price))
    stop = Decimal(str(plan.stop_loss))
    take_profit_1 = Decimal(str(plan.take_profit_1))
    try:
        if spec.arm_r:
            actual_stop, trigger = protection_levels(spec, side, float(executed_price), reference_stop)
            if actual_stop <= 0:
                raise ValueError("Invalid stop after fill")
            stop, take_profit_1 = Decimal(str(actual_stop)), Decimal(str(trigger))
        place_stop(service, side, stop)
        if spec.partial_r:
            partial_quantity = _floor(executed_quantity * Decimal(str(spec.partial_fraction)), rules.step_size)
            if partial_quantity > 0:
                _place_partial(service, side, take_profit_1, partial_quantity, rules.tick_size)
    except Exception:
        # Never leave an unprotected position behind.
        try:
            client.cancel_all_algo_orders(symbol)
        finally:
            service.close_position(side, executed_quantity, executed_price)
        raise
    fee = executed_price * executed_quantity * TAKER_FEE_RATE
    return Trade.objects.create(
        user=config.user,
        symbol=symbol,
        side=side,
        entry_price=executed_price,
        quantity=executed_quantity,
        remaining_quantity=executed_quantity,
        leverage=int(config.leverage),
        stop_loss=stop,
        initial_stop_loss=stop,
        take_profit_1=take_profit_1,
        take_profit_2=Decimal(str(plan.take_profit_2)),
        take_profit_3=Decimal(str(plan.take_profit_3)),
        fees=fee,
        realized_pnl=-fee,
        open_reason=reason,
        setup_tags=[spec.tag],
        is_paper=False,
    )


def place_stop(service: LiveTradingService, side: str, stop: Decimal) -> dict:
    client = service.client
    tick = client.symbol_rules(service.config.symbol).tick_size
    trigger = _floor(_safe_stop_price(side, _floor(stop, tick), client.mark_price(service.config.symbol), tick), tick)
    return client.place_close_algo_order(
        service.config.symbol, "SELL" if side == "LONG" else "BUY", "STOP_MARKET", trigger,
        f"bot-sl-{int(time.time() * 1000)}", close_position=True,
    )


def _place_partial(service: LiveTradingService, side: str, target: Decimal, quantity: Decimal, tick: Decimal) -> dict:
    client = service.client
    trigger = _floor(
        _safe_take_profit_price(side, _floor(target, tick), client.mark_price(service.config.symbol), tick), tick,
    )
    return client.place_close_algo_order(
        service.config.symbol, "SELL" if side == "LONG" else "BUY", "TAKE_PROFIT_MARKET", trigger,
        f"bot-tp1-{int(time.time() * 1000)}", quantity=quantity,
    )


def _apply_exchange_fills(service: LiveTradingService, trade: Trade) -> None:
    avg_exit, gross_pnl, commission = service._sync_close_from_fills(trade)
    if gross_pnl is None:
        return
    trade.realized_pnl = gross_pnl - commission
    trade.fees = commission
    margin_basis = PaperTradingService._margin_basis(trade)
    trade.pnl_percent = trade.realized_pnl / margin_basis * 100 if margin_basis else Decimal("0")
    trade.save(update_fields=["realized_pnl", "fees", "pnl_percent"])


def close_live_trend_trade(service: LiveTradingService, trade: Trade, price: Decimal, reason: str) -> Trade:
    """Bot-initiated close (channel exit): market close, then book the real fills."""
    service.close_trade(trade, price, reason)
    _apply_exchange_fills(service, trade)
    return trade


def reconcile_live_trend_trade(service: LiveTradingService, trade: Trade, mark: float, spec) -> str | None:
    """Sync a live trend trade with its exchange position.

    Returns "closed" when the exchange stop closed it, "partial" when the
    partial take profit filled (the stop is then moved to entry), else None.
    """
    client = service.client
    symbol = service.config.symbol
    price = Decimal(str(mark))
    exchange_quantity = client.position_amount(symbol)
    if exchange_quantity <= 0:
        client.cancel_all_algo_orders(symbol)
        reason = "Profit lock" if trade.profit_lock_moved else "Breakeven stop" if trade.tp1_hit else "Stop loss"
        PaperTradingService.close_trade(trade, price, reason)
        _apply_exchange_fills(service, trade)
        return "closed"
    result = None
    if spec.arm_r and not trade.profit_lock_moved and target_hit(trade.side, mark, float(trade.take_profit_1)):
        previous = trade.stop_loss
        adverse_funding = trade_adverse_funding_per_unit(client, trade)
        trade.stop_loss = locked_stop(
            spec,
            trade.side,
            trade.entry_price,
            adverse_funding_per_unit=adverse_funding,
            reference_price=price,
        )
        try:
            placed = service._move_stop_loss(trade)
        except Exception:
            # Cancel/replace may fail after cancellation. Restore protection if missing.
            trade.stop_loss = previous
            orders = client.get_open_algo_orders(symbol)
            if not any(str(o.get("closePosition")).lower() == "true" for o in orders):
                try:
                    place_stop(service, trade.side, previous)
                except Exception:
                    close_live_trend_trade(service, trade, price, "Stop restoration failed")
                    return "closed"
            raise
        trade.stop_loss = placed if placed is not None else trade.stop_loss
        trade.profit_lock_moved = True
        trade.save(update_fields=["profit_lock_moved", "stop_loss"])
        result = "locked"
    if spec.partial_r and not trade.tp1_hit and exchange_quantity < trade.remaining_quantity:
        closed_quantity = trade.remaining_quantity - exchange_quantity
        direction = Decimal("1") if trade.side == Trade.Side.LONG else Decimal("-1")
        # Estimate until the final close books the exact exchange fills.
        trade.realized_pnl += (
            (trade.take_profit_1 - trade.entry_price) * closed_quantity * direction
            - trade.take_profit_1 * closed_quantity * TAKER_FEE_RATE
        )
        trade.fees += trade.take_profit_1 * closed_quantity * TAKER_FEE_RATE
        trade.remaining_quantity = exchange_quantity
        trade.tp1_hit = True
        trade.breakeven_moved = True
        trade.stop_loss = trade.entry_price
        trade.save()
        service._move_stop_loss(trade)
        result = "partial"
    PaperTradingService.refresh_unrealized_pnl(trade, mark)
    return result


__all__ = [
    "ExistingExchangePosition",
    "LiveTradingDisabled",
    "close_live_trend_trade",
    "entry_service",
    "management_service",
    "open_live_trend_trade",
    "reconcile_live_trend_trade",
    "wants_live",
]
