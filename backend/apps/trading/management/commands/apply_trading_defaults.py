from django.conf import settings
from django.core.management.base import BaseCommand

from ...models import TradingBotConfig


class Command(BaseCommand):
    help = (
        "Seed TRADING_DEFAULT_POSITION_MARGIN_USDT into bot configs that have no position margin yet. "
        "Runs at server start. A margin set on the Settings page (shared by every coin) is never overwritten."
    )

    def handle(self, *args, **options):
        margin = settings.TRADING_DEFAULT_POSITION_MARGIN_USDT
        if margin is None:
            self.stdout.write("TRADING_DEFAULT_POSITION_MARGIN_USDT is empty; nothing to seed.")
            return
        count = TradingBotConfig.objects.filter(position_margin_usdt__isnull=True).update(position_margin_usdt=margin)
        self.stdout.write(self.style.SUCCESS(
            f"Seeded position_margin_usdt={margin} into {count} bot config(s) without a margin; "
            "configs with a Settings-page margin were left unchanged."
        ))
