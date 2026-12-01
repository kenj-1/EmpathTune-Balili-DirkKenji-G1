import io
import os
from unittest.mock import patch

from django.apps import apps as django_apps
from django.core.management import call_command
from django.test import TestCase

from accounts.apps import _is_test_invocation, _post_migrate_bootstrap_superuser
from accounts.models import User


class BootstrapSuperuserCommandTests(TestCase):
    """Tests for `bootstrap_superuser` command and `post_migrate` superuser sync."""

    def test_bootstrap_superuser_creates_and_syncs_curator_superuser_without_leaking_password(self):
        """bootstrap_superuser idempotently creates/syncs a curator superuser and prints secret-free stats."""
        secret_pw = "UnitTestOnlyAdminSecret#2026"
        env = {
            "EMPATH_BOOTSTRAP_ADMIN_USERNAME": "curator_root",
            "EMPATH_BOOTSTRAP_ADMIN_EMAIL": "Curator.Root@EmpathTune.Local",
            "EMPATH_BOOTSTRAP_ADMIN_PASSWORD": secret_pw,
        }

        out_create = io.StringIO()
        with patch.dict(os.environ, env, clear=False):
            call_command("bootstrap_superuser", stdout=out_create)

        summary = out_create.getvalue()
        admin_user = User.objects.get(username="curator_root")
        self.assertEqual(admin_user.email, "curator.root@empathtune.local")
        self.assertEqual(admin_user.role, User.ROLE_CURATOR)
        self.assertTrue(admin_user.is_superuser)
        self.assertTrue(admin_user.is_staff)
        self.assertTrue(admin_user.is_active)
        self.assertTrue(admin_user.check_password(secret_pw))

        self.assertIn("[EmpathTune Bootstrap Summary]", summary)
        self.assertIn("Active DB Engine : sqlite3", summary)
        self.assertIn("Bootstrap Action : created", summary)
        self.assertIn("username=curator_root", summary)
        self.assertIn("email=curator.root@empathtune.local", summary)
        self.assertIn("role=curator", summary)
        self.assertIn("is_superuser=True", summary)
        self.assertIn("users=1", summary)
        self.assertIn("mood_tags=6", summary)
        self.assertIn("tracks=0", summary)
        self.assertNotIn(secret_pw, summary)

        # Verify idempotent re-run & BOOTSTRAP_ADMIN_* fallback aliases upgrade role/flags cleanly
        admin_user.role = User.ROLE_LISTENER
        admin_user.is_superuser = False
        admin_user.save(update_fields=["role", "is_superuser"])

        rotated_pw = "RotatedAdminSecret#2027"
        alias_env = {
            "EMPATH_BOOTSTRAP_ADMIN_USERNAME": "",
            "EMPATH_BOOTSTRAP_ADMIN_EMAIL": "",
            "EMPATH_BOOTSTRAP_ADMIN_PASSWORD": "",
            "BOOTSTRAP_ADMIN_USERNAME": "curator_root",
            "BOOTSTRAP_ADMIN_EMAIL": "curator.root@empathtune.local",
            "BOOTSTRAP_ADMIN_PASSWORD": rotated_pw,
        }
        out_sync = io.StringIO()
        with patch.dict(os.environ, alias_env, clear=False):
            call_command("bootstrap_superuser", stdout=out_sync)

        sync_summary = out_sync.getvalue()
        self.assertEqual(User.objects.count(), 1)
        admin_user.refresh_from_db()
        self.assertEqual(admin_user.role, User.ROLE_CURATOR)
        self.assertTrue(admin_user.is_superuser)
        self.assertTrue(admin_user.check_password(rotated_pw))
        self.assertIn("Bootstrap Action : synced", sync_summary)
        self.assertNotIn(rotated_pw, sync_summary)

    def test_post_migrate_bootstrap_skips_test_argv_and_runs_during_migrate(self):
        """post_migrate skips test invocations and runs idempotently during migrate when password is set."""
        self.assertTrue(_is_test_invocation(["manage.py", "test"]))
        self.assertFalse(_is_test_invocation(["manage.py", "migrate"]))

        secret_pw = "PostMigrateSecret#42"
        env = {
            "EMPATH_BOOTSTRAP_ADMIN_USERNAME": "auto_admin",
            "EMPATH_BOOTSTRAP_ADMIN_EMAIL": "auto_admin@empathtune.local",
            "EMPATH_BOOTSTRAP_ADMIN_PASSWORD": secret_pw,
        }
        music_app_config = django_apps.get_app_config("music")

        # Skipped when sys.argv includes 'test'
        with (
            patch.dict(os.environ, env, clear=False),
            patch("sys.argv", ["manage.py", "test"]),
        ):
            _post_migrate_bootstrap_superuser(sender=music_app_config)
        self.assertFalse(User.objects.filter(username="auto_admin").exists())

        # Executed when sys.argv is `manage.py migrate`
        stdout_buf = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=False),
            patch("sys.argv", ["manage.py", "migrate"]),
            patch("sys.stdout", stdout_buf),
        ):
            _post_migrate_bootstrap_superuser(sender=music_app_config)

        created = User.objects.get(username="auto_admin")
        self.assertEqual(created.role, User.ROLE_CURATOR)
        self.assertTrue(created.is_superuser)
        self.assertTrue(created.check_password(secret_pw))
        self.assertNotIn(secret_pw, stdout_buf.getvalue())
