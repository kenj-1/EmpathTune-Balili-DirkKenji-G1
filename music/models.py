from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinLengthValidator, URLValidator
from django.db import models

from .validators import validate_public_http_url


http_url_validator = URLValidator(schemes=["http", "https"])


class MoodTag(models.Model):
    slug = models.SlugField(max_length=30, unique=True)
    label = models.CharField(max_length=50)
    icon = models.CharField(max_length=10, blank=True, default="")

    class Meta:
        ordering = ["label"]

    def __str__(self):
        return f"{self.icon} {self.label}".strip()


class Track(models.Model):
    SOURCE_CURATOR = "curator"
    SOURCE_ITUNES = "itunes"

    title = models.CharField(
        max_length=200,
        validators=[MinLengthValidator(1)],
    )
    artist = models.CharField(
        max_length=200,
        validators=[MinLengthValidator(1)],
    )
    album = models.CharField(max_length=200, blank=True, default="")
    genre = models.CharField(max_length=80, blank=True, default="")
    preview_url = models.URLField(
        blank=True,
        default="",
        validators=[URLValidator(schemes=["http", "https"])],
    )
    artwork_url = models.URLField(
        blank=True,
        default="",
        validators=[URLValidator(schemes=["http", "https"])],
    )
    duration_seconds = models.PositiveIntegerField(default=30)
    source_provider = models.CharField(max_length=30, default=SOURCE_CURATOR)
    external_id = models.CharField(max_length=120, blank=True, default="")
    store_url = models.URLField(
        blank=True,
        default="",
        validators=[URLValidator(schemes=["http", "https"])],
    )
    moods = models.ManyToManyField(MoodTag, related_name="tracks", blank=True)
    # Deleting a curator/importer account cascades removal of tracks they created.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="curated_tracks",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(title="") & ~models.Q(artist=""),
                name="music_track_non_empty_title_artist",
            ),
            models.UniqueConstraint(
                fields=["source_provider", "external_id"],
                condition=~models.Q(external_id=""),
                name="music_track_unique_provider_external_id",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.title and not self.title.strip():
            errors["title"] = "Track title cannot be blank or whitespace only."
        elif self.title:
            self.title = self.title.strip()

        if self.artist and not self.artist.strip():
            errors["artist"] = "Artist name cannot be blank or whitespace only."
        elif self.artist:
            self.artist = self.artist.strip()

        self.album = (self.album or "").strip()
        self.genre = (self.genre or "").strip()
        self.preview_url = (self.preview_url or "").strip()
        self.artwork_url = (self.artwork_url or "").strip()
        self.store_url = (self.store_url or "").strip()
        self.source_provider = (self.source_provider or self.SOURCE_CURATOR).strip().lower() or self.SOURCE_CURATOR
        self.external_id = (self.external_id or "").strip()

        for url_field in ("preview_url", "artwork_url", "store_url"):
            raw_val = getattr(self, url_field)
            if raw_val:
                try:
                    setattr(self, url_field, validate_public_http_url(raw_val, field_label=url_field))
                except ValidationError as exc:
                    errors[url_field] = exc.messages[0]

        if errors:
            raise ValidationError(errors)

    @staticmethod
    def _validated_http_url(raw_url: str) -> str:
        url = (raw_url or "").strip()
        if not url:
            return ""
        try:
            return validate_public_http_url(url)
        except ValidationError:
            return ""

    @property
    def safe_preview_url(self):
        """Return preview_url only when it passes strict http/https URL validation."""
        return self._validated_http_url(self.preview_url)

    @property
    def safe_artwork_url(self):
        """Return artwork_url only when it passes strict http/https URL validation."""
        return self._validated_http_url(self.artwork_url)

    @property
    def safe_store_url(self):
        """Return store_url only when it passes strict http/https URL validation."""
        return self._validated_http_url(self.store_url)

    @property
    def provider_attribution(self):
        """Return required provider attribution copy for external promotional previews."""
        if (self.source_provider or "").strip().lower() == self.SOURCE_ITUNES:
            return "Preview provided by Apple Music / iTunes"
        return ""

    def __str__(self):
        return f"{self.title} — {self.artist}"


class SongFeeling(models.Model):
    # Deleting a listener account cascades removal of their private song meanings.
    listener = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="song_feelings",
    )
    # Deleting a catalog track cascades removal of personal meanings tied to it.
    track = models.ForeignKey(
        Track,
        on_delete=models.CASCADE,
        related_name="feelings",
    )
    moods = models.ManyToManyField(
        MoodTag,
        related_name="song_feelings",
        blank=True,
    )
    note = models.TextField(
        max_length=240,
        blank=True,
        default="",
        validators=[MaxLengthValidator(240)],
    )
    is_favorite = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["listener", "track"],
                name="unique_listener_track_feeling",
            )
        ]

    def clean(self):
        super().clean()
        self.note = (self.note or "").strip()

    def __str__(self):
        return f"{self.listener.username} on {self.track.title}"


