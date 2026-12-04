from collections.abc import Callable, Mapping
from dataclasses import dataclass
import logging
import os
import sys
import threading
import time
from typing import Any
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import InterfaceError, OperationalError, connections, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from music.models import ListeningEvent, MoodTag, SongFeeling, SyncOutbox, Track

logger = logging.getLogger(__name__)

PRIMARY_DB_ALIAS = "default"
OUTBOX_DB_ALIAS = "local_fallback"

SYNC_POLL_INTERVAL_SECONDS = 20.0
SYNC_BATCH_SIZE = 5
SYNC_WRITE_DELAY_SECONDS = 0.3
MAX_SYNC_RETRIES = 5

_OUTBOX_TABLE_LOCK = threading.Lock()
_SYNC_RUN_LOCK = threading.Lock()
_WORKER_START_LOCK = threading.Lock()
_WORKER_STARTED = False
_WORKER_STOP_EVENT = threading.Event()

_STATE_LOCK = threading.Lock()
_SYNC_STATE: dict[str, Any] = {
    "is_syncing": False,
    "last_sync_attempt_at": None,
    "last_sync_success_at": None,
    "last_error": "",
}

_SKIP_WORKER_COMMANDS = {
    "makemigrations",
    "migrate",
    "collectstatic",
    "check",
    "showmigrations",
    "sync_outbox",
    "dbshell",
    "dumpdata",
    "loaddata",
    "flush",
    "createsuperuser",
    "bootstrap_superuser",
    "shell",
    "shell_plus",
}


@dataclass(frozen=True)
class OutboxWriteResult:
    """Outcome of a primary DB write with automatic local_fallback outbox buffering."""

    status: str  # "written" or "queued"
    queued: bool
    instance: Any = None
    created: bool = False
    outbox_entry: SyncOutbox | None = None


@dataclass(frozen=True)
class SyncBatchResult:
    """Summary of one or more outbox recovery drain batches."""

    checked: int
    synced: int
    failed: int
    deferred: int
    reachable: bool
    error: str = ""


def build_song_feeling_natural_key(username: str, track_id: int) -> str:
    """Build deterministic natural key for (username, track_id) SongFeeling records."""
    return f"song_feeling:{username}:{int(track_id)}"


def build_listening_event_natural_key(
    username: str,
    track_id: int,
    event_type: str,
    recorded_at_iso: str,
    nonce: str | None = None,
) -> str:
    """Build unique natural key for a ListeningEvent occurrence."""
    suffix = nonce or uuid.uuid4().hex[:8]
    return f"listening_event:{username}:{int(track_id)}:{event_type}:{recorded_at_iso}:{suffix}"


def _update_sync_state(**updates: Any) -> None:
    with _STATE_LOCK:
        _SYNC_STATE.update(updates)


def _get_sync_state_copy() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_SYNC_STATE)


def ensure_local_outbox_table() -> None:
    """Ensure SyncOutbox table exists in local_fallback SQLite without touching default."""
    conn = connections[OUTBOX_DB_ALIAS]
    try:
        existing_tables = conn.introspection.table_names()
    except (OperationalError, InterfaceError):
        existing_tables = []

    if SyncOutbox._meta.db_table in existing_tables:
        return

    with _OUTBOX_TABLE_LOCK:
        try:
            existing_tables = conn.introspection.table_names()
        except (OperationalError, InterfaceError):
            existing_tables = []
        if SyncOutbox._meta.db_table in existing_tables:
            return
        call_command("migrate", "music", database=OUTBOX_DB_ALIAS, verbosity=0)


def is_primary_db_reachable() -> tuple[bool, str]:
    """Perform a lightweight SELECT 1 health check against the primary 'default' database."""
    conn = connections[PRIMARY_DB_ALIAS]
    try:
        conn.close_if_unusable_or_obsolete()
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return True, ""
    except (OperationalError, InterfaceError) as exc:
        # Keep diagnostics secret-free (never expose hostnames, DSNs, or credentials).
        return False, f"Primary database unreachable ({exc.__class__.__name__})"


def _resolve_user_and_track(username: str, track_id: int):
    User = get_user_model()
    user = User.objects.using(PRIMARY_DB_ALIAS).get(username=username)
    track = Track.objects.using(PRIMARY_DB_ALIAS).get(pk=int(track_id))
    return user, track


