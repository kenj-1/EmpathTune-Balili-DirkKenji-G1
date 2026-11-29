from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.database import (
    DEFAULT_CONNECT_TIMEOUT,
    build_databases,
    resolve_db_mode,
)


class DatabaseConfigValidationTests(SimpleTestCase):
    """Unit tests for EMPATH_DB_MODE resolution and fail-fast Supabase config checks."""

    @staticmethod
    def _valid_postgres_env(**overrides: str) -> dict[str, str]:
        env = {
            "EMPATH_DB_HOST": "aws-0-ap-southeast-1.pooler.supabase.com",
            "EMPATH_DB_PORT": "5432",
            "EMPATH_DB_NAME": "postgres",
            "EMPATH_DB_USER": "postgres.demoexample12345",
            "EMPATH_DB_PASSWORD": "unit-test-only-password",
        }
        env.update(overrides)
        return env

    def test_db_mode_defaults_to_postgres_when_unset_or_blank(self):
        """Unset, blank, and postgres-alias EMPATH_DB_MODE values resolve to PostgreSQL."""
        base_dir = Path("/tmp/empathtune-test")

        for mode_env in (
            {},
            {"EMPATH_DB_MODE": ""},
            {"EMPATH_DB_MODE": "   "},
            {"EMPATH_DB_MODE": "postgres"},
            {"EMPATH_DB_MODE": "POSTGRESQL"},
            {"EMPATH_DB_MODE": "supabase"},
        ):
            with self.subTest(mode_env=mode_env):
                env = self._valid_postgres_env(**mode_env)
                self.assertEqual(resolve_db_mode(env), "postgres")

                databases = build_databases(env, base_dir=base_dir)
                default_db = databases["default"]
                self.assertEqual(default_db["ENGINE"], "django.db.backends.postgresql")
                self.assertEqual(default_db["PORT"], "5432")
                self.assertTrue(default_db["CONN_HEALTH_CHECKS"])
                self.assertEqual(default_db["OPTIONS"]["sslmode"], "require")
                self.assertEqual(
                    default_db["OPTIONS"]["connect_timeout"],
                    DEFAULT_CONNECT_TIMEOUT,
                )

    def test_postgres_port_defaults_to_5432_when_blank(self):
        """When EMPATH_DB_PORT is omitted or blank, PostgreSQL defaults to Session Pooler 5432."""
        env = self._valid_postgres_env(EMPATH_DB_PORT="")
        default_db = build_databases(env)["default"]
        self.assertEqual(default_db["PORT"], "5432")

    def test_local_mode_uses_sqlite_without_requiring_supabase_credentials(self):
        """EMPATH_DB_MODE=local switches to SQLite even if Supabase credentials are absent."""
        base_dir = Path("/tmp/empathtune-local")

        for local_value in ("local", "LOCAL", "sqlite"):
            with self.subTest(local_value=local_value):
                env = {
                    "EMPATH_DB_MODE": local_value,
                    "EMPATH_DB_USER": "postgres.your-project-ref",
                    "EMPATH_DB_PASSWORD": "your-database-password",
                }
                self.assertEqual(resolve_db_mode(env), "local")
                default_db = build_databases(env, base_dir=base_dir)["default"]
                self.assertEqual(default_db["ENGINE"], "django.db.backends.sqlite3")
                self.assertEqual(default_db["NAME"], base_dir / "db.sqlite3")

    def test_invalid_db_mode_raises_improperly_configured(self):
        """Unsupported EMPATH_DB_MODE values fail fast with ImproperlyConfigured."""
        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "Invalid EMPATH_DB_MODE",
        ):
            build_databases(self._valid_postgres_env(EMPATH_DB_MODE="mysql"))

    def test_transaction_pooler_port_6543_is_rejected(self):
        """Supabase transaction pooler port 6543 is rejected in favor of Session Pooler 5432."""
        env = self._valid_postgres_env(EMPATH_DB_PORT="6543")
        with self.assertRaises(ImproperlyConfigured) as ctx:
            build_databases(env)

        message = str(ctx.exception)
        self.assertIn("6543", message)
        self.assertIn("Session Pooler", message)
        self.assertIn("5432", message)

    def test_invalid_non_numeric_port_is_rejected(self):
        """Non-numeric or out-of-range EMPATH_DB_PORT values raise ImproperlyConfigured."""
        for bad_port in ("not-a-port", "0", "70000"):
            with self.subTest(bad_port=bad_port):
                with self.assertRaisesMessage(
                    ImproperlyConfigured,
                    "EMPATH_DB_PORT must be a valid TCP port number",
                ):
                    build_databases(self._valid_postgres_env(EMPATH_DB_PORT=bad_port))

    def test_missing_required_supabase_env_vars_fail_fast(self):
        """Missing or blank EMPATH_DB_* variables raise ImproperlyConfigured naming the missing keys."""
        with self.assertRaises(ImproperlyConfigured) as ctx:
            build_databases({"EMPATH_DB_MODE": "postgres", "EMPATH_DB_HOST": "   "})

        message = str(ctx.exception)
        for required_key in (
            "EMPATH_DB_HOST",
            "EMPATH_DB_NAME",
            "EMPATH_DB_USER",
            "EMPATH_DB_PASSWORD",
        ):
            self.assertIn(required_key, message)

    def test_placeholder_supabase_credentials_fail_fast(self):
        """Template placeholders (your-project-ref, YOUR_ACTUAL_PROJECT_REF, your-database-password) fail fast."""
        cases = [
            (
                "EMPATH_DB_USER",
                {"EMPATH_DB_USER": "postgres.your-project-ref"},
            ),
            (
                "EMPATH_DB_HOST",
                {"EMPATH_DB_HOST": "db.YOUR_ACTUAL_PROJECT_REF.supabase.co"},
            ),
            (
                "EMPATH_DB_PASSWORD",
                {"EMPATH_DB_PASSWORD": "prefix-your-database-password-suffix"},
            ),
        ]

        for expected_var, overrides in cases:
            with self.subTest(expected_var=expected_var):
                with self.assertRaises(ImproperlyConfigured) as ctx:
                    build_databases(self._valid_postgres_env(**overrides))

                message = str(ctx.exception)
                self.assertIn(expected_var, message)
                self.assertNotIn("prefix-your-database-password-suffix", message)
