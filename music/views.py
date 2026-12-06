import json
import math

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import CreateView, DeleteView, ListView, TemplateView, UpdateView

from .forms import SongFeelingForm, TrackForm
from .models import ListeningEvent, MoodTag, SongFeeling, SyncOutbox, Track
from .validators import validate_public_http_url
from .services.itunes import search_itunes_tracks
from .services.mood_nlp import CANONICAL_MOOD_LABELS, interpret_listening_intent
from .services.outbox_sync import (
    build_listening_event_natural_key,
    build_song_feeling_natural_key,
    enqueue_or_write,
    get_sync_status_snapshot,
)
from .services.queue_retriever import (
    retrieve_dynamic_queue,
    retrieve_queue_candidates,
    score_queue_candidates,
    select_diverse_queue_tracks,
    serialize_queue_track,
)
from .services.recommender import recommend_tracks_for_user

MAX_DB_INT_PK = 9_223_372_036_854_775_807


def _clean_query_text(raw_val: object, max_len: int = 200) -> str:
    """Strip NUL bytes and surrounding whitespace from query/form text safely."""
    if raw_val is None:
        return ""
    return str(raw_val).replace("\x00", "").strip()[:max_len]


def _get_object_or_404_safe_pk(queryset_or_model, raw_pk):
    """Guard 64-bit integer PK bounds before querying SQLite/PostgreSQL to prevent OverflowError 500s."""
    if isinstance(raw_pk, bool) or raw_pk is None:
        raise Http404("No matching record found.")
    try:
        parsed_pk = int(raw_pk)
    except (TypeError, ValueError, OverflowError) as exc:
        raise Http404("No matching record found.") from exc
    if parsed_pk <= 0 or parsed_pk > MAX_DB_INT_PK:
        raise Http404("No matching record found.")
    return get_object_or_404(queryset_or_model, pk=parsed_pk)


def _wants_json_response(request) -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    content_type = (request.content_type or "").lower()
    return ("application/json" in accept and "text/html" not in accept) or (
        "application/json" in content_type
    )


class CuratorRequiredMixin(LoginRequiredMixin):
    """Ensures the current user is authenticated and holds Curator or Superuser privileges."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if getattr(request.user, "role", None) != "curator" and not request.user.is_superuser:
            msg = "Access denied: You do not have Curator privileges to manage the music catalog."
            if _wants_json_response(request):
                return JsonResponse({"status": "error", "message": msg}, status=403)
            messages.error(request, msg)
            return redirect("dashboard:listener")
        return super().dispatch(request, *args, **kwargs)


class ListenerRequiredMixin(LoginRequiredMixin):
    """Ensures the current user is authenticated and holds Listener or Superuser privileges."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if getattr(request.user, "role", None) != "listener" and not request.user.is_superuser:
            msg = "Access denied: Curators cannot access personal Listener song meanings."
            if _wants_json_response(request):
                return JsonResponse({"status": "error", "message": msg}, status=403)
            messages.error(request, msg)
            return redirect("dashboard:curator")
        return super().dispatch(request, *args, **kwargs)


class TrackListView(CuratorRequiredMixin, ListView):
    model = Track
    template_name = "music/curator_track_list.html"
    context_object_name = "tracks"
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        queryset = Track.objects.select_related("created_by").prefetch_related("moods")
        q = _clean_query_text(self.request.GET.get("q", ""), 200)
        mood = _clean_query_text(self.request.GET.get("mood", ""), 30)

        if q:
            queryset = queryset.filter(
                Q(title__icontains=q)
                | Q(artist__icontains=q)
                | Q(album__icontains=q)
                | Q(genre__icontains=q)
            )
        if mood:
            queryset = queryset.filter(moods__slug=mood)

        return queryset.distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["mood_tags"] = MoodTag.objects.all()
        context["search_query"] = _clean_query_text(self.request.GET.get("q", ""), 200)
        context["selected_mood"] = _clean_query_text(self.request.GET.get("mood", ""), 30)
        context["total_catalog_count"] = Track.objects.count()
        return context


class TrackCreateView(CuratorRequiredMixin, CreateView):
    model = Track
    form_class = TrackForm
    template_name = "music/curator_track_form.html"
    success_url = reverse_lazy("music:curator_track_list")
    http_method_names = ["get", "post", "head", "options"]

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save(commit=False)
            self.object.created_by = self.request.user
            self.object.save()
            form.save_m2m()
        messages.success(
            self.request,
            f'Track "{self.object.title}" by {self.object.artist} has been added to the catalog.',
        )
        return redirect(self.get_success_url())

    def form_invalid(self, form):
        messages.error(self.request, "Please correct the errors highlighted below.")
        return super().form_invalid(form)


class TrackUpdateView(CuratorRequiredMixin, UpdateView):
    model = Track
    form_class = TrackForm
    template_name = "music/curator_track_form.html"
    success_url = reverse_lazy("music:curator_track_list")
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Track.objects.select_related("created_by").prefetch_related("moods")

    def get_object(self, queryset=None):
        qs = queryset if queryset is not None else self.get_queryset()
        return _get_object_or_404_safe_pk(qs, self.kwargs.get(self.pk_url_kwarg))

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save(commit=False)
            self.object.save()
            form.save_m2m()
        messages.success(
            self.request,
            f'Track "{self.object.title}" has been updated successfully.',
        )
        return redirect(self.get_success_url())

    def form_invalid(self, form):
        messages.error(self.request, "Please correct the errors highlighted below.")
        return super().form_invalid(form)


class TrackDeleteView(CuratorRequiredMixin, DeleteView):
    model = Track
    template_name = "music/curator_track_confirm_delete.html"
    context_object_name = "track"
    success_url = reverse_lazy("music:curator_track_list")
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Track.objects.select_related("created_by").prefetch_related("moods")

    def get_object(self, queryset=None):
        qs = queryset if queryset is not None else self.get_queryset()
        return _get_object_or_404_safe_pk(qs, self.kwargs.get(self.pk_url_kwarg))

    def form_valid(self, form):
        track_title = self.object.title
        track_artist = self.object.artist
        with transaction.atomic():
            response = super().form_valid(form)
        messages.success(
            self.request,
            f'Track "{track_title}" by {track_artist} has been deleted from the catalog.',
        )
        return response


class TrackDiscoverView(ListenerRequiredMixin, ListView):
    model = Track
    template_name = "music/track_discover.html"
    context_object_name = "tracks"
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        queryset = Track.objects.select_related("created_by").prefetch_related("moods")
        q = _clean_query_text(self.request.GET.get("q", ""), 200)
        mood = _clean_query_text(self.request.GET.get("mood", ""), 30)

        if q:
            queryset = queryset.filter(
                Q(title__icontains=q)
                | Q(artist__icontains=q)
                | Q(album__icontains=q)
                | Q(genre__icontains=q)
            )
        if mood:
            queryset = queryset.filter(moods__slug=mood)

        return queryset.distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user_feelings = (
            SongFeeling.objects.filter(listener=self.request.user)
            .select_related("track", "listener")
            .prefetch_related("moods", "track__moods")
        )
        feelings_by_track = {f.track_id: f for f in user_feelings}

        for track in context["tracks"]:
            track.user_feeling = feelings_by_track.get(track.pk)

        context["mood_tags"] = MoodTag.objects.all()
        context["search_query"] = _clean_query_text(self.request.GET.get("q", ""), 200)
        context["selected_mood"] = _clean_query_text(self.request.GET.get("mood", ""), 30)
        context["saved_track_ids"] = set(feelings_by_track.keys())
        context["total_catalog_count"] = Track.objects.count()
        return context