def _apply_song_feeling_upsert(payload: dict[str, Any]) -> tuple[SongFeeling, bool]:
    username = str(payload["username"]).strip()
    track_id = int(payload["track_id"])
    raw_mood_slugs = list(payload.get("mood_slugs") or [])
    note = str(payload.get("note") or "").strip()
    is_favorite = bool(payload.get("is_favorite", False))
    partial_update = bool(payload.get("partial_update", False))

    user, track = _resolve_user_and_track(username, track_id)

    mood_objs_by_slug = {
        m.slug: m
        for m in MoodTag.objects.using(PRIMARY_DB_ALIAS).filter(slug__in=raw_mood_slugs)
    }
    ordered_moods = [
        mood_objs_by_slug[slug] for slug in raw_mood_slugs if slug in mood_objs_by_slug
    ]

    with transaction.atomic(using=PRIMARY_DB_ALIAS):
        if partial_update:
            existing = (
                SongFeeling.objects.using(PRIMARY_DB_ALIAS)
                .select_for_update()
                .filter(listener=user, track=track)
                .first()
            )
            effective_note = note if (note or existing is None) else existing.note
            effective_favorite = existing.is_favorite if existing is not None else is_favorite
        else:
            effective_note = note
            effective_favorite = is_favorite

        feeling, created = SongFeeling.objects.using(PRIMARY_DB_ALIAS).update_or_create(
            listener=user,
            track=track,
            defaults={
                "note": effective_note,
                "is_favorite": effective_favorite,
            },
        )
        feeling.full_clean()
        if not partial_update or ordered_moods or created:
            feeling.moods.set(ordered_moods)

    return feeling, created


def _apply_song_feeling_toggle_favorite(payload: dict[str, Any]) -> tuple[SongFeeling, bool]:
    username = str(payload["username"]).strip()
    track_id = int(payload["track_id"])
    user, track = _resolve_user_and_track(username, track_id)

    with transaction.atomic(using=PRIMARY_DB_ALIAS):
        existing = (
            SongFeeling.objects.using(PRIMARY_DB_ALIAS)
            .select_for_update()
            .filter(listener=user, track=track)
            .first()
        )
        if "is_favorite" in payload and payload["is_favorite"] is not None:
            next_favorite = bool(payload["is_favorite"])
        else:
            next_favorite = not existing.is_favorite if existing is not None else True

        feeling, created = SongFeeling.objects.using(PRIMARY_DB_ALIAS).update_or_create(
            listener=user,
            track=track,
            defaults={"is_favorite": next_favorite},
        )
        feeling.full_clean()

    return feeling, created


def _apply_listening_event_create(payload: dict[str, Any]) -> tuple[ListeningEvent, bool]:
    username = str(payload["username"]).strip()
    track_id = int(payload["track_id"])
    event_type = str(payload["event_type"]).strip()
    listened_seconds = max(0, min(3600, int(payload.get("listened_seconds", 0) or 0)))

    raw_recorded_at = payload.get("recorded_at")
    recorded_at = parse_datetime(raw_recorded_at) if isinstance(raw_recorded_at, str) else None
    if recorded_at is None:
        recorded_at = timezone.now()
    elif timezone.is_naive(recorded_at):
        recorded_at = timezone.make_aware(recorded_at, timezone.get_current_timezone())

    user, track = _resolve_user_and_track(username, track_id)

    with transaction.atomic(using=PRIMARY_DB_ALIAS):
        event, created = ListeningEvent.objects.using(PRIMARY_DB_ALIAS).update_or_create(
            listener=user,
            track=track,
            event_type=event_type,
            created_at=recorded_at,
            defaults={"listened_seconds": listened_seconds},
        )
        event.full_clean()
        if created:
            # Preserve the original offline event timestamp for idempotent replay matching.
            ListeningEvent.objects.using(PRIMARY_DB_ALIAS).filter(pk=event.pk).update(
                created_at=recorded_at
            )
            event.created_at = recorded_at

    return event, created


def apply_outbox_payload(event_type: str, payload: dict[str, Any]) -> tuple[Any, bool]:
    """Idempotently apply an outbox payload onto the primary 'default' database."""
    if event_type == SyncOutbox.EventType.SONG_FEELING_UPSERT:
        return _apply_song_feeling_upsert(payload)
    if event_type == SyncOutbox.EventType.SONG_FEELING_TOGGLE_FAVORITE:
        return _apply_song_feeling_toggle_favorite(payload)
    if event_type == SyncOutbox.EventType.LISTENING_EVENT_CREATE:
        return _apply_listening_event_create(payload)
    raise ValueError(f"Unsupported SyncOutbox event_type: {event_type!r}")


def enqueue_outbox_event(
    *,
    event_type: str,
    natural_key: str,
    payload: dict[str, Any],
    last_error: str = "",
) -> SyncOutbox:
    """Persist a pending SyncOutbox record into the 'local_fallback' SQLite database."""
    ensure_local_outbox_table()
    sanitized_error = (last_error or "")[:500]
    entry, _ = SyncOutbox.objects.using(OUTBOX_DB_ALIAS).update_or_create(
        event_type=event_type,
        natural_key=natural_key,
        status=SyncOutbox.Status.PENDING,
        defaults={
            "payload": payload,
            "last_error": sanitized_error,
        },
    )
    return entry


