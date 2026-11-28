from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinLengthValidator, URLValidator
from django.db import models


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
    moods = models.ManyToManyField(MoodTag, related_name="tracks", blank=True)
    # Deleting a curator account cascades removal of tracks they created.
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

        if errors:
            raise ValidationError(errors)

    @property
    def safe_preview_url(self):
        """Return preview_url only when it passes strict http/https URL validation."""
        url = (self.preview_url or "").strip()
        if not url:
            return ""
        try:
            http_url_validator(url)
        except ValidationError:
            return ""
        return url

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