class SongFeelingUpsertView(ListenerRequiredMixin, View):
    template_name = "music/song_feeling_form.html"
    http_method_names = ["get", "post", "head", "options"]

    def get_track(self, track_id):
        return _get_object_or_404_safe_pk(
            Track.objects.select_related("created_by").prefetch_related("moods"),
            track_id,
        )

    def get(self, request, track_id):
        track = self.get_track(track_id)
        feeling = (
            SongFeeling.objects.filter(listener=request.user, track=track)
            .select_related("track", "listener")
            .prefetch_related("moods")
            .first()
        )
        form = SongFeelingForm(instance=feeling)
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "track": track,
                "feeling": feeling,
                "is_update": feeling is not None,
            },
        )

    def post(self, request, track_id):
        track = self.get_track(track_id)
        existing_feeling = (
            SongFeeling.objects.filter(listener=request.user, track=track)
            .select_related("track", "listener")
            .prefetch_related("moods")
            .first()
        )
        form = SongFeelingForm(
            request.POST,
            instance=existing_feeling,
            listener=request.user,
            track=track,
        )

        if form.is_valid():
            mood_slugs = [m.slug for m in (form.cleaned_data.get("moods") or [])]
            note_val = form.cleaned_data.get("note", "")
            is_favorite_val = bool(form.cleaned_data.get("is_favorite", False))
            natural_key = build_song_feeling_natural_key(request.user.username, track.pk)
            payload = {
                "username": request.user.username,
                "track_id": track.pk,
                "mood_slugs": mood_slugs,
                "note": note_val,
                "is_favorite": is_favorite_val,
                "partial_update": False,
            }

            def _write_song_feeling():
                with transaction.atomic():
                    feeling = form.save(commit=False)
                    feeling.listener = request.user
                    feeling.track = track
                    feeling.save()
                    form.save_m2m()
                    return feeling, existing_feeling is None

            try:
                result = enqueue_or_write(
                    event_type=SyncOutbox.EventType.SONG_FEELING_UPSERT,
                    natural_key=natural_key,
                    payload=payload,
                    write_fn=_write_song_feeling,
                )
            except IntegrityError:
                form.add_error(
                    None,
                    "You already have a saved personal meaning for this track. Please edit your existing entry instead.",
                )
                messages.error(
                    request,
                    "A personal meaning for this track already exists for your account. Please update your existing entry.",
                )
                return render(
                    request,
                    self.template_name,
                    {
                        "form": form,
                        "track": track,
                        "feeling": existing_feeling,
                        "is_update": existing_feeling is not None,
                    },
                )

            if result.queued:
                messages.info(
                    request,
                    f'Primary database is temporarily unavailable. Your personal meaning for "{track.title}" has been queued locally and will sync automatically.',
                )
            else:
                action_word = "saved" if result.created else "updated"
                messages.success(
                    request,
                    f'Your personal meaning for "{track.title}" has been {action_word}.',
                )
            return redirect("music:my_feelings_list")

        messages.error(request, "Please correct the errors highlighted below.")
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "track": track,
                "feeling": existing_feeling,
                "is_update": existing_feeling is not None,
            },
        )


class MySongFeelingsListView(ListenerRequiredMixin, ListView):
    model = SongFeeling
    template_name = "music/my_feelings_list.html"
    context_object_name = "feelings"
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        queryset = (
            SongFeeling.objects.filter(listener=self.request.user)
            .select_related("track", "listener")
            .prefetch_related("moods", "track__moods")
        )
        mood = _clean_query_text(self.request.GET.get("mood", ""), 30)
        q = _clean_query_text(self.request.GET.get("q", ""), 200)
        favorites_only = _clean_query_text(self.request.GET.get("favorites", ""), 10) == "1"

        if mood:
            queryset = queryset.filter(moods__slug=mood)
        if q:
            queryset = queryset.filter(
                Q(track__title__icontains=q)
                | Q(track__artist__icontains=q)
                | Q(note__icontains=q)
            )
        if favorites_only:
            queryset = queryset.filter(is_favorite=True)

        return queryset.distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user_qs = SongFeeling.objects.filter(listener=self.request.user)
        context["mood_tags"] = MoodTag.objects.all()
        context["selected_mood"] = _clean_query_text(self.request.GET.get("mood", ""), 30)
        context["search_query"] = _clean_query_text(self.request.GET.get("q", ""), 200)
        context["favorites_only"] = _clean_query_text(self.request.GET.get("favorites", ""), 10) == "1"
        context["total_feelings_count"] = user_qs.count()
        context["favorites_count"] = user_qs.filter(is_favorite=True).count()
        return context


class SongFeelingDeleteView(ListenerRequiredMixin, DeleteView):
    model = SongFeeling
    template_name = "music/song_feeling_confirm_delete.html"
    context_object_name = "feeling"
    success_url = reverse_lazy("music:my_feelings_list")
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        # Strict owner-only filter: prevents deleting or inspecting another listener's SongFeeling
        return (
            SongFeeling.objects.filter(listener=self.request.user)
            .select_related("track", "listener")
            .prefetch_related("moods", "track__moods")
        )

    def get_object(self, queryset=None):
        qs = queryset if queryset is not None else self.get_queryset()
        return _get_object_or_404_safe_pk(qs, self.kwargs.get(self.pk_url_kwarg))

    def form_valid(self, form):
        track_title = self.object.track.title
        with transaction.atomic():
            response = super().form_valid(form)
        messages.success(
            self.request,
            f'Your personal meaning for "{track_title}" was removed.',
        )
        return response


CANONICAL_MOOD_SLUG_ORDER = ("love", "sad", "calm", "focus", "happy", "energy")


