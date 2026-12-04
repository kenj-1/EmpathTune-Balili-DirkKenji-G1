import time

from django.core.management.base import BaseCommand

from music.services.outbox_sync import (
    SYNC_BATCH_SIZE,
    SYNC_POLL_INTERVAL_SECONDS,
    SYNC_WRITE_DELAY_SECONDS,
    drain_all_pending_batches,
)


class Command(BaseCommand):
    help = (
        "Drain pending local_fallback SyncOutbox rows into the primary Supabase database "
        "in throttled batches (max 5 per batch, 0.3s delay between writes)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run a single recovery pass draining pending outbox batches and exit.",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=SYNC_POLL_INTERVAL_SECONDS,
            help="Polling interval in seconds for continuous daemon mode (default: 20.0).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=SYNC_BATCH_SIZE,
            help="Maximum number of outbox rows per batch (default: 5).",
        )
        parser.add_argument(
            "--delay",
            type=float,
            default=SYNC_WRITE_DELAY_SECONDS,
            help="Throttle delay in seconds between writes in a batch (default: 0.3).",
        )

    def _run_pass(self, *, batch_size: int, write_delay: float) -> None:
        result = drain_all_pending_batches(
            batch_size=batch_size,
            write_delay=write_delay,
        )
        if result.checked == 0:
            self.stdout.write("Outbox sync: 0 pending items.")
            return
        if not result.reachable:
            self.stderr.write(
                f"Outbox sync deferred ({result.deferred} pending): {result.error or 'primary DB unreachable'}"
            )
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"Outbox sync pass complete: checked={result.checked}, "
                f"synced={result.synced}, failed={result.failed}, deferred={result.deferred}."
            )
        )

    def handle(self, *args, **options):
        once = bool(options["once"])
        interval = max(1.0, float(options["interval"]))
        batch_size = max(1, int(options["batch_size"]))
        write_delay = max(0.0, float(options["delay"]))

        if once:
            self._run_pass(batch_size=batch_size, write_delay=write_delay)
            return

        self.stdout.write(
            f"Starting continuous EmpathTune outbox sync worker "
            f"(interval={interval:g}s, batch_size={batch_size}, delay={write_delay:g}s)..."
        )
        try:
            while True:
                self._run_pass(batch_size=batch_size, write_delay=write_delay)
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Outbox sync worker stopped.")
