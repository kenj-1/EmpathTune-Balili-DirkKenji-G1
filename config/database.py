from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import sys
from typing import Any
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

AUTO_MODES = ("", "auto")
POSTGRES_MODES = ("postgres", "postgresql", "supabase")
LOCAL_MODES = ("local", "sqlite", "sqlite3")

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
DEFAULT_FALLBACK_TIMEOUT = 3.0
DEFAULT_STATEMENT_TIMEOUT_MS = 30000
DEFAULT_LOCK_TIMEOUT_MS = 10000
DEFAULT_IDLE_IN_TRANSACTION_TIMEOUT_MS = 60000
DEFAULT_POSTGRES_SESSION_OPTIONS = (
    f"-c statement_timeout={DEFAULT_STATEMENT_TIMEOUT_MS} "
    f"-c lock_timeout={DEFAULT_LOCK_TIMEOUT_MS} "
    f"-c idle_in_transaction_session_timeout={DEFAULT_IDLE_IN_TRANSACTION_TIMEOUT_MS}"
)


@dataclass(frozen=True)
class DatabaseResolution:
    """Resolved database backend configuration and secret-free fallback diagnostics."""

    requested_mode: str
    active_backend: str
    engine: str
    used_fallback: bool
    fallback_reason: str
    databases: dict[str, dict[str, Any]]


def resolve_db_mode(environ: Mapping[str, str] | None = None) -> str:
    """Resolve EMPATH_DB_MODE ('auto' default, strict 'postgres', or forced 'local')."""
    env = os.environ if environ is None else environ
    raw_mode = env.get("EMPATH_DB_MODE", "")
    normalized_mode = (raw_mode or "").strip().lower()

    if normalized_mode in AUTO_MODES:
        return "auto"
    if normalized_mode in POSTGRES_MODES:
        return "postgres"
    if normalized_mode in LOCAL_MODES:
        return "local"

    raise ImproperlyConfigured(
        "Invalid EMPATH_DB_MODE. Expected 'auto' (default, Supabase PostgreSQL with "
        "SQLite fallback), 'postgres' (strict Supabase PostgreSQL), or 'local' "
        "(offline SQLite)."
    )


def resolve_fallback_timeout(environ: Mapping[str, str] | None = None) -> float:
    """Parse EMPATH_DB_FALLBACK_TIMEOUT in seconds (default 3.0s, clamped to 0.5..30s)."""
    env = os.environ if environ is None else environ
    raw_val = (env.get("EMPATH_DB_FALLBACK_TIMEOUT") or "").strip()
    if not raw_val:
        return DEFAULT_FALLBACK_TIMEOUT
    try:
        parsed = float(raw_val)
    except ValueError:
        return DEFAULT_FALLBACK_TIMEOUT
    if parsed <= 0:
        return DEFAULT_FALLBACK_TIMEOUT
    return min(max(parsed, 0.5), 30.0)


def _contains_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(token in lowered for token in PLACEHOLDER_SUBSTRINGS)


def _local_fallback_db_config(resolved_base_dir: Path) -> dict[str, Any]:
    return {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": resolved_base_dir / "db.sqlite3",
    }


def _sqlite_databases(resolved_base_dir: Path) -> dict[str, dict[str, Any]]:
    return {
        "default": _local_fallback_db_config(resolved_base_dir),
        "local_fallback": _local_fallback_db_config(resolved_base_dir),
    }