class SoundProfileInsightsView(ListenerRequiredMixin, TemplateView):
    """
    Listener-only personal Sound Profile Insights view (`/music/insights/`)
    summarizing emotional mood distribution, listening time, and top resonated tracks
    strictly for `request.user`.
    """

    template_name = "music/sound_profile.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user

        user_feelings = list(
            SongFeeling.objects.filter(listener=user)
            .select_related("track")
            .prefetch_related("moods", "track__moods")
        )
        user_events = list(
            ListeningEvent.objects.filter(listener=user)
            .select_related("track")
            .prefetch_related("track__moods")
        )

        total_saved_meanings = len(user_feelings)
        favorite_count = sum(1 for f in user_feelings if f.is_favorite)
        meaningful_listens_count = sum(
            1 for ev in user_events if ev.event_type == ListeningEvent.EventType.MEANINGFUL_LISTEN
        )
        completed_listens_count = sum(
            1 for ev in user_events if ev.event_type == ListeningEvent.EventType.COMPLETION
        )
        total_listened_seconds = sum(ev.listened_seconds for ev in user_events)
        total_listening_minutes = round(total_listened_seconds / 60.0, 1)

        # Order the 6 canonical MoodTag categories cleanly, followed by any extra tags
        all_mood_tags = list(MoodTag.objects.all())
        order_index = {slug: idx for idx, slug in enumerate(CANONICAL_MOOD_SLUG_ORDER)}
        all_mood_tags.sort(key=lambda m: (order_index.get(m.slug, 99), m.label.lower()))

        mood_counts: dict[int, int] = {m.pk: 0 for m in all_mood_tags}
        for feeling in user_feelings:
            for mood in feeling.moods.all():
                mood_counts[mood.pk] = mood_counts.get(mood.pk, 0) + 1

        total_mood_assignments = sum(mood_counts.values())
        mood_distribution = []
        dominant_mood = None
        highest_mood_count = 0

        for mood in all_mood_tags:
            count = mood_counts.get(mood.pk, 0)
            percentage = (
                round((count / total_mood_assignments) * 100, 1)
                if total_mood_assignments > 0
                else 0.0
            )
            bar_width = (
                min(100, max(4 if count > 0 else 0, round(percentage)))
                if total_mood_assignments > 0
                else 0
            )
            entry = {
                "mood": mood,
                "slug": mood.slug,
                "label": mood.label,
                "icon": mood.icon,
                "count": count,
                "percentage": percentage,
                "bar_width": bar_width,
            }
            mood_distribution.append(entry)
            if count > highest_mood_count:
                highest_mood_count = count
                dominant_mood = entry

        # Rank top resonated tracks for request.user
        feelings_by_track: dict[int, SongFeeling] = {f.track_id: f for f in user_feelings}
        tracks_by_id: dict[int, Track] = {f.track_id: f.track for f in user_feelings}
        event_stats_by_track: dict[int, dict[str, int]] = {}

        for ev in user_events:
            tracks_by_id.setdefault(ev.track_id, ev.track)
            bucket = event_stats_by_track.setdefault(
                ev.track_id,
                {
                    "play_start": 0,
                    "meaningful_listen": 0,
                    "completion": 0,
                    "replay": 0,
                    "early_skip": 0,
                    "seconds": 0,
                },
            )
            if ev.event_type in bucket:
                bucket[ev.event_type] += 1
            bucket["seconds"] += ev.listened_seconds

        ranked_tracks = []
        for track_id, track in tracks_by_id.items():
            feeling = feelings_by_track.get(track_id)
            stats = event_stats_by_track.get(
                track_id,
                {
                    "play_start": 0,
                    "meaningful_listen": 0,
                    "completion": 0,
                    "replay": 0,
                    "early_skip": 0,
                    "seconds": 0,
                },
            )
            is_fav = bool(feeling and feeling.is_favorite)
            has_feeling = feeling is not None
            meaningful_c = stats["meaningful_listen"]
            completion_c = stats["completion"]
            replay_c = stats["replay"]
            skip_c = stats["early_skip"]

            resonance_score = (
                (100 if is_fav else 0)
                + (50 if has_feeling else 0)
                + (completion_c * 20)
                + (meaningful_c * 15)
                + (replay_c * 15)
                - (skip_c * 8)
            )

            # Skip tracks where the user's only interaction was skipping early without saving a feeling
            if not has_feeling and meaningful_c == 0 and completion_c == 0 and replay_c == 0 and skip_c > 0:
                continue

            ranked_tracks.append(
                {
                    "track": track,
                    "feeling": feeling,
                    "is_favorite": is_fav,
                    "has_feeling": has_feeling,
                    "meaningful_count": meaningful_c,
                    "completion_count": completion_c,
                    "replay_count": replay_c,
                    "listened_seconds": stats["seconds"],
                    "resonance_score": resonance_score,
                }
            )

        ranked_tracks.sort(
            key=lambda item: (
                item["resonance_score"],
                1 if item["is_favorite"] else 0,
                1 if item["has_feeling"] else 0,
                item["completion_count"] + item["meaningful_count"] + item["replay_count"],
                item["track"].pk or 0,
            ),
            reverse=True,
        )

        context.update(
            {
                "total_saved_meanings": total_saved_meanings,
                "favorite_count": favorite_count,
                "meaningful_listens_count": meaningful_listens_count,
                "completed_listens_count": completed_listens_count,
                "total_listened_seconds": total_listened_seconds,
                "total_listening_minutes": total_listening_minutes,
                "total_mood_assignments": total_mood_assignments,
                "mood_distribution": mood_distribution,
                "dominant_mood": dominant_mood,
                "top_resonated_tracks": ranked_tracks[:10],
            }
        )
        return context


class ListeningHistoryListView(ListenerRequiredMixin, ListView):
    """
    Listener-only paginated listening history (`/music/history/`) scoped strictly
    to `request.user` with optional `?event=<event_type>` filtering.
    """

    model = ListeningEvent
    template_name = "music/listening_history.html"
    context_object_name = "events"
    paginate_by = 20
    http_method_names = ["get", "head", "options"]

    def get_selected_event(self) -> str:
        return _clean_query_text(self.request.GET.get("event", ""), 40)

    def get_queryset(self):
        queryset = (
            ListeningEvent.objects.filter(listener=self.request.user)
            .select_related("track")
            .prefetch_related("track__moods")
        )
        selected_event = self.get_selected_event()
        if selected_event:
            if selected_event in ListeningEvent.VALID_EVENT_TYPES:
                queryset = queryset.filter(event_type=selected_event)
            else:
                queryset = queryset.none()
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        page_events = list(context["events"])
        page_track_ids = {ev.track_id for ev in page_events}
        saved_feeling_track_ids = (
            set(
                SongFeeling.objects.filter(
                    listener=self.request.user,
                    track_id__in=page_track_ids,
                ).values_list("track_id", flat=True)
            )
            if page_track_ids
            else set()
        )
        context["selected_event"] = self.get_selected_event()
        context["event_choices"] = ListeningEvent.EventType.choices
        context["saved_feeling_track_ids"] = saved_feeling_track_ids
        context["total_history_count"] = ListeningEvent.objects.filter(
            listener=self.request.user
        ).count()
        return context


ALLOWED_EXTERNAL_PROVIDERS = {Track.SOURCE_ITUNES}
_strict_http_url_validator = URLValidator(schemes=["http", "https"])


def _clean_optional_url_field(raw_value, field_name: str, errors: dict[str, str]) -> str:
    if raw_value is None:
        return ""
    if isinstance(raw_value, bool) or not isinstance(raw_value, str):
        errors[field_name] = f"Enter a valid public http:// or https:// URL for {field_name}."
        return ""
    value = raw_value.replace("\x00", "").strip()
    if not value:
        return ""
    try:
        return validate_public_http_url(value, field_label=field_name)
    except ValidationError:
        errors[field_name] = f"Enter a valid public http:// or https:// URL for {field_name}."
        return ""


def serialize_track_payload(track: Track) -> dict:
    """Serialize a Track model instance into a consistent dictionary for JSON responses."""
    return {
        "id": track.pk,
        "external_id": track.external_id,
        "title": track.title,
        "artist": track.artist,
        "album": track.album,
        "genre": track.genre,
        "artwork_url": track.safe_artwork_url,
        "preview_url": track.safe_preview_url,
        "duration_seconds": track.duration_seconds,
        "store_url": track.safe_store_url,
        "source_provider": track.source_provider,
        "attribution": track.provider_attribution,
    }


