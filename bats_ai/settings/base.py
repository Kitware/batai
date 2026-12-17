from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import django_stubs_ext
from environ import Env
import osgeo

from resonant_settings.allauth import *
from resonant_settings.celery import *
from resonant_settings.django import *
from resonant_settings.django_extensions import *
from resonant_settings.logging import *
from resonant_settings.oauth_toolkit import *

django_stubs_ext.monkeypatch()

env = Env()

BASE_DIR = Path(__file__).resolve(strict=True).parent.parent.parent

ROOT_URLCONF = "bats_ai.urls"

WSGI_APPLICATION = "bats_ai.wsgi.application"

INSTALLED_APPS = [
    # Install local apps first, to ensure any overridden resources are found first
    "bats_ai.core.apps.CoreConfig",
    # Apps with overrides
    "auth_style",
    "resonant_settings.allauth_support",
    # Everything else
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "corsheaders",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.humanize",
    "django.contrib.messages",
    "django.contrib.postgres",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.staticfiles",
    "django_extensions",
    "oauth2_provider",
    "resonant_utils",
    "s3_file_field",
    # Bat AI
    "django.contrib.gis",
    "django_celery_results",
]

MIDDLEWARE = [
    # CorsMiddleware must be added before other response-generating middleware,
    # so it can potentially add CORS headers to those responses too.
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoiseMiddleware must be directly after SecurityMiddleware
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # GZipMiddleware can be after WhiteNoiseMiddleware, as WhiteNoise performs its own compression
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.contrib.sites.middleware.CurrentSiteMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]

# Internal datetimes are timezone-aware, so this only affects rendering and form input
TIME_ZONE = "UTC"

DATABASES = {
    "default": {
<<<<<<< before updating
        **env.db_url("DJANGO_DATABASE_URL", engine="django.contrib.gis.db.backends.postgis"),
        "CONN_MAX_AGE": timedelta(minutes=10).total_seconds(),
=======
        **env.db_url("DJANGO_DATABASE_URL", engine="django.db.backends.postgresql"),
        "CONN_MAX_AGE": dt.timedelta(minutes=10).total_seconds(),
>>>>>>> after updating
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STORAGES: dict[str, dict[str, Any]] = {
    # Inject the "default" storage in particular run configurations
    "staticfiles": {
        # CompressedManifestStaticFilesStorage does not work properly with drf-
        # https://github.com/axnsan12/drf-yasg/issues/761
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

STATIC_ROOT = BASE_DIR / "staticfiles"
# Django staticfiles auto-creates any intermediate directories, but do so here to prevent warnings.
STATIC_ROOT.mkdir(exist_ok=True)

BATAI_WEB_URL: str = env.url("DJANGO_BATAI_WEB_URL").geturl()

BATAI_NABAT_API_URL: str = env.str(
    "DJANGO_BATAI_NABAT_API_URL", default="https://api.sciencebase.gov/nabat-graphql/graphql"
)

# DJANGO_BATAI_NABAT_TASK_TIME_LIMIT: seconds a NABat recording processing task may run before
# it's stopped and marked as failed.
BATAI_NABAT_TASK_TIME_LIMIT: int = env.int("DJANGO_BATAI_NABAT_TASK_TIME_LIMIT", default=300)
# DJANGO_BATAI_NABAT_TASK_QUEUE_TIMEOUT: seconds a queued NABat recording processing task may wait
# for a worker before it's discarded and marked as failed.
BATAI_NABAT_TASK_QUEUE_TIMEOUT: int = env.int(
    "DJANGO_BATAI_NABAT_TASK_QUEUE_TIMEOUT", default=2 * 60 * 60
)

# DJANGO_BATAI_NABAT_TASK_MAX_FAILURES: how many times processing a NABat recording may fail in a
# way likely to recur (time limit, worker lost, spectrogram generation) before it stops being
# retried automatically. Opening the recording directly still retries it.
BATAI_NABAT_TASK_MAX_FAILURES: int = env.int("DJANGO_BATAI_NABAT_TASK_MAX_FAILURES", default=3)

# DJANGO_BATAI_SAVE_SPECTROGRAM_CONTOURS: when false (default), spectrogram tasks skip contour
# extraction and store empty PulseMetadata.contours.
BATAI_SAVE_SPECTROGRAM_CONTOURS: bool = env.bool(
    "DJANGO_BATAI_SAVE_SPECTROGRAM_CONTOURS", default=False
)

# DJANGO_BATAI_USE_ORIGINAL_SR_SPECTROGRAMS: when true, BatBot writes .origsr.jpg assets and
# spectrogram tasks store those images as the uncompressed/compressed spectrograms (and masks).
BATAI_USE_ORIGINAL_SR_SPECTROGRAMS: bool = env.bool(
    "DJANGO_BATAI_USE_ORIGINAL_SR_SPECTROGRAMS", default=True
)

# Django's docs suggest that STATIC_URL should be a relative path,
# for convenience serving a site on a subpath.
STATIC_URL = "static/"

# Make Django and Allauth redirects consistent, but both may be changed.
LOGIN_REDIRECT_URL = "/"
ACCOUNT_LOGOUT_REDIRECT_URL = "/"

CORS_ALLOWED_ORIGINS: list[str] = env.list("DJANGO_CORS_ALLOWED_ORIGINS", cast=str, default=[])
CORS_ALLOWED_ORIGIN_REGEXES: list[str] = env.list(
    "DJANGO_CORS_ALLOWED_ORIGIN_REGEXES", cast=str, default=[]
)

FILE_UPLOAD_HANDLERS = [
    # TODO: why is this needed? It excludes "MemoryFileUploadHandler"
    "django.core.files.uploadhandler.TemporaryFileUploadHandler",
]
CELERY_RESULT_BACKEND = "django-db"

CELERY_BEAT_SCHEDULE = {
    "delete-expired-files-daily": {
        "task": "bats_ai.tasks.periodic.delete_expired_exported_files",
        "schedule": 86400,  # every 24 hours (in seconds)
    },
}

GDAL_LIBRARY_PATH = osgeo.GDAL_LIBRARY_PATH
GEOS_LIBRARY_PATH = osgeo.GEOS_LIBRARY_PATH
