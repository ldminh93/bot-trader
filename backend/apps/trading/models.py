from django.contrib.auth import get_user_model
from django.core.validators import MinValueValidator
from django.db import models

User = get_user_model()


class UserBinanceCredential(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="binance_credential")
    api_key = models.CharField(max_length=255)
    api_secret_encrypted = models.TextField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class UserDiscordAlertConfig(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="discord_alert_config")
    webhook_url_encrypted = models.TextField(blank=True)
    is_enabled = models.BooleanField(default=False)
    notify_info = models.BooleanField(default=True)
    notify_warning = models.BooleanField(default=True)
    notify_error = models.BooleanField(default=True)
    notify_scanner_changes = models.BooleanField(default=True)
    error_escalation_enabled = models.BooleanField(default=True)
    error_escalation_threshold = models.PositiveSmallIntegerField(default=3)
    error_escalation_window_minutes = models.PositiveSmallIntegerField(default=15)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class AutoScannerSettings(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="auto_scanner_settings")
    enabled = models.BooleanField(default=False)
    top_n = models.PositiveSmallIntegerField(
        default=5,
        help_text="Number of top gainers and top losers to auto-register per run.",
    )
    quote_asset = models.CharField(max_length=12, default="USDT")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


def default_position_margin_usdt():
    from django.conf import settings

    return getattr(settings, "TRADING_DEFAULT_POSITION_MARGIN_USDT", None)


def default_leverage():
    from django.conf import settings

    return getattr(settings, "TRADING_DEFAULT_LEVERAGE", 10)