def import_external_track(data: dict, user) -> tuple[Track, bool]:
    """
    Validate external search metadata and atomically get-or-create a canonical Track record.

    Prevents duplicate external tracks via (source_provider, external_id) lookup + DB constraint,
    never substitutes fallback audio, and requires store_url attribution for iTunes previews.
    """
    if not isinstance(data, dict):
        raise ValidationError({"__all__": ["Track metadata payload must be an object."]})

    errors: dict[str, str] = {}
    raw_provider = data.get("source_provider")
    if raw_provider is None or raw_provider == "":
        source_provider = Track.SOURCE_ITUNES
    elif isinstance(raw_provider, bool) or not isinstance(raw_provider, str):
        errors["source_provider"] = "Unsupported external music provider."
        source_provider = ""
    else:
        source_provider = raw_provider.replace("\x00", "").strip().lower()
    if source_provider and source_provider not in ALLOWED_EXTERNAL_PROVIDERS:
        errors["source_provider"] = "Unsupported external music provider."

    raw_ext_id = data.get("external_id")
    if raw_ext_id is None or raw_ext_id == "":
        external_id = ""
    elif isinstance(raw_ext_id, bool) or not isinstance(raw_ext_id, (str, int)):
        errors["external_id"] = "External track identifier must be a string or integer."
        external_id = ""
    else:
        external_id = str(raw_ext_id).replace("\x00", "").strip()[:120]
    if not external_id and "external_id" not in errors:
        errors["external_id"] = "External track identifier is required."

    def _clean_required_str(key: str, label: str, max_len: int) -> str:
        raw_val = data.get(key)
        if raw_val is None:
            errors[key] = f"{label} is required."
            return ""
        if isinstance(raw_val, bool) or not isinstance(raw_val, str):
            errors[key] = f"{label} must be text."
            return ""
        cleaned = raw_val.replace("\x00", "").strip()[:max_len]
        if not cleaned:
            errors[key] = f"{label} is required."
        return cleaned

    def _clean_optional_str(key: str, label: str, max_len: int) -> str:
        raw_val = data.get(key)
        if raw_val is None or raw_val == "":
            return ""
        if isinstance(raw_val, bool) or not isinstance(raw_val, str):
            errors[key] = f"{label} must be text."
            return ""
        return raw_val.replace("\x00", "").strip()[:max_len]

    title = _clean_required_str("title", "Track title", 200)
    artist = _clean_required_str("artist", "Artist name", 200)
    album = _clean_optional_str("album", "Album", 200)
    genre = _clean_optional_str("genre", "Genre", 80)
    artwork_url = _clean_optional_url_field(data.get("artwork_url"), "artwork_url", errors)
    preview_url = _clean_optional_url_field(data.get("preview_url"), "preview_url", errors)
    store_url = _clean_optional_url_field(data.get("store_url"), "store_url", errors)

    if source_provider == Track.SOURCE_ITUNES and preview_url and not store_url and "store_url" not in errors:
        errors["store_url"] = (
            "An Apple Music / iTunes store_url is required for 30-second promotional previews."
        )

    raw_duration = data.get("duration_seconds", 30)
    if raw_duration in (None, ""):
        duration_seconds = 30
    elif isinstance(raw_duration, bool):
        errors["duration_seconds"] = "Duration must be a positive integer in seconds."
        duration_seconds = 30
    else:
        try:
            parsed_duration = int(raw_duration)
            if parsed_duration <= 0 or parsed_duration > 86_400:
                raise ValueError
            duration_seconds = min(30, parsed_duration) if source_provider == Track.SOURCE_ITUNES else parsed_duration
        except (TypeError, ValueError, OverflowError):
            errors["duration_seconds"] = "Duration must be a positive integer in seconds."
            duration_seconds = 30

    if errors:
        raise ValidationError(errors)

    with transaction.atomic():
        existing_track = (
            Track.objects.select_for_update()
            .filter(source_provider=source_provider, external_id=external_id)
            .first()
        )
        if existing_track is not None:
            updated_fields: list[str] = []
            for attr_name, candidate_val in (
                ("album", album),
                ("genre", genre),
                ("artwork_url", artwork_url),
                ("preview_url", preview_url),
                ("store_url", store_url),
            ):
                if candidate_val and not getattr(existing_track, attr_name):
                    setattr(existing_track, attr_name, candidate_val)
                    updated_fields.append(attr_name)
            if updated_fields:
                existing_track.full_clean()
                existing_track.save(update_fields=[*updated_fields, "updated_at"])
            return existing_track, False

        track = Track(
            title=title,
            artist=artist,
            album=album,
            genre=genre,
            preview_url=preview_url,
            artwork_url=artwork_url,
            duration_seconds=duration_seconds,
            source_provider=source_provider,
            external_id=external_id,
            store_url=store_url,
            created_by=user,
        )
        track.full_clean()
        try:
            with transaction.atomic():
                track.save()
        except IntegrityError:
            existing_track = Track.objects.get(
                source_provider=source_provider,
                external_id=external_id,
            )
            return existing_track, False

        return track, True


@login_required
@require_GET
def music_search_api_view(request):
    """Authenticated JSON search endpoint (`/music/api/search/?q=<term>`)."""
    query = _clean_query_text(request.GET.get("q", ""), 200)
    limit = request.GET.get("limit", 12)
    country = _clean_query_text(request.GET.get("country", "PH"), 8) or "PH"

    payload = search_itunes_tracks(query=query, limit=limit, country=country)
    results = payload.get("results") or []

    if results:
        ext_ids = [item["external_id"] for item in results if item.get("external_id")]
        existing_map = dict(
            Track.objects.filter(
                source_provider=Track.SOURCE_ITUNES,
                external_id__in=ext_ids,
            ).values_list("external_id", "id")
        )
        for item in results:
            catalog_id = existing_map.get(item["external_id"])
            item["catalog_track_id"] = catalog_id
            item["feeling_url"] = (
                reverse("music:song_feeling_upsert", args=[catalog_id])
                if catalog_id is not None
                else None
            )

    return JsonResponse(payload, status=200)


@login_required
@require_POST
def track_import_api_view(request):
    """Authenticated endpoint (`/music/api/tracks/import/`) to get-or-create an external Track."""
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            raw_data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Malformed JSON request body.",
                    "errors": {"__all__": ["Malformed JSON request body."]},
                },
                status=400,
            )
    else:
        raw_data = request.POST.dict()

    try:
        track, created = import_external_track(raw_data, user=request.user)
    except ValidationError as exc:
        error_dict = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"__all__": list(exc.messages)}
        )
        return JsonResponse(
            {
                "status": "error",
                "message": "Please provide valid external track metadata.",
                "errors": error_dict,
            },
            status=400,
        )

    feeling_url = reverse("music:song_feeling_upsert", args=[track.pk])
    if (
        request.POST.get("redirect_to_feeling") == "1"
        and "application/json" not in (request.headers.get("Accept") or "").lower()
    ):
        return redirect(feeling_url)

    return JsonResponse(
        {
            "status": "ok",
            "created": created,
            "track": serialize_track_payload(track),
            "feeling_url": feeling_url,
        },
        status=201 if created else 200,
    )


