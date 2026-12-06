from collections.abc import Mapping
import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from config.database import (
    build_databases,
    resolve_database_configuration,
    resolve_db_mode,
)

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DEV_FALLBACK_SECRET_KEY = "django-insecure-dev-key-change-in-prod"
INSECURE_SECRET_KEY_PLACEHOLDERS = frozenset(
    {
        DEV_FALLBACK_SECRET_KEY,
        "your-dev-secret-key",
        "your-secret-key",
        "<generate-strong-random-secret-key>",
        "changeme",
        "secret",
    }
)


def resolve_debug(environ: Mapping[str, str] | None = None) -> bool:
    """Resolve DEBUG from DJANGO_DEBUG, defaulting safely to False when unset or '0'."""
    env = os.environ if environ is None else environ
    raw_debug = (env.get("DJANGO_DEBUG") or "0").strip().lower()
    return raw_debug in ("1", "true", "yes", "on")


def resolve_secret_key(
    environ: Mapping[str, str] | None = None,
    *,
    debug: bool = False,
) -> str:
    """
    Read SECRET_KEY from EMPATH_SECRET_KEY (or SECRET_KEY).
    Raises ImproperlyConfigured when DEBUG is False and the key is missing, blank,
    or using an insecure development/template placeholder.
    """
    env = os.environ if environ is None else environ
    raw_key = (env.get("EMPATH_SECRET_KEY") or env.get("SECRET_KEY") or "").strip()

    if not debug:
        if (
            not raw_key
            or raw_key.lower() in INSECURE_SECRET_KEY_PLACEHOLDERS
            or raw_key.lower().startswith("django-insecure-")
        ):
            raise ImproperlyConfigured(
                "EMPATH_SECRET_KEY must be set to a strong, non-placeholder secret key in "
                "environment variables when DJANGO_DEBUG=0 (production mode)."
            )
        return raw_key

    return raw_key or DEV_FALLBACK_SECRET_KEY


def _normalize_host_entry(raw_host: str) -> str:
    cleaned = (raw_host or "").strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        parsed = urlsplit(cleaned)
        cleaned = (parsed.hostname or "").strip()
    else:
        cleaned = cleaned.split("/", 1)[0].strip()
    return cleaned


def build_allowed_hosts(environ: Mapping[str, str] | None = None) -> list[str]:
    """Build ALLOWED_HOSTS from local defaults, DJANGO_ALLOWED_HOSTS / ALLOWED_HOSTS, and RENDER_EXTERNAL_HOSTNAME."""
    env = os.environ if environ is None else environ
    hosts = ["127.0.0.1", "localhost"]
    for env_key in ("DJANGO_ALLOWED_HOSTS", "ALLOWED_HOSTS"):
        for raw_host in env.get(env_key, "").split(","):
            normalized = _normalize_host_entry(raw_host)
            if normalized:
                hosts.append(normalized)
    render_hostname = _normalize_host_entry(env.get("RENDER_EXTERNAL_HOSTNAME", ""))
    if render_hostname:
        hosts.append(render_hostname)
    return list(dict.fromkeys(hosts))


def build_csrf_trusted_origins(environ: Mapping[str, str] | None = None) -> list[str]:
    """Build CSRF_TRUSTED_ORIGINS from RENDER_EXTERNAL_HOSTNAME and DJANGO_CSRF_TRUSTED_ORIGINS / CSRF_TRUSTED_ORIGINS."""
    env = os.environ if environ is None else environ
    origins: list[str] = []
    render_hostname = env.get("RENDER_EXTERNAL_HOSTNAME", "").strip().rstrip("/")
    if render_hostname:
        if render_hostname.startswith(("http://", "https://")):
            origins.append(render_hostname)
        else:
            origins.append(f"https://{render_hostname}")
    for env_key in ("DJANGO_CSRF_TRUSTED_ORIGINS", "CSRF_TRUSTED_ORIGINS"):
        for raw_origin in env.get(env_key, "").split(","):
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


def resolve_hsts_seconds(
    environ: Mapping[str, str] | None = None,
    *,
    debug: bool = False,
) -> int:
    """Enable HSTS in production (DEBUG=False) unless explicitly overridden via DJANGO_SECURE_HSTS_SECONDS."""
    if debug:
        return 0
    env = os.environ if environ is None else environ
    raw_hsts = (env.get("DJANGO_SECURE_HSTS_SECONDS") or "").strip()
    if raw_hsts:
        try:
            return max(0, int(raw_hsts))
        except ValueError:
            return 31_536_000
    return 31_536_000


def resolve_ssl_redirect(
    environ: Mapping[str, str] | None = None,
    *,
    debug: bool = False,
) -> bool:
    """
    Enable SECURE_SSL_REDIRECT automatically on Render HTTPS when DEBUG=False (or when
    DJANGO_SECURE_SSL_REDIRECT=1), while keeping local HTTP checks free of 301 loops.
    """
    if debug:
        return False
    env = os.environ if environ is None else environ
    raw_flag = (env.get("DJANGO_SECURE_SSL_REDIRECT") or "").strip().lower()
    if raw_flag in ("1", "true", "yes", "on"):
        return True
    if raw_flag in ("0", "false", "no", "off"):
        return False
    return bool((env.get("RENDER_EXTERNAL_HOSTNAME") or "").strip())


DEBUG = resolve_debug(os.environ)
SECRET_KEY = resolve_secret_key(os.environ, debug=DEBUG)

ALLOWED_HOSTS = build_allowed_hosts(os.environ)
CSRF_TRUSTED_ORIGINS = build_csrf_trusted_origins(os.environ)

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = resolve_ssl_redirect(os.environ, debug=DEBUG)
SECURE_HSTS_SECONDS = resolve_hsts_seconds(os.environ, debug=DEBUG)
SECURE_HSTS_INCLUDE_SUBDOMAINS = SECURE_HSTS_SECONDS > 0
SECURE_HSTS_PRELOAD = SECURE_HSTS_SECONDS > 0
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = "Lax"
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
ASGI_APPLICATION = "config.asgi.application"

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