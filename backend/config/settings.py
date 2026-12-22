import os
from pathlib import Path

import dj_database_url
from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent
if not Path("/.dockerenv").exists():
    local_env = dotenv_values(BASE_DIR.parent / ".env")
    for key in (
        "DJANGO_SECRET_KEY",
        "BINANCE_TESTNET",
        "ENABLE_LIVE_TRADING",
        "FERNET_KEY",
        "CORS_ALLOWED_ORIGINS",
        "TRADING_FIXED_SYMBOLS",
        "TRADING_MAX_SPREAD_BPS",
    ):
        value = local_env.get(key)
        if value is not None:
            os.environ.setdefault(key, value)

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "unsafe-development-key")
DEBUG = os.getenv("DEBUG", "true").lower() == "true"
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "channels",
    "apps.accounts",
    "apps.trading",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}

AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
}

CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3333").split(",")
    if origin.strip()
]
# Django's CSRF middleware checks the Origin header against this list for any
# CSRF-protected view (e.g. /admin/ login) regardless of DRF/JWT auth, which
# doesn't enforce CSRF itself. Defaults to whatever CORS_ALLOWED_ORIGINS is
# set to — same trusted frontends, one env var — with an optional separate
# override via CSRF_TRUSTED_ORIGINS if they ever need to differ.
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CSRF_TRUSTED_ORIGINS", os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3333")
    ).split(",")
    if origin.strip()
]

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    }
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
TRADING_FIXED_SYMBOLS = tuple(dict.fromkeys(
    symbol.strip().upper()
    for symbol in os.getenv("TRADING_FIXED_SYMBOLS", "").split(",")
    if symbol.strip()
))
TRADING_MAX_SPREAD_BPS = float(os.getenv("TRADING_MAX_SPREAD_BPS", "5"))
CELERY_BEAT_SCHEDULE = {
    "run-active-bots": {
        "task": "apps.trading.tasks.run_active_bots",
        # 66+ scanner coins x ~7-8 Binance API calls each, every cycle, adds up
        # fast — 10s was enough to trip Binance's per-IP request-weight ban
        # (-1003 / HTTP 418) once bot cycles ran at their intended concurrency
        # instead of being backed up behind a Celery queue, at that coin count.
        # Reduced to 40 scanner coins (2026-0+9-21), so back to 10s — still
        # lower total request volume than the 66-coin/10s config that caused
        # the ban, but watch for -1003/418 if scanner coin count grows again.
        "schedule": 20.0,
    },
    "auto-register-top-movers": {
        "task": "apps.trading.tasks.auto_register_top_movers",
        "schedule": 900.0,
    },
    "cleanup-old-snapshots": {
        "task": "apps.trading.tasks.cleanup_old_snapshots",
        "schedule": 86400.0,  # once per day
    },
    "resolve-decision-outcomes": {
        "task": "apps.trading.tasks.resolve_decision_outcomes",
        # Grouped per symbol/interval (few kline requests per run); a Binance
        # ban just leaves outcomes pending until the next run.
        "schedule": 300.0,
    },
    "prune-signal-decisions": {
        "task": "apps.trading.tasks.prune_signal_decisions",
        "schedule": 86400.0,
    },
}
if TRADING_FIXED_SYMBOLS:
    del CELERY_BEAT_SCHEDULE["auto-register-top-movers"]
    CELERY_BEAT_SCHEDULE["update-streamed-paper-positions"] = {
        "task": "apps.trading.tasks.update_streamed_paper_positions",
        "schedule": 1.0,
        "options": {"expires": 2},
    }

BINANCE_TESTNET = os.getenv("BINANCE_TESTNET", "true").lower() == "true"
ENABLE_LIVE_TRADING = os.getenv("ENABLE_LIVE_TRADING", "false").lower() == "true"


def _optional_decimal_env(name):
    from decimal import Decimal, InvalidOperation

    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


# Initial position margin for configs that have none (seeded at server start by
# apply_trading_defaults, and the default for new configs). The Settings page owns it after that.
TRADING_DEFAULT_POSITION_MARGIN_USDT = _optional_decimal_env("TRADING_DEFAULT_POSITION_MARGIN_USDT")
TRADING_DEFAULT_LEVERAGE = int(os.getenv("TRADING_DEFAULT_LEVERAGE", "10"))
FERNET_KEY = os.getenv("FERNET_KEY", "")