class TradingBotConfig(models.Model):
    class MarginType(models.TextChoices):
        ISOLATED = "isolated", "Isolated"
        CROSS = "cross", "Cross"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bot_configs")
    symbol = models.CharField(max_length=24, default="BTCUSDT")
    timeframe_signal = models.CharField(max_length=8, default="15m")
    timeframe_trend = models.CharField(max_length=8, default="1h")
    leverage = models.PositiveSmallIntegerField(default=default_leverage)
    margin_type = models.CharField(max_length=12, choices=MarginType.choices, default=MarginType.ISOLATED)
    risk_per_trade_percent = models.DecimalField(max_digits=5, decimal_places=2, default=1)
    max_daily_loss_percent = models.DecimalField(max_digits=5, decimal_places=2, default=3)
    daily_loss_limit_enabled = models.BooleanField(
        default=True,
        help_text="Block new entries once today's realized loss reaches max_daily_loss_percent of paper balance.",
    )
    max_margin_loss_percent = models.DecimalField(max_digits=5, decimal_places=2, default=20)
    entry_score_threshold = models.PositiveSmallIntegerField(default=55)
    max_open_positions = models.PositiveSmallIntegerField(
        default=5,
        help_text="Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    adx_min = models.DecimalField(max_digits=6, decimal_places=2, default=20)
    adx_period = models.PositiveSmallIntegerField(
        default=14,
        help_text="Lookback period (candles) used to calculate ADX/ATR. Was hardcoded to 14.",
    )
    atr_multiplier_sl = models.DecimalField(max_digits=6, decimal_places=2, default=0.5)
    atr_multiplier_tp = models.DecimalField(max_digits=6, decimal_places=2, default=3)
    use_trailing_stop = models.BooleanField(default=True)
    trailing_atr_multiplier = models.DecimalField(max_digits=6, decimal_places=2, default=1.2)
    enable_long = models.BooleanField(default=True)
    enable_short = models.BooleanField(default=True)
    require_trend_alignment = models.BooleanField(default=True)
    require_open_interest_confirmation = models.BooleanField(default=False)
    require_volume_confirmation = models.BooleanField(default=False)
    auto_regime_enabled = models.BooleanField(default=True)
    confidence_leverage_enabled = models.BooleanField(
        default=True,
        help_text="Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    min_effective_leverage = models.PositiveSmallIntegerField(
        default=0,
        help_text="Minimum leverage when confidence scaling is active. 0 = no floor (allow full scaling). "
        "Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    block_choppy_entries = models.BooleanField(
        default=False,
        help_text="Block new entries when the calculated regime is CHOPPY or PULLBACK (signal TF is sideways or weakening).",
    )
    block_sideway_entries = models.BooleanField(
        default=True,
        help_text="Skip new entries while the signal-timeframe trend state is SIDEWAY, including the "
        "pullback-recovery path (a recently-confirmed trend that has since cooled to SIDEWAY). "
        "These setups enter close to the anchor MA with a thin stop and have shown a worse win rate.",
    )
    use_closed_candle_confirmation = models.BooleanField(default=True)
    pullback_entry_enabled = models.BooleanField(default=True)
    max_entry_distance_atr = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    extended_move_lookback_candles = models.PositiveSmallIntegerField(
        default=20,
        help_text="Candles to look back for a big move that already happened before this entry "
        "(see extended_move_min_pct). 0 = disabled.",
    )
    extended_move_min_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=20,
        help_text="Minimum price move %% over extended_move_lookback_candles that counts as an "
        "already-completed move. If reached and the current candle isn't making a fresh "
        "high/low in that direction, the entry is blocked as chasing a finished move "
        "(e.g. shorting a coin that already dumped and is now just chopping near the low). "
        "Applies to both LONG and SHORT. 0 = disabled.",
    )
    macro_extension_max_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=10,
        help_text="Block entries when price is already more than this %% away from MA99 in the "
        "trade's direction (LONG: above, SHORT: below) — the trend is mature and the entry is "
        "late, even if price is back at MA25 after consolidating. 0 = disabled.",
    )
    long_window_move_lookback_candles = models.PositiveSmallIntegerField(
        default=72,
        help_text="Second, longer lookback for the already-completed-move check (see "
        "long_window_move_min_pct). Catches pumps/dumps that finished too long ago for "
        "extended_move_lookback_candles to see. 0 = disabled.",
    )
    long_window_move_min_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=12,
        help_text="Minimum price move %% over long_window_move_lookback_candles that counts as an "
        "already-completed move; same fresh-extreme rule as extended_move_min_pct. 0 = disabled.",
    )
    # ── SHORT-only tuning ────────────────────────────────────────────────────
    # Crypto downtrends behave asymmetrically to uptrends (fast dump, violent
    # mean-reversion bounce/short-squeeze) vs. an uptrend's longer grind, so
    # SHORT continuation entries have shown a structurally worse win rate
    # than the mirrored LONG case. These fields only ever feed the SHORT
    # branch of score_signal (see signal_service.py) — LONG entries are
    # governed exclusively by the shared fields above and are unaffected by
    # anything in this block.
    short_entry_score_threshold = models.PositiveSmallIntegerField(
        default=65,
        help_text="SHORT-only override of entry_score_threshold — a higher bar to compensate for "
        "SHORT's worse risk/reward (violent mean-reversion bounces). 0 = same threshold as LONG.",
    )
    short_extended_move_lookback_candles = models.PositiveSmallIntegerField(
        default=40,
        help_text="SHORT-only override of extended_move_lookback_candles. Dumps often take longer "
        "to finish than the shared lookback catches, so SHORT gets a longer window by default. "
        "0 = same lookback as LONG (extended_move_lookback_candles). Does not affect LONG.",
    )
    short_extended_move_fresh_extreme_buffer_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.3,
        help_text="SHORT-only: a 'fresh low' must undercut the prior low by at least this %% to "
        "count as the dump still actively happening, instead of a marginal stop-hunt wick during "
        "basing. 0 = any lower low counts (old behaviour). Does not affect LONG.",
    )
    short_funding_meaningful_threshold = models.DecimalField(
        max_digits=8,
        decimal_places=6,
        default=0.0003,
        help_text="SHORT-only: funding rate must exceed this (raw decimal, e.g. 0.0003 = 0.03%) to "
        "score as 'crowded long, favours short'. A barely-positive funding rate is normal baseline, "
        "not a squeeze signal. 0 = any positive funding counts (old behaviour). Does not affect LONG.",
    )
    short_rsi_oversold_max = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=25,
        help_text="SHORT-only: block new SHORT entries when RSI(14) is at/below this value — an "
        "already-oversold reading means the down move has likely already run its course, the same "
        "setup that tends to bounce into a loss. 0 = disabled. Does not affect LONG.",
    )
    is_running = models.BooleanField(default=False)
    auto_registered = models.BooleanField(
        default=False,
        help_text="True if this config was created by the top-movers auto-scanner (eligible for sync removal).",
    )
    admin_mirrored = models.BooleanField(
        default=False,
        help_text=(
            "True if this config was auto-created for a regular user because an admin "
            "has this coin (eligible for removal once no admin has it anymore). Never "
            "set on a coin the user added themselves."
        ),
    )

    class TopMoverSide(models.TextChoices):
        GAINER = "gainer", "Long (top gainer)"
        LOSER = "loser", "Short (top loser)"

    top_mover_side = models.CharField(
        max_length=8,
        choices=TopMoverSide.choices,
        null=True,
        blank=True,
        help_text="Which top-movers side (gainer/long or loser/short) this coin was registered from. Null for manually added coins.",
    )
    class StrategyMode(models.TextChoices):
        CLASSIC = "classic", "Classic MA signal (15m)"
        BREAKOUT_1H = "breakout_1h", "Breakout 1h with 4h trend, 30% at 1R"
        DONCHIAN_4H = "donchian_4h", "Donchian 4h trend following"

    strategy_mode = models.CharField(
        max_length=20,
        choices=StrategyMode.choices,
        default=StrategyMode.CLASSIC,
        help_text="Paper-only channel-breakout modes; see services/trend_strategy_service.py.",
    )
    live_mode_requested = models.BooleanField(
        default=False,
        help_text="Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    paper_balance = models.DecimalField(max_digits=20, decimal_places=8, default=10000)
    position_margin_usdt = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        null=True,
        blank=True,
        default=default_position_margin_usdt,
        help_text="Fixed margin allocated to each new position. Null uses risk-based sizing. "
        "Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    atr_min_percent = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=0,
        help_text="Minimum ATR as % of price. 0 disables the filter.",
    )
    require_4h_alignment = models.BooleanField(
        default=False,
        help_text="Require 4H trend to align with the signal before entering.",
    )
    auto_suppress_losing_tags = models.BooleanField(
        default=True,
        help_text="Block setup tags with negative net PnL over the last 20 trades for the same symbol, side and mode. "
        "Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    funding_rate_threshold = models.DecimalField(
        max_digits=8,
        decimal_places=6,
        default=0,
        help_text="Block LONG when funding > threshold, SHORT when < -threshold (raw decimal, e.g. 0.0005 = 0.05%). 0 = disabled.",
    )
    sl_cooldown_candles = models.PositiveSmallIntegerField(
        default=4,
        help_text="Candles to wait before re-entering after a stop loss hit. 0 = disabled.",
    )
    atr_spike_max_ratio = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=0,
        help_text="Block entry when ATR / ATR_MA20 exceeds this ratio (volatility spike). 0 = disabled.",
    )
    min_tf_alignment_score = models.PositiveSmallIntegerField(
        default=0,
        help_text="Minimum number of timeframes (0-3) aligned with signal direction. 0 = disabled.",
    )
    min_confidence_to_trade = models.PositiveSmallIntegerField(
        default=0,
        help_text="Block entries below this confidence score. 0 = disabled.",
    )
    allow_grade_d_entries = models.BooleanField(
        default=True,
        help_text="When off, new entries graded D (confidence less than 8 points above the entry "
        "threshold after regime/alignment adjustments) are skipped. Applies to mirrored follower "
        "entries too. Account-wide: applies to every scanner coin, kept in sync across all of a "
        "user's configs.",
    )
    auto_suppress_losing_symbols = models.BooleanField(
        default=False,
        help_text="Block this symbol when its last 20 closed trades in the current mode have negative net PnL. "
        "Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    partial_entry_enabled = models.BooleanField(
        default=False,
        help_text="Enter at partial_entry_size_pct% first; scale in the rest when price confirms above/below MA7.",
    )
    partial_entry_size_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=50,
        help_text="Percentage of planned quantity to enter initially (e.g. 50 = half size). Rest added on confirmation.",
    )
    max_consecutive_losses = models.PositiveSmallIntegerField(
        default=2,
        help_text="Pause new entries after N consecutive losses on this symbol. 0 = disabled.",
    )
    circuit_breaker_hours = models.DecimalField(
        max_digits=4, decimal_places=1, default=4,
        help_text="Hours to block new entries after hitting max_consecutive_losses.",
    )
    volume_spike_multiplier = models.DecimalField(
        max_digits=4, decimal_places=2, default=0,
        help_text="Require signal candle volume >= N × volume MA20 (e.g. 2.0). 0 = disabled.",
    )
    ma_slope_min_pct = models.DecimalField(
        max_digits=6, decimal_places=4, default=0,
        help_text="Minimum MA7 slope (% change per candle over 5 bars) in signal direction. 0 = disabled.",
    )
    adx_tp_high_threshold = models.PositiveSmallIntegerField(
        default=0,
        help_text="When ADX ≥ this, widen TP R-multiple by 33%. 0 = disabled.",
    )
    adx_tp_low_threshold = models.PositiveSmallIntegerField(
        default=0,
        help_text="When ADX ≤ this, narrow TP R-multiple by 33%. 0 = disabled.",
    )
    early_exit_min_conditions = models.PositiveSmallIntegerField(
        default=3,
        help_text="Conditions needed to trigger early exit (was hardcoded 2). Higher = less sensitive.",
    )
    early_exit_grace_candles = models.PositiveSmallIntegerField(
        default=2,
        help_text="Minimum 15m candles to wait after entry before early exit is allowed. 0 = no grace.",
    )
    early_exit_min_loss_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Early exit is suppressed until margin ROI drops below this negative threshold (e.g. 5 = -5%). 0 = disabled.",
    )
    require_confirmed_higher_tf = models.BooleanField(
        default=True,
        help_text="Require higher TF to be CONFIRMED_UPTREND/DOWNTREND (not weak/early). Blocks entries on weak trends.",
    )
    require_ma7_slope_confirmation = models.BooleanField(
        default=True,
        help_text="Require MA7 slope to point in the trade direction. Blocks entries where MA7 has flattened or turned against the trade.",
    )
    require_funding_confirmation = models.BooleanField(
        default=True,
        help_text="Require funding rate to be within the acceptable band. Blocks entries into crowded/overheated funding.",
    )
    tp3_trailing_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=3,
        help_text="Trailing stop % after TP3 price is reached. 0 = close immediately at TP3.",
    )
    early_breakeven_r = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=0,
        help_text="Move SL halfway to entry when profit reaches this R multiple. 0 = disabled.",
    )
    lock_profit_r = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=0,
        help_text="Lock in (lock_profit_r − 1) R of profit when price reaches this R multiple. 0 = disabled.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Fields that represent a single account-wide setting rather than a
    # per-coin one, even though each is stored as a column on this per-coin
    # row (no separate account-settings table exists). BotConfigView.put
    # propagates any change to one of these fields across every other
    # TradingBotConfig row for the same user; account_wide_defaults() below
    # is the read-side counterpart, used to seed a brand-new coin (manual add
    # or top-movers auto-sync) with the account's current shared value
    # instead of this model's per-field default.
    ACCOUNT_WIDE_FIELDS = (
        "live_mode_requested",
        "max_open_positions",
        "position_margin_usdt",
        "leverage",
        "confidence_leverage_enabled",
        "min_effective_leverage",
        "auto_suppress_losing_tags",
        "auto_suppress_losing_symbols",
        "enable_long",
        "enable_short",
        "allow_grade_d_entries",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "symbol"], name="unique_user_symbol_config")
        ]

    @classmethod
    def account_wide_defaults(cls, user) -> dict:
        # The most recently saved coin carries the operator's latest choice;
        # an arbitrary row could be one that was seeded with a stale value.
        existing = cls.objects.filter(user=user).order_by("-updated_at", "-pk").first()
        if not existing:
            return {}
        return {field: getattr(existing, field) for field in cls.ACCOUNT_WIDE_FIELDS}


