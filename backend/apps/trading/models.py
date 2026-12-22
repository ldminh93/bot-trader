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

    class StrategyMode(models.TextChoices):
        BREAKOUT_1H = "breakout_1h", "Breakout A (48h, 2x5m, lock 0.30%)"
        DONCHIAN_4H = "donchian_4h", "Donchian 4h trend following"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bot_configs")
    symbol = models.CharField(max_length=24, default="BTCUSDT")
    strategy_mode = models.CharField(
        max_length=20,
        choices=StrategyMode.choices,
        default=StrategyMode.BREAKOUT_1H,
        help_text="Channel-breakout modes; see services/trend_strategy_service.py.",
    )
    leverage = models.PositiveSmallIntegerField(default=default_leverage)
    margin_type = models.CharField(max_length=12, choices=MarginType.choices, default=MarginType.ISOLATED)
    risk_per_trade_percent = models.DecimalField(max_digits=5, decimal_places=2, default=1)
    max_daily_loss_percent = models.DecimalField(max_digits=5, decimal_places=2, default=3)
    daily_loss_limit_enabled = models.BooleanField(
        default=True,
        help_text="Block new entries once today's realized loss reaches max_daily_loss_percent of paper balance.",
    )
    max_open_positions = models.PositiveSmallIntegerField(
        default=5,
        help_text="Account-wide: applies to every scanner coin, kept in sync across all of a user's configs.",
    )
    enable_long = models.BooleanField(default=True)
    enable_short = models.BooleanField(default=True)
    is_running = models.BooleanField(default=False)
    admin_mirrored = models.BooleanField(
        default=False,
        help_text=(
            "True if this config was auto-created for a regular user because an admin "
            "has this coin (eligible for removal once no admin has it anymore). Never "
            "set on a coin the user added themselves."
        ),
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
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    ACCOUNT_WIDE_FIELDS = (
        "live_mode_requested",
        "max_open_positions",
        "position_margin_usdt",
        "leverage",
        "enable_long",
        "enable_short",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "symbol"], name="unique_user_symbol_config")
        ]

    @classmethod
    def account_wide_defaults(cls, user) -> dict:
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
    r_multiple = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    mfe_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    mae_pct = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    mfe_r = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    mae_r = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        indexes = [
            models.Index(fields=["user", "-opened_at"], name="trade_user_opened_at_idx"),
            models.Index(fields=["user", "status"], name="trade_user_status_idx"),
            models.Index(fields=["user", "closed_at"], name="trade_user_closed_at_idx"),
        ]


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
