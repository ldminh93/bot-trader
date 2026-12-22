import pytest


@pytest.fixture(autouse=True)
def _neutral_env_defaults(settings):
    # Tests must not depend on the sizing defaults or the fixed-symbol list in
    # the local .env; tests that need fixed-symbol mode set it themselves.
    settings.TRADING_DEFAULT_POSITION_MARGIN_USDT = None
    settings.TRADING_DEFAULT_LEVERAGE = 10
    settings.TRADING_FIXED_SYMBOLS = ()
