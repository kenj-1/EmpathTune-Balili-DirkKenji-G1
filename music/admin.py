from django.contrib import admin
from .models import ListeningEvent, MoodTag, SongFeeling, SyncOutbox, Track


@admin.register(MoodTag)
class MoodTagAdmin(admin.ModelAdmin):
    list_display = ("label", "slug", "icon")
    search_fields = ("label", "slug")
    prepopulated_fields = {"slug": ("label",)}


@admin.register(Track)
class TrackAdmin(admin.ModelAdmin):
    list_display = ("title", "artist", "album", "genre", "created_by", "created_at")
    list_filter = ("genre", "moods", "created_at")
    search_fields = ("title", "artist", "album", "genre")
    filter_horizontal = ("moods",)


@admin.register(SongFeeling)
class SongFeelingAdmin(admin.ModelAdmin):
    list_display = ("listener", "track", "is_favorite", "updated_at")
    list_filter = ("is_favorite", "moods", "updated_at")
    search_fields = ("listener__username", "track__title", "track__artist", "note")
    filter_horizontal = ("moods",)


@admin.register(ListeningEvent)
class ListeningEventAdmin(admin.ModelAdmin):
    list_display = ("listener", "track", "event_type", "listened_seconds", "created_at")
    list_filter = ("event_type", "created_at")
    search_fields = ("listener__username", "track__title", "track__artist")


@admin.register(SyncOutbox)
class SyncOutboxAdmin(admin.ModelAdmin):
    list_display = ("event_type", "natural_key", "status", "retry_count", "created_at", "synced_at")
    list_filter = ("status", "event_type", "created_at")
    search_fields = ("natural_key", "last_error")
    readonly_fields = ("created_at", "updated_at", "synced_at")


