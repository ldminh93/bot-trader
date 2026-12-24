from django.db import migrations, models


class Migration(migrations.Migration):
    """Label only: breakout_1h now enters on the 24h channel. No schema or data change."""

    dependencies = [
        ("trading", "0054_remove_classic_mode"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tradingbotconfig",
            name="strategy_mode",
            field=models.CharField(
                choices=[
                    ("breakout_1h", "Breakout A (24h, 2x5m, lock 0.30%)"),
                    ("donchian_4h", "Donchian 4h trend following"),
                ],
                default="breakout_1h",
                help_text="Channel-breakout modes; see services/trend_strategy_service.py.",
                max_length=20,
            ),
        ),
    ]