class CoinCatalog(models.Model):
    """Admin-curated whitelist of symbols users are allowed to add to their own scanner."""

    symbol = models.CharField(max_length=24, unique=True)
    added_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["symbol"]

    def __str__(self) -> str:
        return self.symbol


class MarketSnapshot(models.Model):
    class Trend(models.TextChoices):
        SIDEWAY = "SIDEWAY", "Sideway"
        EARLY_UPTREND = "EARLY_UPTREND", "Early uptrend"
        CONFIRMED_UPTREND = "CONFIRMED_UPTREND", "Confirmed uptrend"
        WEAK_UPTREND = "WEAK_UPTREND", "Weak uptrend"
        EARLY_DOWNTREND = "EARLY_DOWNTREND", "Early downtrend"
        CONFIRMED_DOWNTREND = "CONFIRMED_DOWNTREND", "Confirmed downtrend"
        WEAK_DOWNTREND = "WEAK_DOWNTREND", "Weak downtrend"

    symbol = models.CharField(max_length=24, db_index=True)
    timeframe = models.CharField(max_length=8)
    price = models.DecimalField(max_digits=24, decimal_places=10)
    ma7 = models.DecimalField(max_digits=24, decimal_places=10, null=True)
    ma25 = models.DecimalField(max_digits=24, decimal_places=10, null=True)
    ma99 = models.DecimalField(max_digits=24, decimal_places=10, null=True)
    delta = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    cvd = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    open_interest = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    open_interest_change_percent = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    funding_rate = models.DecimalField(max_digits=14, decimal_places=10, default=0)
    top_trader_account_ratio = models.DecimalField(max_digits=14, decimal_places=8, default=0)
    top_trader_position_ratio = models.DecimalField(max_digits=14, decimal_places=8, default=0)
    adx = models.DecimalField(max_digits=12, decimal_places=6, null=True)
    atr = models.DecimalField(max_digits=24, decimal_places=10, null=True)
    volume = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    volume_ma20 = models.DecimalField(max_digits=28, decimal_places=10, null=True)
    trend = models.CharField(max_length=24, choices=Trend.choices, default=Trend.SIDEWAY)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # build_opportunity_scoreboard/collect_market_snapshot's "latest
            # snapshot for this symbol+timeframe" lookup only had the
            # standalone symbol/created_at indexes to work with, forcing a
            # slow scan+sort once this table grew into the millions of rows
            # (measured: single-digit-minute query times under production
            # load). A single composite index covering the exact filter+sort
            # this query runs lets Postgres satisfy it directly.
            models.Index(
                fields=["symbol", "timeframe", "-created_at"],
                name="trading_snap_sym_tf_idx",
            ),
        ]