def enqueue_or_write(
    *,
    event_type: str,
    natural_key: str,
    payload: dict[str, Any],
    write_fn: Callable[[], tuple[Any, bool]] | None = None,
) -> OutboxWriteResult:
    """
    Attempt a primary DB write on 'default' first; seamlessly fall back to local_fallback
    SyncOutbox on OperationalError or InterfaceError.
    """
    writer = write_fn if write_fn is not None else (lambda: apply_outbox_payload(event_type, payload))
    try:
        instance, created = writer()
        return OutboxWriteResult(
            status="written",
            queued=False,
            instance=instance,
            created=created,
        )
    except (OperationalError, InterfaceError) as exc:
        safe_error = f"{exc.__class__.__name__}: primary write buffered locally"
        logger.warning(
            "Primary DB write failed for %s (%s); queuing in local_fallback outbox.",
            event_type,
            exc.__class__.__name__,
        )
        entry = enqueue_outbox_event(
            event_type=event_type,
            natural_key=natural_key,
            payload=payload,
            last_error=safe_error,
        )
        _update_sync_state(last_error=safe_error)
        return OutboxWriteResult(
            status="queued",
            queued=True,
            outbox_entry=entry,
        )


def drain_outbox_batch(
    *,
    batch_size: int = SYNC_BATCH_SIZE,
    write_delay: float = SYNC_WRITE_DELAY_SECONDS,
) -> SyncBatchResult:
    """
    Drain up to `batch_size` pending SyncOutbox rows into 'default' with a gentle
    `write_delay` between writes to avoid overloading Supabase recovery.
    """
    with _SYNC_RUN_LOCK:
        _update_sync_state(
            is_syncing=True,
            last_sync_attempt_at=timezone.now().isoformat(),
        )
        try:
            ensure_local_outbox_table()
            pending_rows = list(
                SyncOutbox.objects.using(OUTBOX_DB_ALIAS)
                .filter(status=SyncOutbox.Status.PENDING)
                .order_by("created_at", "id")[:batch_size]
            )
            if not pending_rows:
                return SyncBatchResult(
                    checked=0,
                    synced=0,
                    failed=0,
                    deferred=0,
                    reachable=True,
                )

            reachable, reachability_error = is_primary_db_reachable()
            if not reachable:
                _update_sync_state(last_error=reachability_error)
                return SyncBatchResult(
                    checked=len(pending_rows),
                    synced=0,
                    failed=0,
                    deferred=len(pending_rows),
                    reachable=False,
                    error=reachability_error,
                )

            User = get_user_model()
            synced = 0
            failed = 0
            deferred = 0
            last_error = ""

            for idx, entry in enumerate(pending_rows):
                if idx > 0 and write_delay > 0:
                    time.sleep(write_delay)

                try:
                    apply_outbox_payload(entry.event_type, entry.payload)
                except (OperationalError, InterfaceError) as exc:
                    entry.retry_count += 1
                    entry.last_error = f"Transient DB error ({exc.__class__.__name__})"
                    if entry.retry_count >= MAX_SYNC_RETRIES:
                        entry.status = SyncOutbox.Status.FAILED
                        failed += 1
                    else:
                        deferred += 1
                    entry.save(
                        using=OUTBOX_DB_ALIAS,
                        update_fields=["retry_count", "last_error", "status", "updated_at"],
                    )
                    last_error = entry.last_error
                    deferred += len(pending_rows) - idx - 1
                    _update_sync_state(last_error=last_error)
                    return SyncBatchResult(
                        checked=len(pending_rows),
                        synced=synced,
                        failed=failed,
                        deferred=deferred,
                        reachable=False,
                        error=last_error,
                    )
                except (
                    User.DoesNotExist,
                    Track.DoesNotExist,
                    ValidationError,
                    ValueError,
                    KeyError,
                    TypeError,
                ) as exc:
                    entry.retry_count += 1
                    entry.last_error = str(exc)[:500]
                    entry.status = SyncOutbox.Status.FAILED
                    entry.save(
                        using=OUTBOX_DB_ALIAS,
                        update_fields=["retry_count", "last_error", "status", "updated_at"],
                    )
                    failed += 1
                    last_error = entry.last_error
                else:
                    entry.status = SyncOutbox.Status.SYNCED
                    entry.synced_at = timezone.now()
                    entry.last_error = ""
                    entry.save(
                        using=OUTBOX_DB_ALIAS,
                        update_fields=["status", "synced_at", "last_error", "updated_at"],
                    )
                    synced += 1

            if synced > 0 and failed == 0:
                _update_sync_state(
                    last_sync_success_at=timezone.now().isoformat(),
                    last_error="",
                )
            elif last_error:
                _update_sync_state(last_error=last_error)

            return SyncBatchResult(
                checked=len(pending_rows),
                synced=synced,
                failed=failed,
                deferred=deferred,
                reachable=True,
                error=last_error,
            )
        finally:
            _update_sync_state(is_syncing=False)