@login_required
@require_POST
def listening_event_api_view(request):
    """
    Authenticated POST endpoint (`/music/api/listening-events/`) recording a ListeningEvent
    atomically for `request.user`.
    """
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            raw_data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Malformed JSON request body.",
                    "errors": {"__all__": ["Malformed JSON request body."]},
                },
                status=400,
            )
    else:
        raw_data = request.POST.dict()

    if not isinstance(raw_data, dict):
        return JsonResponse(
            {
                "status": "error",
                "message": "Listening event payload must be a JSON object.",
                "errors": {"__all__": ["Listening event payload must be a JSON object."]},
            },
            status=400,
        )

    errors: dict[str, str] = {}

    raw_track_id = raw_data.get("track_id")
    parsed_track_id = None
    if isinstance(raw_track_id, bool) or raw_track_id in (None, ""):
        errors["track_id"] = "A valid numeric track_id is required."
    else:
        try:
            parsed_track_id = int(raw_track_id)
            if parsed_track_id <= 0 or parsed_track_id > MAX_DB_INT_PK:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            errors["track_id"] = "track_id must be a positive integer."
            parsed_track_id = None

    raw_event_type = raw_data.get("event_type")
    event_type = (
        raw_event_type.replace("\x00", "").strip()
        if isinstance(raw_event_type, str)
        else ""
    )
    if event_type not in ListeningEvent.VALID_EVENT_TYPES:
        errors["event_type"] = (
            "event_type must be one of: " + ", ".join(ListeningEvent.VALID_EVENT_TYPES) + "."
        )

    raw_seconds = raw_data.get("listened_seconds", 0)
    clamped_seconds = 0
    if raw_seconds not in (None, ""):
        if isinstance(raw_seconds, bool):
            errors["listened_seconds"] = "listened_seconds must be an integer."
        else:
            try:
                parsed_float = float(raw_seconds)
                if not math.isfinite(parsed_float):
                    raise ValueError("Non-finite seconds")
                parsed_seconds = int(parsed_float)
                clamped_seconds = max(0, min(3600, parsed_seconds))
            except (TypeError, ValueError, OverflowError):
                errors["listened_seconds"] = "listened_seconds must be a numeric value."

    if errors:
        return JsonResponse(
            {
                "status": "error",
                "message": "Invalid listening event payload.",
                "errors": errors,
            },
            status=400,
        )

    recorded_at_iso = timezone.now().isoformat()
    natural_key = build_listening_event_natural_key(
        request.user.username,
        parsed_track_id,
        event_type,
        recorded_at_iso,
    )
    payload = {
        "username": request.user.username,
        "track_id": parsed_track_id,
        "event_type": event_type,
        "listened_seconds": clamped_seconds,
        "recorded_at": recorded_at_iso,
    }

    def _write_listening_event():
        track = _get_object_or_404_safe_pk(Track, parsed_track_id)
        with transaction.atomic():
            event = ListeningEvent(
                listener=request.user,
                track=track,
                event_type=event_type,
                listened_seconds=clamped_seconds,
            )
            event.full_clean()
            event.save()
            return event, True

    result = enqueue_or_write(
        event_type=SyncOutbox.EventType.LISTENING_EVENT_CREATE,
        natural_key=natural_key,
        payload=payload,
        write_fn=_write_listening_event,
    )

    if result.queued:
        return JsonResponse(
            {
                "status": "queued",
                "queued": True,
                "outbox_id": result.outbox_entry.pk if result.outbox_entry else None,
                "event_type": event_type,
                "listened_seconds": clamped_seconds,
                "track_id": parsed_track_id,
            },
            status=202,
        )

    event = result.instance
    return JsonResponse(
        {
            "status": "ok",
            "queued": False,
            "id": event.pk,
            "event_type": event.event_type,
            "listened_seconds": event.listened_seconds,
            "track_id": parsed_track_id,
        },
        status=201,
    )


VALID_SESSION_FEEDBACK_RATINGS = ("yes", "somewhat", "no")


def _has_listener_privileges(user) -> bool:
    """Return True only for authenticated Listener or Superuser accounts."""
    return bool(
        user
        and user.is_authenticated
        and (getattr(user, "role", None) == "listener" or user.is_superuser)
    )


def _listener_forbidden_json() -> JsonResponse:
    return JsonResponse(
        {
            "status": "error",
            "message": "Access denied: Curators cannot access personal Listener song meanings.",
        },
        status=403,
    )


@login_required
@require_GET
def track_checkin_status_api_view(request, track_id: int):
    """
    Authenticated GET endpoint (`/music/api/tracks/<track_id>/check-in-status/`)
    reporting whether `request.user` already has a saved `SongFeeling` for `track`.
    """
    if not _has_listener_privileges(request.user):
        return _listener_forbidden_json()
    track = _get_object_or_404_safe_pk(Track, track_id)
    has_feeling = SongFeeling.objects.filter(listener=request.user, track=track).exists()
    return JsonResponse(
        {
            "has_feeling": has_feeling,
            "track_id": track.pk,
        },
        status=200,
    )


