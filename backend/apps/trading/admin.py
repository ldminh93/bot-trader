from django.contrib import admin

from .models import (
    BotLog,
    CoinCatalog,
    Trade,
    TradingBotConfig,
    UserBinanceCredential,
    UserDiscordAlertConfig,
)


@admin.register(UserBinanceCredential)
class UserBinanceCredentialAdmin(admin.ModelAdmin):
    list_display = ("user", "is_active", "created_at", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("user__username", "user__email")
    readonly_fields = ("created_at", "updated_at")


@admin.register(UserDiscordAlertConfig)
class UserDiscordAlertConfigAdmin(admin.ModelAdmin):
    list_display = (
        "user", "is_enabled", "notify_info", "notify_warning", "notify_error",
        "error_escalation_enabled", "error_escalation_threshold",
    )
    list_filter = ("is_enabled", "error_escalation_enabled")
    search_fields = ("user__username", "user__email")
    readonly_fields = ("created_at", "updated_at")


@admin.register(CoinCatalog)
class CoinCatalogAdmin(admin.ModelAdmin):
    list_display = ("symbol", "added_by", "created_at")
    search_fields = ("symbol",)
    readonly_fields = ("created_at",)


@admin.register(TradingBotConfig)
class TradingBotConfigAdmin(admin.ModelAdmin):
    list_display = (
        "user", "symbol", "strategy_mode",
        "is_running", "live_mode_requested", "leverage", "margin_type",
        "enable_long", "enable_short", "created_at",
    )
    list_filter = (
        "strategy_mode", "is_running", "live_mode_requested", "margin_type",
        "enable_long", "enable_short",
    )
    search_fields = ("user__username", "user__email", "symbol")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        ("Identity", {
            "fields": ("user", "symbol", "strategy_mode"),
        }),
        ("Mode", {
            "fields": ("is_running", "live_mode_requested", "paper_balance"),
        }),
        ("Position Sizing", {
            "fields": (
                "leverage", "margin_type", "risk_per_trade_percent",
                "position_margin_usdt", "max_open_positions",
            ),
        }),
        ("Risk & Direction", {
            "fields": (
                "daily_loss_limit_enabled", "max_daily_loss_percent",
                "enable_long", "enable_short",
            ),
        }),
        ("Timestamps", {
            "fields": ("created_at", "updated_at"),
        }),
    )


@admin.register(Trade)
class TradeAdmin(admin.ModelAdmin):
    list_display = (
        "user", "symbol", "side", "status", "entry_price", "exit_price",
        "quantity", "leverage", "realized_pnl", "pnl_percent",
        "is_paper", "profit_lock_moved", "opened_at", "closed_at",
    )
    list_filter = ("status", "side", "is_paper", "symbol", "profit_lock_moved")
    search_fields = ("user__username", "user__email", "symbol", "open_reason", "close_reason")
    readonly_fields = ("opened_at", "closed_at")
    date_hierarchy = "opened_at"


@admin.register(BotLog)
class BotLogAdmin(admin.ModelAdmin):
    list_display = ("user", "symbol", "level", "category", "message", "created_at")
    list_filter = ("level", "category", "symbol")
    search_fields = ("user__username", "user__email", "symbol", "message")
    readonly_fields = ("created_at",)
    date_hierarchy = "created_at"
