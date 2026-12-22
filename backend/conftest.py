import pytest


@pytest.fixture(autouse=True)
def _neutral_position_defaults(settings):
    # Tests must not depend on the sizing defaults in the local .env.
    settings.TRADING_DEFAULT_POSITION_MARGIN_USDT = None
    settings.TRADING_DEFAULT_LEVERAGE = 10