@login_required
@require_POST
def track_quick_feeling_api_view(request, track_id: int):
    """
    Authenticated POST endpoint (`/music/api/tracks/<track_id>/quick-feeling/`)
    creating or updating `request.user`'s `SongFeeling` from the gentle check-in card.
    """
    if not _has_listener_privileges(request.user):
        return _listener_forbidden_json()
    track = _get_object_or_404_safe_pk(Track, track_id)
    content_type = (request.content_type or "").lower()

    errors: dict[str, str] = {}
    raw_moods_list: list[str] = []
    raw_note: object = ""

    if "application/json" in content_type:
        try:
            raw_data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Malformed JSON request body.",
                    "errors": {"__all__": ["Malformed JSON request body."]},
                },
                status=400,
            )
        if not isinstance(raw_data, dict):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Quick check-in payload must be a JSON object.",
                    "errors": {"__all__": ["Quick check-in payload must be a JSON object."]},
                },
                status=400,
            )
        raw_moods = raw_data.get("mood_slugs")
        if raw_moods is None and "moods" in raw_data:
            raw_moods = raw_data.get("moods")
        if raw_moods in (None, ""):
            raw_moods_list = []
        elif isinstance(raw_moods, str):
            raw_moods_list = [
                part.replace("\x00", "").strip().lower()
                for part in raw_moods.split(",")
                if part.replace("\x00", "").strip()
            ]
        elif isinstance(raw_moods, list):
            for item in raw_moods:
                if not isinstance(item, str):
                    errors["mood_slugs"] = "Each mood slug must be a string."
                    break
                cleaned_slug = item.replace("\x00", "").strip().lower()
                if cleaned_slug:
                    raw_moods_list.append(cleaned_slug)
        else:
            errors["mood_slugs"] = "mood_slugs must be a list of 1 to 3 mood slugs."

        raw_note = raw_data.get("note", "")
    else:
        form_mood_entries = request.POST.getlist("mood_slugs") or request.POST.getlist("moods")
        for entry in form_mood_entries:
            for part in str(entry).split(","):
                cleaned_slug = part.replace("\x00", "").strip().lower()
                if cleaned_slug:
                    raw_moods_list.append(cleaned_slug)
        raw_note = request.POST.get("note", "")

    deduped_slugs: list[str] = []
    for slug in raw_moods_list:
        if slug not in deduped_slugs:
            deduped_slugs.append(slug)

    if raw_note is None:
        cleaned_note = ""
    elif isinstance(raw_note, bool) or not isinstance(raw_note, str):
        errors["note"] = "Personal note must be text."
        cleaned_note = ""
    else:
        cleaned_note = raw_note.replace("\x00", "").strip()
        if len(cleaned_note) > 240:
            errors["note"] = "Personal note must be 240 characters or fewer."

    if "mood_slugs" not in errors:
        if len(deduped_slugs) > 3:
            errors["mood_slugs"] = "Select at most 3 mood tags."
        elif deduped_slugs:
            mood_objs_by_slug = {
                m.slug: m for m in MoodTag.objects.filter(slug__in=deduped_slugs)
            }
            unknown_slugs = [slug for slug in deduped_slugs if slug not in mood_objs_by_slug]
            if unknown_slugs:
                errors["mood_slugs"] = f"Unknown mood slug(s): {', '.join(unknown_slugs)}."
        else:
            mood_objs_by_slug = {}
    else:
        mood_objs_by_slug = {}

    if not errors and not deduped_slugs and not cleaned_note:
        errors["__all__"] = "Select at least one mood or write a short note before saving."

    if errors:
        return JsonResponse(
            {
                "status": "error",
                "message": "Please select 1–3 valid moods or write a note (up to 240 characters).",
                "errors": errors,
            },
            status=400,
        )

    selected_mood_objs = [mood_objs_by_slug[slug] for slug in deduped_slugs]
    natural_key = build_song_feeling_natural_key(request.user.username, track.pk)
    payload = {
        "username": request.user.username,
        "track_id": track.pk,
        "mood_slugs": deduped_slugs,
        "note": cleaned_note,
        "is_favorite": False,
        "partial_update": True,
    }

    def _write_quick_feeling():
        with transaction.atomic():
            feeling = (
                SongFeeling.objects.select_for_update()
                .filter(listener=request.user, track=track)
                .first()
            )
            if feeling is None:
                feeling = SongFeeling(
                    listener=request.user,
                    track=track,
                    note=cleaned_note,
                )
                feeling.full_clean()
                feeling.save()
                feeling.moods.set(selected_mood_objs)
                created = True
            else:
                if cleaned_note:
                    feeling.note = cleaned_note
                feeling.full_clean()
                feeling.save()
                if selected_mood_objs:
                    feeling.moods.set(selected_mood_objs)
                created = False
            return feeling, created

    result = enqueue_or_write(
        event_type=SyncOutbox.EventType.SONG_FEELING_UPSERT,
        natural_key=natural_key,
        payload=payload,
        write_fn=_write_quick_feeling,
    )

    if result.queued:
        return JsonResponse(
            {
                "status": "queued",
                "queued": True,
                "outbox_id": result.outbox_entry.pk if result.outbox_entry else None,
                "track_id": track.pk,
                "message": "Primary database unavailable; feeling queued locally for sync.",
            },
            status=202,
        )

    feeling = result.instance
    saved_slugs = [m.slug for m in feeling.moods.all()]

    return JsonResponse(
        {
            "status": "ok",
            "queued": False,
            "created": result.created,
            "track_id": track.pk,
            "feeling": {
                "id": feeling.pk,
                "track_id": track.pk,
                "mood_slugs": saved_slugs,
                "note": feeling.note,
                "is_favorite": feeling.is_favorite,
            },
        },
        status=201 if result.created else 200,
    )


def _build_strict_mood_playable_queue(
    user,
    *,
    target_moods: list[str],
    avoided_moods: list[str],
    recommendations: list[dict] | None = None,
    limit: int = 15,
) -> list[dict]:
    """
    Build an artist-diversified queue of playable catalog `Track`s that genuinely match
    `target_moods` (personal `SongFeeling` matches first, then catalog `MoodTag` matches)
    while excluding `avoided_moods`. Returns `[]` when zero playable tracks match the mood.
    """
    normalized_targets = [m.strip().lower() for m in (target_moods or []) if m and m.strip()]
    if not normalized_targets:
        return []

    target_set = set(normalized_targets)
    playable_rec_reasons: dict[int, str] = {}
    if recommendations:
        for rec in recommendations:
            rec_id = rec.get("id")
            if rec_id and rec.get("preview_url"):
                explanation = str(rec.get("explanation") or "").strip()
                playable_rec_reasons[int(rec_id)] = explanation

    ctx = retrieve_queue_candidates(
        user,
        target_moods=normalized_targets,
        avoided_moods=avoided_moods,
    )
    if not ctx.candidates:
        return []

    scored_all = score_queue_candidates(user, ctx)
    mood_matched = [
        item
        for item in scored_all
        if bool(
            target_set
            & (
                item.candidate.catalog_mood_slugs
                | item.candidate.feeling_mood_slugs
                | item.candidate.note_mood_slugs
            )
        )
        or (item.candidate.track.pk in playable_rec_reasons)
    ]
    if not mood_matched:
        return []

    diversified = select_diverse_queue_tracks(mood_matched, limit=limit)
    return [
        serialize_queue_track(
            scored_item.candidate.track,
            reason=scored_item.reason,
            score=effective_score,
        )
        for scored_item, effective_score in diversified
    ]


@login_required
@require_POST
def mood_chat_api_view(request):
    """
    Authenticated POST endpoint (`/music/api/mood-chat/`) interpreting English/Taglish
    mood prompts deterministically and returning personal-meaning-ranked `Track` recommendations.
    """
    if not _has_listener_privileges(request.user):
        return _listener_forbidden_json()
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            raw_data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Malformed JSON request body.",
                    "errors": {"__all__": ["Malformed JSON request body."]},
                },
                status=400,
            )
        if not isinstance(raw_data, dict):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Mood chat payload must be a JSON object.",
                    "errors": {"__all__": ["Mood chat payload must be a JSON object."]},
                },
                status=400,
            )
    else:
        raw_data = request.POST.dict()

    raw_prompt_val = raw_data.get("prompt", "")
    if raw_prompt_val is None:
        raw_prompt = ""
    elif isinstance(raw_prompt_val, bool) or not isinstance(raw_prompt_val, str):
        return JsonResponse(
            {
                "status": "error",
                "message": "Prompt must be text.",
                "errors": {"prompt": "Prompt must be text."},
            },
            status=400,
        )
    else:
        raw_prompt = raw_prompt_val.replace("\x00", "").strip()[:500]

    raw_feedback_val = raw_data.get("session_feedback", "")
    session_feedback = ""
    if raw_feedback_val not in (None, ""):
        if isinstance(raw_feedback_val, bool) or not isinstance(raw_feedback_val, str):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Invalid session_feedback value.",
                    "errors": {"session_feedback": "session_feedback must be 'yes', 'somewhat', or 'no'."},
                },
                status=400,
            )
        session_feedback = raw_feedback_val.strip().lower()
        if session_feedback not in VALID_SESSION_FEEDBACK_RATINGS:
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Invalid session_feedback rating.",
                    "errors": {
                        "session_feedback": (
                            "session_feedback must be one of: "
                            + ", ".join(VALID_SESSION_FEEDBACK_RATINGS)
                            + "."
                        )
                    },
                },
                status=400,
            )

    if session_feedback and not raw_prompt:
        return JsonResponse(
            {
                "status": "ok",
                "feedback_recorded": True,
                "session_feedback": session_feedback,
                "interpretation": None,
                "needs_clarification": False,
                "clarification_question": "",
                "clarification_choices": [],
                "recommendations": [],
                "playable_queue": [],
                "autoplay_track": None,
            },
            status=200,
        )

    intent = interpret_listening_intent(raw_prompt)
    recommendations = (
        []
        if intent["needs_clarification"]
        else recommend_tracks_for_user(request.user, intent, limit=15)
    )
    playable_queue = (
        []
        if intent["needs_clarification"]
        else _build_strict_mood_playable_queue(
            request.user,
            target_moods=intent["target_moods"],
            avoided_moods=intent["avoided_moods"],
            recommendations=recommendations,
            limit=15,
        )
    )

    interpretation_payload = {
        "prompt": intent["prompt"],
        "current_moods": intent["current_moods"],
        "current_mood_labels": [
            CANONICAL_MOOD_LABELS.get(slug, slug.title()) for slug in intent["current_moods"]
        ],
        "desired_moods": intent["desired_moods"],
        "desired_mood_labels": [
            CANONICAL_MOOD_LABELS.get(slug, slug.title()) for slug in intent["desired_moods"]
        ],
        "target_moods": intent["target_moods"],
        "target_mood_labels": [
            CANONICAL_MOOD_LABELS.get(slug, slug.title()) for slug in intent["target_moods"]
        ],
        "avoided_moods": intent["avoided_moods"],
        "avoided_mood_labels": [
            CANONICAL_MOOD_LABELS.get(slug, slug.title()) for slug in intent["avoided_moods"]
        ],
        "energy": intent["energy"],
        "activity": intent["activity"],
        "confidence": intent["confidence"],
    }

    return JsonResponse(
        {
            "status": "ok",
            "interpretation": interpretation_payload,
            "needs_clarification": intent["needs_clarification"],
            "clarification_question": intent["clarification_question"],
            "clarification_choices": intent["clarification_choices"],
            "recommendations": recommendations,
            "playable_queue": playable_queue,
            "autoplay_track": playable_queue[0] if playable_queue else None,
            "feedback_recorded": bool(session_feedback),
            "session_feedback": session_feedback or None,
        },
        status=200,
    )


