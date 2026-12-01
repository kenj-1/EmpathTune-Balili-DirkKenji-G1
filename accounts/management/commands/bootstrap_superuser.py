from collections.abc import Mapping
import os
import sys
from typing import Any, TextIO

from django.core.management.base import BaseCommand
from django.db import OperationalError, ProgrammingError, transaction

from accounts.models import User
from config.database import get_active_database_summary

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_EMAIL = "admin@empathtune.local"
PLACEHOLDER_ADMIN_PASSWORDS = (
    "your-admin-password",
    "your_admin_password",
    "<your-admin-password>",
    "changeme",
)


def _resolve_bootstrap_credentials(
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str, str]:
    """Read bootstrap admin username, email, and password from env + fallback aliases."""
    env = os.environ if environ is None else environ

    raw_username = (
        env.get("EMPATH_BOOTSTRAP_ADMIN_USERNAME")
        or env.get("BOOTSTRAP_ADMIN_USERNAME")
        or ""
    ).strip()
    username = raw_username or DEFAULT_ADMIN_USERNAME

    raw_email = (
        env.get("EMPATH_BOOTSTRAP_ADMIN_EMAIL")
        or env.get("BOOTSTRAP_ADMIN_EMAIL")
        or ""
    ).strip().lower()
    email = raw_email or DEFAULT_ADMIN_EMAIL

    raw_password = (
        env.get("EMPATH_BOOTSTRAP_ADMIN_PASSWORD")
        or env.get("BOOTSTRAP_ADMIN_PASSWORD")
        or ""
    )
    if raw_password.strip().lower() in PLACEHOLDER_ADMIN_PASSWORDS:
        raw_password = ""

    return username, email, raw_password


def has_configured_bootstrap_password(
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True when a non-empty, non-placeholder bootstrap admin password is set."""
    _, _, password = _resolve_bootstrap_credentials(environ)
    return bool(password and password.strip())


def _safe_music_counts() -> tuple[int, int]:
    """Return (mood_tag_count, track_count), defaulting to (0, 0) if unmigrated."""
    try:
        from music.models import MoodTag, Track

        return MoodTag.objects.count(), Track.objects.count()
    except (OperationalError, ProgrammingError, ImportError):
        return 0, 0


def bootstrap_admin_from_env(
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    quiet_when_unconfigured: bool = False,
) -> dict[str, Any]:
    """
    Idempotently create or sync the Curator superuser from environment variables
    and write a secret-free status & stored-row summary to stdout.
    """
    username, email, password = _resolve_bootstrap_credentials(environ)
    has_password = bool(password and password.strip())

    if not has_password and quiet_when_unconfigured:
        return {"action": "skipped_unconfigured", "user": None}

    user: User | None = None
    action = "skipped_unconfigured"

    if has_password:
        with transaction.atomic():
            user = User.objects.filter(username=username).first()
            email_conflict = (
                User.objects.filter(email__iexact=email)
                .exclude(pk=user.pk if user is not None else None)
                .exists()
            )
            effective_email = (
                f"{username.lower()}@empathtune.local" if email_conflict else email
            )

            if user is None:
                user = User(
                    username=username,
                    email=effective_email,
                    role=User.ROLE_CURATOR,
                    is_superuser=True,
                    is_staff=True,
                    is_active=True,
                )
                user.set_password(password)
                user.save()
                action = "created"
            else:
                user.role = User.ROLE_CURATOR
                user.is_superuser = True
                user.is_staff = True
                user.is_active = True
                if not email_conflict and (user.email or "").lower() != effective_email:
                    user.email = effective_email
                if not user.check_password(password):
                    user.set_password(password)
                user.save()
                action = "synced"
    else:
        user = (
            User.objects.filter(username=username).first()
            or User.objects.filter(is_superuser=True).order_by("id").first()
        )
        if user is not None:
            action = "inspected"

    db_info = get_active_database_summary()
    total_users = User.objects.count()
    mood_count, track_count = _safe_music_counts()

    out = sys.stdout if stdout is None else stdout
    fallback_note = (
        f", fallback=True ({db_info['fallback_reason']})"
        if db_info["used_fallback"] and db_info["fallback_reason"]
        else f", fallback={db_info['used_fallback']}"
    )
    out.write(
        "[EmpathTune Bootstrap Summary]\n"
        f"  Active DB Engine : {db_info['active_backend']} "
        f"(mode={db_info['requested_mode']}{fallback_note})\n"
        f"  Bootstrap Action : {action}\n"
    )
    if user is not None:
        out.write(
            f"  Superuser        : username={user.username} | email={user.email} | "
            f"role={user.role} | is_superuser={user.is_superuser} | is_staff={user.is_staff}\n"
        )
    else:
        out.write(
            "  Superuser        : none "
            "(set EMPATH_BOOTSTRAP_ADMIN_PASSWORD in .env to create or sync)\n"
        )
    out.write(
        f"  Stored Row Counts: users={total_users} | mood_tags={mood_count} | tracks={track_count}\n"
    )

    return {
        "action": action,
        "active_backend": db_info["active_backend"],
        "requested_mode": db_info["requested_mode"],
        "used_fallback": db_info["used_fallback"],
        "username": user.username if user else None,
        "email": user.email if user else None,
        "role": user.role if user else None,
        "is_superuser": bool(user.is_superuser) if user else False,
        "total_users": total_users,
        "total_mood_tags": mood_count,
        "total_tracks": track_count,
    }


class Command(BaseCommand):
    help = (
        "Idempotently create or sync the Curator superuser from EMPATH_BOOTSTRAP_ADMIN_* "
        "environment variables and print a secret-free database & account summary."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        bootstrap_admin_from_env(
            environ=os.environ,
            stdout=self.stdout,
            quiet_when_unconfigured=False,
        )
