from collections.abc import Mapping
import os
from pathlib import Path
from dotenv import load_dotenv

from config.database import (
    build_databases,
    resolve_database_configuration,
    resolve_db_mode,
)

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def build_allowed_hosts(environ: Mapping[str, str] | None = None) -> list[str]:
    """Build ALLOWED_HOSTS from local defaults, DJANGO_ALLOWED_HOSTS, and RENDER_EXTERNAL_HOSTNAME."""
    env = os.environ if environ is None else environ
    hosts = ["127.0.0.1", "localhost"]
    hosts.extend(
        host.strip()
        for host in env.get("DJANGO_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    )
    render_hostname = env.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
    if render_hostname:
        hosts.append(render_hostname)
    return list(dict.fromkeys(hosts))


def build_csrf_trusted_origins(environ: Mapping[str, str] | None = None) -> list[str]:
    """Build CSRF_TRUSTED_ORIGINS from RENDER_EXTERNAL_HOSTNAME and DJANGO_CSRF_TRUSTED_ORIGINS."""
    env = os.environ if environ is None else environ
    origins: list[str] = []
    render_hostname = env.get("RENDER_EXTERNAL_HOSTNAME", "").strip().rstrip("/")
    if render_hostname:
        if render_hostname.startswith(("http://", "https://")):
            origins.append(render_hostname)
        else:
            origins.append(f"https://{render_hostname}")
    for raw_origin in env.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(","):
        origin = raw_origin.strip().rstrip("/")
        if origin:
            if not origin.startswith(("http://", "https://")):
                origin = f"https://{origin}"
            origins.append(origin)
    return list(dict.fromkeys(origins))


def build_staticfiles_dirs(base_dir: Path) -> list[Path]:
    """Include BASE_DIR / 'static' only when present so collectstatic works in clean builds."""
    static_dir = Path(base_dir) / "static"
    return [static_dir] if static_dir.is_dir() else []


SECRET_KEY = os.environ.get("EMPATH_SECRET_KEY") or "django-insecure-dev-key-change-in-prod"
DEBUG = os.environ.get("DJANGO_DEBUG", "0").strip().lower() in ("1", "true", "yes", "on")

ALLOWED_HOSTS = build_allowed_hosts(os.environ)
CSRF_TRUSTED_ORIGINS = build_csrf_trusted_origins(os.environ)

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Local Apps
    "accounts",
    "dashboard",
    "music",
]

AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Database Configuration ('auto' tries Supabase PostgreSQL 5432 first, falls back to local SQLite)
_DB_RESOLUTION = resolve_database_configuration(os.environ, BASE_DIR)
DB_MODE = _DB_RESOLUTION.requested_mode
DATABASES = _DB_RESOLUTION.databases
DATABASE_ROUTERS = ["config.database.OutboxDatabaseRouter"]
ACTIVE_DB_BACKEND = _DB_RESOLUTION.active_backend
DB_FALLBACK_ACTIVE = _DB_RESOLUTION.used_fallback
DB_FALLBACK_REASON = _DB_RESOLUTION.fallback_reason

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = build_staticfiles_dirs(BASE_DIR)

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Auth Redirects
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard:router"
LOGOUT_REDIRECT_URL = "login"