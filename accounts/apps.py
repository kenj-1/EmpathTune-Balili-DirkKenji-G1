import os
import sys

from django.apps import AppConfig, apps as django_apps
from django.db import OperationalError, ProgrammingError
from django.db.models.signals import post_migrate


def _is_test_invocation(argv: list[str] | None = None) -> bool:
    args = sys.argv if argv is None else argv
    return any(
        arg == "test" or arg.endswith("pytest") or "pytest" in os.path.basename(arg)
        for arg in args
    )


def _post_migrate_bootstrap_superuser(sender, **kwargs) -> None:
    """
    Automatically run idempotent superuser bootstrap after `manage.py migrate`
    when EMPATH_BOOTSTRAP_ADMIN_PASSWORD (or BOOTSTRAP_ADMIN_PASSWORD) is set.
    Skipped automatically during automated test runs.
    """
    if _is_test_invocation():
        return

    target_app = "music" if django_apps.is_installed("music") else "accounts"
    if getattr(sender, "name", None) != target_app:
        return

    from accounts.management.commands.bootstrap_superuser import (
        bootstrap_admin_from_env,
        has_configured_bootstrap_password,
    )

    if not has_configured_bootstrap_password(os.environ):
        return

    try:
        bootstrap_admin_from_env(
            environ=os.environ,
            quiet_when_unconfigured=True,
        )
    except (OperationalError, ProgrammingError):
        # Safely ignore if partial migrations ran before the accounts_user table existed.
        return


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self) -> None:
        post_migrate.connect(
            _post_migrate_bootstrap_superuser,
            dispatch_uid="accounts.bootstrap_superuser_post_migrate",
        )
