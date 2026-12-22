import re

from rest_framework import serializers

from .models import (
    BotLog,
    CoinCatalog,
    Trade,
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
            "admin_mirrored",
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

    def validate_leverage(self, value: int) -> int:
        if value < 1 or value > 125:
            raise serializers.ValidationError("Leverage must be between 1x and 125x")
        return value

    def validate_position_margin_usdt(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError("Position margin must be greater than 0 USDT")
        return value

    def validate_max_open_positions(self, value: int) -> int:
        if value < 1 or value > 20:
            raise serializers.ValidationError("Maximum open positions must be between 1 and 20")
        return value


class TradeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Trade
        fields = "__all__"
        read_only_fields = ("user", "r_multiple", "mfe_pct", "mae_pct", "mfe_r", "mae_r")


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
