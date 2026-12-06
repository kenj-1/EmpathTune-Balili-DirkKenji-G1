import io
import os
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.views.defaults import bad_request, page_not_found, permission_denied, server_error

from config.database import (
    DEFAULT_CONNECT_TIMEOUT,
    OutboxDatabaseRouter,
    build_databases,
    check_postgres_reachability,
    resolve_database_configuration,
    resolve_db_mode,
    resolve_fallback_timeout,
)
from config.settings import (
    DEV_FALLBACK_SECRET_KEY,
    build_allowed_hosts,
    build_csrf_trusted_origins,
    build_staticfiles_dirs,
    resolve_debug,
    resolve_hsts_seconds,
    resolve_secret_key,
    resolve_ssl_redirect,
)


class DatabaseConfigValidationTests(SimpleTestCase):
    """Unit tests for EMPATH_DB_MODE ('auto', 'postgres', 'local'), fallback, and Supabase checks."""

    @staticmethod
    def _valid_postgres_env(**overrides: str) -> dict[str, str]:
        env = {
            "EMPATH_DB_MODE": "postgres",
            "EMPATH_DB_HOST": "aws-0-ap-southeast-1.pooler.supabase.com",
            "EMPATH_DB_PORT": "5432",
            "EMPATH_DB_NAME": "postgres",
            "EMPATH_DB_USER": "postgres.demoexample12345",
            "EMPATH_DB_PASSWORD": "unit-test-only-password",
        }
        env.update(overrides)
        return env

    def test_db_mode_defaults_to_auto_and_selects_postgres_when_reachable(self):
        """Unset, blank, and 'auto' EMPATH_DB_MODE resolve to 'auto' and use PostgreSQL when reachable."""
        base_dir = Path("/tmp/empathtune-auto-pg")

        for mode_env in (
            {},
            {"EMPATH_DB_MODE": ""},
            {"EMPATH_DB_MODE": "   "},
            {"EMPATH_DB_MODE": "auto"},
            {"EMPATH_DB_MODE": "AUTO"},
        ):
            with self.subTest(mode_env=mode_env):
                env = self._valid_postgres_env(**mode_env)
                if "EMPATH_DB_MODE" not in mode_env:
                    env.pop("EMPATH_DB_MODE", None)

                self.assertEqual(resolve_db_mode(env), "auto")
                with patch(
                    "config.database.check_postgres_reachability",
                    return_value=(True, ""),
                ) as mock_probe:
                    resolution = resolve_database_configuration(
                        env,
                        base_dir=base_dir,
                        emit_warning=False,
                    )

                mock_probe.assert_called_once()
                self.assertEqual(resolution.requested_mode, "auto")
                self.assertEqual(resolution.active_backend, "postgresql")
                self.assertFalse(resolution.used_fallback)
                self.assertEqual(resolution.fallback_reason, "")

                default_db = resolution.databases["default"]
                self.assertEqual(default_db["ENGINE"], "django.db.backends.postgresql")
                self.assertEqual(default_db["PORT"], "5432")
                self.assertTrue(default_db["CONN_HEALTH_CHECKS"])
                self.assertEqual(default_db["OPTIONS"]["sslmode"], "require")
                self.assertEqual(
                    default_db["OPTIONS"]["connect_timeout"],
                    DEFAULT_CONNECT_TIMEOUT,
                )

        # Verify DATABASE_URL is also supported cleanly in auto/postgres modes
        url_env = {
            "EMPATH_DB_MODE": "auto",
            "DATABASE_URL": (
                "postgresql://postgres.demoexample12345:url-only-secret"
                "@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres"
            ),
        }
        with patch(
            "config.database.check_postgres_reachability",
            return_value=(True, ""),
        ):
            url_res = resolve_database_configuration(url_env, base_dir=base_dir, emit_warning=False)
        self.assertEqual(url_res.active_backend, "postgresql")
        self.assertEqual(url_res.databases["default"]["USER"], "postgres.demoexample12345")
        self.assertEqual(url_res.databases["default"]["PORT"], "5432")

    def test_auto_mode_falls_back_to_sqlite_when_unconfigured_or_placeholder(self):
        """EMPATH_DB_MODE=auto falls back to local SQLite with a secret-free warning when unconfigured."""
        base_dir = Path("/tmp/empathtune-auto-unconfigured")
        cases = [
            {"EMPATH_DB_MODE": "auto"},
            {
                "EMPATH_DB_MODE": "auto",
                "EMPATH_DB_HOST": "aws-0-ap-southeast-1.pooler.supabase.com",
                "EMPATH_DB_PORT": "5432",
                "EMPATH_DB_NAME": "postgres",
                "EMPATH_DB_USER": "postgres.your-project-ref",
                "EMPATH_DB_PASSWORD": "my-hidden-your-database-password-token",
            },
        ]

        for env in cases:
            with self.subTest(env_keys=sorted(env.keys())):
                stderr_buf = io.StringIO()
                with patch("sys.stderr", stderr_buf):
                    resolution = resolve_database_configuration(
                        env,
                        base_dir=base_dir,
                        emit_warning=True,
                    )

                warning_text = stderr_buf.getvalue()
                self.assertEqual(resolution.requested_mode, "auto")
                self.assertEqual(resolution.active_backend, "sqlite3")
                self.assertTrue(resolution.used_fallback)
                self.assertEqual(
                    resolution.databases["default"]["ENGINE"],
                    "django.db.backends.sqlite3",
                )
                self.assertEqual(
                    resolution.databases["default"]["NAME"],
                    base_dir / "db.sqlite3",
                )
                self.assertIn("WARNING", warning_text)
                self.assertIn("falling back to local SQLite", warning_text)
                self.assertNotIn("my-hidden-your-database-password-token", warning_text)
                self.assertNotIn(
                    "my-hidden-your-database-password-token",
                    resolution.fallback_reason,
                )

    def test_auto_mode_falls_back_to_sqlite_when_network_unreachable(self):
        """EMPATH_DB_MODE=auto falls back to SQLite when socket/handshake reachability fails."""
        base_dir = Path("/tmp/empathtune-auto-offline")
        env = self._valid_postgres_env(
            EMPATH_DB_MODE="auto",
            EMPATH_DB_FALLBACK_TIMEOUT="2",
            EMPATH_DB_PASSWORD="super-secret-live-password-999",
        )
        self.assertEqual(resolve_fallback_timeout(env), 2.0)

        # Verify check_postgres_reachability catches socket TimeoutError without leaking secrets
        with patch("socket.create_connection", side_effect=TimeoutError("timed out")):
            ok, reason = check_postgres_reachability(
                {
                    "host": env["EMPATH_DB_HOST"],
                    "port": "5432",
                    "name": "postgres",
                    "user": env["EMPATH_DB_USER"],
                    "password": env["EMPATH_DB_PASSWORD"],
                },
                timeout_seconds=2.0,
            )
        self.assertFalse(ok)
        self.assertIn("timed out", reason)
        self.assertNotIn("super-secret-live-password-999", reason)

        stderr_buf = io.StringIO()
        with (
            patch("socket.create_connection", side_effect=OSError("Network unreachable")),
            patch("sys.stderr", stderr_buf),
        ):
            resolution = resolve_database_configuration(env, base_dir=base_dir, emit_warning=True)

        self.assertEqual(resolution.active_backend, "sqlite3")
        self.assertTrue(resolution.used_fallback)
        self.assertIn("OSError", resolution.fallback_reason)
        self.assertNotIn("super-secret-live-password-999", stderr_buf.getvalue())

    def test_strict_postgres_mode_requires_valid_config_without_fallback(self):
        """EMPATH_DB_MODE=postgres/postgresql/supabase enforces PostgreSQL without silent SQLite fallback."""
        base_dir = Path("/tmp/empathtune-strict-pg")

        for pg_alias in ("postgres", "POSTGRESQL", "supabase"):
            with self.subTest(pg_alias=pg_alias):
                env = self._valid_postgres_env(EMPATH_DB_MODE=pg_alias)
                self.assertEqual(resolve_db_mode(env), "postgres")
                with patch("config.database.check_postgres_reachability") as mock_probe:
                    databases = build_databases(env, base_dir=base_dir)
                mock_probe.assert_not_called()
                self.assertEqual(
                    databases["default"]["ENGINE"],
                    "django.db.backends.postgresql",
                )

    def test_postgres_port_defaults_to_5432_when_blank(self):
        """When EMPATH_DB_PORT is omitted or blank, PostgreSQL defaults to Session Pooler 5432."""
        env = self._valid_postgres_env(EMPATH_DB_PORT="")
        default_db = build_databases(env)["default"]
        self.assertEqual(default_db["PORT"], "5432")

    def test_local_mode_uses_sqlite_without_requiring_supabase_credentials(self):
        """EMPATH_DB_MODE=local/sqlite/sqlite3 switches immediately to SQLite without network probes."""
        base_dir = Path("/tmp/empathtune-local")

        for local_value in ("local", "LOCAL", "sqlite", "sqlite3"):
            with self.subTest(local_value=local_value):
                env = {
                    "EMPATH_DB_MODE": local_value,
                    "EMPATH_DB_USER": "postgres.your-project-ref",
                    "EMPATH_DB_PASSWORD": "your-database-password",
                }
                self.assertEqual(resolve_db_mode(env), "local")
                with patch("config.database.check_postgres_reachability") as mock_probe:
                    default_db = build_databases(env, base_dir=base_dir)["default"]
                mock_probe.assert_not_called()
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
        """Supabase transaction pooler port 6543 is rejected in both postgres and auto modes."""
        for mode in ("postgres", "auto"):
            with self.subTest(mode=mode):
                env = self._valid_postgres_env(EMPATH_DB_MODE=mode, EMPATH_DB_PORT="6543")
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

    def test_missing_required_supabase_env_vars_fail_fast_in_strict_postgres_mode(self):
        """Missing or blank EMPATH_DB_* variables raise ImproperlyConfigured in strict postgres mode."""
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

    def test_placeholder_supabase_credentials_fail_fast_in_strict_postgres_mode(self):
        """Template placeholders fail fast in strict postgres mode without echoing secret values."""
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

    def test_dual_db_alias_registers_local_fallback_and_outbox_router(self):
        """Dual DB config registers local_fallback SQLite alongside default and routes SyncOutbox."""
        from music.models import SongFeeling, SyncOutbox

        base_dir = Path("/tmp/empathtune-dual-db")
        pg_env = self._valid_postgres_env(EMPATH_DB_MODE="postgres")
        pg_dbs = build_databases(pg_env, base_dir=base_dir)
        self.assertEqual(pg_dbs["default"]["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(pg_dbs["default"]["PORT"], "5432")
        self.assertTrue(pg_dbs["default"]["CONN_HEALTH_CHECKS"])
        self.assertEqual(pg_dbs["local_fallback"]["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(pg_dbs["local_fallback"]["NAME"], base_dir / "db.sqlite3")

        local_dbs = build_databases({"EMPATH_DB_MODE": "local"}, base_dir=base_dir)
        self.assertEqual(local_dbs["local_fallback"]["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(local_dbs["local_fallback"]["NAME"], base_dir / "db.sqlite3")

        router = OutboxDatabaseRouter()
        self.assertEqual(router.db_for_read(SyncOutbox), "local_fallback")
        self.assertEqual(router.db_for_write(SyncOutbox), "local_fallback")
        self.assertIsNone(router.db_for_read(SongFeeling))
        self.assertIsNone(router.db_for_write(SongFeeling))
        self.assertTrue(router.allow_migrate("local_fallback", "music", model_name="syncoutbox"))
        self.assertFalse(router.allow_migrate("default", "music", model_name="syncoutbox"))
        self.assertFalse(router.allow_migrate("local_fallback", "music", model_name="songfeeling"))
        self.assertIn("config.database.OutboxDatabaseRouter", settings.DATABASE_ROUTERS)


class RenderProductionSettingsTests(SimpleTestCase):
    """Unit tests for Render hosting, HTTPS/CSRF security, WhiteNoise, and static files settings."""

    def test_render_external_hostname_populates_allowed_hosts_and_csrf_trusted_origins(self):
        """RENDER_EXTERNAL_HOSTNAME automatically populates ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS."""
        self.assertEqual(build_allowed_hosts({}), ["127.0.0.1", "localhost"])
        self.assertEqual(build_csrf_trusted_origins({}), [])

        render_env = {
            "RENDER_EXTERNAL_HOSTNAME": "empathtune-balili.onrender.com",
            "DJANGO_ALLOWED_HOSTS": "empathtune.example.com, localhost",
            "ALLOWED_HOSTS": "custom.empathtune.org, https://portal.empathtune.org/",
            "DJANGO_CSRF_TRUSTED_ORIGINS": "https://empathtune.example.com, https://staging.example.com/",
            "CSRF_TRUSTED_ORIGINS": "custom.empathtune.org",
        }
        self.assertEqual(
            build_allowed_hosts(render_env),
            [
                "127.0.0.1",
                "localhost",
                "empathtune.example.com",
                "custom.empathtune.org",
                "portal.empathtune.org",
                "empathtune-balili.onrender.com",
            ],
        )
        self.assertEqual(
            build_csrf_trusted_origins(render_env),
            [
                "https://empathtune-balili.onrender.com",
                "https://empathtune.example.com",
                "https://staging.example.com",
                "https://custom.empathtune.org",
            ],
        )

        # Verify end-to-end execution of config/settings.py exposing ACTIVE_DB_BACKEND
        settings_path = Path(settings.BASE_DIR) / "config" / "settings.py"
        isolated_env = {
            "EMPATH_SECRET_KEY": "unit-test-only-secret-key",
            "DJANGO_DEBUG": "0",
            "EMPATH_DB_MODE": "local",
            "RENDER_EXTERNAL_HOSTNAME": "empathtune-live.onrender.com",
        }
        with patch("dotenv.load_dotenv"), patch.dict(os.environ, isolated_env, clear=True):
            loaded_settings = runpy.run_path(str(settings_path))

        self.assertFalse(loaded_settings["DEBUG"])
        self.assertEqual(loaded_settings["ACTIVE_DB_BACKEND"], "sqlite3")
        self.assertFalse(loaded_settings["DB_FALLBACK_ACTIVE"])
        self.assertIn("empathtune-live.onrender.com", loaded_settings["ALLOWED_HOSTS"])
        self.assertIn(
            "https://empathtune-live.onrender.com",
            loaded_settings["CSRF_TRUSTED_ORIGINS"],
        )
        self.assertEqual(
            loaded_settings["SECURE_PROXY_SSL_HEADER"],
            ("HTTP_X_FORWARDED_PROTO", "https"),
        )
        self.assertTrue(loaded_settings["SESSION_COOKIE_SECURE"])
        self.assertTrue(loaded_settings["CSRF_COOKIE_SECURE"])

    def test_whitenoise_middleware_configured_immediately_after_security_middleware(self):
        """WhiteNoiseMiddleware is placed right after SecurityMiddleware in MIDDLEWARE."""
        security_mw = "django.middleware.security.SecurityMiddleware"
        whitenoise_mw = "whitenoise.middleware.WhiteNoiseMiddleware"

        self.assertIn(security_mw, settings.MIDDLEWARE)
        self.assertIn(whitenoise_mw, settings.MIDDLEWARE)
        self.assertEqual(
            settings.MIDDLEWARE.index(whitenoise_mw),
            settings.MIDDLEWARE.index(security_mw) + 1,
        )

    def test_static_root_staticfiles_dirs_guard_and_compressed_storage(self):
        """STATIC_ROOT, CompressedStaticFilesStorage, and absent-static-dir guard are configured."""
        self.assertEqual(settings.STATIC_ROOT, Path(settings.BASE_DIR) / "staticfiles")
        self.assertEqual(
            settings.STORAGES["staticfiles"]["BACKEND"],
            "whitenoise.storage.CompressedStaticFilesStorage",
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_base = Path(tmp_dir)
            self.assertEqual(build_staticfiles_dirs(tmp_base), [])

            static_dir = tmp_base / "static"
            static_dir.mkdir()
            self.assertEqual(build_staticfiles_dirs(tmp_base), [static_dir])

    def test_debug_defaults_false_and_secret_key_fails_fast_when_debug_is_false(self):
        """DEBUG defaults to False when unset/'0', and production mode rejects missing/dev-fallback SECRET_KEY."""
        self.assertFalse(resolve_debug({}))
        self.assertFalse(resolve_debug({"DJANGO_DEBUG": "0"}))
        self.assertFalse(resolve_debug({"DJANGO_DEBUG": "false"}))
        self.assertTrue(resolve_debug({"DJANGO_DEBUG": "1"}))
        self.assertTrue(resolve_debug({"DJANGO_DEBUG": "true"}))

        # Local debug=True allows dev fallback when EMPATH_SECRET_KEY is unset
        self.assertEqual(resolve_secret_key({}, debug=True), DEV_FALLBACK_SECRET_KEY)

        # Production debug=False rejects missing, blank, template placeholder, and django-insecure-* keys
        for bad_env in (
            {},
            {"EMPATH_SECRET_KEY": "   "},
            {"EMPATH_SECRET_KEY": DEV_FALLBACK_SECRET_KEY},
            {"EMPATH_SECRET_KEY": "your-dev-secret-key"},
            {"EMPATH_SECRET_KEY": "django-insecure-custom-placeholder"},
        ):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(ImproperlyConfigured):
                    resolve_secret_key(bad_env, debug=False)

        # Valid strong key succeeds when debug=False
        strong_key = "prod-unit-test-strong-random-key-9876543210"
        self.assertEqual(
            resolve_secret_key({"EMPATH_SECRET_KEY": strong_key}, debug=False),
            strong_key,
        )

    def test_wsgi_asgi_entrypoints_and_production_hsts_ssl_settings(self):
        """WSGI and ASGI callables load cleanly and production HSTS/SSL/cookie flags resolve safely."""
        import config.asgi
        import config.wsgi

        self.assertEqual(settings.WSGI_APPLICATION, "config.wsgi.application")
        self.assertEqual(settings.ASGI_APPLICATION, "config.asgi.application")
        self.assertTrue(callable(config.wsgi.application))
        self.assertTrue(callable(config.asgi.application))
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SECURE_REFERRER_POLICY, "strict-origin-when-cross-origin")

        self.assertEqual(resolve_hsts_seconds({}, debug=True), 0)
        self.assertEqual(resolve_hsts_seconds({}, debug=False), 31_536_000)
        self.assertEqual(
            resolve_hsts_seconds({"DJANGO_SECURE_HSTS_SECONDS": "86400"}, debug=False),
            86_400,
        )

        self.assertFalse(resolve_ssl_redirect({}, debug=True))
        self.assertFalse(resolve_ssl_redirect({}, debug=False))
        self.assertTrue(
            resolve_ssl_redirect(
                {"RENDER_EXTERNAL_HOSTNAME": "empathtune.onrender.com"},
                debug=False,
            )
        )
        self.assertFalse(
            resolve_ssl_redirect(
                {
                    "RENDER_EXTERNAL_HOSTNAME": "empathtune.onrender.com",
                    "DJANGO_SECURE_SSL_REDIRECT": "0",
                },
                debug=False,
            )
        )
        self.assertTrue(
            resolve_ssl_redirect({"DJANGO_SECURE_SSL_REDIRECT": "1"}, debug=False)
        )

    def test_repository_secret_hygiene_and_gitignore_protections(self):
        """Repository excludes .env/db.sqlite3/staticfiles and contains zero @csrf_exempt or |safe leaks."""
        base_dir = Path(settings.BASE_DIR)
        gitignore_text = (base_dir / ".gitignore").read_text(encoding="utf-8")
        for required_entry in (".env", "db.sqlite3", "*.sqlite3", "staticfiles/"):
            self.assertIn(required_entry, gitignore_text)

        env_example_text = (base_dir / ".env.example").read_text(encoding="utf-8")
        self.assertIn("EMPATH_SECRET_KEY=your-dev-secret-key", env_example_text)
        self.assertIn("EMPATH_DB_PASSWORD=your-database-password", env_example_text)

        skip_dirs = {".git", ".venv", "venv", "__pycache__", "staticfiles"}
        for path in base_dir.rglob("*"):
            if not path.is_file() or any(part in skip_dirs for part in path.parts):
                continue
            if path.name == ".env":
                continue
            if path.suffix == ".py" and path.name != "tests.py":
                py_src = path.read_text(encoding="utf-8")
                self.assertNotIn("@csrf_exempt", py_src, f"Unexpected @csrf_exempt in {path}")
                self.assertNotIn("mark_safe(", py_src, f"Unexpected mark_safe in {path}")
            elif path.suffix == ".html" and "docs" not in path.parts:
                html_src = path.read_text(encoding="utf-8")
                self.assertNotIn("|safe", html_src, f"Unexpected |safe filter in {path}")
                self.assertNotIn("{% autoescape off %}", html_src, f"Unexpected autoescape off in {path}")


class ProductionCustomErrorPageTests(TestCase):
    """Integration check that custom 400/403/404/500 templates exist and render cleanly under DEBUG=False."""

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"])
    def test_unknown_route_renders_custom_404_template_when_debug_false(self):
        client = Client(raise_request_exception=False)
        resp = client.get("/this-route-does-not-exist-99999/")
        self.assertEqual(resp.status_code, 404)
        html = resp.content.decode("utf-8")
        self.assertIn("Error 404", html)
        self.assertIn("Page or Record Not Found", html)
        for tpl_name in ("400.html", "403.html", "404.html", "500.html"):
            self.assertTrue((Path(settings.BASE_DIR) / "templates" / tpl_name).is_file())

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"])
    def test_custom_400_403_404_500_handlers_render_without_context_crashes_or_secret_leaks(self):
        """DisallowedHost (400) and all custom error handlers render cleanly when DEBUG=False."""
        client = Client(raise_request_exception=False)

        # DisallowedHost triggers before AuthenticationMiddleware; 400.html must not crash into 500
        bad_host_resp = client.get("/", HTTP_HOST="untrusted-evil-host.example")
        self.assertEqual(bad_host_resp.status_code, 400)
        bad_host_html = bad_host_resp.content.decode("utf-8")
        self.assertIn("Error 400", bad_host_html)
        self.assertIn("Bad Request", bad_host_html)
        self.assertNotIn(settings.SECRET_KEY, bad_host_html)

        factory = RequestFactory()
        req = factory.get("/error-check/")
        req.user = AnonymousUser()

        resp_400 = bad_request(req, Exception("Malformed request"))
        self.assertEqual(resp_400.status_code, 400)
        self.assertIn(b"Error 400", resp_400.content)

        resp_403 = permission_denied(req, Exception("Forbidden"))
        self.assertEqual(resp_403.status_code, 403)
        self.assertIn(b"Error 403", resp_403.content)

        resp_404 = page_not_found(req, Exception("Missing"))
        self.assertEqual(resp_404.status_code, 404)
        self.assertIn(b"Error 404", resp_404.content)

        resp_500 = server_error(req)
        self.assertEqual(resp_500.status_code, 500)
        html_500 = resp_500.content.decode("utf-8")
        self.assertIn("Error 500", html_500)
        self.assertNotIn(settings.SECRET_KEY, html_500)
        self.assertNotIn("Traceback", html_500)

        # Zero-context rendering check for standalone 400.html and 500.html
        self.assertIn("Error 400", render_to_string("400.html", {}))
        self.assertIn("Error 500", render_to_string("500.html", {}))

    def test_postgres_session_timeouts_cookie_samesite_and_sqlite_foreign_keys_pragma(self):
        """PostgreSQL OPTIONS enforce session timeouts, cookies enforce SameSite=Lax, and SQLite enables foreign_keys."""
        env = DatabaseConfigValidationTests._valid_postgres_env(EMPATH_DB_MODE="postgres")
        default_pg = build_databases(env)["default"]
        pg_options = default_pg["OPTIONS"].get("options", "")
        self.assertIn("statement_timeout=30000", pg_options)
        self.assertIn("lock_timeout=10000", pg_options)
        self.assertIn("idle_in_transaction_session_timeout=60000", pg_options)
        self.assertEqual(default_pg["OPTIONS"]["sslmode"], "require")
        self.assertTrue(default_pg["CONN_HEALTH_CHECKS"])

        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(settings.CSRF_COOKIE_SAMESITE, "Lax")
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)

        if connection.vendor == "sqlite":
            with connection.cursor() as cursor:
                cursor.execute("PRAGMA foreign_keys;")
                self.assertEqual(cursor.fetchone()[0], 1)