class Trade(models.Model):
    class Side(models.TextChoices):
        LONG = "LONG", "Long"
        SHORT = "SHORT", "Short"

    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        CLOSED = "CLOSED", "Closed"
        CANCELLED = "CANCELLED", "Cancelled"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="trades")
    symbol = models.CharField(max_length=24, db_index=True)
    side = models.CharField(max_length=8, choices=Side.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    entry_price = models.DecimalField(max_digits=24, decimal_places=10)
    exit_price = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    quantity = models.DecimalField(
        max_digits=24,
        decimal_places=10,
        validators=[MinValueValidator(0)],
    )
    remaining_quantity = models.DecimalField(max_digits=24, decimal_places=10, default=0)
    leverage = models.PositiveSmallIntegerField(default=1)
    stop_loss = models.DecimalField(max_digits=24, decimal_places=10)
    take_profit_1 = models.DecimalField(max_digits=24, decimal_places=10)
    take_profit_2 = models.DecimalField(max_digits=24, decimal_places=10)
    take_profit_3 = models.DecimalField(max_digits=24, decimal_places=10)
    realized_pnl = models.DecimalField(max_digits=24, decimal_places=10, default=0)
    unrealized_pnl = models.DecimalField(max_digits=24, decimal_places=10, default=0)
    pnl_percent = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    fees = models.DecimalField(max_digits=24, decimal_places=10, default=0)
    open_reason = models.TextField()
    close_reason = models.TextField(blank=True)
    setup_tags = models.JSONField(default=list, blank=True)
    replay_payload = models.JSONField(default=dict, blank=True)
    is_paper = models.BooleanField(default=True)
    tp1_hit = models.BooleanField(default=False)
    tp2_hit = models.BooleanField(default=False)
    tp3_hit = models.BooleanField(default=False)
    tp3_trail_price = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    initial_stop_loss = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    early_breakeven_moved = models.BooleanField(default=False)
    breakeven_moved = models.BooleanField(default=False)
    profit_lock_moved = models.BooleanField(default=False)
    partial_entry_filled = models.BooleanField(
        default=True,
        help_text="False while waiting for scale-in confirmation after a partial entry.",
    )
    opened_at = models.DateTimeField(auto_now_add=True)

    closed_at = models.DateTimeField(null=True, blank=True)

    # Diagnostics (spec 004). All nullable: legacy trades have no excursion
    # data and must read as "unavailable", never as zero. MFE/MAE are both
    # non-negative magnitudes (best / worst move against entry), in percent of
    # entry price and in multiples of the initial risk per unit.
    r_multiple = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    mfe_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    mae_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    mfe_r = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    mae_r = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        indexes = [
            # TradesView's unscoped "this user's trades, newest first" query
            # only had the standalone user_id (FK) index to work with, so
            # Postgres filtered by user then filesorted every matching row by
            # opened_at. This composite lets it satisfy filter+sort in one
            # index scan.
            models.Index(fields=["user", "-opened_at"], name="trade_user_opened_at_idx"),
            # Open-position checks (has_open_position, open_count, the bot
            # loop's daily-loss/open-position lookups) filter on user+status
            # without caring about order; a plain user_id index still forces
            # a scan across all of that user's historical trades to find the
            # (usually few) OPEN ones.
            models.Index(fields=["user", "status"], name="trade_user_status_idx"),
            # Calendar/date-scoped and range-scoped trade queries bucket
            # CLOSED trades by closed_at. Paired with the range-comparison
            # rewrite in TradesView (avoiding the __date cast, which a plain
            # btree index can't be used through), this lets those queries hit
            # the index instead of scanning the whole table.
            models.Index(fields=["user", "closed_at"], name="trade_user_closed_at_idx"),
        ]


class TradeSnapshot(models.Model):
    """Order-flow/positioning readings captured once per bot cycle while a
    trade is OPEN, so the Trade History view can chart how delta/CVD/open
    interest/L-S ratios evolved over that specific trade's lifetime — the
    trade-agnostic MarketSnapshot rows don't retain that per-trade history."""

    trade = models.ForeignKey(Trade, on_delete=models.CASCADE, related_name="snapshots")
    price = models.DecimalField(max_digits=24, decimal_places=10)
    delta = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    cvd = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    open_interest = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    open_interest_change_percent = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    funding_rate = models.DecimalField(max_digits=14, decimal_places=10, default=0)
    top_trader_account_ratio = models.DecimalField(max_digits=14, decimal_places=8, default=0)
    top_trader_position_ratio = models.DecimalField(max_digits=14, decimal_places=8, default=0)
    volume = models.DecimalField(max_digits=28, decimal_places=10, default=0)
    volume_ma20 = models.DecimalField(max_digits=28, decimal_places=10, null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]


class BotLog(models.Model):
    class Level(models.TextChoices):
        INFO = "INFO", "Info"
        WARNING = "WARNING", "Warning"
        ERROR = "ERROR", "Error"

    class Category(models.TextChoices):
        TRADE = "TRADE", "Trade"
        SCANNER = "SCANNER", "Scanner"
        SYSTEM = "SYSTEM", "System"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bot_logs")
    symbol = models.CharField(max_length=24)
    level = models.CharField(max_length=12, choices=Level.choices, default=Level.INFO)
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.SYSTEM)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class SignalDecision(models.Model):
    """One entry decision for a symbol/side candidate in a bot cycle — either
    TAKEN or rejected by a named gate (see decision_ledger_service.GateCode).
    Forward outcomes (1h/4h/24h) are filled in later by outcome_service so a
    gate's value (would the blocked entry have won?) can be measured."""

    TAKEN = "taken"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="signal_decisions")
    config = models.ForeignKey(
        TradingBotConfig, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    symbol = models.CharField(max_length=24)
    side = models.CharField(max_length=8)
    result = models.CharField(max_length=40)
    is_paper = models.BooleanField(default=True)
    score = models.SmallIntegerField(default=0)
    confidence = models.SmallIntegerField(default=0)
    grade = models.CharField(max_length=2, blank=True, default="")
    regime = models.CharField(max_length=24, blank=True, default="")
    setup_tags = models.JSONField(default=list, blank=True)
    price = models.DecimalField(max_digits=24, decimal_places=10)
    ref_stop = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    ref_tp1 = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    levels_source = models.CharField(max_length=12, default="none")
    # Signal-timeframe ATR at decision time, so forward outcomes can be replayed
    # against any stop distance (diagnostics level sweep). Null on older rows.
    atr = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    signal_candle_ts = models.BigIntegerField(default=0)
    trade = models.ForeignKey(
        Trade, on_delete=models.SET_NULL, null=True, blank=True, related_name="decisions"
    )
    outcome_1h = models.JSONField(default=dict, blank=True)
    outcome_4h = models.JSONField(default=dict, blank=True)
    outcome_24h = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["config", "side", "result", "signal_candle_ts"],
                name="signal_decision_dedupe_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="sigdec_user_created_idx"),
            models.Index(fields=["user", "result", "-created_at"], name="sigdec_user_result_idx"),
        ]
