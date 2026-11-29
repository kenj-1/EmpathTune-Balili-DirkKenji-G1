from collections.abc import Mapping
import os
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

POSTGRES_MODES = ("", "postgres", "postgresql", "supabase")
LOCAL_MODES = ("local", "sqlite")

REQUIRED_POSTGRES_ENV_VARS = (
    "EMPATH_DB_HOST",
    "EMPATH_DB_NAME",
    "EMPATH_DB_USER",
    "EMPATH_DB_PASSWORD",
)

PLACEHOLDER_ENV_VARS = (
    "EMPATH_DB_HOST",
    "EMPATH_DB_PORT",
    "EMPATH_DB_NAME",
    "EMPATH_DB_USER",
    "EMPATH_DB_PASSWORD",
)

PLACEHOLDER_SUBSTRINGS = (
    "your-project-ref",
    "your_project_ref",
    "your-actual-project-ref",
    "your_actual_project_ref",
    "your-database-password",
    "your_database_password",
    "<project-ref>",
    "<your-project-ref>",
    "<your-database-password>",
)

DEFAULT_POSTGRES_PORT = "5432"
UNSUPPORTED_TRANSACTION_POOLER_PORT = "6543"
DEFAULT_CONNECT_TIMEOUT = 15


def resolve_db_mode(environ: Mapping[str, str] | None = None) -> str:
    """Resolve EMPATH_DB_MODE, strictly defaulting to 'postgres' when unset or blank."""
    env = os.environ if environ is None else environ
    raw_mode = env.get("EMPATH_DB_MODE", "")
    normalized_mode = (raw_mode or "").strip().lower()

    if normalized_mode in POSTGRES_MODES:
        return "postgres"
    if normalized_mode in LOCAL_MODES:
        return "local"

    raise ImproperlyConfigured(
        "Invalid EMPATH_DB_MODE. Expected 'postgres' (default, Supabase PostgreSQL) "
        "or 'local' (offline SQLite fallback)."
    )


def _contains_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(token in lowered for token in PLACEHOLDER_SUBSTRINGS)


def build_databases(
    environ: Mapping[str, str] | None = None,
    base_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Build and validate Django's DATABASES setting without exposing secret values."""
    env = os.environ if environ is None else environ
    resolved_base_dir = (
        Path(__file__).resolve().parent.parent if base_dir is None else Path(base_dir)
    )
    db_mode = resolve_db_mode(env)

    if db_mode == "local":
        return {
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": resolved_base_dir / "db.sqlite3",
            }
        }

    raw_port = (env.get("EMPATH_DB_PORT") or "").strip()
    db_port = raw_port or DEFAULT_POSTGRES_PORT

    if db_port == UNSUPPORTED_TRANSACTION_POOLER_PORT:
        raise ImproperlyConfigured(
            "EMPATH_DB_PORT=6543 (Supabase Transaction Pooler) is not supported for "
            "Django migrations and session management. Configure Supabase Session "
            "Pooler on port 5432 or a Direct Connection (port 5432) instead."
        )

    if not db_port.isdigit() or not (1 <= int(db_port) <= 65535):
        raise ImproperlyConfigured(
            "EMPATH_DB_PORT must be a valid TCP port number (use 5432 for Supabase "
            "Session Pooler or Direct Connection)."
        )

    missing_vars = [
        var_name
        for var_name in REQUIRED_POSTGRES_ENV_VARS
        if not (env.get(var_name) or "").strip()
    ]
    if missing_vars:
        raise ImproperlyConfigured(
            "Missing required Supabase PostgreSQL environment variable(s): "
            f"{', '.join(missing_vars)}. Copy .env.example to .env and configure your "
            "Supabase Session Pooler credentials (port 5432), or set "
            "EMPATH_DB_MODE=local for offline SQLite testing."
        )

    placeholder_vars = [
        var_name
        for var_name in PLACEHOLDER_ENV_VARS
        if _contains_placeholder((env.get(var_name) or "").strip())
    ]
    if placeholder_vars:
        raise ImproperlyConfigured(
            "Placeholder Supabase credential value(s) detected in: "
            f"{', '.join(placeholder_vars)}. Replace template placeholders (such as "
            "'your-project-ref', 'YOUR_ACTUAL_PROJECT_REF', or "
            "'your-database-password') in .env with live Supabase Session Pooler "
            "credentials on port 5432, or set EMPATH_DB_MODE=local for offline testing."
        )

    db_host = env["EMPATH_DB_HOST"].strip()
    db_name = env["EMPATH_DB_NAME"].strip()
    db_user = env["EMPATH_DB_USER"].strip()
    db_password = env["EMPATH_DB_PASSWORD"]

    return {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": db_name,
            "USER": db_user,
            "PASSWORD": db_password,
            "HOST": db_host,
            "PORT": db_port,
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {
                "sslmode": "require",
                "connect_timeout": DEFAULT_CONNECT_TIMEOUT,
            },
        }
    }
