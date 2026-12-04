from django.urls import path
from .views import (
    ListeningHistoryListView,
    MySongFeelingsListView,
    SongFeelingDeleteView,
    SongFeelingUpsertView,
    SoundProfileInsightsView,
    TrackCreateView,
    TrackDeleteView,
    TrackDiscoverView,
    TrackListView,
    TrackUpdateView,
    listening_event_api_view,
    mood_chat_api_view,
    music_search_api_view,
    queue_refill_api_view,
    sync_status_api_view,
    track_checkin_status_api_view,
    track_import_api_view,
    track_quick_feeling_api_view,
    track_toggle_favorite_api_view,
)

app_name = "music"

urlpatterns = [
    # Curator Catalog CRUD Routes
    path("curator/tracks/", TrackListView.as_view(), name="curator_track_list"),
    path("curator/tracks/new/", TrackCreateView.as_view(), name="curator_track_create"),
    path("curator/tracks/<int:pk>/edit/", TrackUpdateView.as_view(), name="curator_track_update"),
    path("curator/tracks/<int:pk>/delete/", TrackDeleteView.as_view(), name="curator_track_delete"),
    # Listener Discovery & Personal Song Meanings CRUD Routes
    path("discover/", TrackDiscoverView.as_view(), name="track_discover"),
    path("track/<int:track_id>/feeling/", SongFeelingUpsertView.as_view(), name="song_feeling_upsert"),
    path("my-feelings/", MySongFeelingsListView.as_view(), name="my_feelings_list"),
    path("feeling/<int:pk>/delete/", SongFeelingDeleteView.as_view(), name="song_feeling_delete"),
    # Phase 4: Personal Sound Profile Insights & Listening History Routes
    path("insights/", SoundProfileInsightsView.as_view(), name="sound_profile"),
    path("history/", ListeningHistoryListView.as_view(), name="listening_history"),
    # Authenticated Live Music Search, External Track Import, & Listening Events API Routes
    path("api/search/", music_search_api_view, name="api_search"),
    path("api/tracks/import/", track_import_api_view, name="api_track_import"),
    path("api/listening-events/", listening_event_api_view, name="api_listening_events"),
    # Phase 3 & Phase 4: Adaptive Micro-Feedback Check-Ins, Mood Chat & Favorite Toggle API Routes
    path(
        "api/tracks/<int:track_id>/check-in-status/",
        track_checkin_status_api_view,
        name="api_track_checkin_status",
    ),
    path(
        "api/tracks/<int:track_id>/quick-feeling/",
        track_quick_feeling_api_view,
        name="api_track_quick_feeling",
    ),
    path(
        "api/tracks/<int:track_id>/toggle-favorite/",
        track_toggle_favorite_api_view,
        name="api_track_toggle_favorite",
    ),
    path("api/mood-chat/", mood_chat_api_view, name="api_mood_chat"),
    path("api/queue/refill/", queue_refill_api_view, name="api_queue_refill"),
    path("api/sync-status/", sync_status_api_view, name="api_sync_status"),
]
