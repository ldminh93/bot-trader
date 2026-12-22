import re

from rest_framework import serializers

from .models import (
    AutoScannerSettings,
    BotLog,
    CoinCatalog,
    MarketSnapshot,
    Trade,
    TradeSnapshot,
    TradingBotConfig,
    UserDiscordAlertConfig,
)


class CoinCatalogSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoinCatalog
        fields = ("symbol", "created_at")
        read_only_fields = ("created_at",)

    def validate_symbol(self, value: str) -> str:
        normalized = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{1,20}USDT", normalized):
            raise serializers.ValidationError("Symbol must be a valid USDT futures pair, for example BTCUSDT")
        return normalized


class TradingBotConfigSerializer(serializers.ModelSerializer):
    live_trading_available = serializers.SerializerMethodField()
    live_trading_message = serializers.SerializerMethodField()

    class Meta:
        model = TradingBotConfig
        exclude = ("user",)
        read_only_fields = (
            "is_running",
            "auto_registered",
            "admin_mirrored",
            "top_mover_side",
            "created_at",
            "updated_at",
            "live_trading_available",
            "live_trading_message",
        )

    def _live_trading_status(self, obj) -> tuple[bool, str]:
        from django.conf import settings

        from .services.credential_service import decrypt_secret

        if not settings.ENABLE_LIVE_TRADING:
            return False, "Live trading is disabled by the server."
        venue = "Binance Testnet" if settings.BINANCE_TESTNET else "Binance Mainnet (real funds)"
        credential = getattr(obj.user, "binance_credential", None)
        if not credential or not credential.is_active:
            return False, f"Store an active API credential for {venue}."
        try:
            decrypt_secret(credential.api_secret_encrypted)
        except ValueError:
            return False, "Re-save the Binance API key and secret, then test the connection."
        if obj.live_mode_requested:
            return True, f"Live mode enabled on {venue}."
        return True, f"API credential stored for {venue}. Test the connection before enabling live mode."

    def get_live_trading_available(self, obj) -> bool:
        return self._live_trading_status(obj)[0]

    def get_live_trading_message(self, obj) -> str:
        return self._live_trading_status(obj)[1]

    def validate_symbol(self, value: str) -> str:
        normalized = value.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{1,20}USDT", normalized):
            raise serializers.ValidationError("Symbol must be a valid USDT futures pair, for example BTCUSDT")
        return normalized

    def validate_timeframe_signal(self, value: str) -> str:
        allowed = {"1m", "3m", "5m", "15m", "30m", "1h", "4h"}
        if value not in allowed:
            raise serializers.ValidationError(f"Signal timeframe must be one of: {', '.join(sorted(allowed))}")
        return value

    def validate_timeframe_trend(self, value: str) -> str:
        allowed = {"15m", "30m", "1h", "4h"}
        if value not in allowed:
            raise serializers.ValidationError(f"Trend timeframe must be one of: {', '.join(sorted(allowed))}")
        return value

    def validate_leverage(self, value: int) -> int:
        if value < 1 or value > 125:
            raise serializers.ValidationError("Leverage must be between 1x and 125x")
        return value

    def validate_position_margin_usdt(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError("Position margin must be greater than 0 USDT")
        return value

    def validate_atr_multiplier_sl(self, value):
        if value < 0 or value > 2:
            raise serializers.ValidationError("SL ATR buffer must be between 0 and 2")
        return value

    def validate_atr_multiplier_tp(self, value):
        if value < 1 or value > 6:
            raise serializers.ValidationError("TP3 risk multiple must be between 1 and 6")
        return value

    def validate_max_open_positions(self, value: int) -> int:
        if value < 1 or value > 20:
            raise serializers.ValidationError("Maximum open positions must be between 1 and 20")
        return value

    def validate_max_margin_loss_percent(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError("Margin loss cap must be between 0% and 100%")
        return value

    def validate_entry_score_threshold(self, value: int) -> int:
        if value < 20 or value > 90:
            raise serializers.ValidationError("Entry score threshold must be between 20 and 90")
        return value

    def validate_max_entry_distance_atr(self, value):
        if value < 0.2 or value > 5:
            raise serializers.ValidationError("Max entry distance must be between 0.2 ATR and 5 ATR")
        return value

    def validate_extended_move_lookback_candles(self, value: int) -> int:
        if value < 0 or value > 200:
            raise serializers.ValidationError("Extended-move lookback must be between 0 and 200 candles")
        return value

    def validate_extended_move_min_pct(self, value):
        if value < 0 or value > 50:
            raise serializers.ValidationError("Extended-move threshold must be between 0% and 50%")
        return value

    def validate_macro_extension_max_pct(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError("MA99 extension limit must be between 0% and 100%")
        return value

    def validate_long_window_move_lookback_candles(self, value: int) -> int:
        if value < 0 or value > 200:
            raise serializers.ValidationError("Long-window lookback must be between 0 and 200 candles")
        return value

    def validate_long_window_move_min_pct(self, value):
        if value < 0 or value > 50:
            raise serializers.ValidationError("Long-window threshold must be between 0% and 50%")
        return value

    def validate_short_entry_score_threshold(self, value: int) -> int:
        if value != 0 and (value < 20 or value > 90):
            raise serializers.ValidationError(
                "SHORT entry score threshold must be 0 (disabled) or between 20 and 90"
            )
        return value

    def validate_short_extended_move_lookback_candles(self, value: int) -> int:
        if value < 0 or value > 200:
            raise serializers.ValidationError(
                "SHORT extended-move lookback must be between 0 and 200 candles"
            )
        return value

    def validate_short_extended_move_fresh_extreme_buffer_pct(self, value):
        if value < 0 or value > 10:
            raise serializers.ValidationError(
                "SHORT fresh-extreme buffer must be between 0% and 10%"
            )
        return value

    def validate_short_funding_meaningful_threshold(self, value):
        if value < 0 or value > 0.01:
            raise serializers.ValidationError(
                "SHORT funding-meaningful threshold must be between 0 and 0.01 (1%)"
            )
        return value

    def validate_short_rsi_oversold_max(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError(
                "SHORT RSI oversold max must be between 0 and 100"
            )
        return value


class AutoScannerSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutoScannerSettings
        fields = ("enabled", "top_n", "quote_asset", "last_synced_at")
        read_only_fields = ("last_synced_at",)

    def validate_top_n(self, value: int) -> int:
        if value < 1 or value > 30:
            raise serializers.ValidationError("Top N must be between 1 and 30")
        return value

    def validate_quote_asset(self, value: str) -> str:
        return value.strip().upper()


class MarketSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = MarketSnapshot
        fields = "__all__"


class TradeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Trade
        fields = "__all__"
        read_only_fields = ("user", "r_multiple", "mfe_pct", "mae_pct", "mfe_r", "mae_r")


class TradeSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = TradeSnapshot
        fields = "__all__"


class BotLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = BotLog
        fields = "__all__"


class CredentialSerializer(serializers.Serializer):
    api_key = serializers.CharField(max_length=255, write_only=True)
    api_secret = serializers.CharField(max_length=255, write_only=True)
    is_active = serializers.BooleanField(default=True)


class DiscordAlertConfigSerializer(serializers.ModelSerializer):
    webhook_url = serializers.CharField(write_only=True, required=False, allow_blank=True)
    webhook_configured = serializers.SerializerMethodField()

    class Meta:
        model = UserDiscordAlertConfig
        fields = (
            "is_enabled",
            "notify_info",
            "notify_warning",
            "notify_error",
            "notify_scanner_changes",
            "error_escalation_enabled",
            "error_escalation_threshold",
            "error_escalation_window_minutes",
            "webhook_url",
            "webhook_configured",
        )
        read_only_fields = ("webhook_configured",)

    def get_webhook_configured(self, obj) -> bool:
        return bool(obj.webhook_url_encrypted)

    def validate_error_escalation_threshold(self, value: int) -> int:
        if value < 2 or value > 20:
            raise serializers.ValidationError("Error escalation threshold must be between 2 and 20")
        return value

    def validate_error_escalation_window_minutes(self, value: int) -> int:
        if value < 1 or value > 240:
            raise serializers.ValidationError("Error escalation window must be between 1 and 240 minutes")
        return value