def drain_all_pending_batches(
    *,
    batch_size: int = SYNC_BATCH_SIZE,
    write_delay: float = SYNC_WRITE_DELAY_SECONDS,
) -> SyncBatchResult:
    """Drain all currently pending outbox rows in throttled batches of `batch_size`."""
    total_checked = 0
    total_synced = 0
    total_failed = 0
    total_deferred = 0
    reachable = True
    last_error = ""

    while True:
        batch = drain_outbox_batch(batch_size=batch_size, write_delay=write_delay)
        total_checked += batch.checked
        total_synced += batch.synced
        total_failed += batch.failed
        total_deferred = batch.deferred
        reachable = batch.reachable
        if batch.error:
            last_error = batch.error

        if not batch.reachable or batch.checked < batch_size:
            break

    return SyncBatchResult(
        checked=total_checked,
        synced=total_synced,
        failed=total_failed,
        deferred=total_deferred,
        reachable=reachable,
        error=last_error,
    )


def get_sync_status_snapshot(*, check_db_health: bool = True) -> dict[str, Any]:
    """Return secret-free outbox queue counts and primary DB health metadata."""
    ensure_local_outbox_table()
    pending_count = SyncOutbox.objects.using(OUTBOX_DB_ALIAS).filter(
        status=SyncOutbox.Status.PENDING
    ).count()
    failed_count = SyncOutbox.objects.using(OUTBOX_DB_ALIAS).filter(
        status=SyncOutbox.Status.FAILED
    ).count()
    synced_count = SyncOutbox.objects.using(OUTBOX_DB_ALIAS).filter(
        status=SyncOutbox.Status.SYNCED
    ).count()

    if check_db_health:
        db_healthy, db_error = is_primary_db_reachable()
    else:
        db_healthy, db_error = True, ""

    state = _get_sync_state_copy()
    from config.database import get_active_database_summary

    db_summary = get_active_database_summary()

    return {
        "status": "ok",
        "pending_count": pending_count,
        "failed_count": failed_count,
        "synced_count": synced_count,
        "is_syncing": bool(state["is_syncing"]),
        "db_healthy": db_healthy,
        "db_backend": db_summary["active_backend"],
        "last_error": db_error or state["last_error"],
        "last_sync_attempt_at": state["last_sync_attempt_at"],
        "last_sync_success_at": state["last_sync_success_at"],
    }


def should_start_outbox_worker(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """
    Return True only for long-running web processes; disabled during test runs,
    short-lived management commands, and the Django runserver reloader parent process.
    """
    args = sys.argv if argv is None else argv
    env = os.environ if environ is None else environ

    if str(env.get("EMPATH_DISABLE_OUTBOX_WORKER", "")).strip().lower() in ("1", "true", "yes"):
        return False

    if any(
        arg == "test" or arg.endswith("pytest") or "pytest" in os.path.basename(arg)
        for arg in args
    ):
        return False

    if len(args) >= 2 and args[1] in _SKIP_WORKER_COMMANDS:
        return False

    if len(args) >= 2 and args[1] == "runserver" and "--noreload" not in args:
        return env.get("RUN_MAIN") == "true"

    return True


def _outbox_worker_loop(
    poll_interval: float = SYNC_POLL_INTERVAL_SECONDS,
    batch_size: int = SYNC_BATCH_SIZE,
    write_delay: float = SYNC_WRITE_DELAY_SECONDS,
) -> None:
    while not _WORKER_STOP_EVENT.is_set():
        try:
            drain_all_pending_batches(batch_size=batch_size, write_delay=write_delay)
        except Exception:
            logger.exception("Unexpected error in EmpathTune background outbox sync worker.")
        _WORKER_STOP_EVENT.wait(timeout=poll_interval)


def start_outbox_sync_worker(
    *,
    poll_interval: float = SYNC_POLL_INTERVAL_SECONDS,
    batch_size: int = SYNC_BATCH_SIZE,
    write_delay: float = SYNC_WRITE_DELAY_SECONDS,
) -> bool:
    """Start the background throttled outbox recovery daemon thread once per server process."""
    global _WORKER_STARTED

    if not should_start_outbox_worker():
        return False

    with _WORKER_START_LOCK:
        if _WORKER_STARTED:
            return False
        _WORKER_STOP_EVENT.clear()
        thread = threading.Thread(
            target=_outbox_worker_loop,
            kwargs={
                "poll_interval": poll_interval,
                "batch_size": batch_size,
                "write_delay": write_delay,
            },
            name="empathtune-outbox-sync",
            daemon=True,
        )
        thread.start()
        _WORKER_STARTED = True
        return True