class ListeningEvent(models.Model):
    class EventType(models.TextChoices):
        PLAY_START = "play_start", "Play Started"
        MEANINGFUL_LISTEN = "meaningful_listen", "Meaningful Listen"
        COMPLETION = "completion", "Completed Preview"
        EARLY_SKIP = "early_skip", "Skipped Early"
        REPLAY = "replay", "Replayed"

    VALID_EVENT_TYPES = (
        EventType.PLAY_START,
        EventType.MEANINGFUL_LISTEN,
        EventType.COMPLETION,
        EventType.EARLY_SKIP,
        EventType.REPLAY,
    )

    # Deleting a listener cascades removal of their listening behavior history.
    listener = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="listening_events",
    )
    # Deleting a catalog track cascades removal of listening events tied to it.
    track = models.ForeignKey(
        Track,
        on_delete=models.CASCADE,
        related_name="listening_events",
    )
    event_type = models.CharField(
        max_length=24,
        choices=EventType.choices,
    )
    listened_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["listener", "-created_at"],
                name="music_listen_user_created_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    event_type__in=[
                        "play_start",
                        "meaningful_listen",
                        "completion",
                        "early_skip",
                        "replay",
                    ]
                ),
                name="music_listeningevent_valid_event_type",
            ),
        ]

    def clean(self):
        super().clean()
        normalized = (self.event_type or "").strip()
        self.event_type = normalized
        if normalized not in self.VALID_EVENT_TYPES:
            raise ValidationError(
                {"event_type": f"Unsupported listening event type: {normalized!r}."}
            )

    def __str__(self):
        return f"{self.listener.username} — {self.event_type} — {self.track.title}"


class SyncOutbox(models.Model):
    """Local SQLite outbox queue buffering offline SongFeeling and ListeningEvent writes."""

    class EventType(models.TextChoices):
        SONG_FEELING_UPSERT = "song_feeling_upsert", "Song Feeling Upsert"
        SONG_FEELING_TOGGLE_FAVORITE = (
            "song_feeling_toggle_favorite",
            "Song Feeling Toggle Favorite",
        )
        LISTENING_EVENT_CREATE = "listening_event_create", "Listening Event Create"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SYNCED = "synced", "Synced"
        FAILED = "failed", "Failed"

    VALID_STATUSES = (
        Status.PENDING,
        Status.SYNCED,
        Status.FAILED,
    )

    event_type = models.CharField(
        max_length=48,
        choices=EventType.choices,
        db_index=True,
    )
    natural_key = models.CharField(max_length=255, db_index=True)
    payload = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    retry_count = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="music_outbox_stat_created_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "synced", "failed"]),
                name="music_syncoutbox_valid_status",
            ),
        ]

    def __str__(self):
        return f"[{self.status}] {self.event_type} ({self.natural_key})"


