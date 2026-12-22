from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ...models import TradingBotConfig
from ...services.coin_mirror_service import mirror_admin_coins_to_regular_users


class Command(BaseCommand):
    help = "Configure the selected admin's fixed-symbol scanner."

    def add_arguments(self, parser):
        parser.add_argument("username", help="Username of the admin who generates signals")

    def handle(self, *args, **options):
        symbols = settings.TRADING_FIXED_SYMBOLS
        if not symbols:
            raise CommandError("Set TRADING_FIXED_SYMBOLS before configuring the scanner.")
        user_model = get_user_model()
        try:
            user = user_model.objects.get(**{user_model.USERNAME_FIELD: options["username"], "is_staff": True})
        except user_model.DoesNotExist as exc:
            raise CommandError("Admin account not found.") from exc

        with transaction.atomic():
            TradingBotConfig.objects.filter(user=user).exclude(symbol__in=symbols).update(is_running=False)
            for symbol in symbols:
                TradingBotConfig.objects.update_or_create(
                    user=user,
                    symbol=symbol,
                    defaults={
                        "is_running": True,
                        "strategy_mode": TradingBotConfig.StrategyMode.BREAKOUT_1H,
                    },
                )
        mirror_admin_coins_to_regular_users()
        self.stdout.write(self.style.SUCCESS(f"Scanner configured for {', '.join(symbols)}."))
