from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.urls import reverse_lazy
from django.views.decorators.http import require_safe
from django.views.generic.edit import UpdateView
from accounts.forms import UserProfileForm
from accounts.models import User
from music.models import ListeningEvent, MoodTag, SongFeeling, Track


@login_required
@require_safe
def dashboard_router(request):
    """Dispatches users directly to their designated role dashboard."""
    if request.user.role == "curator" or request.user.is_superuser:
        return redirect("dashboard:curator")
    return redirect("dashboard:listener")


def _wants_json_response(request) -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    content_type = (request.content_type or "").lower()
    return ("application/json" in accept and "text/html" not in accept) or (
        "application/json" in content_type
    )


@login_required
@require_safe
def listener_dashboard(request):
    """Listener-only space with personal mood preferences, saved song meanings, and listening activity."""
    if request.user.role != "listener" and not request.user.is_superuser:
        msg = "Access denied: Curators cannot access the personal Listener workspace."
        if _wants_json_response(request):
            return JsonResponse({"status": "error", "message": msg}, status=403)
        messages.error(request, msg)
        return redirect("dashboard:curator")

    user_feelings_qs = (
        SongFeeling.objects.filter(listener=request.user)
        .select_related("track", "listener")
        .prefetch_related("moods", "track__moods")
    )
    user_events_qs = ListeningEvent.objects.filter(listener=request.user).select_related("track")

    saved_meanings_count = user_feelings_qs.count()
    favorites_count = user_feelings_qs.filter(is_favorite=True).count()
    meaningful_listens_count = user_events_qs.filter(
        event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN
    ).count()
    total_events_count = user_events_qs.count()
    available_tracks_count = Track.objects.count()
    recent_feelings = user_feelings_qs[:5]
    recent_listening_events = user_events_qs[:6]
    mood_tags = MoodTag.objects.all()

    context = {
        "title": "Listener Workspace",
        "listener_stats": {
            "saved_meanings_count": saved_meanings_count,
            "favorites_count": favorites_count,
            "meaningful_listens_count": meaningful_listens_count,
            "total_events_count": total_events_count,
            "available_tracks_count": available_tracks_count,
        },
        "saved_meanings_count": saved_meanings_count,
        "favorites_count": favorites_count,
        "meaningful_listens_count": meaningful_listens_count,
        "available_tracks_count": available_tracks_count,
        "recent_feelings": recent_feelings,
        "recent_listening_events": recent_listening_events,
        "mood_tags": mood_tags,
    }
    return render(request, "dashboard/listener_dashboard.html", context)


@login_required
@require_safe
def curator_dashboard(request):
    """Curator-only administrative catalog space with URL tamper defense."""
    if request.user.role != "curator" and not request.user.is_superuser:
        msg = "Access denied: You do not have Curator privileges to view that page."
        if _wants_json_response(request):
            return JsonResponse({"status": "error", "message": msg}, status=403)
        messages.error(request, msg)
        return redirect("dashboard:listener")

    total_tracks = Track.objects.count()
    total_moods = MoodTag.objects.count()
    active_listeners = User.objects.filter(role="listener").count()
    recent_tracks = Track.objects.select_related("created_by").prefetch_related("moods")[:5]

    context = {
        "title": "Curator Management Console",
        "catalog_stats": {
            "total_recordings": total_tracks,
            "mood_tags_count": total_moods,
            "pending_mood_audits": total_moods,
            "active_listeners": active_listeners,
        },
        "total_tracks": total_tracks,
        "mood_tags_count": total_moods,
        "active_listeners": active_listeners,
        "recent_tracks": recent_tracks,
    }
    return render(request, "dashboard/curator_dashboard.html", context)


class ProfileUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    model = User
    form_class = UserProfileForm
    template_name = "dashboard/profile.html"
    success_url = reverse_lazy("dashboard:profile")
    success_message = "Your profile has been updated successfully!"
    http_method_names = ["get", "post", "head", "options"]

    def get_object(self, queryset=None):
        # Security Guard: strictly returns the logged-in user so URL manipulation cannot touch other records
        return self.request.user

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error("email", "This email is already in use by another account.")
            return self.form_invalid(form)

    def form_invalid(self, form):
        messages.error(self.request, "Please correct the errors highlighted below.")
        return super().form_invalid(form)