class OutboxDatabaseRouter:
    """Route SyncOutbox reads, writes, and migrations exclusively to 'local_fallback'."""

    OUTBOX_APP_LABEL = "music"
    OUTBOX_MODEL_NAME = "syncoutbox"

    @classmethod
    def _is_outbox_model(cls, model) -> bool:
        return (
            model._meta.app_label == cls.OUTBOX_APP_LABEL
            and model._meta.model_name == cls.OUTBOX_MODEL_NAME
        )

    def db_for_read(self, model, **hints):
        if self._is_outbox_model(model):
            return "local_fallback"
        return None

    def db_for_write(self, model, **hints):
        if self._is_outbox_model(model):
            return "local_fallback"
        return None

    def allow_relation(self, obj1, obj2, **hints):
        if self._is_outbox_model(obj1.__class__) or self._is_outbox_model(obj2.__class__):
            return obj1._state.db == obj2._state.db
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label == self.OUTBOX_APP_LABEL and model_name == self.OUTBOX_MODEL_NAME:
            return db == "local_fallback"
        if db == "local_fallback":
            return False
        return None


def _parse_database_url(raw_url: str) -> dict[str, str]:
    """Parse a postgres:// or postgresql:// DATABASE_URL without leaking secrets."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return {}

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured(
            "Unsupported DATABASE_URL scheme. Expected 'postgres://' or 'postgresql://'."
        )

    try:
        port_str = str(parsed.port) if parsed.port is not None else ""
    except ValueError as exc:
        raise ImproperlyConfigured(
            "DATABASE_URL contains an invalid TCP port number (use 5432 for Supabase "
            "Session Pooler or Direct Connection)."
        ) from exc

    return {
        "host": (parsed.hostname or "").strip(),
        "port": port_str,
        "name": unquote((parsed.path or "").lstrip("/")).strip(),
        "user": unquote(parsed.username or "").strip(),
        "password": unquote(parsed.password or ""),
    }


def _extract_postgres_params(
    env: Mapping[str, str],
) -> tuple[dict[str, str] | None, str]:
    """
    Validate and extract PostgreSQL connection parameters from EMPATH_DB_* or DATABASE_URL.
    Raises ImproperlyConfigured immediately on unsupported port 6543 or invalid TCP ports.
    Returns (params_dict, "") when valid, or (None, non_secret_problem_message) when
    credentials are missing or contain template placeholders.
    """
    raw_db_url = (env.get("DATABASE_URL") or "").strip()
    url_parts: dict[str, str] = {}
    if raw_db_url:
        if _contains_placeholder(raw_db_url):
            url_parts = {"_placeholder_url": "1"}
        else:
            url_parts = _parse_database_url(raw_db_url)

    def _pick_non_placeholder(env_key: str, url_key: str, strip_val: bool = True) -> str:
        raw_env_val = env.get(env_key) or ""
        candidate = raw_env_val.strip() if strip_val else raw_env_val
        if candidate and not _contains_placeholder(candidate):
            return candidate
        url_candidate = url_parts.get(url_key, "")
        if url_candidate and not _contains_placeholder(url_candidate):
            return url_candidate
        return candidate

    raw_port = (env.get("EMPATH_DB_PORT") or "").strip() or url_parts.get("port", "")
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

    db_host = _pick_non_placeholder("EMPATH_DB_HOST", "host", strip_val=True)
    db_name = _pick_non_placeholder("EMPATH_DB_NAME", "name", strip_val=True)
    db_user = _pick_non_placeholder("EMPATH_DB_USER", "user", strip_val=True)
    db_password = _pick_non_placeholder("EMPATH_DB_PASSWORD", "password", strip_val=False)

    resolved_map = {
        "EMPATH_DB_HOST": db_host,
        "EMPATH_DB_NAME": db_name,
        "EMPATH_DB_USER": db_user,
        "EMPATH_DB_PASSWORD": db_password.strip(),
    }
    missing_vars = [key for key, val in resolved_map.items() if not val]
    if missing_vars:
        return (
            None,
            "Missing required Supabase PostgreSQL environment variable(s): "
            f"{', '.join(missing_vars)}. Copy .env.example to .env and configure your "
            "Supabase Session Pooler credentials (port 5432), or set "
            "EMPATH_DB_MODE=local for offline SQLite testing.",
        )

    placeholder_vars = [
        var_name
        for var_name in PLACEHOLDER_ENV_VARS
        if _contains_placeholder((env.get(var_name) or "").strip())
        and var_name
        in {
            "EMPATH_DB_HOST": db_host,
            "EMPATH_DB_PORT": db_port,
            "EMPATH_DB_NAME": db_name,
            "EMPATH_DB_USER": db_user,
            "EMPATH_DB_PASSWORD": db_password,
        }
        and _contains_placeholder(
            {
                "EMPATH_DB_HOST": db_host,
                "EMPATH_DB_PORT": db_port,
                "EMPATH_DB_NAME": db_name,
                "EMPATH_DB_USER": db_user,
                "EMPATH_DB_PASSWORD": db_password,
            }[var_name]
        )
    ]
    if url_parts.get("_placeholder_url") and not placeholder_vars:
        placeholder_vars.append("DATABASE_URL")

    if placeholder_vars:
        return (
            None,
            "Placeholder Supabase credential value(s) detected in: "
            f"{', '.join(placeholder_vars)}. Replace template placeholders (such as "
            "'your-project-ref', 'YOUR_ACTUAL_PROJECT_REF', or "
            "'your-database-password') in .env with live Supabase Session Pooler "
            "credentials on port 5432, or set EMPATH_DB_MODE=local for offline testing.",
        )

    return (
        {
            "host": db_host,
            "port": db_port,
            "name": db_name,
            "user": db_user,
            "password": db_password,
        },
        "",
    )


def check_postgres_reachability(
    pg_params: Mapping[str, str],
    timeout_seconds: float = DEFAULT_FALLBACK_TIMEOUT,
) -> tuple[bool, str]:
    """
    Perform a fast TCP socket + PostgreSQL handshake check within timeout_seconds.
    Never includes credentials, hostnames, or raw connection strings in error messages.
    """
    host = pg_params["host"]
    port = int(pg_params["port"])
    connect_timeout_int = max(1, int(round(timeout_seconds)))

    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            pass
    except TimeoutError:
        return False, f"Supabase TCP connection timed out after {timeout_seconds:g}s"
    except OSError as exc:
        return False, f"Supabase network unreachable ({exc.__class__.__name__})"

    try:
        import psycopg

        conn = psycopg.connect(
            host=host,
            port=port,
            dbname=pg_params["name"],
            user=pg_params["user"],
            password=pg_params["password"],
            sslmode="require",
            connect_timeout=connect_timeout_int,
        )
        conn.close()
    except Exception as exc:
        return False, f"Supabase PostgreSQL handshake failed ({exc.__class__.__name__})"

    return True, ""


def _build_postgres_databases_dict(
    pg_params: Mapping[str, str],
    resolved_base_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    base_dir = (
        Path(__file__).resolve().parent.parent
        if resolved_base_dir is None
        else Path(resolved_base_dir)
    )
    return {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": pg_params["name"],
            "USER": pg_params["user"],
            "PASSWORD": pg_params["password"],
            "HOST": pg_params["host"],
            "PORT": pg_params["port"],
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {
                "sslmode": "require",
                "connect_timeout": DEFAULT_CONNECT_TIMEOUT,
                "options": DEFAULT_POSTGRES_SESSION_OPTIONS,
            },
        },
        "local_fallback": _local_fallback_db_config(base_dir),
    }


def resolve_database_configuration(
    environ: Mapping[str, str] | None = None,
    base_dir: Path | None = None,
    emit_warning: bool = True,
) -> DatabaseResolution:
    """
    Resolve DATABASES and active backend metadata for 'auto', 'postgres', and 'local' modes.
    Never logs or exposes secret values.
    """
    env = os.environ if environ is None else environ
    resolved_base_dir = (
        Path(__file__).resolve().parent.parent if base_dir is None else Path(base_dir)
    )
    db_mode = resolve_db_mode(env)

    if db_mode == "local":
        sqlite_dbs = _sqlite_databases(resolved_base_dir)
        return DatabaseResolution(
            requested_mode="local",
            active_backend="sqlite3",
            engine=sqlite_dbs["default"]["ENGINE"],
            used_fallback=False,
            fallback_reason="",
            databases=sqlite_dbs,
        )

    if db_mode == "postgres":
        pg_params, config_error = _extract_postgres_params(env)
        if pg_params is None:
            raise ImproperlyConfigured(config_error)
        pg_dbs = _build_postgres_databases_dict(pg_params, resolved_base_dir)
        return DatabaseResolution(
            requested_mode="postgres",
            active_backend="postgresql",
            engine=pg_dbs["default"]["ENGINE"],
            used_fallback=False,
            fallback_reason="",
            databases=pg_dbs,
        )

    # db_mode == "auto": attempt Supabase PostgreSQL first (still rejecting port 6543),
    # and fall back to local SQLite if credentials are missing/placeholders or unreachable.
    pg_params, _config_error = _extract_postgres_params(env)

    if pg_params is None:
        reason = "Supabase credentials missing, invalid, or contain placeholders"
        if emit_warning:
            print(
                f"[EmpathTune DB] WARNING: {reason}; falling back to local SQLite (db.sqlite3).",
                file=sys.stderr,
            )
        sqlite_dbs = _sqlite_databases(resolved_base_dir)
        return DatabaseResolution(
            requested_mode="auto",
            active_backend="sqlite3",
            engine=sqlite_dbs["default"]["ENGINE"],
            used_fallback=True,
            fallback_reason=reason,
            databases=sqlite_dbs,
        )

    timeout_seconds = resolve_fallback_timeout(env)
    is_reachable, reachability_reason = check_postgres_reachability(
        pg_params,
        timeout_seconds=timeout_seconds,
    )
    if not is_reachable:
        reason = reachability_reason or "Supabase PostgreSQL unreachable"
        if emit_warning:
            print(
                f"[EmpathTune DB] WARNING: {reason}; falling back to local SQLite (db.sqlite3).",
                file=sys.stderr,
            )
        sqlite_dbs = _sqlite_databases(resolved_base_dir)
        return DatabaseResolution(
            requested_mode="auto",
            active_backend="sqlite3",
            engine=sqlite_dbs["default"]["ENGINE"],
            used_fallback=True,
            fallback_reason=reason,
            databases=sqlite_dbs,
        )

    pg_dbs = _build_postgres_databases_dict(pg_params, resolved_base_dir)
    return DatabaseResolution(
        requested_mode="auto",
        active_backend="postgresql",
        engine=pg_dbs["default"]["ENGINE"],
        used_fallback=False,
        fallback_reason="",
        databases=pg_dbs,
    )


def build_databases(
    environ: Mapping[str, str] | None = None,
    base_dir: Path | None = None,
    emit_warning: bool = True,
) -> dict[str, dict[str, Any]]:
    """Build and validate Django's DATABASES setting without exposing secret values."""
    return resolve_database_configuration(
        environ=environ,
        base_dir=base_dir,
        emit_warning=emit_warning,
    ).databases


def get_active_database_summary() -> dict[str, Any]:
    """Return secret-free diagnostic metadata for the active Django default database."""
    from django.conf import settings

    default_cfg = getattr(settings, "DATABASES", {}).get("default", {})
    engine = str(default_cfg.get("ENGINE", ""))
    if "postgresql" in engine or "postgis" in engine:
        backend = "postgresql"
    elif "sqlite" in engine:
        backend = "sqlite3"
    else:
        backend = engine.rsplit(".", 1)[-1] if engine else "unknown"

    return {
        "requested_mode": getattr(settings, "DB_MODE", "auto"),
        "active_backend": backend,
        "engine": engine,
        "used_fallback": bool(getattr(settings, "DB_FALLBACK_ACTIVE", False)),
        "fallback_reason": str(getattr(settings, "DB_FALLBACK_REASON", "") or ""),
    }