@login_required
@require_POST
def track_toggle_favorite_api_view(request, track_id: int):
    """
    Authenticated POST endpoint (`/music/api/tracks/<track_id>/toggle-favorite/`)
    atomically toggling `is_favorite` on `request.user`'s `SongFeeling` (or creating
    a favorite `SongFeeling` if none exists yet).
    """
    if not _has_listener_privileges(request.user):
        return _listener_forbidden_json()
    track = _get_object_or_404_safe_pk(Track, track_id)

    natural_key = build_song_feeling_natural_key(request.user.username, track.pk)
    payload = {
        "username": request.user.username,
        "track_id": track.pk,
    }
    captured_favorites_count = 0

    def _write_toggle_favorite():
        nonlocal captured_favorites_count
        with transaction.atomic():
            feeling = (
                SongFeeling.objects.select_for_update()
                .filter(listener=request.user, track=track)
                .first()
            )
            if feeling is None:
                feeling = SongFeeling(
                    listener=request.user,
                    track=track,
                    is_favorite=True,
                )
                feeling.full_clean()
                feeling.save()
                created = True
            else:
                feeling.is_favorite = not feeling.is_favorite
                feeling.full_clean()
                feeling.save(update_fields=["is_favorite", "updated_at"])
                created = False

            captured_favorites_count = SongFeeling.objects.filter(
                listener=request.user,
                is_favorite=True,
            ).count()
            return feeling, created

    result = enqueue_or_write(
        event_type=SyncOutbox.EventType.SONG_FEELING_TOGGLE_FAVORITE,
        natural_key=natural_key,
        payload=payload,
        write_fn=_write_toggle_favorite,
    )

    if result.queued:
        return JsonResponse(
            {
                "status": "queued",
                "queued": True,
                "outbox_id": result.outbox_entry.pk if result.outbox_entry else None,
                "track_id": track.pk,
                "message": "Favorite update queued locally for sync.",
            },
            status=202,
        )

    feeling = result.instance
    return JsonResponse(
        {
            "status": "ok",
            "queued": False,
            "created": result.created,
            "track_id": track.pk,
            "is_favorite": feeling.is_favorite,
            "favorites_count": captured_favorites_count,
        },
        status=200,
    )


@login_required
@require_GET
def sync_status_api_view(request):
    """Lightweight JSON endpoint (`/music/api/sync-status/`) reporting outbox queue & DB health."""
    return JsonResponse(get_sync_status_snapshot(check_db_health=True), status=200)


QUEUE_REFILL_DEFAULT_LIMIT = 12
QUEUE_REFILL_MIN_LIMIT = 1
QUEUE_REFILL_MAX_LIMIT = 25


