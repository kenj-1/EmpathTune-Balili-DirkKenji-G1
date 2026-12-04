from django.apps import AppConfig


class MusicConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "music"

    def ready(self) -> None:
        from music.services.outbox_sync import start_outbox_sync_worker

        start_outbox_sync_worker()

