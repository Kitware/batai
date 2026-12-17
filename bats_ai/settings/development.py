from __future__ import annotations

from django_extensions.utils import InternalIPS

from .base import *

# Import these afterwards, to override
from resonant_settings.development.celery import *
from resonant_settings.development.debug_toolbar import *
from resonant_settings.development.minio_storage import *

INSTALLED_APPS += [
    "debug_toolbar",
    "django_browser_reload",
]
# Force WhiteNoise to serve static files, even when using "manage.py runserver_plus"
staticfiles_index = INSTALLED_APPS.index("django.contrib.staticfiles")
INSTALLED_APPS.insert(staticfiles_index, "whitenoise.runserver_nostatic")

# Include Debug Toolbar middleware as early as possible in the list.
# However, it must come after any other middleware that encodes the response's content,
# such as GZipMiddleware.
MIDDLEWARE.insert(
    MIDDLEWARE.index("django.middleware.gzip.GZipMiddleware") + 1,
    "debug_toolbar.middleware.DebugToolbarMiddleware",
)
# Should be listed after middleware that encode the response.
MIDDLEWARE += [
    "django_browser_reload.middleware.BrowserReloadMiddleware",
]

# DEBUG is not enabled for testing, to maintain parity with production.
# Also, do not directly reference DEBUG when toggling application features; it's more sustainable
# to add new settings as individual feature flags.
DEBUG = True

# base.py's 10-minute CONN_MAX_AGE is right for a production WSGI server that reuses
# worker threads across many requests. runserver_plus (Werkzeug) spawns a new thread
# per request instead, so each connection's "close if too old" check never gets a
# second chance to run on that thread - the connection just stays open indefinitely
# once the thread exits, since nothing else closes it. Under frequent polling this
# silently exhausts Postgres's max_connections. Closing on every request instead
# costs a few ms of reconnect overhead, unnoticeable for a single local developer.
DATABASES["default"]["CONN_MAX_AGE"] = 0

SECRET_KEY = "insecure-secret"

# This is typically only overridden when running from Docker.
INTERNAL_IPS = InternalIPS(env.list("DJANGO_INTERNAL_IPS", cast=str, default=["127.0.0.1"]))
CORS_ALLOWED_ORIGIN_REGEXES = env.list(
    "DJANGO_CORS_ALLOWED_ORIGIN_REGEXES",
    cast=str,
    default=[r"^http://localhost:\d+$", r"^http://127\.0\.0\.1:\d+$"],
)

STORAGES["default"] = {
    "BACKEND": "minio_storage.storage.MinioMediaStorage",
}

MAILERS: dict[str, dict[str, Any]] = {
    "default": {
        "BACKEND": "django.core.mail.backends.console.EmailBackend",
    },
}

OAUTH2_PROVIDER["ALLOWED_REDIRECT_URI_SCHEMES"] = ["http", "https"]
# In development, always present the approval dialog
OAUTH2_PROVIDER["REQUEST_APPROVAL_PROMPT"] = "force"

SHELL_PLUS_IMPORTS = [
    "from bats_ai.core import tasks",
]

BATAI_NABAT_OIDC_CLIENT_ID: str = env.str("DJANGO_BATAI_NABAT_OIDC_CLIENT_ID", default="batai")
BATAI_NABAT_OIDC_CLIENT_SECRET: str = env.str(
    "DJANGO_BATAI_NABAT_OIDC_CLIENT_SECRET", default="batai-local-dev-secret"
)
BATAI_NABAT_OIDC_ISSUER: str = env.str(
    "DJANGO_BATAI_NABAT_OIDC_ISSUER", default="http://localhost:8081/auth/realms/NABAT"
)
BATAI_NABAT_OIDC_BASE_URL: str = env.str(
    "DJANGO_BATAI_NABAT_OIDC_BASE_URL", default="http://localhost:8081/auth/realms/NABAT"
)