@login_required
@require_POST
def queue_refill_api_view(request):
    """
    Authenticated, CSRF-protected POST endpoint (`/music/api/queue/refill/`)
    returning dynamically retrieved, scored, and artist-diversified playable catalog
    `Track` payloads (`is_auto: True`) without triggering external API calls.
    """
    content_type = (request.content_type or "").lower()
    is_json = "application/json" in content_type

    if is_json:
        try:
            raw_data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Malformed JSON request body.",
                    "errors": {"__all__": ["Malformed JSON request body."]},
                },
                status=400,
            )
        if not isinstance(raw_data, dict):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Queue refill payload must be a JSON object.",
                    "errors": {"__all__": ["Queue refill payload must be a JSON object."]},
                },
                status=400,
            )
    else:
        raw_data = request.POST.dict()

    errors: dict[str, str] = {}

    raw_seed_id = raw_data.get("seed_track_id")
    parsed_seed_id: int | None = None
    if raw_seed_id not in (None, ""):
        if isinstance(raw_seed_id, bool):
            errors["seed_track_id"] = "seed_track_id must be a positive integer."
        else:
            try:
                parsed_seed_id = int(raw_seed_id)
                if parsed_seed_id <= 0 or parsed_seed_id > MAX_DB_INT_PK:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                errors["seed_track_id"] = "seed_track_id must be a positive integer."
                parsed_seed_id = None

    def _clean_optional_seed_text(field_key: str, max_len: int) -> str:
        raw_val = raw_data.get(field_key, "")
        if raw_val is None:
            return ""
        if isinstance(raw_val, bool) or not isinstance(raw_val, str):
            errors[field_key] = f"{field_key} must be a string."
            return ""
        return raw_val.replace("\x00", "").strip()[:max_len]

    cleaned_seed_title = _clean_optional_seed_text("seed_title", 200)
    cleaned_seed_artist = _clean_optional_seed_text("seed_artist", 200)
    cleaned_seed_genre = _clean_optional_seed_text("seed_genre", 80)

    cleaned_excluded_ids: list[int] = []
    if is_json:
        raw_excluded = raw_data.get("excluded_ids", [])
        if raw_excluded in (None, ""):
            raw_excluded = []
        if not isinstance(raw_excluded, list):
            errors["excluded_ids"] = "excluded_ids must be a list of track IDs."
        else:
            for item in raw_excluded:
                if item in (None, ""):
                    continue
                if isinstance(item, bool):
                    errors["excluded_ids"] = "Each excluded track ID must be a positive integer."
                    break
                try:
                    parsed_item = int(item)
                    if parsed_item <= 0 or parsed_item > MAX_DB_INT_PK:
                        raise ValueError
                    cleaned_excluded_ids.append(parsed_item)
                except (TypeError, ValueError, OverflowError):
                    errors["excluded_ids"] = "Each excluded track ID must be a positive integer."
                    break
    else:
        for entry in request.POST.getlist("excluded_ids"):
            for part in str(entry).split(","):
                part = part.replace("\x00", "").strip()
                if not part:
                    continue
                try:
                    parsed_item = int(part)
                    if parsed_item <= 0 or parsed_item > MAX_DB_INT_PK:
                        raise ValueError
                    cleaned_excluded_ids.append(parsed_item)
                except (ValueError, OverflowError):
                    errors["excluded_ids"] = "Each excluded track ID must be a positive integer."
                    break

    cleaned_existing_artists: list[str] = []
    if is_json:
        raw_artists = raw_data.get("existing_artists", [])
        if raw_artists in (None, ""):
            raw_artists = []
        if not isinstance(raw_artists, list):
            errors["existing_artists"] = "existing_artists must be a list of artist names."
        else:
            for artist_item in raw_artists[:25]:
                if artist_item is None:
                    continue
                if not isinstance(artist_item, str):
                    errors["existing_artists"] = "Each entry in existing_artists must be a string."
                    break
                stripped_artist = artist_item.strip()[:200]
                if stripped_artist:
                    cleaned_existing_artists.append(stripped_artist)
    else:
        for entry in request.POST.getlist("existing_artists"):
            stripped_artist = str(entry).strip()[:200]
            if stripped_artist:
                cleaned_existing_artists.append(stripped_artist)

    raw_target_mood = raw_data.get("target_mood", "")
    cleaned_target_mood = ""
    if raw_target_mood is not None:
        if isinstance(raw_target_mood, bool) or not isinstance(raw_target_mood, str):
            errors["target_mood"] = "target_mood must be a mood slug string."
        else:
            cleaned_target_mood = raw_target_mood.strip().lower()[:30]

    cleaned_target_moods: list[str] = []
    if is_json:
        raw_target_moods = raw_data.get("target_moods", [])
        if raw_target_moods in (None, ""):
            raw_target_moods = []
        if isinstance(raw_target_moods, str):
            cleaned_target_moods = [
                part.strip().lower()[:30]
                for part in raw_target_moods.split(",")
                if part.strip()
            ]
        elif isinstance(raw_target_moods, list):
            for slug_item in raw_target_moods[:12]:
                if slug_item is None:
                    continue
                if not isinstance(slug_item, str):
                    errors["target_moods"] = "Each target mood must be a string slug."
                    break
                stripped_slug = slug_item.strip().lower()[:30]
                if stripped_slug and stripped_slug not in cleaned_target_moods:
                    cleaned_target_moods.append(stripped_slug)
        else:
            errors["target_moods"] = "target_moods must be a list of mood slugs."
    else:
        for entry in request.POST.getlist("target_moods"):
            for part in str(entry).split(","):
                stripped_slug = part.strip().lower()[:30]
                if stripped_slug and stripped_slug not in cleaned_target_moods:
                    cleaned_target_moods.append(stripped_slug)

    cleaned_avoided_moods: list[str] = []
    if is_json:
        raw_avoided = raw_data.get("avoided_moods", [])
        if raw_avoided in (None, ""):
            raw_avoided = []
        if isinstance(raw_avoided, str):
            cleaned_avoided_moods = [
                part.strip().lower()[:30]
                for part in raw_avoided.split(",")
                if part.strip()
            ]
        elif isinstance(raw_avoided, list):
            for slug_item in raw_avoided[:12]:
                if slug_item is None:
                    continue
                if not isinstance(slug_item, str):
                    errors["avoided_moods"] = "Each avoided mood must be a string slug."
                    break
                stripped_slug = slug_item.strip().lower()[:30]
                if stripped_slug and stripped_slug not in cleaned_avoided_moods:
                    cleaned_avoided_moods.append(stripped_slug)
        else:
            errors["avoided_moods"] = "avoided_moods must be a list of mood slugs."
    else:
        for entry in request.POST.getlist("avoided_moods"):
            for part in str(entry).split(","):
                stripped_slug = part.strip().lower()[:30]
                if stripped_slug and stripped_slug not in cleaned_avoided_moods:
                    cleaned_avoided_moods.append(stripped_slug)

    raw_limit = raw_data.get("limit", QUEUE_REFILL_DEFAULT_LIMIT)
    clamped_limit = QUEUE_REFILL_DEFAULT_LIMIT
    if raw_limit not in (None, ""):
        if isinstance(raw_limit, bool):
            errors["limit"] = "limit must be an integer."
        else:
            try:
                parsed_limit = int(raw_limit)
                clamped_limit = max(
                    QUEUE_REFILL_MIN_LIMIT,
                    min(QUEUE_REFILL_MAX_LIMIT, parsed_limit),
                )
            except (TypeError, ValueError, OverflowError):
                errors["limit"] = "limit must be an integer."

    raw_strict_mood = raw_data.get("strict_mood", False)
    strict_mood = False
    if raw_strict_mood in (None, ""):
        strict_mood = False
    elif isinstance(raw_strict_mood, bool):
        strict_mood = raw_strict_mood
    elif isinstance(raw_strict_mood, int) and raw_strict_mood in (0, 1):
        strict_mood = bool(raw_strict_mood)
    elif isinstance(raw_strict_mood, str):
        strict_mood = raw_strict_mood.replace("\x00", "").strip().lower() in ("1", "true", "yes")
    else:
        errors["strict_mood"] = "strict_mood must be a boolean."

    if errors:
        return JsonResponse(
            {
                "status": "error",
                "message": "Invalid queue refill request payload.",
                "errors": errors,
            },
            status=400,
        )

    combined_target_moods: list[str] = []
    if cleaned_target_mood:
        combined_target_moods.append(cleaned_target_mood)
    for slug in cleaned_target_moods:
        if slug not in combined_target_moods:
            combined_target_moods.append(slug)

    if strict_mood and combined_target_moods and parsed_seed_id is None and not cleaned_seed_title:
        tracks = _build_strict_mood_playable_queue(
            request.user,
            target_moods=combined_target_moods,
            avoided_moods=cleaned_avoided_moods,
            limit=clamped_limit,
        )
        if cleaned_excluded_ids:
            excluded_lookup = set(cleaned_excluded_ids)
            tracks = [t for t in tracks if t["id"] not in excluded_lookup]
    else:
        tracks = retrieve_dynamic_queue(
            request.user,
            seed_track_id=parsed_seed_id,
            seed_title=cleaned_seed_title,
            seed_artist=cleaned_seed_artist,
            seed_genre=cleaned_seed_genre,
            excluded_ids=cleaned_excluded_ids,
            existing_artists=cleaned_existing_artists,
            target_mood=cleaned_target_mood,
            target_moods=cleaned_target_moods,
            avoided_moods=cleaned_avoided_moods,
            limit=clamped_limit,
        )

    return JsonResponse(
        {
            "status": "ok",
            "count": len(tracks),
            "limit": clamped_limit,
            "seed_track_id": parsed_seed_id,
            "seed_title": cleaned_seed_title or None,
            "seed_artist": cleaned_seed_artist or None,
            "seed_genre": cleaned_seed_genre or None,
            "target_mood": cleaned_target_mood or (
                cleaned_target_moods[0] if cleaned_target_moods else None
            ),
            "tracks": tracks,
        },
        status=200,
    )


