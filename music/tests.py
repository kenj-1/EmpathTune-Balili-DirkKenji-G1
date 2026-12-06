from datetime import timedelta
import io
import json
from unittest.mock import patch
from urllib.error import URLError

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, InterfaceError, OperationalError, transaction
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.views.defaults import permission_denied, server_error

from .forms import SongFeelingForm, TrackForm
from .models import ListeningEvent, MoodTag, SongFeeling, SyncOutbox, Track
from .services.itunes import ITUNES_ATTRIBUTION
from .services.mood_nlp import interpret_listening_intent, score_note_mood_associations
from .services.outbox_sync import (
    build_listening_event_natural_key,
    drain_outbox_batch,
    enqueue_outbox_event,
    should_start_outbox_worker,
)
from .services.queue_retriever import (
    REASON_COLD_START_DISCOVERY,
    REASON_COOCCURRENCE,
    REASON_NOVELTY,
    REASON_POPULAR_FOR_MOOD,
    REASON_SAVED_FEELING,
    REASON_SIMILAR_VIBE,
    STAGE_COLD_START,
    STAGE_MATURING,
    STAGE_VETERAN,
    get_collective_mood_priors,
    get_listener_maturity,
    get_seed_cooccurrence_scores,
    retrieve_dynamic_queue,
    retrieve_queue_candidates,
)
from .services.recommender import recommend_tracks_for_user

User = get_user_model()


class MoodCatalogAndFeelingTests(TestCase):
    """Comprehensive PD3 regression, validation, RBAC, IDOR, and error-handling test suite."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="curator_user",
            email="curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="listener_a",
            email="listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="listener_b",
            email="listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.track = Track.objects.create(
            title="Clair de Lune",
            artist="Claude Debussy",
            album="Suite bergamasque",
            genre="Classical",
            preview_url="https://example.com/clair-de-lune",
            created_by=cls.curator,
        )

    def test_core_moods_seeded(self):
        """Seed migration 0002 populates EmpathTune's 6 canonical mood tags."""
        expected_slugs = {"love", "sad", "calm", "focus", "happy", "energy"}
        seeded_slugs = set(MoodTag.objects.values_list("slug", flat=True))
        self.assertTrue(expected_slugs.issubset(seeded_slugs))
        self.assertEqual(MoodTag.objects.count(), 6)

    def test_curator_valid_track_creation(self):
        """1. Valid Curator track creation persists created_by and MoodTag M2M relations atomically."""
        self.client.login(username="curator_user", password="StrongPassword123!")
        calm_mood = MoodTag.objects.get(slug="calm")
        focus_mood = MoodTag.objects.get(slug="focus")

        response = self.client.post(
            reverse("music:curator_track_create"),
            {
                "title": "  Weightless  ",
                "artist": "  Marconi Union  ",
                "album": "Weightless (Ambient Transmissions)",
                "genre": "Ambient",
                "preview_url": "https://example.com/weightless",
                "moods": [calm_mood.pk, focus_mood.pk],
            },
            follow=True,
        )

        self.assertRedirects(response, reverse("music:curator_track_list"))
        track = Track.objects.get(title="Weightless")
        self.assertEqual(track.artist, "Marconi Union")
        self.assertEqual(track.created_by, self.curator)
        self.assertEqual(track.safe_preview_url, "https://example.com/weightless")
        self.assertCountEqual(list(track.moods.all()), [calm_mood, focus_mood])
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("added to the catalog" in msg for msg in messages_list))

    def test_curator_valid_track_update_and_post_delete(self):
        """2. Valid Curator track update and POST-only deletion persist changes with PRG redirects."""
        self.client.force_login(self.curator)
        calm_mood = MoodTag.objects.get(slug="calm")
        happy_mood = MoodTag.objects.get(slug="happy")
        track = Track.objects.create(
            title="Gymnopedie No. 1",
            artist="Erik Satie",
            album="Trois Gymnopedies",
            genre="Classical",
            created_by=self.curator,
        )
        track.moods.set([calm_mood])

        # Update
        update_resp = self.client.post(
            reverse("music:curator_track_update", args=[track.pk]),
            {
                "title": "Gymnopedie No. 1 (Remastered)",
                "artist": "Erik Satie",
                "album": "Piano Works",
                "genre": "Classical",
                "preview_url": "https://example.com/gymnopedie",
                "moods": [happy_mood.pk],
            },
            follow=True,
        )
        self.assertRedirects(update_resp, reverse("music:curator_track_list"))
        track.refresh_from_db()
        self.assertEqual(track.title, "Gymnopedie No. 1 (Remastered)")
        self.assertEqual(track.album, "Piano Works")
        self.assertEqual(list(track.moods.all()), [happy_mood])
        update_msgs = [str(m) for m in get_messages(update_resp.wsgi_request)]
        self.assertTrue(any("updated successfully" in msg for msg in update_msgs))

        # Delete via POST
        delete_resp = self.client.post(
            reverse("music:curator_track_delete", args=[track.pk]),
            follow=True,
        )
        self.assertRedirects(delete_resp, reverse("music:curator_track_list"))
        self.assertFalse(Track.objects.filter(pk=track.pk).exists())
        delete_msgs = [str(m) for m in get_messages(delete_resp.wsgi_request)]
        self.assertTrue(any("deleted from the catalog" in msg for msg in delete_msgs))

    def test_curator_invalid_track_input_rejected(self):
        """3. Whitespace-only title/artist and non-http(s) preview_url schemes are rejected server-side."""
        # Form-level validation
        blank_form = TrackForm(
            data={"title": "   ", "artist": "   ", "preview_url": "ftp://files.example.com/a.mp3"}
        )
        self.assertFalse(blank_form.is_valid())
        self.assertIn("title", blank_form.errors)
        self.assertIn("artist", blank_form.errors)
        self.assertIn("preview_url", blank_form.errors)

        js_scheme_form = TrackForm(
            data={
                "title": "Safe Song",
                "artist": "Safe Artist",
                "preview_url": "javascript:alert(1)",
            }
        )
        self.assertFalse(js_scheme_form.is_valid())
        self.assertIn("preview_url", js_scheme_form.errors)

        # Defense-in-depth safe_preview_url blocks non-http(s) values
        unsafe_track = Track(
            title="Unsafe", artist="Test", preview_url="javascript:alert(1)", created_by=self.curator
        )
        self.assertEqual(unsafe_track.safe_preview_url, "")

        # View-level POST rejection does not persist invalid track
        self.client.force_login(self.curator)
        initial_count = Track.objects.count()
        response = self.client.post(
            reverse("music:curator_track_create"),
            {
                "title": "   ",
                "artist": "   ",
                "preview_url": "ftp://invalid.example.com/track",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Track.objects.count(), initial_count)
        self.assertIn("form", response.context)
        self.assertTrue(response.context["form"].errors)

    def test_listener_valid_song_feeling_creation_and_update(self):
        """4. Valid Listener SongFeeling creation and update persist 1-3 moods, note, and favorite flag."""
        self.client.login(username="listener_a", password="StrongPassword123!")
        calm_mood = MoodTag.objects.get(slug="calm")
        focus_mood = MoodTag.objects.get(slug="focus")
        upsert_url = reverse("music:song_feeling_upsert", args=[self.track.pk])

        # Create
        create_resp = self.client.post(
            upsert_url,
            {
                "moods": [calm_mood.pk],
                "note": "  Helps me unwind after class.  ",
                "is_favorite": True,
            },
            follow=True,
        )
        self.assertRedirects(create_resp, reverse("music:my_feelings_list"))
        feeling = SongFeeling.objects.get(listener=self.listener_a, track=self.track)
        self.assertEqual(feeling.note, "Helps me unwind after class.")
        self.assertTrue(feeling.is_favorite)
        self.assertEqual(list(feeling.moods.all()), [calm_mood])
        create_msgs = [str(m) for m in get_messages(create_resp.wsgi_request)]
        self.assertTrue(any("saved" in msg for msg in create_msgs))

        # Update (upsert enforces single canonical row per listener+track)
        update_resp = self.client.post(
            upsert_url,
            {
                "moods": [calm_mood.pk, focus_mood.pk],
                "note": "Updated reflection note.",
                "is_favorite": False,
            },
            follow=True,
        )
        self.assertRedirects(update_resp, reverse("music:my_feelings_list"))
        self.assertEqual(
            SongFeeling.objects.filter(listener=self.listener_a, track=self.track).count(),
            1,
        )
        feeling.refresh_from_db()
        self.assertEqual(feeling.note, "Updated reflection note.")
        self.assertFalse(feeling.is_favorite)
        self.assertCountEqual(list(feeling.moods.all()), [calm_mood, focus_mood])
        update_msgs = [str(m) for m in get_messages(update_resp.wsgi_request)]
        self.assertTrue(any("updated" in msg for msg in update_msgs))

    def test_listener_invalid_song_feeling_input_rejected(self):
        """5. SongFeelingForm rejects empty input, >3 moods, >240-char note, and duplicate (listener, track)."""
        # 0 moods and whitespace note rejected
        empty_form = SongFeelingForm(data={"moods": [], "note": "   ", "is_favorite": False})
        self.assertFalse(empty_form.is_valid())
        self.assertTrue(empty_form.non_field_errors())

        # >3 moods rejected
        four_moods = list(MoodTag.objects.values_list("pk", flat=True)[:4])
        too_many_form = SongFeelingForm(
            data={"moods": four_moods, "note": "Too many moods", "is_favorite": False}
        )
        self.assertFalse(too_many_form.is_valid())
        self.assertIn("moods", too_many_form.errors)

        # >240-char note rejected
        overlong_note_form = SongFeelingForm(
            data={"moods": four_moods[:1], "note": "x" * 241, "is_favorite": False}
        )
        self.assertFalse(overlong_note_form.is_valid())
        self.assertIn("note", overlong_note_form.errors)

        # Duplicate (listener, track) creation caught cleanly instead of IntegrityError
        SongFeeling.objects.create(
            listener=self.listener_a, track=self.track, note="Original feeling"
        )
        duplicate_form = SongFeelingForm(
            data={"moods": four_moods[:1], "note": "Duplicate feeling", "is_favorite": False},
            listener=self.listener_a,
            track=self.track,
        )
        self.assertFalse(duplicate_form.is_valid())
        self.assertTrue(duplicate_form.non_field_errors())

        # View-level POST with invalid input returns 200 with form errors and creates nothing
        self.client.force_login(self.listener_b)
        resp = self.client.post(
            reverse("music:song_feeling_upsert", args=[self.track.pk]),
            {"moods": [], "note": "   ", "is_favorite": False},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            SongFeeling.objects.filter(listener=self.listener_b, track=self.track).exists()
        )

    def test_login_required_redirects_anonymous_users(self):
        """6. Anonymous requests to Curator, Listener, and Dashboard routes redirect to /accounts/login/."""
        feeling = SongFeeling.objects.create(
            listener=self.listener_a, track=self.track, note="Private reflection"
        )
        login_url = reverse("login")
        protected_urls = [
            reverse("dashboard:router"),
            reverse("dashboard:listener"),
            reverse("dashboard:curator"),
            reverse("dashboard:profile"),
            reverse("music:curator_track_list"),
            reverse("music:curator_track_create"),
            reverse("music:curator_track_update", args=[self.track.pk]),
            reverse("music:curator_track_delete", args=[self.track.pk]),
            reverse("music:track_discover"),
            reverse("music:song_feeling_upsert", args=[self.track.pk]),
            reverse("music:my_feelings_list"),
            reverse("music:song_feeling_delete", args=[feeling.pk]),
        ]

        for url in protected_urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, f"Expected redirect for anonymous GET {url}")
            self.assertTrue(
                response["Location"].startswith(login_url),
                f"Expected redirect to {login_url}, got {response['Location']} for {url}",
            )

    def test_role_based_access_control_blocks_cross_role_access(self):
        """7. Listeners are blocked from Curator routes and Curators are blocked from Listener routes."""
        feeling = SongFeeling.objects.create(
            listener=self.listener_a, track=self.track, note="Private listener entry"
        )

        # Listener blocked from Curator routes
        self.client.force_login(self.listener_a)
        curator_only_urls = [
            reverse("dashboard:curator"),
            reverse("music:curator_track_list"),
            reverse("music:curator_track_create"),
            reverse("music:curator_track_update", args=[self.track.pk]),
            reverse("music:curator_track_delete", args=[self.track.pk]),
        ]
        for url in curator_only_urls:
            resp = self.client.get(url)
            self.assertRedirects(resp, reverse("dashboard:listener"))

        # Curator blocked from Listener routes
        self.client.force_login(self.curator)
        listener_only_urls = [
            reverse("dashboard:listener"),
            reverse("music:track_discover"),
            reverse("music:song_feeling_upsert", args=[self.track.pk]),
            reverse("music:my_feelings_list"),
            reverse("music:song_feeling_delete", args=[feeling.pk]),
        ]
        for url in listener_only_urls:
            resp = self.client.get(url)
            self.assertRedirects(resp, reverse("dashboard:curator"))

    def test_listener_idor_blocked_for_other_users_song_feeling(self):
        """8. Listener A attempting GET/POST on Listener B's SongFeeling delete URL receives 404."""
        feeling_b = SongFeeling.objects.create(
            listener=self.listener_b,
            track=self.track,
            note="Listener B strictly private reflection",
            is_favorite=True,
        )

        self.client.force_login(self.listener_a)

        # Listener A cannot view Listener B's feeling in My Meanings
        list_resp = self.client.get(reverse("music:my_feelings_list"))
        self.assertEqual(list_resp.status_code, 200)
        self.assertNotContains(list_resp, "Listener B strictly private reflection")

        # Listener A attempting GET or POST on Listener B's delete URL gets 404
        delete_url = reverse("music:song_feeling_delete", args=[feeling_b.pk])
        tamper_get = self.client.get(delete_url)
        self.assertEqual(tamper_get.status_code, 404)

        tamper_post = self.client.post(delete_url)
        self.assertEqual(tamper_post.status_code, 404)

        # Listener B's record remains completely intact
        feeling_b.refresh_from_db()
        self.assertEqual(feeling_b.note, "Listener B strictly private reflection")
        self.assertTrue(feeling_b.is_favorite)

    def test_post_only_delete_and_confirmation_flow(self):
        """9. GET on delete URLs renders confirmation without deleting; POST deletes and redirects."""
        # Track delete confirmation flow (Curator)
        disposable_track = Track.objects.create(
            title="Disposable Track",
            artist="Test Artist",
            created_by=self.curator,
        )
        self.client.force_login(self.curator)
        track_delete_url = reverse("music:curator_track_delete", args=[disposable_track.pk])

        get_track_resp = self.client.get(track_delete_url)
        self.assertEqual(get_track_resp.status_code, 200)
        self.assertTemplateUsed(get_track_resp, "music/curator_track_confirm_delete.html")
        self.assertTrue(Track.objects.filter(pk=disposable_track.pk).exists())

        post_track_resp = self.client.post(track_delete_url)
        self.assertRedirects(post_track_resp, reverse("music:curator_track_list"))
        self.assertFalse(Track.objects.filter(pk=disposable_track.pk).exists())

        # SongFeeling delete confirmation flow (Listener)
        disposable_feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track,
            note="Temporary reflection to remove",
        )
        self.client.force_login(self.listener_a)
        feeling_delete_url = reverse("music:song_feeling_delete", args=[disposable_feeling.pk])

        get_feeling_resp = self.client.get(feeling_delete_url)
        self.assertEqual(get_feeling_resp.status_code, 200)
        self.assertTemplateUsed(get_feeling_resp, "music/song_feeling_confirm_delete.html")
        self.assertTrue(SongFeeling.objects.filter(pk=disposable_feeling.pk).exists())

        post_feeling_resp = self.client.post(feeling_delete_url)
        self.assertRedirects(post_feeling_resp, reverse("music:my_feelings_list"))
        self.assertFalse(SongFeeling.objects.filter(pk=disposable_feeling.pk).exists())

    def test_invalid_url_ids_return_404_without_crashing(self):
        """10. Non-existent Track or SongFeeling IDs return 404 cleanly instead of 500."""
        missing_id = 999999

        # Curator invalid Track IDs
        self.client.force_login(self.curator)
        self.assertEqual(
            self.client.get(reverse("music:curator_track_update", args=[missing_id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("music:curator_track_delete", args=[missing_id])).status_code,
            404,
        )

        # Listener invalid Track & SongFeeling IDs
        self.client.force_login(self.listener_a)
        self.assertEqual(
            self.client.get(reverse("music:song_feeling_upsert", args=[missing_id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("music:song_feeling_upsert", args=[missing_id]),
                {"note": "Nonexistent track"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("music:song_feeling_delete", args=[missing_id])).status_code,
            404,
        )

    @override_settings(DEBUG=False)
    def test_custom_error_pages_and_csrf_protection(self):
        """Custom Midnight Indigo 404/403/500 pages render cleanly and CSRF blocks unverified POSTs."""
        # 404 page
        resp_404 = self.client.get("/this-route-does-not-exist-empathtune/")
        self.assertEqual(resp_404.status_code, 404)
        self.assertContains(resp_404, "Error 404", status_code=404)
        self.assertContains(resp_404, "Page or Record Not Found", status_code=404)

        # 403 page via Django permission_denied handler
        request = RequestFactory().get("/forbidden/")
        request.user = AnonymousUser()
        resp_403 = permission_denied(request, exception=Exception("Access denied"))
        self.assertEqual(resp_403.status_code, 403)
        self.assertIn(b"Error 403", resp_403.content)

        # Standalone 500 page renders safely with empty context (no context processors)
        html_500 = render_to_string("500.html", {})
        self.assertIn("Error 500", html_500)
        self.assertIn('href="/"', html_500)
        resp_500 = server_error(request)
        self.assertEqual(resp_500.status_code, 500)

        # CSRF enforcement rejects POST without CSRF token
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_resp = csrf_client.post(reverse("signup"), {"username": "csrf_test"})
        self.assertEqual(csrf_resp.status_code, 403)

    def test_account_model_constraints_and_profile_self_isolation(self):
        """User model enforces unique case-insensitive email, valid roles, and self-only profile edits."""
        # Invalid role rejected by model validation and DB CheckConstraint
        bad_role_user = User(username="invalid_role_user", email="badrole@example.com", role="admin")
        bad_role_user.set_password("StrongPassword123!")
        with self.assertRaises(ValidationError):
            bad_role_user.full_clean()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    username="bad_role_db",
                    email="badrole_db@example.com",
                    password="StrongPassword123!",
                    role="superadmin",
                )

        # Case-insensitive duplicate email rejected at DB constraint level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    username="dup_email_user",
                    email="LISTENER_A@example.com",
                    password="StrongPassword123!",
                    role="listener",
                )

        # ProfileUpdateView rejects another user's email and only edits request.user
        self.client.force_login(self.listener_a)
        dup_email_resp = self.client.post(
            reverse("dashboard:profile"),
            {
                "first_name": "Listener",
                "last_name": "A",
                "email": "listener_b@example.com",
                "contact_number": "",
                "bio": "Trying duplicate email",
            },
        )
        self.assertEqual(dup_email_resp.status_code, 200)
        self.listener_a.refresh_from_db()
        self.assertEqual(self.listener_a.email, "listener_a@example.com")


class _MockHTTPResponse(io.BytesIO):
    """Minimal context-manager stream stub for mocking urllib.request.urlopen."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


class LiveMusicSearchAndImportTests(TestCase):
    """Mocked unit tests for Phase 1A iTunes search service, search API, and track import."""

    @classmethod
    def setUpTestData(cls):
        cls.listener_a = User.objects.create_user(
            username="search_listener_a",
            email="search_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="search_listener_b",
            email="search_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.curator = User.objects.create_user(
            username="search_curator",
            email="search_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )

    def test_search_api_requires_login_and_returns_normalized_itunes_json(self):
        """GET /music/api/search/ enforces @login_required and normalizes mocked iTunes results."""
        search_url = reverse("music:api_search")

        # Unauthenticated request redirects to login
        anon_resp = self.client.get(search_url, {"q": "Tadhana"})
        self.assertEqual(anon_resp.status_code, 302)
        self.assertTrue(anon_resp["Location"].startswith(reverse("login")))

        mock_upstream_payload = {
            "resultCount": 3,
            "results": [
                {
                    "trackId": 1440857781,
                    "trackName": "Tadhana",
                    "artistName": "Up Dharma Down",
                    "collectionName": "Capacities",
                    "primaryGenreName": "Indie Pop",
                    "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/Music/100x100bb.jpg",
                    "previewUrl": "https://audio-ssl.itunes.apple.com/itunes-assets/sample.m4a",
                    "trackTimeMillis": 222000,
                    "trackViewUrl": "https://music.apple.com/ph/album/tadhana/1440857780?i=1440857781",
                },
                {
                    # Missing previewUrl must stay "" (never substitute demo audio)
                    "trackId": 1440857799,
                    "trackName": "Indak",
                    "artistName": "Up Dharma Down",
                    "collectionName": "Capacities",
                    "primaryGenreName": "Indie Pop",
                    "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/Music/100x100bb.jpg",
                    "trackTimeMillis": 250000,
                    "trackViewUrl": "https://music.apple.com/ph/album/indak/1440857780?i=1440857799",
                },
                {
                    # Preview without store_url must not expose unattributed previewUrl
                    "trackId": 1440857805,
                    "trackName": "Unattributed Sample",
                    "artistName": "Up Dharma Down",
                    "previewUrl": "https://audio-ssl.itunes.apple.com/itunes-assets/unattributed.m4a",
                },
            ],
        }

        self.client.force_login(self.listener_a)
        with patch(
            "music.services.itunes.urlopen",
            return_value=_MockHTTPResponse(json.dumps(mock_upstream_payload).encode("utf-8")),
        ) as mock_urlopen:
            resp = self.client.get(search_url, {"q": "Up Dharma Down", "limit": "5"})

        mock_urlopen.assert_called_once()
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["provider"], "itunes")
        self.assertEqual(body["count"], 3)
        self.assertEqual(len(body["results"]), 3)

        first = body["results"][0]
        self.assertEqual(first["external_id"], "1440857781")
        self.assertEqual(first["title"], "Tadhana")
        self.assertEqual(first["artist"], "Up Dharma Down")
        self.assertEqual(first["album"], "Capacities")
        self.assertEqual(
            first["artwork_url"],
            "https://is1-ssl.mzstatic.com/image/thumb/Music/100x100bb.jpg",
        )
        self.assertEqual(
            first["preview_url"],
            "https://audio-ssl.itunes.apple.com/itunes-assets/sample.m4a",
        )
        self.assertEqual(first["duration_seconds"], 30)
        self.assertEqual(
            first["store_url"],
            "https://music.apple.com/ph/album/tadhana/1440857780?i=1440857781",
        )
        self.assertEqual(first["source_provider"], "itunes")
        self.assertEqual(first["attribution"], ITUNES_ATTRIBUTION)
        self.assertIsNone(first["catalog_track_id"])

        # Missing previewUrl stays empty; preview without store_url is cleared
        self.assertEqual(body["results"][1]["preview_url"], "")
        self.assertEqual(body["results"][2]["store_url"], "")
        self.assertEqual(body["results"][2]["preview_url"], "")

    def test_search_api_handles_empty_query_and_upstream_failures_gracefully(self):
        """Empty queries skip HTTP calls, and upstream timeouts/errors return structured fallback JSON."""
        search_url = reverse("music:api_search")
        self.client.force_login(self.listener_a)

        # Empty/whitespace query does not call upstream network
        with patch("music.services.itunes.urlopen") as mock_urlopen:
            empty_resp = self.client.get(search_url, {"q": "   "})
        mock_urlopen.assert_not_called()
        self.assertEqual(empty_resp.status_code, 200)
        empty_data = empty_resp.json()
        self.assertEqual(empty_data["status"], "empty")
        self.assertEqual(empty_data["count"], 0)
        self.assertEqual(empty_data["results"], [])
        self.assertEqual(empty_data["provider"], "itunes")

        # Network timeout / URLError returns structured error state without raising 500
        for exc in (TimeoutError("Read timed out"), URLError("DNS lookup failed")):
            with self.subTest(exc=type(exc).__name__):
                with patch("music.services.itunes.urlopen", side_effect=exc):
                    err_resp = self.client.get(search_url, {"q": "Debussy"})
                self.assertEqual(err_resp.status_code, 200)
                err_data = err_resp.json()
                self.assertEqual(err_data["status"], "error")
                self.assertEqual(err_data["count"], 0)
                self.assertEqual(err_data["results"], [])
                self.assertEqual(err_data["provider"], "itunes")
                self.assertTrue(err_data["message"])

        # Malformed upstream JSON also falls back cleanly
        with patch(
            "music.services.itunes.urlopen",
            return_value=_MockHTTPResponse(b"not-valid-json"),
        ):
            bad_json_resp = self.client.get(search_url, {"q": "Debussy"})
        self.assertEqual(bad_json_resp.status_code, 200)
        self.assertEqual(bad_json_resp.json()["status"], "error")

    def test_external_track_import_creates_reuses_without_duplicates_and_supports_feeling(self):
        """POST /music/api/tracks/import/ requires login, validates URLs/attribution, and deduplicates."""
        import_url = reverse("music:api_track_import")
        valid_payload = {
            "external_id": "1440857781",
            "title": "  Tadhana  ",
            "artist": "  Up Dharma Down  ",
            "album": "Capacities",
            "genre": "Indie Pop",
            "artwork_url": "https://is1-ssl.mzstatic.com/image/thumb/Music/100x100bb.jpg",
            "preview_url": "https://audio-ssl.itunes.apple.com/itunes-assets/sample.m4a",
            "duration_seconds": 30,
            "store_url": "https://music.apple.com/ph/album/tadhana/1440857780?i=1440857781",
            "source_provider": "itunes",
        }

        # Anonymous POST redirects to login
        anon_resp = self.client.post(
            import_url,
            data=json.dumps(valid_payload),
            content_type="application/json",
        )
        self.assertEqual(anon_resp.status_code, 302)

        self.client.force_login(self.listener_a)

        # Reject iTunes preview missing store_url attribution or unsafe URL scheme
        missing_store_payload = dict(valid_payload, store_url="")
        bad_resp = self.client.post(
            import_url,
            data=json.dumps(missing_store_payload),
            content_type="application/json",
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertIn("store_url", bad_resp.json()["errors"])
        self.assertEqual(Track.objects.filter(external_id="1440857781").count(), 0)

        # First import creates canonical Track (201)
        create_resp = self.client.post(
            import_url,
            data=json.dumps(valid_payload),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)
        create_body = create_resp.json()
        self.assertTrue(create_body["created"])
        track_id = create_body["track"]["id"]
        self.assertEqual(create_body["track"]["title"], "Tadhana")
        self.assertEqual(create_body["track"]["artist"], "Up Dharma Down")
        self.assertEqual(create_body["track"]["source_provider"], "itunes")
        self.assertEqual(create_body["track"]["attribution"], ITUNES_ATTRIBUTION)
        self.assertEqual(
            create_body["feeling_url"],
            reverse("music:song_feeling_upsert", args=[track_id]),
        )

        # Second import by another listener reuses the exact same Track without duplicates (200)
        self.client.force_login(self.listener_b)
        reuse_resp = self.client.post(
            import_url,
            data=json.dumps(valid_payload),
            content_type="application/json",
        )
        self.assertEqual(reuse_resp.status_code, 200)
        reuse_body = reuse_resp.json()
        self.assertFalse(reuse_body["created"])
        self.assertEqual(reuse_body["track"]["id"], track_id)
        self.assertEqual(
            Track.objects.filter(source_provider="itunes", external_id="1440857781").count(),
            1,
        )

        # Listener can immediately save a personal SongFeeling on the imported Track
        calm_mood = MoodTag.objects.get(slug="calm")
        feeling_resp = self.client.post(
            reuse_body["feeling_url"],
            {"moods": [calm_mood.pk], "note": "Late-night rainy commute song.", "is_favorite": True},
            follow=True,
        )
        self.assertRedirects(feeling_resp, reverse("music:my_feelings_list"))
        self.assertTrue(
            SongFeeling.objects.filter(listener=self.listener_b, track_id=track_id).exists()
        )

        # Multiple Curator tracks with blank external_id remain unaffected by conditional unique index
        Track.objects.create(title="Curator Song 1", artist="Artist 1", created_by=self.curator)
        Track.objects.create(title="Curator Song 2", artist="Artist 2", created_by=self.curator)
        self.assertEqual(Track.objects.filter(source_provider="curator", external_id="").count(), 2)

    def test_discover_and_views_render_persistent_player_live_search_and_in_app_buttons(self):
        """Authenticated pages render the persistent player bar, player.js, live search UI, and [data-play-track] buttons without raw preview_url redirects."""
        preview_track = Track.objects.create(
            title="From The Start",
            artist="Laufey",
            album="Bewitched",
            genre="Jazz Pop",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/from-the-start.m4a",
            artwork_url="https://is1-ssl.mzstatic.com/image/thumb/Music/laufey.jpg",
            store_url="https://music.apple.com/ph/album/from-the-start/1690001?i=1690002",
            source_provider="itunes",
            external_id="1690002",
            created_by=self.curator,
        )
        silent_track = Track.objects.create(
            title="Acoustic Sketch (No Preview)",
            artist="Indie Studio",
            preview_url="",
            source_provider="curator",
            created_by=self.curator,
        )
        SongFeeling.objects.create(
            listener=self.listener_a,
            track=preview_track,
            note="Warm afternoon jazz feeling.",
            is_favorite=True,
        )

        # Unauthenticated login page does not render the authenticated player bar
        login_resp = self.client.get(reverse("login"))
        self.assertEqual(login_resp.status_code, 200)
        self.assertNotContains(login_resp, 'id="empath-player-bar"')

        # Authenticated /music/discover/ renders player bar, player.js, live search, chips, and in-app triggers
        self.client.force_login(self.listener_a)
        discover_resp = self.client.get(reverse("music:track_discover"))
        self.assertEqual(discover_resp.status_code, 200)
        html = discover_resp.content.decode("utf-8")

        self.assertIn('class="has-empath-player"', html)
        self.assertIn('id="empath-player-bar"', html)
        self.assertIn('aria-label="Music preview player"', html)
        self.assertIn('<audio id="empath-audio" preload="none"></audio>', html)
        self.assertIn("css/player.css", html)
        self.assertIn("js/player.js", html)
        self.assertIn('id="live-music-search"', html)
        self.assertIn(f'data-search-url="{reverse("music:api_search")}"', html)
        self.assertIn(f'data-import-url="{reverse("music:api_track_import")}"', html)
        self.assertIn('id="live-search-status"', html)
        for chip_label in ("Taylor Swift", "The Weeknd", "Laufey", "Cup of Joe"):
            self.assertIn(f'data-quick-search="{chip_label}"', html)

        # In-app [data-play-track] button for preview_track and honest unavailable badge for silent_track
        self.assertIn("data-play-track", html)
        self.assertIn(f'data-preview-url="{preview_track.preview_url}"', html)
        self.assertIn(f'data-store-url="{preview_track.store_url}"', html)
        self.assertIn(ITUNES_ATTRIBUTION, html)
        self.assertIn("Preview unavailable", html)

        # Raw preview_url must NEVER be rendered as an external <a href="..."> redirect
        for route in (
            reverse("music:track_discover"),
            reverse("music:my_feelings_list"),
            reverse("music:song_feeling_upsert", args=[preview_track.pk]),
            reverse("dashboard:listener"),
        ):
            page_html = self.client.get(route).content.decode("utf-8")
            self.assertIn("data-play-track", page_html)
            self.assertNotIn(f'href="{preview_track.preview_url}"', page_html)

        # Curator catalog view also uses in-app [data-play-track] buttons instead of raw preview_url anchors
        self.client.force_login(self.curator)
        curator_html = self.client.get(reverse("music:curator_track_list")).content.decode("utf-8")
        self.assertIn("data-play-track", curator_html)
        self.assertIn("Preview unavailable", curator_html)
        self.assertNotIn(f'href="{preview_track.preview_url}"', curator_html)


class ListeningEventAndQueueTests(TestCase):
    """Phase 2 tests for ListeningEvent model constraints, event API, and Up Next queue controls."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="queue_curator",
            email="queue_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="queue_listener_a",
            email="queue_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="queue_listener_b",
            email="queue_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.track = Track.objects.create(
            title="Pasilyo",
            artist="SunKissed Lola",
            album="Pasilyo Single",
            genre="OPM",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/pasilyo.m4a",
            store_url="https://music.apple.com/ph/album/pasilyo/1650001?i=1650002",
            source_provider="itunes",
            external_id="1650002",
            created_by=cls.curator,
        )

    def test_listening_event_model_creation_and_invalid_event_type_rejected(self):
        """ListeningEvent accepts the 5 canonical choices and rejects invalid event_type values."""
        for choice_value in ListeningEvent.VALID_EVENT_TYPES:
            ev = ListeningEvent(
                listener=self.listener_a,
                track=self.track,
                event_type=choice_value,
                listened_seconds=12,
            )
            ev.full_clean()
            ev.save()

        self.assertEqual(ListeningEvent.objects.filter(listener=self.listener_a).count(), 5)

        invalid_ev = ListeningEvent(
            listener=self.listener_a,
            track=self.track,
            event_type="autonomous_queue_fill",
            listened_seconds=5,
        )
        with self.assertRaises(ValidationError):
            invalid_ev.full_clean()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ListeningEvent.objects.create(
                    listener=self.listener_a,
                    track=self.track,
                    event_type="invalid_choice",
                    listened_seconds=5,
                )

    def test_listening_event_api_auth_validation_clamping_and_isolation(self):
        """POST /music/api/listening-events/ enforces login, validates input, clamps seconds, and isolates users."""
        events_url = reverse("music:api_listening_events")

        # Anonymous POST redirects to login
        anon_resp = self.client.post(
            events_url,
            data=json.dumps({"track_id": self.track.pk, "event_type": "play_start"}),
            content_type="application/json",
        )
        self.assertEqual(anon_resp.status_code, 302)

        self.client.force_login(self.listener_a)

        # Non-POST method rejected cleanly with 405
        get_resp = self.client.get(events_url)
        self.assertEqual(get_resp.status_code, 405)

        # Valid POST persists event for request.user and returns 201 JSON
        valid_resp = self.client.post(
            events_url,
            data=json.dumps(
                {
                    "track_id": self.track.pk,
                    "event_type": "meaningful_listen",
                    "listened_seconds": 18,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(valid_resp.status_code, 201)
        body = valid_resp.json()
        self.assertEqual(body["event_type"], "meaningful_listen")
        self.assertEqual(body["listened_seconds"], 18)
        self.assertEqual(body["track_id"], self.track.pk)
        self.assertTrue(
            ListeningEvent.objects.filter(
                pk=body["id"],
                listener=self.listener_a,
                track=self.track,
                event_type="meaningful_listen",
            ).exists()
        )
        self.assertEqual(ListeningEvent.objects.filter(listener=self.listener_b).count(), 0)

        # Clamps out-of-bounds listened_seconds into 0..3600
        clamped_resp = self.client.post(
            events_url,
            data=json.dumps(
                {
                    "track_id": self.track.pk,
                    "event_type": "completion",
                    "listened_seconds": 99999,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(clamped_resp.status_code, 201)
        self.assertEqual(clamped_resp.json()["listened_seconds"], 3600)

        # Invalid payloads return 400 without unhandled 500s
        for invalid_payload in (
            {"track_id": "abc", "event_type": "play_start"},
            {"track_id": self.track.pk, "event_type": "not_a_valid_event"},
            {"track_id": self.track.pk, "event_type": "play_start", "listened_seconds": "nan_val"},
        ):
            with self.subTest(payload=invalid_payload):
                bad_resp = self.client.post(
                    events_url,
                    data=json.dumps(invalid_payload),
                    content_type="application/json",
                )
                self.assertEqual(bad_resp.status_code, 400)

        # Malformed JSON returns 400
        malformed_resp = self.client.post(
            events_url,
            data="{broken-json",
            content_type="application/json",
        )
        self.assertEqual(malformed_resp.status_code, 400)

        # Nonexistent numeric track_id returns 404 via get_object_or_404
        missing_track_resp = self.client.post(
            events_url,
            data=json.dumps({"track_id": 999999, "event_type": "play_start"}),
            content_type="application/json",
        )
        self.assertEqual(missing_track_resp.status_code, 404)

    def test_discover_renders_up_next_queue_panel_and_queue_action_buttons(self):
        """GET /music/discover/ renders Up Next queue controls, Play Next, + Queue, and data-track-id."""
        self.client.force_login(self.listener_a)
        resp = self.client.get(reverse("music:track_discover"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertIn('id="empath-queue-panel"', html)
        self.assertIn('aria-label="Up Next queue"', html)
        self.assertIn('id="empath-autoplay-toggle"', html)
        self.assertIn('id="empath-prev-btn"', html)
        self.assertIn('id="empath-next-btn"', html)
        self.assertIn('id="empath-queue-toggle-btn"', html)
        self.assertIn("Up Next", html)
        self.assertIn(f'data-events-url="{reverse("music:api_listening_events")}"', html)
        self.assertIn("data-queue-track", html)
        self.assertIn("Play Next", html)
        self.assertIn("+ Queue", html)
        self.assertIn(f'data-track-id="{self.track.pk}"', html)


class MoodNLPAndRecommenderPhase3Tests(TestCase):
    """Phase 3 tests for English/Taglish mood intent NLP, personal-meaning recommender, check-ins, and Mood Chat."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="p3_curator",
            email="p3_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="p3_listener_a",
            email="p3_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="p3_listener_b",
            email="p3_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )

        cls.mood_love = MoodTag.objects.get(slug="love")
        cls.mood_sad = MoodTag.objects.get(slug="sad")
        cls.mood_calm = MoodTag.objects.get(slug="calm")
        cls.mood_focus = MoodTag.objects.get(slug="focus")
        cls.mood_happy = MoodTag.objects.get(slug="happy")
        cls.mood_energy = MoodTag.objects.get(slug="energy")

        cls.track_rain = Track.objects.create(
            title="Rainy Window",
            artist="Luna Echo",
            preview_url="https://example.com/audio/rainy-window.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_rain.moods.add(cls.mood_calm)

        cls.track_sunrise = Track.objects.create(
            title="Sunrise Coffee",
            artist="Morning Acoustic",
            preview_url="https://example.com/audio/sunrise-coffee.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_sunrise.moods.add(cls.mood_calm)

        cls.track_heartbreak = Track.objects.create(
            title="Midnight Tears",
            artist="Blue Hour",
            preview_url="",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_heartbreak.moods.add(cls.mood_sad)

        cls.track_study = Track.objects.create(
            title="Lo-Fi Desk Lamp",
            artist="Quiet Pages",
            preview_url="https://example.com/audio/lofi-desk.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_study.moods.add(cls.mood_focus)

    def test_interpret_listening_intent_english_taglish_contrast_and_clarification(self):
        """Deterministic NLP handles English, Taglish, contrast/negation clauses, and vague-input clarification."""
        # 1. English contrast + negation: sad current state, avoid sad/depressing, desire comforting/calm
        contrast = interpret_listening_intent(
            "I'm sad, but I don't want anything too depressing. I want something comforting"
        )
        self.assertFalse(contrast["needs_clarification"])
        self.assertIn("sad", contrast["current_moods"])
        self.assertIn("sad", contrast["avoided_moods"])
        self.assertIn("calm", contrast["desired_moods"])
        self.assertEqual(contrast["target_moods"], ["calm"])
        self.assertNotIn("sad", contrast["target_moods"])
        self.assertGreaterEqual(contrast["confidence"], 0.65)

        # 2. Taglish negation prompt
        taglish = interpret_listening_intent("pero ayoko ng malungkot")
        self.assertFalse(taglish["needs_clarification"])
        self.assertIn("sad", taglish["avoided_moods"])
        self.assertNotIn("sad", taglish["target_moods"])
        self.assertTrue(len(taglish["target_moods"]) >= 1)

        # 3. Taglish contrast with explicit desired mood
        taglish_pivot = interpret_listening_intent("Pagod na ako pero gusto ko maging masaya")
        self.assertFalse(taglish_pivot["needs_clarification"])
        self.assertIn("happy", taglish_pivot["desired_moods"])
        self.assertEqual(taglish_pivot["target_moods"], ["happy"])

        # 4. English study/love/workout prompts
        study = interpret_listening_intent("Help me focus while studying")
        self.assertIn("focus", study["target_moods"])
        self.assertEqual(study["activity"], "studying")

        love = interpret_listening_intent("♡ Falling in love")
        self.assertIn("love", love["target_moods"])

        # 5. Later positive clause supersedes earlier negation
        superseded = interpret_listening_intent("Not calm earlier, but help me calm down now")
        self.assertIn("calm", superseded["target_moods"])
        self.assertNotIn("calm", superseded["avoided_moods"])

        # 6. Low-confidence empty or vague inputs trigger clarification
        for vague_prompt in ("", "   ", "play something", "idk", "music"):
            with self.subTest(prompt=vague_prompt):
                res = interpret_listening_intent(vague_prompt)
                self.assertTrue(res["needs_clarification"])
                self.assertTrue(bool(res["clarification_question"]))
                self.assertTrue(len(res["clarification_choices"]) >= 2)
                self.assertLess(res["confidence"], 0.5)

        # 7. Free-text note association extraction ignores negated moods
        note_scores = score_note_mood_associations("Feels super comforting and peaceful, not sad at all")
        self.assertIn("calm", note_scores)
        self.assertNotIn("sad", note_scores)

    def test_recommend_tracks_personal_meaning_priority_and_avoided_mood_exclusion(self):
        """Two listeners with different SongFeeling associations get personalized rankings; avoided moods are excluded."""
        # Listener A attaches a personal 'calm' meaning + favorite to Sunrise Coffee
        feeling_a = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track_sunrise,
            note="My quiet morning peace ritual",
            is_favorite=True,
        )
        feeling_a.moods.add(self.mood_calm)

        # Listener B attaches a personal 'calm' note & tag to Rainy Window, and tags Sunrise Coffee as 'sad'
        feeling_b_rain = SongFeeling.objects.create(
            listener=self.listener_b,
            track=self.track_rain,
            note="Soothing comfort when overwhelmed",
        )
        feeling_b_rain.moods.add(self.mood_calm)

        feeling_b_sad = SongFeeling.objects.create(
            listener=self.listener_b,
            track=self.track_sunrise,
            note="Reminds me of heartbreak",
        )
        feeling_b_sad.moods.add(self.mood_sad)

        intent = interpret_listening_intent(
            "I'm sad, but I don't want anything too depressing. I want something comforting"
        )
        recs_a = recommend_tracks_for_user(self.listener_a, intent, limit=10)
        recs_b = recommend_tracks_for_user(self.listener_b, intent, limit=10)

        self.assertGreaterEqual(len(recs_a), 2)
        self.assertGreaterEqual(len(recs_b), 1)

        # Listener A gets Sunrise Coffee #1 with personal meaning explanation; Listener B gets Rainy Window #1
        self.assertEqual(recs_a[0]["id"], self.track_sunrise.pk)
        self.assertIn("personal", recs_a[0]["explanation"].lower())
        self.assertEqual(recs_b[0]["id"], self.track_rain.pk)
        self.assertIn("personal", recs_b[0]["explanation"].lower())

        # Avoided 'sad' excludes catalog-sad Midnight Tears for both users AND excludes Sunrise Coffee for Listener B
        ids_a = [item["id"] for item in recs_a]
        ids_b = [item["id"] for item in recs_b]
        self.assertNotIn(self.track_heartbreak.pk, ids_a)
        self.assertNotIn(self.track_heartbreak.pk, ids_b)
        self.assertNotIn(self.track_sunrise.pk, ids_b)

        # Early skip penalty lowers a track below unskipped peers
        ListeningEvent.objects.create(
            listener=self.listener_b,
            track=self.track_study,
            event_type=ListeningEvent.EventType.EARLY_SKIP,
            listened_seconds=2,
        )
        extra_focus_track = Track.objects.create(
            title="Deep Work Synth",
            artist=" Study Collective",
            preview_url="https://example.com/audio/deep-work.m4a",
            source_provider="curator",
            created_by=self.curator,
        )
        extra_focus_track.moods.add(self.mood_focus)

        focus_intent = interpret_listening_intent("Help me focus while studying")
        focus_recs = recommend_tracks_for_user(self.listener_b, focus_intent, limit=10)
        self.assertEqual(focus_recs[0]["id"], extra_focus_track.pk)

    def test_checkin_status_and_quick_feeling_endpoints_auth_validation_and_persistence(self):
        """GET check-in-status and POST quick-feeling enforce auth, 1–3 mood validation, 240-char limit, and user isolation."""
        status_url = reverse("music:api_track_checkin_status", args=[self.track_rain.pk])
        quick_url = reverse("music:api_track_quick_feeling", args=[self.track_rain.pk])

        # Anonymous requests redirect to login
        self.assertEqual(self.client.get(status_url).status_code, 302)
        self.assertEqual(
            self.client.post(
                quick_url,
                data=json.dumps({"mood_slugs": ["calm"]}),
                content_type="application/json",
            ).status_code,
            302,
        )

        # Listener B creates a feeling first; Listener A must still see has_feeling=False
        b_feeling = SongFeeling.objects.create(listener=self.listener_b, track=self.track_rain, note="B's note")
        b_feeling.moods.add(self.mood_calm)

        self.client.force_login(self.listener_a)
        initial_status = self.client.get(status_url)
        self.assertEqual(initial_status.status_code, 200)
        self.assertEqual(
            initial_status.json(),
            {"has_feeling": False, "track_id": self.track_rain.pk},
        )

        # Validation failures: empty payload, >3 moods, unknown mood slug, >240-char note
        for bad_payload in (
            {"mood_slugs": [], "note": "   "},
            {"mood_slugs": ["calm", "focus", "happy", "energy"]},
            {"mood_slugs": ["nonexistent_mood"]},
            {"mood_slugs": ["calm"], "note": "x" * 241},
        ):
            with self.subTest(payload=bad_payload):
                bad_resp = self.client.post(
                    quick_url,
                    data=json.dumps(bad_payload),
                    content_type="application/json",
                )
                self.assertEqual(bad_resp.status_code, 400)

        self.assertFalse(SongFeeling.objects.filter(listener=self.listener_a, track=self.track_rain).exists())

        # Valid JSON POST creates SongFeeling (201)
        create_resp = self.client.post(
            quick_url,
            data=json.dumps({"mood_slugs": ["calm", "focus"], "note": "Peaceful evening study song"}),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)
        created_json = create_resp.json()
        self.assertTrue(created_json["created"])
        self.assertCountEqual(created_json["feeling"]["mood_slugs"], ["calm", "focus"])
        self.assertEqual(created_json["feeling"]["note"], "Peaceful evening study song")

        # Status endpoint now reports has_feeling=True for Listener A
        after_status = self.client.get(status_url)
        self.assertEqual(after_status.status_code, 200)
        self.assertTrue(after_status.json()["has_feeling"])

        # Form-encoded POST updates existing SongFeeling atomically without duplicating (200)
        update_resp = self.client.post(
            quick_url,
            data={"mood_slugs": ["happy"], "note": "Now feels uplifting too"},
        )
        self.assertEqual(update_resp.status_code, 200)
        updated_json = update_resp.json()
        self.assertFalse(updated_json["created"])
        self.assertEqual(updated_json["feeling"]["mood_slugs"], ["happy"])
        self.assertEqual(updated_json["feeling"]["note"], "Now feels uplifting too")
        self.assertEqual(
            SongFeeling.objects.filter(listener=self.listener_a, track=self.track_rain).count(),
            1,
        )

    def test_mood_chat_api_auth_clarification_recommendations_and_feedback(self):
        """POST /music/api/mood-chat/ enforces auth, clarifies vague prompts, ranks tracks without fake audio, and records feedback."""
        chat_url = reverse("music:api_mood_chat")

        # Anonymous POST redirects to login
        anon_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "I want something comforting"}),
            content_type="application/json",
        )
        self.assertEqual(anon_resp.status_code, 302)

        self.client.force_login(self.listener_a)

        # Low-confidence prompt returns clarification question and empty recommendations
        vague_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "play something"}),
            content_type="application/json",
        )
        self.assertEqual(vague_resp.status_code, 200)
        vague_body = vague_resp.json()
        self.assertTrue(vague_body["needs_clarification"])
        self.assertTrue(bool(vague_body["clarification_question"]))
        self.assertEqual(vague_body["recommendations"], [])

        # Track without preview_url keeps preview_url="" (never substitutes demo audio)
        sad_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "☂ In my feelings"}),
            content_type="application/json",
        )
        self.assertEqual(sad_resp.status_code, 200)
        sad_body = sad_resp.json()
        self.assertFalse(sad_body["needs_clarification"])
        self.assertEqual(len(sad_body["recommendations"]), 1)
        rec = sad_body["recommendations"][0]
        for expected_key in (
            "id",
            "title",
            "artist",
            "artwork_url",
            "preview_url",
            "source_provider",
            "store_url",
            "explanation",
        ):
            self.assertIn(expected_key, rec)
        self.assertEqual(rec["id"], self.track_heartbreak.pk)
        self.assertEqual(rec["preview_url"], "")

        # Session feedback recording ("yes" / "somewhat" / "no") and invalid rating rejection
        fb_resp = self.client.post(
            chat_url,
            data=json.dumps({"session_feedback": "yes"}),
            content_type="application/json",
        )
        self.assertEqual(fb_resp.status_code, 200)
        self.assertTrue(fb_resp.json()["feedback_recorded"])
        self.assertEqual(fb_resp.json()["session_feedback"], "yes")

        bad_fb_resp = self.client.post(
            chat_url,
            data=json.dumps({"session_feedback": "not_a_rating"}),
            content_type="application/json",
        )
        self.assertEqual(bad_fb_resp.status_code, 400)

    def test_discover_renders_gentle_checkin_card_and_mood_chat_ui(self):
        """GET /music/discover/ renders #gentle-check-in, Gentle check-ins toggle, and Mood Chat card."""
        self.client.force_login(self.listener_a)
        resp = self.client.get(reverse("music:track_discover"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertIn('id="gentle-check-in"', html)
        self.assertIn('aria-label="Listening check-in"', html)
        self.assertIn("How does this song make you feel?", html)
        self.assertIn("Gentle check-ins", html)
        self.assertIn("How are you feeling?", html)
        self.assertIn("☂ In my feelings", html)
        self.assertIn("♡ Falling in love", html)
        self.assertIn("◎ Need to focus", html)
        self.assertIn("☀ Lift me up", html)
        self.assertIn("Load All into Queue", html)
        self.assertIn("Did this queue match what you wanted?", html)


class SoundProfileAndHistoryPhase4Tests(TestCase):
    """Phase 4 tests for Sound Profile Insights, Listening History, and Favorite Toggle."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="p4_curator",
            email="p4_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="p4_listener_a",
            email="p4_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="p4_listener_b",
            email="p4_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )

        cls.mood_calm = MoodTag.objects.get(slug="calm")
        cls.mood_focus = MoodTag.objects.get(slug="focus")
        cls.mood_sad = MoodTag.objects.get(slug="sad")

        cls.track_fav = Track.objects.create(
            title="Clair de Lune",
            artist="Claude Debussy",
            preview_url="https://example.com/audio/clair-de-lune.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_second = Track.objects.create(
            title="Study Rain",
            artist="Ambient Loft",
            preview_url="https://example.com/audio/study-rain.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_fresh = Track.objects.create(
            title="Untagged Discovery",
            artist="New Horizon",
            preview_url="https://example.com/audio/untagged.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )
        cls.track_b_private = Track.objects.create(
            title="Listener B Secret Song",
            artist="Private Echo",
            preview_url="https://example.com/audio/private-b.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )

    def test_sound_profile_insights_rbac_isolation_mood_distribution_and_top_tracks(self):
        """GET /music/insights/ enforces Listener RBAC, isolates per-user stats, computes 6-mood bars, and ranks top tracks."""
        insights_url = reverse("music:sound_profile")

        # Anonymous redirects to login; Curator redirects to curator dashboard
        self.assertEqual(self.client.get(insights_url).status_code, 302)
        self.client.force_login(self.curator)
        curator_resp = self.client.get(insights_url)
        self.assertEqual(curator_resp.status_code, 302)
        self.assertEqual(curator_resp.url, reverse("dashboard:curator"))

        # Seed Listener A feelings & events (120 seconds = 2.0 minutes)
        f1 = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track_fav,
            note="My favorite evening reflection piece",
            is_favorite=True,
        )
        f1.moods.add(self.mood_calm, self.mood_focus)

        f2 = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track_second,
            note="Gentle background rain",
            is_favorite=False,
        )
        f2.moods.add(self.mood_calm)

        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=self.track_fav,
            event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN,
            listened_seconds=30,
        )
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=self.track_fav,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=90,
        )

        # Seed Listener B private data (must never leak into Listener A's Sound Profile)
        fb = SongFeeling.objects.create(
            listener=self.listener_b,
            track=self.track_b_private,
            note="Private B note",
            is_favorite=True,
        )
        fb.moods.add(self.mood_sad)
        ListeningEvent.objects.create(
            listener=self.listener_b,
            track=self.track_b_private,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=180,
        )

        self.client.force_login(self.listener_a)
        resp = self.client.get(insights_url)
        self.assertEqual(resp.status_code, 200)

        self.assertEqual(resp.context["total_saved_meanings"], 2)
        self.assertEqual(resp.context["favorite_count"], 1)
        self.assertEqual(resp.context["meaningful_listens_count"], 1)
        self.assertEqual(resp.context["completed_listens_count"], 1)
        self.assertEqual(resp.context["total_listening_minutes"], 2.0)

        dist_by_slug = {item["slug"]: item for item in resp.context["mood_distribution"]}
        self.assertEqual(
            set(dist_by_slug.keys()),
            {"love", "sad", "calm", "focus", "happy", "energy"},
        )
        self.assertEqual(dist_by_slug["calm"]["count"], 2)
        self.assertAlmostEqual(dist_by_slug["calm"]["percentage"], 66.7, places=1)
        self.assertEqual(dist_by_slug["focus"]["count"], 1)
        self.assertAlmostEqual(dist_by_slug["focus"]["percentage"], 33.3, places=1)
        self.assertEqual(dist_by_slug["sad"]["count"], 0)

        top_tracks = resp.context["top_resonated_tracks"]
        self.assertEqual(len(top_tracks), 2)
        self.assertEqual(top_tracks[0]["track"].pk, self.track_fav.pk)

        html = resp.content.decode("utf-8")
        self.assertIn("empath-mood-bar__fill", html)
        self.assertIn("Clair de Lune", html)
        self.assertIn("Edit Feeling", html)
        self.assertIn("+ Queue", html)
        self.assertIn('id="gentle-check-in"', html)
        self.assertIn('id="empath-queue-panel"', html)
        self.assertNotIn("Listener B Secret Song", html)

    def test_listening_history_rbac_event_filtering_pagination_and_isolation(self):
        """GET /music/history/ enforces Listener RBAC, isolates request.user, filters by ?event=, and paginates at 20."""
        history_url = reverse("music:listening_history")

        self.assertEqual(self.client.get(history_url).status_code, 302)
        self.client.force_login(self.curator)
        self.assertEqual(self.client.get(history_url).status_code, 302)

        for idx in range(21):
            ListeningEvent.objects.create(
                listener=self.listener_a,
                track=self.track_fav,
                event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN,
                listened_seconds=12 + (idx % 5),
            )
        for _ in range(2):
            ListeningEvent.objects.create(
                listener=self.listener_a,
                track=self.track_second,
                event_type=ListeningEvent.EventType.COMPLETION,
                listened_seconds=29,
            )
        ListeningEvent.objects.create(
            listener=self.listener_b,
            track=self.track_b_private,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=30,
        )

        self.client.force_login(self.listener_a)

        # Page 1 shows 20 of Listener A's 23 events and never shows Listener B's event
        p1 = self.client.get(history_url)
        self.assertEqual(p1.status_code, 200)
        self.assertTrue(p1.context["is_paginated"])
        self.assertEqual(len(p1.context["events"]), 20)
        self.assertNotIn("Listener B Secret Song", p1.content.decode("utf-8"))

        # Page 2 shows remaining 3 events
        p2 = self.client.get(history_url + "?page=2")
        self.assertEqual(p2.status_code, 200)
        self.assertEqual(len(p2.context["events"]), 3)

        # Filter by ?event=completion returns strictly Listener A's 2 completion rows
        comp_resp = self.client.get(history_url + "?event=completion")
        self.assertEqual(comp_resp.status_code, 200)
        self.assertEqual(len(comp_resp.context["events"]), 2)
        self.assertTrue(
            all(ev.event_type == "completion" for ev in comp_resp.context["events"])
        )

        # Unknown event filter returns empty queryset cleanly (200)
        unknown_resp = self.client.get(history_url + "?event=unknown_event")
        self.assertEqual(unknown_resp.status_code, 200)
        self.assertEqual(len(unknown_resp.context["events"]), 0)

    def test_toggle_favorite_api_creates_flips_preserves_notes_and_isolates_users(self):
        """POST /music/api/tracks/<id>/toggle-favorite/ creates/toggles is_favorite atomically for request.user."""
        toggle_url = reverse("music:api_track_toggle_favorite", args=[self.track_fresh.pk])

        # Anonymous redirects to login; GET rejected with 405
        self.assertEqual(self.client.post(toggle_url).status_code, 302)
        self.client.force_login(self.listener_a)
        self.assertEqual(self.client.get(toggle_url).status_code, 405)
        self.assertEqual(
            self.client.post(reverse("music:api_track_toggle_favorite", args=[999999])).status_code,
            404,
        )

        # 1st POST creates a favorite SongFeeling when none existed yet
        first_resp = self.client.post(toggle_url)
        self.assertEqual(first_resp.status_code, 200)
        first_data = first_resp.json()
        self.assertEqual(first_data["track_id"], self.track_fresh.pk)
        self.assertTrue(first_data["is_favorite"])

        feeling = SongFeeling.objects.get(listener=self.listener_a, track=self.track_fresh)
        self.assertTrue(feeling.is_favorite)

        # Attach a note & mood, then toggle off -> preserves note & mood while flipping is_favorite=False
        feeling.note = "Keep this personal reflection safe"
        feeling.save()
        feeling.moods.add(self.mood_calm)

        second_resp = self.client.post(toggle_url)
        self.assertEqual(second_resp.status_code, 200)
        self.assertFalse(second_resp.json()["is_favorite"])

        feeling.refresh_from_db()
        self.assertFalse(feeling.is_favorite)
        self.assertEqual(feeling.note, "Keep this personal reflection safe")
        self.assertEqual(list(feeling.moods.values_list("slug", flat=True)), ["calm"])
        self.assertEqual(
            SongFeeling.objects.filter(listener=self.listener_b, track=self.track_fresh).count(),
            0,
        )

    def test_my_feelings_favorites_filter_and_inline_favorite_toggle_buttons(self):
        """GET /music/my-feelings/?favorites=1 filters to favorites only and renders filter pills + toggle buttons."""
        fav_feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track_fav,
            note="Starred song",
            is_favorite=True,
        )
        fav_feeling.moods.add(self.mood_calm)

        non_fav_feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track_second,
            note="Regular reflection",
            is_favorite=False,
        )
        non_fav_feeling.moods.add(self.mood_focus)

        self.client.force_login(self.listener_a)
        resp = self.client.get(reverse("music:my_feelings_list") + "?favorites=1")
        self.assertEqual(resp.status_code, 200)
        feelings_list = list(resp.context["feelings"])
        self.assertEqual(len(feelings_list), 1)
        self.assertEqual(feelings_list[0].track_id, self.track_fav.pk)

        html = resp.content.decode("utf-8")
        self.assertIn("data-toggle-favorite", html)
        self.assertIn("?favorites=1", html)
        self.assertIn("Clair de Lune", html)
        self.assertNotIn("Study Rain", html)


class EndToEndLifecycleAndSecurityPhase5Tests(TestCase):
    """Phase 5 end-to-end Listener lifecycle, cold-start zero-state, and cross-role/cross-user security audit tests."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="p5_curator",
            email="p5_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="p5_listener_a",
            email="p5_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="p5_listener_b",
            email="p5_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.mood_calm = MoodTag.objects.get(slug="calm")
        cls.mood_sad = MoodTag.objects.get(slug="sad")

    def test_end_to_end_listener_journey_import_events_quick_feeling_mood_chat_favorite_insights_history(self):
        """Full Listener lifecycle from cold-start through import, listening events, quick-feeling, mood-chat, favorite, insights, and history."""
        self.client.force_login(self.listener_a)

        # 0. Cold-start verification (0 tracks, 0 feelings, 0 listening events — zero-division safe)
        cold_insights = self.client.get(reverse("music:sound_profile"))
        self.assertEqual(cold_insights.status_code, 200)
        self.assertEqual(cold_insights.context["total_saved_meanings"], 0)
        self.assertEqual(cold_insights.context["total_listening_minutes"], 0.0)
        self.assertTrue(
            all(item["percentage"] == 0.0 for item in cold_insights.context["mood_distribution"])
        )

        cold_history = self.client.get(reverse("music:listening_history"))
        self.assertEqual(cold_history.status_code, 200)
        self.assertEqual(len(cold_history.context["events"]), 0)

        cold_chat = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "I want something comforting and calm"}),
            content_type="application/json",
        )
        self.assertEqual(cold_chat.status_code, 200)
        self.assertEqual(cold_chat.json()["recommendations"], [])

        # Seed one generic catalog-only calm track for ranking comparison
        generic_calm = Track.objects.create(
            title="Generic Calm Piano",
            artist="Studio Ensemble",
            preview_url="https://example.com/audio/generic-calm.m4a",
            source_provider="curator",
            created_by=self.curator,
        )
        generic_calm.moods.add(self.mood_calm)

        # 1. Import a searched iTunes track
        import_resp = self.client.post(
            reverse("music:api_track_import"),
            data=json.dumps(
                {
                    "external_id": "177009911",
                    "title": "Falling Behind",
                    "artist": "Laufey",
                    "album": "Everything I Know About Love",
                    "genre": "Jazz",
                    "artwork_url": "https://is1-ssl.mzstatic.com/image/thumb/Music/falling.jpg",
                    "preview_url": "https://audio-ssl.itunes.apple.com/itunes-assets/falling.m4a",
                    "duration_seconds": 30,
                    "store_url": "https://music.apple.com/ph/album/falling-behind/177009910?i=177009911",
                    "source_provider": "itunes",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(import_resp.status_code, 201)
        imported_track_id = import_resp.json()["track"]["id"]

        # 2. Post play_start (0s), meaningful_listen (12s), and completion (30s) -> 42s = 0.7 min
        events_url = reverse("music:api_listening_events")
        for ev_type, secs in (
            ("play_start", 0),
            ("meaningful_listen", 12),
            ("completion", 30),
        ):
            ev_resp = self.client.post(
                events_url,
                data=json.dumps(
                    {
                        "track_id": imported_track_id,
                        "event_type": ev_type,
                        "listened_seconds": secs,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(ev_resp.status_code, 201)

        # 3. Check 10-second gentle check-in status (False -> submit quick-feeling -> True)
        status_url = reverse("music:api_track_checkin_status", args=[imported_track_id])
        self.assertFalse(self.client.get(status_url).json()["has_feeling"])

        qf_resp = self.client.post(
            reverse("music:api_track_quick_feeling", args=[imported_track_id]),
            data=json.dumps(
                {
                    "mood_slugs": ["calm"],
                    "note": "Comforting warm acoustic evening sanctuary",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(qf_resp.status_code, 201)
        self.assertTrue(self.client.get(status_url).json()["has_feeling"])

        # 4. Query /music/api/mood-chat/ and verify personal-meaning track ranks #1 ahead of catalog-only track
        chat_resp = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps(
                {
                    "prompt": "I'm sad, but I don't want anything too depressing. I want something comforting"
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(chat_resp.status_code, 200)
        chat_json = chat_resp.json()
        self.assertFalse(chat_json["needs_clarification"])
        recs = chat_json["recommendations"]
        self.assertGreaterEqual(len(recs), 2)
        self.assertEqual(recs[0]["id"], imported_track_id)
        self.assertIn("personal", recs[0]["explanation"].lower())

        # 5. Toggle favorite on the imported track
        fav_resp = self.client.post(
            reverse("music:api_track_toggle_favorite", args=[imported_track_id])
        )
        self.assertEqual(fav_resp.status_code, 200)
        self.assertTrue(fav_resp.json()["is_favorite"])

        # 6. Verify /music/insights/ and /music/history/ reflect the exact records & secure store links
        insights_resp = self.client.get(reverse("music:sound_profile"))
        self.assertEqual(insights_resp.status_code, 200)
        self.assertEqual(insights_resp.context["total_saved_meanings"], 1)
        self.assertEqual(insights_resp.context["favorite_count"], 1)
        self.assertEqual(insights_resp.context["meaningful_listens_count"], 1)
        self.assertEqual(insights_resp.context["completed_listens_count"], 1)
        self.assertEqual(insights_resp.context["total_listening_minutes"], 0.7)
        self.assertEqual(
            insights_resp.context["top_resonated_tracks"][0]["track"].pk,
            imported_track_id,
        )
        insights_html = insights_resp.content.decode("utf-8")
        self.assertIn("Falling Behind", insights_html)
        self.assertIn('target="_blank" rel="noopener noreferrer"', insights_html)

        history_resp = self.client.get(reverse("music:listening_history"))
        self.assertEqual(history_resp.status_code, 200)
        self.assertEqual(len(history_resp.context["events"]), 3)
        history_html = history_resp.content.decode("utf-8")
        self.assertIn("Falling Behind", history_html)
        self.assertIn('target="_blank" rel="noopener noreferrer"', history_html)

    def test_phase1_to_phase4_security_anonymous_curator_rbac_post_only_and_user_isolation(self):
        """Unauthenticated users, Curators, GET-on-POST mutations, and cross-user access attempts are strictly blocked."""
        track_a = Track.objects.create(
            title="Listener A Private Resonance",
            artist="Secret Acoustic",
            preview_url="https://example.com/audio/secret-a.m4a",
            source_provider="curator",
            created_by=self.curator,
        )
        feeling_a = SongFeeling.objects.create(
            listener=self.listener_a,
            track=track_a,
            note="Listener A secret diary entry",
            is_favorite=True,
        )
        feeling_a.moods.add(self.mood_calm)
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=track_a,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=28,
        )

        # 1. Anonymous users are redirected (302) on all Phase 1–4 views & APIs
        anon_get_urls = [
            reverse("music:sound_profile"),
            reverse("music:listening_history"),
            reverse("music:api_search") + "?q=Laufey",
            reverse("music:api_track_checkin_status", args=[track_a.pk]),
        ]
        for url in anon_get_urls:
            with self.subTest(anon_get=url):
                self.assertEqual(self.client.get(url).status_code, 302)

        anon_post_urls = [
            reverse("music:api_track_import"),
            reverse("music:api_listening_events"),
            reverse("music:api_track_quick_feeling", args=[track_a.pk]),
            reverse("music:api_track_toggle_favorite", args=[track_a.pk]),
            reverse("music:api_mood_chat"),
        ]
        for url in anon_post_urls:
            with self.subTest(anon_post=url):
                self.assertEqual(self.client.post(url).status_code, 302)

        # 2. Authenticated GET on POST-only mutation endpoints returns 405
        self.client.force_login(self.listener_a)
        for url in anon_post_urls:
            with self.subTest(get_on_post=url):
                self.assertEqual(self.client.get(url).status_code, 405)

        # 3. Curators are blocked from Listener-only views (302 -> curator dashboard) and Listener-meaning JSON APIs (403)
        self.client.force_login(self.curator)
        for listener_page in (
            reverse("music:track_discover"),
            reverse("music:my_feelings_list"),
            reverse("music:sound_profile"),
            reverse("music:listening_history"),
        ):
            with self.subTest(curator_page=listener_page):
                c_resp = self.client.get(listener_page)
                self.assertEqual(c_resp.status_code, 302)
                self.assertEqual(c_resp.url, reverse("dashboard:curator"))

        self.assertEqual(
            self.client.get(reverse("music:api_track_checkin_status", args=[track_a.pk])).status_code,
            403,
        )
        for curator_blocked_post in (
            reverse("music:api_track_quick_feeling", args=[track_a.pk]),
            reverse("music:api_track_toggle_favorite", args=[track_a.pk]),
            reverse("music:api_mood_chat"),
        ):
            with self.subTest(curator_api=curator_blocked_post):
                self.assertEqual(
                    self.client.post(
                        curator_blocked_post,
                        data=json.dumps({"mood_slugs": ["calm"], "prompt": "calm"}),
                        content_type="application/json",
                    ).status_code,
                    403,
                )

        # 4. Listener B cannot see or mutate Listener A's private meanings, insights, or history
        self.client.force_login(self.listener_b)
        b_meanings_html = self.client.get(reverse("music:my_feelings_list")).content.decode("utf-8")
        self.assertNotIn("Listener A secret diary entry", b_meanings_html)
        self.assertNotIn("Listener A Private Resonance", b_meanings_html)

        b_insights = self.client.get(reverse("music:sound_profile"))
        self.assertEqual(b_insights.context["total_saved_meanings"], 0)
        self.assertEqual(b_insights.context["favorite_count"], 0)
        self.assertNotIn("Listener A Private Resonance", b_insights.content.decode("utf-8"))

        b_history = self.client.get(reverse("music:listening_history"))
        self.assertEqual(len(b_history.context["events"]), 0)
        self.assertNotIn("Listener A Private Resonance", b_history.content.decode("utf-8"))

        # Listener B attempting to delete Listener A's SongFeeling gets 404 and leaves A's record intact
        del_attempt = self.client.post(reverse("music:song_feeling_delete", args=[feeling_a.pk]))
        self.assertEqual(del_attempt.status_code, 404)
        self.assertTrue(SongFeeling.objects.filter(pk=feeling_a.pk).exists())


class AsyncOutboxSupabaseSyncTests(TestCase):
    """Tests for dual-DB local_fallback outbox buffering and throttled recovery sync."""

    databases = "__all__"

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="outbox_curator",
            email="outbox_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener = User.objects.create_user(
            username="outbox_listener",
            email="outbox_listener@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.mood_calm = MoodTag.objects.get(slug="calm")
        cls.mood_focus = MoodTag.objects.get(slug="focus")
        cls.track = Track.objects.create(
            title="Midnight Outbox Echo",
            artist="Resilient Ensemble",
            album="Offline Sessions",
            genre="Ambient",
            preview_url="https://audio-ssl.itunes.apple.com/preview-outbox.m4a",
            store_url="https://music.apple.com/ph/album/midnight-outbox/1",
            source_provider=Track.SOURCE_ITUNES,
            external_id="outbox-itunes-1",
            created_by=cls.curator,
        )

    def test_song_feeling_save_queues_in_local_fallback_on_operational_error_and_syncs_on_recovery(self):
        """
        Simulated Supabase OperationalError during SongFeeling creation buffers in local_fallback
        SyncOutbox, and `sync_outbox --once` replays it cleanly and idempotently upon recovery.
        """
        self.client.force_login(self.listener)
        upsert_url = reverse("music:song_feeling_upsert", args=[self.track.pk])

        with patch.object(
            SongFeeling,
            "save",
            side_effect=OperationalError("Simulated Supabase pooler disconnect"),
        ):
            response = self.client.post(
                upsert_url,
                {
                    "moods": [self.mood_calm.pk, self.mood_focus.pk],
                    "note": "Buffered safely while Supabase was unreachable",
                    "is_favorite": "on",
                },
                follow=True,
            )

        self.assertRedirects(response, reverse("music:my_feelings_list"))
        messages_list = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("queued locally" in msg for msg in messages_list))

        # Primary DB has zero SongFeeling rows; local_fallback outbox holds 1 pending row
        self.assertEqual(SongFeeling.objects.using("default").count(), 0)
        pending_entries = SyncOutbox.objects.using("local_fallback").filter(
            status=SyncOutbox.Status.PENDING
        )
        self.assertEqual(pending_entries.count(), 1)
        entry = pending_entries.first()
        self.assertEqual(entry.event_type, SyncOutbox.EventType.SONG_FEELING_UPSERT)
        self.assertEqual(
            entry.natural_key,
            f"song_feeling:{self.listener.username}:{self.track.pk}",
        )
        self.assertEqual(entry.payload["username"], self.listener.username)
        self.assertEqual(entry.payload["track_id"], self.track.pk)
        self.assertEqual(entry.payload["mood_slugs"], ["calm", "focus"])
        self.assertTrue(entry.payload["is_favorite"])

        # Once Supabase recovers, `sync_outbox --once` replays it cleanly into default
        stdout_buf = io.StringIO()
        call_command("sync_outbox", "--once", "--delay", "0", stdout=stdout_buf)

        self.assertEqual(SongFeeling.objects.using("default").count(), 1)
        synced_feeling = SongFeeling.objects.using("default").get(
            listener=self.listener,
            track=self.track,
        )
        self.assertEqual(synced_feeling.note, "Buffered safely while Supabase was unreachable")
        self.assertTrue(synced_feeling.is_favorite)
        self.assertCountEqual(
            list(synced_feeling.moods.all()),
            [self.mood_calm, self.mood_focus],
        )

        entry.refresh_from_db(using="local_fallback")
        self.assertEqual(entry.status, SyncOutbox.Status.SYNCED)
        self.assertIsNotNone(entry.synced_at)

        # Re-running sync_outbox --once remains idempotent
        call_command("sync_outbox", "--once", "--delay", "0", stdout=io.StringIO())
        self.assertEqual(SongFeeling.objects.using("default").count(), 1)

    def test_listening_event_and_quick_feeling_fallback_on_interface_error_and_sync(self):
        """InterfaceError on JSON API writes returns 202 queued and replays via sync_outbox --once."""
        self.client.force_login(self.listener)

        with patch.object(
            ListeningEvent,
            "save",
            side_effect=InterfaceError("Simulated closed PostgreSQL connection"),
        ):
            ev_resp = self.client.post(
                reverse("music:api_listening_events"),
                data=json.dumps(
                    {
                        "track_id": self.track.pk,
                        "event_type": ListeningEvent.EventType.MEANINGFUL_LISTEN,
                        "listened_seconds": 18,
                    }
                ),
                content_type="application/json",
            )

        self.assertEqual(ev_resp.status_code, 202)
        ev_body = ev_resp.json()
        self.assertEqual(ev_body["status"], "queued")
        self.assertTrue(ev_body["queued"])

        with patch.object(
            SongFeeling,
            "save",
            side_effect=InterfaceError("Simulated closed PostgreSQL connection"),
        ):
            qf_resp = self.client.post(
                reverse("music:api_track_quick_feeling", args=[self.track.pk]),
                data=json.dumps({"mood_slugs": ["calm"], "note": "Quick offline check-in"}),
                content_type="application/json",
            )

        self.assertEqual(qf_resp.status_code, 202)
        self.assertTrue(qf_resp.json()["queued"])
        self.assertEqual(
            SyncOutbox.objects.using("local_fallback")
            .filter(status=SyncOutbox.Status.PENDING)
            .count(),
            2,
        )

        call_command("sync_outbox", "--once", "--delay", "0", stdout=io.StringIO())

        self.assertEqual(ListeningEvent.objects.using("default").count(), 1)
        self.assertEqual(SongFeeling.objects.using("default").count(), 1)
        self.assertEqual(
            SyncOutbox.objects.using("local_fallback")
            .filter(status=SyncOutbox.Status.PENDING)
            .count(),
            0,
        )
        self.assertEqual(
            SyncOutbox.objects.using("local_fallback")
            .filter(status=SyncOutbox.Status.SYNCED)
            .count(),
            2,
        )

    def test_throttled_batch_drain_and_deferral_when_primary_unreachable(self):
        """Batch worker caps at 5 items per batch, sleeps 0.3s between writes, and defers if offline."""
        base_dt = timezone.now()
        for idx in range(7):
            event_ts = (base_dt + timedelta(seconds=idx)).isoformat()
            enqueue_outbox_event(
                event_type=SyncOutbox.EventType.LISTENING_EVENT_CREATE,
                natural_key=build_listening_event_natural_key(
                    self.listener.username,
                    self.track.pk,
                    ListeningEvent.EventType.PLAY_START,
                    event_ts,
                    nonce=f"n{idx}",
                ),
                payload={
                    "username": self.listener.username,
                    "track_id": self.track.pk,
                    "event_type": ListeningEvent.EventType.PLAY_START,
                    "listened_seconds": idx + 1,
                    "recorded_at": event_ts,
                },
            )

        with patch(
            "music.services.outbox_sync.is_primary_db_reachable",
            return_value=(False, "Primary database unreachable"),
        ):
            deferred_res = drain_outbox_batch(batch_size=5, write_delay=0.3)

        self.assertFalse(deferred_res.reachable)
        self.assertEqual(deferred_res.synced, 0)
        self.assertEqual(deferred_res.deferred, 5)
        self.assertEqual(ListeningEvent.objects.using("default").count(), 0)

        with patch("music.services.outbox_sync.time.sleep") as mock_sleep:
            batch_one = drain_outbox_batch(batch_size=5, write_delay=0.3)

        self.assertTrue(batch_one.reachable)
        self.assertEqual(batch_one.synced, 5)
        self.assertEqual(mock_sleep.call_count, 4)
        mock_sleep.assert_called_with(0.3)
        self.assertEqual(
            SyncOutbox.objects.using("local_fallback")
            .filter(status=SyncOutbox.Status.PENDING)
            .count(),
            2,
        )

        with patch("music.services.outbox_sync.time.sleep") as mock_sleep_two:
            batch_two = drain_outbox_batch(batch_size=5, write_delay=0.3)

        self.assertEqual(batch_two.synced, 2)
        self.assertEqual(mock_sleep_two.call_count, 1)
        self.assertEqual(ListeningEvent.objects.using("default").count(), 7)

    def test_sync_status_api_and_navbar_pill_rendering(self):
        """Sync status endpoint requires auth, reports queue counts/DB health, and base.html renders pill."""
        sync_url = reverse("music:api_sync_status")
        self.assertEqual(self.client.get(sync_url).status_code, 302)

        self.client.force_login(self.listener)
        enqueue_outbox_event(
            event_type=SyncOutbox.EventType.SONG_FEELING_TOGGLE_FAVORITE,
            natural_key=f"song_feeling:{self.listener.username}:{self.track.pk}",
            payload={"username": self.listener.username, "track_id": self.track.pk},
        )

        status_resp = self.client.get(sync_url)
        self.assertEqual(status_resp.status_code, 200)
        status_json = status_resp.json()
        self.assertEqual(status_json["status"], "ok")
        self.assertEqual(status_json["pending_count"], 1)
        self.assertTrue(status_json["db_healthy"])

        page_html = self.client.get(reverse("dashboard:listener")).content.decode("utf-8")
        self.assertIn('id="empath-sync-status-pill"', page_html)
        self.assertIn(f'data-sync-status-url="{sync_url}"', page_html)
        self.assertIn("js/sync_status.js", page_html)

    def test_background_worker_disabled_during_test_runs(self):
        """Auto-starting AppConfig outbox thread is disabled during test runs and CLI commands."""
        self.assertFalse(should_start_outbox_worker(["manage.py", "test"], {}))
        self.assertFalse(should_start_outbox_worker(["pytest"], {}))
        self.assertFalse(should_start_outbox_worker(["manage.py", "sync_outbox"], {}))
        self.assertFalse(
            should_start_outbox_worker(
                ["gunicorn", "config.wsgi:application"],
                {"EMPATH_DISABLE_OUTBOX_WORKER": "1"},
            )
        )
        self.assertTrue(should_start_outbox_worker(["gunicorn", "config.wsgi:application"], {}))


class DynamicQueueRetrievalAndRefillTests(TestCase):
    """Automated unit and API tests for dynamic queue candidate retrieval, scoring, diversity, and refill."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="dynq_curator",
            email="dynq_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="dynq_listener_a",
            email="dynq_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="dynq_listener_b",
            email="dynq_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.calm = MoodTag.objects.get(slug="calm")
        cls.focus = MoodTag.objects.get(slug="focus")
        cls.sad = MoodTag.objects.get(slug="sad")
        cls.happy = MoodTag.objects.get(slug="happy")

        cls.seed_track = Track.objects.create(
            title="Seed Nocturne",
            artist="Seed Pianist",
            album="Midnight Keys",
            genre="Classical",
            preview_url="https://example.com/audio/seed-nocturne.mp3",
            created_by=cls.curator,
        )
        cls.seed_track.moods.set([cls.calm])

    def test_multi_source_retrieval_excludes_unplayable_excluded_ids_and_avoided_moods(self):
        """1. Candidate retrieval excludes unplayable tracks, seed/excluded_ids, and avoided_moods without remote calls."""
        playable_good = Track.objects.create(
            title="Calm Rain",
            artist="Ambient Studio",
            preview_url="https://example.com/audio/calm-rain.mp3",
            created_by=self.curator,
        )
        playable_good.moods.set([self.calm])

        queued_excluded = Track.objects.create(
            title="Already Queued",
            artist="Queue Artist",
            preview_url="https://example.com/audio/already-queued.mp3",
            created_by=self.curator,
        )
        queued_excluded.moods.set([self.calm])

        missing_preview = Track.objects.create(
            title="Silent Entry",
            artist="No Audio",
            preview_url="",
            created_by=self.curator,
        )
        missing_preview.moods.set([self.calm])

        unsafe_scheme = Track.objects.create(
            title="Unsafe Scheme",
            artist="Bad URL",
            preview_url="ftp://files.example.com/unsafe.mp3",
            created_by=self.curator,
        )

        itunes_without_store = Track.objects.create(
            title="Unattributed iTunes Preview",
            artist="External Artist",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/unattributed.m4a",
            store_url="",
            source_provider=Track.SOURCE_ITUNES,
            external_id="unattr-9001",
            created_by=self.curator,
        )

        avoided_catalog_track = Track.objects.create(
            title="Heartbreak Ballad",
            artist="Senti Singer",
            preview_url="https://example.com/audio/heartbreak.mp3",
            created_by=self.curator,
        )
        avoided_catalog_track.moods.set([self.calm, self.sad])

        avoided_personal_note_track = Track.objects.create(
            title="Hidden Grief",
            artist="Indie Duo",
            preview_url="https://example.com/audio/hidden-grief.mp3",
            created_by=self.curator,
        )
        SongFeeling.objects.create(
            listener=self.listener_a,
            track=avoided_personal_note_track,
            note="Malungkot at heartbroken memory",
        )

        with patch("music.services.itunes.urlopen") as mock_urlopen:
            ctx = retrieve_queue_candidates(
                self.listener_a,
                seed_track=self.seed_track,
                excluded_ids=[queued_excluded.pk],
                target_mood="calm",
                avoided_moods=["sad"],
            )
            mock_urlopen.assert_not_called()

        retrieved_ids = {item.track.pk for item in ctx.candidates}
        self.assertIn(playable_good.pk, retrieved_ids)
        self.assertNotIn(self.seed_track.pk, retrieved_ids)
        self.assertNotIn(queued_excluded.pk, retrieved_ids)
        self.assertNotIn(missing_preview.pk, retrieved_ids)
        self.assertNotIn(unsafe_scheme.pk, retrieved_ids)
        self.assertNotIn(itunes_without_store.pk, retrieved_ids)
        self.assertNotIn(avoided_catalog_track.pk, retrieved_ids)
        self.assertNotIn(avoided_personal_note_track.pk, retrieved_ids)

    def test_personal_song_feeling_outranks_generic_catalog_and_early_skip_penalizes_rank(self):
        """2. Personal SongFeeling outranks generic catalog matches while early_skip penalizes rank."""
        personal_track = Track.objects.create(
            title="Personal Sanctuary",
            artist="Artist One",
            preview_url="https://example.com/audio/personal.mp3",
            created_by=self.curator,
        )
        personal_feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=personal_track,
            note="Helps me breathe and unwind.",
        )
        personal_feeling.moods.set([self.calm])

        other_users_track = Track.objects.create(
            title="Other User Feeling Only",
            artist="Artist Two",
            preview_url="https://example.com/audio/other-user.mp3",
            created_by=self.curator,
        )
        other_feeling = SongFeeling.objects.create(
            listener=self.listener_b,
            track=other_users_track,
            note="Listener B private meaning.",
            is_favorite=True,
        )
        other_feeling.moods.set([self.calm])

        catalog_vibe_track = Track.objects.create(
            title="Catalog Calm Match",
            artist="Artist Three",
            preview_url="https://example.com/audio/catalog-calm.mp3",
            created_by=self.curator,
        )
        catalog_vibe_track.moods.set([self.calm])

        skipped_vibe_track = Track.objects.create(
            title="Skipped Calm Match",
            artist="Artist Four",
            preview_url="https://example.com/audio/skipped-calm.mp3",
            created_by=self.curator,
        )
        skipped_vibe_track.moods.set([self.calm])
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=skipped_vibe_track,
            event_type=ListeningEvent.EventType.EARLY_SKIP,
            listened_seconds=2,
        )

        results = retrieve_dynamic_queue(
            self.listener_a,
            seed_track=self.seed_track,
            limit=10,
        )
        by_id = {item["id"]: item for item in results}
        ordered_ids = [item["id"] for item in results]

        self.assertEqual(ordered_ids[0], personal_track.pk)
        self.assertEqual(by_id[personal_track.pk]["reason"], REASON_SAVED_FEELING)
        self.assertEqual(by_id[catalog_vibe_track.pk]["reason"], REASON_SIMILAR_VIBE)
        self.assertEqual(by_id[other_users_track.pk]["reason"], REASON_NOVELTY)

        # Personal meaning > catalog mood match > unplayed generic track > early-skipped track
        self.assertGreater(by_id[personal_track.pk]["score"], by_id[catalog_vibe_track.pk]["score"])
        self.assertGreater(by_id[catalog_vibe_track.pk]["score"], by_id[other_users_track.pk]["score"])
        self.assertGreater(by_id[other_users_track.pk]["score"], by_id[skipped_vibe_track.pk]["score"])
        self.assertLess(
            ordered_ids.index(personal_track.pk),
            ordered_ids.index(catalog_vibe_track.pk),
        )
        self.assertLess(
            ordered_ids.index(catalog_vibe_track.pk),
            ordered_ids.index(skipped_vibe_track.pk),
        )

    def test_artist_diversity_prevents_more_than_two_consecutive_tracks_when_alternatives_exist(self):
        """3. Greedy diversity re-ranking caps consecutive same-artist runs at <= 2 when alternatives exist."""
        dominant_tracks = []
        for idx in range(4):
            t = Track.objects.create(
                title=f"Laufey Song {idx + 1}",
                artist="Laufey",
                preview_url=f"https://example.com/audio/laufey-{idx + 1}.mp3",
                created_by=self.curator,
            )
            t.moods.set([self.calm])
            f = SongFeeling.objects.create(
                listener=self.listener_a,
                track=t,
                note=f"Saved feeling {idx + 1}",
            )
            f.moods.set([self.calm])
            dominant_tracks.append(t)

        alt_one = Track.objects.create(
            title="Alt Artist One",
            artist="Cup of Joe",
            preview_url="https://example.com/audio/coj-1.mp3",
            created_by=self.curator,
        )
        alt_one.moods.set([self.calm])

        alt_two = Track.objects.create(
            title="Alt Artist Two",
            artist="Up Dharma Down",
            preview_url="https://example.com/audio/udd-1.mp3",
            created_by=self.curator,
        )
        alt_two.moods.set([self.calm])

        batch = retrieve_dynamic_queue(
            self.listener_a,
            seed_track=self.seed_track,
            limit=6,
        )
        artists = [item["artist"] for item in batch]
        self.assertEqual(len(artists), 6)

        max_consecutive = 0
        current_run = 0
        prev_artist = None
        for art in artists:
            if art == prev_artist:
                current_run += 1
            else:
                current_run = 1
                prev_artist = art
            max_consecutive = max(max_consecutive, current_run)

        self.assertLessEqual(max_consecutive, 2)

        # Also respects existing_artists tail at the end of the current Up Next queue
        tail_continued = retrieve_dynamic_queue(
            self.listener_a,
            seed_track=self.seed_track,
            existing_artists=["Laufey", "Laufey"],
            limit=4,
        )
        self.assertTrue(tail_continued)
        self.assertNotEqual(tail_continued[0]["artist"], "Laufey")

    def test_queue_refill_endpoint_enforces_auth_csrf_and_returns_valid_auto_tracks(self):
        """4. POST /music/api/queue/refill/ enforces login & CSRF, clamps limit, and returns valid JSON tracks."""
        refill_url = reverse("music:api_queue_refill")
        self.assertEqual(refill_url, "/music/api/queue/refill/")

        track_one = Track.objects.create(
            title="Refill Track Alpha",
            artist="Alpha Band",
            album="Alpha LP",
            preview_url="https://example.com/audio/alpha.mp3",
            artwork_url="https://example.com/art/alpha.jpg",
            duration_seconds=30,
            created_by=self.curator,
        )
        track_one.moods.set([self.calm, self.focus])
        feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=track_one,
            note="Deep study calm",
            is_favorite=True,
        )
        feeling.moods.set([self.calm])

        track_two = Track.objects.create(
            title="Refill Track Beta",
            artist="Beta Artist",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/beta.m4a",
            store_url="https://music.apple.com/ph/album/beta/100?i=101",
            source_provider=Track.SOURCE_ITUNES,
            external_id="beta-101",
            created_by=self.curator,
        )
        track_two.moods.set([self.calm])

        # Unauthenticated POST redirects to login
        anon_resp = self.client.post(
            refill_url,
            data=json.dumps({"seed_track_id": self.seed_track.pk}),
            content_type="application/json",
        )
        self.assertEqual(anon_resp.status_code, 302)

        # CSRF enforcement check
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.listener_a)
        csrf_blocked = csrf_client.post(
            refill_url,
            data=json.dumps({"seed_track_id": self.seed_track.pk}),
            content_type="application/json",
        )
        self.assertEqual(csrf_blocked.status_code, 403)

        self.client.force_login(self.listener_a)

        # GET rejected with 405
        self.assertEqual(self.client.get(refill_url).status_code, 405)

        # Malformed JSON rejected with 400
        bad_json = self.client.post(
            refill_url,
            data="not-json",
            content_type="application/json",
        )
        self.assertEqual(bad_json.status_code, 400)

        # Valid POST clamps limit (99 -> 25) and returns serialized auto-queue tracks
        ok_resp = self.client.post(
            refill_url,
            data=json.dumps(
                {
                    "seed_track_id": self.seed_track.pk,
                    "excluded_ids": [self.seed_track.pk],
                    "existing_artists": ["Seed Pianist"],
                    "target_mood": "calm",
                    "avoided_moods": ["sad"],
                    "limit": 99,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ok_resp.status_code, 200)
        payload = ok_resp.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["limit"], 25)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(len(payload["tracks"]), 2)

        first = payload["tracks"][0]
        self.assertEqual(first["id"], track_one.pk)
        for required_key in (
            "id",
            "title",
            "artist",
            "album",
            "preview_url",
            "artwork_url",
            "duration_seconds",
            "source_provider",
            "store_url",
            "moods",
            "reason",
            "score",
            "is_auto",
        ):
            self.assertIn(required_key, first)
        self.assertTrue(first["is_auto"])
        self.assertEqual(first["reason"], REASON_SAVED_FEELING)
        self.assertCountEqual(first["moods"], ["calm", "focus"])

        # Verify Up Next drawer template exposes the refill endpoint URL & status region
        discover_html = self.client.get(reverse("music:track_discover")).content.decode("utf-8")
        self.assertIn(f'data-queue-refill-url="{refill_url}"', discover_html)
        self.assertIn('id="empath-queue-refill-status"', discover_html)


class MoodAutoplayAndSearchSeedQueueTests(TestCase):
    """Tests for unsaved search-seed dynamic queue bridging and mood-prompt autoplay queue generation."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="mseed_curator",
            email="mseed_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="mseed_listener_a",
            email="mseed_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="mseed_listener_b",
            email="mseed_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.calm = MoodTag.objects.get(slug="calm")
        cls.sad = MoodTag.objects.get(slug="sad")
        cls.happy = MoodTag.objects.get(slug="happy")
        cls.energy = MoodTag.objects.get(slug="energy")
        cls.love = MoodTag.objects.get(slug="love")

    def test_refill_with_unsaved_search_seed_deduplicates_and_diversifies_playable_tracks(self):
        """1. POST /music/api/queue/refill/ with seed_title/seed_artist/seed_genre (seed_track_id=None) deduplicates and diversifies."""
        # Exact same title + artist as the unsaved search seed -> must be excluded from Up Next
        duplicate_seed_in_db = Track.objects.create(
            title="NOT CUTE ANYMORE",
            artist="ILLIT",
            genre="K-Pop",
            preview_url="https://example.com/audio/not-cute-anymore.mp3",
            created_by=self.curator,
        )
        duplicate_seed_in_db.moods.set([self.happy, self.energy])

        # 3 playable tracks by the same searched artist ("ILLIT") to test <= 2 consecutive artist diversity
        illit_tracks = []
        for idx, song_name in enumerate(("Magnetic", "Cherish (My Love)", "Tick-Tack")):
            tr = Track.objects.create(
                title=song_name,
                artist="ILLIT",
                genre="K-Pop",
                preview_url=f"https://example.com/audio/illit-{idx + 1}.mp3",
                created_by=self.curator,
            )
            tr.moods.set([self.happy, self.energy])
            illit_tracks.append(tr)

        #Genre-aligned playable tracks by alternative artists
        alt_kpop = Track.objects.create(
            title="Super Shy",
            artist="NewJeans",
            genre="K-Pop",
            preview_url="https://example.com/audio/super-shy.mp3",
            created_by=self.curator,
        )
        alt_kpop.moods.set([self.happy])

        alt_pop = Track.objects.create(
            title="Salamin, Salamin",
            artist="BINI",
            genre="Pop",
            preview_url="https://example.com/audio/salamin.mp3",
            created_by=self.curator,
        )
        feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=alt_pop,
            note="Instant happy energy booster",
            is_favorite=True,
        )
        feeling.moods.set([self.happy])

        # Unplayable track must never enter Up Next
        unplayable = Track.objects.create(
            title="Unplayable Demo",
            artist="ILLIT",
            genre="K-Pop",
            preview_url="",
            created_by=self.curator,
        )

        self.client.force_login(self.listener_a)
        refill_url = reverse("music:api_queue_refill")

        with patch("music.services.itunes.urlopen") as mock_urlopen:
            resp = self.client.post(
                refill_url,
                data=json.dumps(
                    {
                        "seed_track_id": None,
                        "seed_title": "  not cute anymore ",
                        "seed_artist": " ILLIT ",
                        "seed_genre": "K-Pop",
                        "excluded_ids": [],
                        "existing_artists": ["ILLIT"],
                        "limit": 10,
                    }
                ),
                content_type="application/json",
            )
            mock_urlopen.assert_not_called()

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIsNone(body["seed_track_id"])
        self.assertEqual(body["seed_title"], "not cute anymore")
        self.assertEqual(body["seed_artist"], "ILLIT")
        self.assertEqual(body["seed_genre"], "K-Pop")

        tracks = body["tracks"]
        returned_ids = [t["id"] for t in tracks]
        self.assertEqual(len(returned_ids), len(set(returned_ids)))
        self.assertNotIn(duplicate_seed_in_db.pk, returned_ids)
        self.assertNotIn(unplayable.pk, returned_ids)
        self.assertIn(alt_pop.pk, returned_ids)
        self.assertIn(alt_kpop.pk, returned_ids)

        for item in tracks:
            self.assertTrue(item["preview_url"])
            self.assertTrue(item["is_auto"])
            self.assertTrue(bool(item["reason"]))

        # Verify artist diversity spacing (including seed tail "ILLIT"): never > 2 consecutive by same artist
        sequence_with_seed = ["ILLIT"] + [t["artist"] for t in tracks]
        max_run = 0
        cur_run = 0
        prev_art = None
        for art in sequence_with_seed:
            if art == prev_art:
                cur_run += 1
            else:
                cur_run = 1
                prev_art = art
            max_run = max(max_run, cur_run)
        self.assertLessEqual(max_run, 2)

    def test_refill_with_target_mood_and_avoided_moods_prioritizes_personal_feelings(self):
        """2. POST /music/api/queue/refill/ with target_mood + avoided_moods prioritizes SongFeelings and excludes avoided moods."""
        personal_calm = Track.objects.create(
            title="Quiet Harbor",
            artist="Harbor Strings",
            genre="Ambient",
            preview_url="https://example.com/audio/quiet-harbor.mp3",
            created_by=self.curator,
        )
        f_calm = SongFeeling.objects.create(
            listener=self.listener_a,
            track=personal_calm,
            note="Comforting calm sanctuary",
        )
        f_calm.moods.set([self.calm])

        catalog_calm = Track.objects.create(
            title="Morning Mist",
            artist="Forest Piano",
            genre="Classical",
            preview_url="https://example.com/audio/morning-mist.mp3",
            created_by=self.curator,
        )
        catalog_calm.moods.set([self.calm])

        avoided_sad_catalog = Track.objects.create(
            title="Rainy Goodbyes",
            artist="Blue Quartet",
            preview_url="https://example.com/audio/rainy-goodbyes.mp3",
            created_by=self.curator,
        )
        avoided_sad_catalog.moods.set([self.calm, self.sad])

        avoided_sad_personal = Track.objects.create(
            title="Bittersweet Echo",
            artist="Echo Duo",
            preview_url="https://example.com/audio/bittersweet.mp3",
            created_by=self.curator,
        )
        avoided_sad_personal.moods.set([self.calm])
        f_sad = SongFeeling.objects.create(
            listener=self.listener_a,
            track=avoided_sad_personal,
            note="Too sad right now",
        )
        f_sad.moods.set([self.sad])

        self.client.force_login(self.listener_a)
        resp = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps(
                {
                    "seed_track_id": None,
                    "target_mood": "calm",
                    "avoided_moods": ["sad"],
                    "limit": 10,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        tracks = payload["tracks"]
        ids = [t["id"] for t in tracks]

        self.assertGreaterEqual(len(tracks), 2)
        self.assertEqual(ids[0], personal_calm.pk)
        self.assertEqual(tracks[0]["reason"], REASON_SAVED_FEELING)
        self.assertIn(catalog_calm.pk, ids)
        self.assertLess(ids.index(personal_calm.pk), ids.index(catalog_calm.pk))
        self.assertNotIn(avoided_sad_catalog.pk, ids)
        self.assertNotIn(avoided_sad_personal.pk, ids)

    def test_mood_chat_returns_autoplay_track_and_strict_playable_queue_without_breaking_clarify_or_empty(self):
        """3. POST /music/api/mood-chat/ returns #1 autoplay_track & playable_queue when matched, and empty on clarify/unplayable."""
        comfort_personal = Track.objects.create(
            title="Warm Blanket",
            artist="Soft Keys",
            preview_url="https://example.com/audio/warm-blanket.mp3",
            created_by=self.curator,
        )
        f_comfort = SongFeeling.objects.create(
            listener=self.listener_a,
            track=comfort_personal,
            note="Comforting calm song after a hard day",
        )
        f_comfort.moods.set([self.calm])

        comfort_catalog = Track.objects.create(
            title="Evening Tea",
            artist="LoFi Lounge",
            preview_url="https://example.com/audio/evening-tea.mp3",
            created_by=self.curator,
        )
        comfort_catalog.moods.set([self.calm])

        sad_unwanted = Track.objects.create(
            title="Crying Alone",
            artist="Tearful Ballads",
            preview_url="https://example.com/audio/crying-alone.mp3",
            created_by=self.curator,
        )
        sad_unwanted.moods.set([self.sad])

        love_unplayable_only = Track.objects.create(
            title="Silent Serenade",
            artist="Acoustic Poet",
            preview_url="",
            created_by=self.curator,
        )
        love_unplayable_only.moods.set([self.love])

        self.client.force_login(self.listener_a)
        chat_url = reverse("music:api_mood_chat")

        # Resolved mood with playable matches returns #1 autoplay_track + remaining playable_queue
        comfort_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "I'm sad, but don't play sad songs, give me something comforting"}),
            content_type="application/json",
        )
        self.assertEqual(comfort_resp.status_code, 200)
        comfort_data = comfort_resp.json()
        self.assertFalse(comfort_data["needs_clarification"])
        self.assertIsNotNone(comfort_data["autoplay_track"])
        self.assertEqual(comfort_data["autoplay_track"]["id"], comfort_personal.pk)
        playable_ids = [t["id"] for t in comfort_data["playable_queue"]]
        self.assertEqual(playable_ids, [comfort_personal.pk, comfort_catalog.pk])
        self.assertNotIn(sad_unwanted.pk, playable_ids)

        # Ambiguous prompt returns needs_clarification=True with empty playable_queue (never interrupts playback)
        clarify_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "idk play whatever"}),
            content_type="application/json",
        )
        self.assertEqual(clarify_resp.status_code, 200)
        clarify_data = clarify_resp.json()
        self.assertTrue(clarify_data["needs_clarification"])
        self.assertIsNone(clarify_data["autoplay_track"])
        self.assertEqual(clarify_data["playable_queue"], [])

        # Mood with only unplayable tracks returns autoplay_track=None & playable_queue=[] instead of random off-mood audio
        unplayable_mood_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "♡ Falling in love"}),
            content_type="application/json",
        )
        self.assertEqual(unplayable_mood_resp.status_code, 200)
        unplayable_data = unplayable_mood_resp.json()
        self.assertFalse(unplayable_data["needs_clarification"])
        self.assertIsNone(unplayable_data["autoplay_track"])
        self.assertEqual(unplayable_data["playable_queue"], [])
        self.assertEqual(len(unplayable_data["recommendations"]), 1)
        self.assertEqual(unplayable_data["recommendations"][0]["id"], love_unplayable_only.pk)

    def test_mood_chat_forms_prevent_get_reload_and_populate_autoplay_on_cold_start_catalog(self):
        """4. Dashboard & Discover mood forms enforce method='post' data-no-pjax, and untagged playable catalog tracks still populate autoplay_track."""
        untagged_playable = Track.objects.create(
            title="Midnight City Lights",
            artist="Neon Synth",
            genre="Pop",
            preview_url="https://example.com/audio/midnight-city-lights.mp3",
            created_by=self.curator,
        )

        self.client.force_login(self.listener_a)
        chat_url = reverse("music:api_mood_chat")

        for page_url in (reverse("dashboard:listener"), reverse("music:track_discover")):
            html = self.client.get(page_url).content.decode("utf-8")
            self.assertIn("data-mood-chat-form", html)
            self.assertIn("data-no-pjax", html)
            self.assertIn('method="post"', html)
            self.assertIn(f'action="{chat_url}"', html)

        # Quick mood chip on cold-start catalog (where playable tracks lack MoodTag M2M rows) still populates autoplay_track
        chip_resp = self.client.post(
            chat_url,
            data=json.dumps({"prompt": "☀ Lift me up"}),
            content_type="application/json",
        )
        self.assertEqual(chip_resp.status_code, 200)
        chip_data = chip_resp.json()
        self.assertFalse(chip_data["needs_clarification"])
        self.assertIsNotNone(chip_data["autoplay_track"])
        self.assertEqual(chip_data["autoplay_track"]["id"], untagged_playable.pk)
        self.assertEqual(chip_data["playable_queue"][0]["id"], untagged_playable.pk)









class ComprehensiveSystemQAAuditTests(TestCase):
    """
    Comprehensive QA audit regression suite covering:
    1. Full endpoint 400/404/405/500 sweep under DEBUG=True & DEBUG=False
    2. Quick-feeling popover (`moods` & `mood_slugs`) contract
    3. Multi-signal queue scoring, behavioral boosts/penalties, & EN/Taglish negations
    4. Provider timeout/HTTP fallbacks, Preview unavailable, & clarification prompts
    5. Atomic DB rollback, CSRF (`enforce_csrf_checks=True`), RBAC (`403`/`302`), IDOR, & XSS escaping
    6. Frontend JS async race protection, manual queue priority, 10s check-in clock, & focus/Escape UX
    """

    databases = "__all__"

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="qa_curator",
            email="qa_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="qa_listener_a",
            email="qa_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="qa_listener_b",
            email="qa_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.calm = MoodTag.objects.get(slug="calm")
        cls.focus = MoodTag.objects.get(slug="focus")
        cls.sad = MoodTag.objects.get(slug="sad")
        cls.happy = MoodTag.objects.get(slug="happy")
        cls.energy = MoodTag.objects.get(slug="energy")
        cls.love = MoodTag.objects.get(slug="love")

        cls.playable_track = Track.objects.create(
            title="QA Sanctuary Piano",
            artist="QA Ensemble",
            album="Midnight Indigo",
            genre="Classical",
            preview_url="https://example.com/audio/qa-sanctuary.mp3",
            artwork_url="https://example.com/art/qa-sanctuary.jpg",
            created_by=cls.curator,
        )
        cls.playable_track.moods.set([cls.calm])

        cls.feeling_a = SongFeeling.objects.create(
            listener=cls.listener_a,
            track=cls.playable_track,
            note="Quiet gentle evening reflection",
            is_favorite=True,
        )
        cls.feeling_a.moods.set([cls.calm])

    def test_endpoint_400_and_500_sweep_under_debug_true_and_false(self):
        """1. Sweep all HTML & JSON routes under DEBUG=True and DEBUG=False for malformed, empty, invalid-type, NUL-byte, and boundary/overflow IDs."""
        hosts = ["testserver", "localhost", "127.0.0.1"]
        overflow_id = 999999999999999999999999999999
        missing_id = 999999

        json_post_endpoints = [
            reverse("music:api_track_import"),
            reverse("music:api_listening_events"),
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            reverse("music:api_mood_chat"),
            reverse("music:api_queue_refill"),
        ]

        for debug_flag in (True, False):
            with self.subTest(debug=debug_flag), override_settings(
                DEBUG=debug_flag,
                ALLOWED_HOSTS=hosts,
            ):
                anon_client = Client(raise_request_exception=False)
                listener_client = Client(raise_request_exception=False)
                curator_client = Client(raise_request_exception=False)
                listener_client.force_login(self.listener_a)
                curator_client.force_login(self.curator)

                # Guest routes
                for guest_url in (reverse("login"), reverse("signup")):
                    resp = anon_client.get(guest_url)
                    self.assertEqual(resp.status_code, 200)

                # Listener HTML + GET API routes (including NUL-byte & unusual query strings)
                listener_get_urls = [
                    reverse("dashboard:router"),
                    reverse("dashboard:listener"),
                    reverse("dashboard:profile"),
                    reverse("music:track_discover"),
                    reverse("music:track_discover") + "?q=calm%00piano&mood=calm%00",
                    reverse("music:song_feeling_upsert", args=[self.playable_track.pk]),
                    reverse("music:my_feelings_list"),
                    reverse("music:my_feelings_list") + "?q=study%00&favorites=1&mood=calm",
                    reverse("music:song_feeling_delete", args=[self.feeling_a.pk]),
                    reverse("music:sound_profile"),
                    reverse("music:listening_history"),
                    reverse("music:listening_history") + "?event=invalid%00type&page=9999",
                    reverse("music:api_search") + "?q=",
                    reverse("music:api_track_checkin_status", args=[self.playable_track.pk]),
                    reverse("music:api_sync_status"),
                ]
                for url in listener_get_urls:
                    resp = listener_client.get(url)
                    self.assertLess(resp.status_code, 500, f"500 error on GET {url} (DEBUG={debug_flag})")
                    if url != reverse("music:listening_history") + "?event=invalid%00type&page=9999":
                        self.assertIn(resp.status_code, (200, 302), f"Unexpected status {resp.status_code} on {url}")
                    else:
                        # Out-of-range page on ListView returns clean 404, never 500
                        self.assertEqual(resp.status_code, 404)

                # Curator HTML routes
                curator_get_urls = [
                    reverse("dashboard:curator"),
                    reverse("music:curator_track_list"),
                    reverse("music:curator_track_list") + "?q=piano%00&mood=calm%00",
                    reverse("music:curator_track_create"),
                    reverse("music:curator_track_update", args=[self.playable_track.pk]),
                    reverse("music:curator_track_delete", args=[self.playable_track.pk]),
                ]
                for url in curator_get_urls:
                    resp = curator_client.get(url)
                    self.assertEqual(resp.status_code, 200, f"Unexpected status on curator GET {url}")

                # Malformed JSON, invalid UTF-8, and non-object JSON bodies on all JSON POST APIs -> clean 400
                for api_url in json_post_endpoints:
                    for bad_raw in (b"{malformed-json", b"\xff\xfe\x00", b"[1, 2, 3]", b"12345"):
                        bad_resp = listener_client.post(
                            api_url,
                            data=bad_raw,
                            content_type="application/json",
                        )
                        self.assertEqual(
                            bad_resp.status_code,
                            400,
                            f"Expected 400 on {api_url} for {bad_raw!r}, got {bad_resp.status_code}",
                        )

                # Invalid types, floats ("Infinity", "NaN", 1e500), booleans, dicts, and overflow IDs in JSON payloads
                adversarial_payloads = [
                    (
                        reverse("music:api_track_import"),
                        {
                            "external_id": ["bad"],
                            "title": {"nested": 1},
                            "artist": True,
                            "duration_seconds": 999999999999999999999999,
                            "preview_url": 12345,
                        },
                        400,
                    ),
                    (
                        reverse("music:api_listening_events"),
                        {
                            "track_id": overflow_id,
                            "event_type": "play_start",
                            "listened_seconds": "Infinity",
                        },
                        400,
                    ),
                    (
                        reverse("music:api_listening_events"),
                        {
                            "track_id": self.playable_track.pk,
                            "event_type": ["not-a-string"],
                            "listened_seconds": "NaN",
                        },
                        400,
                    ),
                    (
                        reverse("music:api_listening_events"),
                        {
                            "track_id": missing_id,
                            "event_type": "play_start",
                            "listened_seconds": 5,
                        },
                        404,
                    ),
                    (
                        reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
                        {"mood_slugs": {"not": "list"}, "note": ["not-text"]},
                        400,
                    ),
                    (
                        reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
                        {},
                        400,
                    ),
                    (
                        reverse("music:api_mood_chat"),
                        {"prompt": ["not-a-string"], "session_feedback": True},
                        400,
                    ),
                    (
                        reverse("music:api_queue_refill"),
                        {
                            "seed_track_id": overflow_id,
                            "excluded_ids": [overflow_id],
                            "limit": 10**50,
                            "strict_mood": {"bad": 1},
                        },
                        400,
                    ),
                ]
                for api_url, payload, expected_code in adversarial_payloads:
                    adv_resp = listener_client.post(
                        api_url,
                        data=json.dumps(payload),
                        content_type="application/json",
                    )
                    self.assertEqual(
                        adv_resp.status_code,
                        expected_code,
                        f"Expected {expected_code} on {api_url} for {payload}, got {adv_resp.status_code}",
                    )

                # Boundary IDs (999999 and 64-bit integer overflow) in URL path parameters -> clean 404 (never OverflowError 500)
                for bad_id in (missing_id, overflow_id):
                    self.assertEqual(
                        curator_client.get(reverse("music:curator_track_update", args=[bad_id])).status_code,
                        404,
                    )
                    self.assertEqual(
                        curator_client.get(reverse("music:curator_track_delete", args=[bad_id])).status_code,
                        404,
                    )
                    self.assertEqual(
                        listener_client.get(reverse("music:song_feeling_upsert", args=[bad_id])).status_code,
                        404,
                    )
                    self.assertEqual(
                        listener_client.get(reverse("music:song_feeling_delete", args=[bad_id])).status_code,
                        404,
                    )
                    self.assertEqual(
                        listener_client.get(reverse("music:api_track_checkin_status", args=[bad_id])).status_code,
                        404,
                    )
                    self.assertEqual(
                        listener_client.post(
                            reverse("music:api_track_quick_feeling", args=[bad_id]),
                            data=json.dumps({"mood_slugs": ["calm"]}),
                            content_type="application/json",
                        ).status_code,
                        404,
                    )
                    self.assertEqual(
                        listener_client.post(reverse("music:api_track_toggle_favorite", args=[bad_id])).status_code,
                        404,
                    )

                # Empty POST payloads on HTML forms re-render cleanly with validation errors (200), never 500
                self.assertEqual(anon_client.post(reverse("signup"), {}).status_code, 200)
                self.assertEqual(anon_client.post(reverse("login"), {}).status_code, 200)
                self.assertEqual(listener_client.post(reverse("dashboard:profile"), {}).status_code, 200)
                self.assertEqual(curator_client.post(reverse("music:curator_track_create"), {}).status_code, 200)
                self.assertEqual(
                    listener_client.post(
                        reverse("music:song_feeling_upsert", args=[self.playable_track.pk]),
                        {},
                    ).status_code,
                    200,
                )

    def test_unsupported_http_methods_return_clean_405(self):
        """1b. Unsupported HTTP methods across GET-only views, POST-only APIs, and form views return 405."""
        listener_client = Client(raise_request_exception=False)
        curator_client = Client(raise_request_exception=False)
        anon_client = Client(raise_request_exception=False)
        listener_client.force_login(self.listener_a)
        curator_client.force_login(self.curator)

        # GET on POST-only APIs -> 405
        post_only_apis = [
            reverse("music:api_track_import"),
            reverse("music:api_listening_events"),
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            reverse("music:api_track_toggle_favorite", args=[self.playable_track.pk]),
            reverse("music:api_mood_chat"),
            reverse("music:api_queue_refill"),
        ]
        for url in post_only_apis:
            self.assertEqual(listener_client.get(url).status_code, 405, f"Expected 405 on GET {url}")
            self.assertEqual(listener_client.put(url).status_code, 405, f"Expected 405 on PUT {url}")

        # POST & DELETE on GET-only listener views & APIs -> 405
        listener_get_only = [
            reverse("dashboard:router"),
            reverse("dashboard:listener"),
            reverse("music:track_discover"),
            reverse("music:my_feelings_list"),
            reverse("music:sound_profile"),
            reverse("music:listening_history"),
            reverse("music:api_search"),
            reverse("music:api_track_checkin_status", args=[self.playable_track.pk]),
            reverse("music:api_sync_status"),
        ]
        for url in listener_get_only:
            self.assertEqual(listener_client.post(url).status_code, 405, f"Expected 405 on POST {url}")
            self.assertEqual(listener_client.delete(url).status_code, 405, f"Expected 405 on DELETE {url}")

        # POST & DELETE on GET-only curator views -> 405
        for url in (reverse("dashboard:curator"), reverse("music:curator_track_list")):
            self.assertEqual(curator_client.post(url).status_code, 405, f"Expected 405 on POST {url}")
            self.assertEqual(curator_client.delete(url).status_code, 405, f"Expected 405 on DELETE {url}")

        # PUT & DELETE on GET/POST form views -> 405
        self.assertEqual(anon_client.put(reverse("signup")).status_code, 405)
        self.assertEqual(anon_client.delete(reverse("signup")).status_code, 405)
        self.assertEqual(listener_client.put(reverse("dashboard:profile")).status_code, 405)
        self.assertEqual(
            listener_client.put(reverse("music:song_feeling_upsert", args=[self.playable_track.pk])).status_code,
            405,
        )
        self.assertEqual(
            listener_client.delete(reverse("music:song_feeling_delete", args=[self.feeling_a.pk])).status_code,
            405,
        )
        self.assertEqual(curator_client.put(reverse("music:curator_track_create")).status_code, 405)
        self.assertEqual(
            curator_client.put(reverse("music:curator_track_update", args=[self.playable_track.pk])).status_code,
            405,
        )
        self.assertEqual(
            curator_client.delete(reverse("music:curator_track_delete", args=[self.playable_track.pk])).status_code,
            405,
        )

    def test_quick_feeling_popover_accepts_both_moods_and_mood_slugs_keys(self):
        """1c. Regression test for DEF-01: quick-feeling endpoint accepts both 'moods' and 'mood_slugs' payloads."""
        fresh_track = Track.objects.create(
            title="Popover Regression Track",
            artist="Popover Artist",
            preview_url="https://example.com/audio/popover.mp3",
            created_by=self.curator,
        )
        self.client.force_login(self.listener_a)
        qf_url = reverse("music:api_track_quick_feeling", args=[fresh_track.pk])

        # Legacy `moods` key with empty note (previously failed with 400)
        resp_moods = self.client.post(
            qf_url,
            data=json.dumps({"moods": ["calm", "focus"], "note": ""}),
            content_type="application/json",
        )
        self.assertEqual(resp_moods.status_code, 201)
        self.assertCountEqual(resp_moods.json()["feeling"]["mood_slugs"], ["calm", "focus"])

        # Canonical `mood_slugs` key updates cleanly
        resp_slugs = self.client.post(
            qf_url,
            data=json.dumps({"mood_slugs": ["love"], "note": "Saved from player bar popover"}),
            content_type="application/json",
        )
        self.assertEqual(resp_slugs.status_code, 200)
        feeling = SongFeeling.objects.get(listener=self.listener_a, track=fresh_track)
        self.assertEqual(list(feeling.moods.values_list("slug", flat=True)), ["love"])
        self.assertEqual(feeling.note, "Saved from player bar popover")

    def test_queue_multi_signal_scoring_behavioral_boosts_and_bilingual_negation_filtering(self):
        """2. Personal SongFeeling outranks catalog; completion/replay boosts rank; early_skip penalizes; EN & Taglish negations filter cleanly."""
        personal_focus = Track.objects.create(
            title="Personal Study Flow",
            artist="Focus Artist A",
            preview_url="https://example.com/audio/personal-focus.mp3",
            created_by=self.curator,
        )
        pf = SongFeeling.objects.create(
            listener=self.listener_a,
            track=personal_focus,
            note="Helps me concentrate during exam coding sessions",
        )
        pf.moods.set([self.focus])

        completed_catalog = Track.objects.create(
            title="Completed Study LoFi",
            artist="Focus Artist B",
            preview_url="https://example.com/audio/completed-focus.mp3",
            created_by=self.curator,
        )
        completed_catalog.moods.set([self.focus])
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=completed_catalog,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=28,
        )
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=completed_catalog,
            event_type=ListeningEvent.EventType.REPLAY,
            listened_seconds=30,
        )

        neutral_catalog = Track.objects.create(
            title="Unplayed Study Synth",
            artist="Focus Artist C",
            preview_url="https://example.com/audio/unplayed-focus.mp3",
            created_by=self.curator,
        )
        neutral_catalog.moods.set([self.focus])

        skipped_catalog = Track.objects.create(
            title="Skipped Study Drone",
            artist="Focus Artist D",
            preview_url="https://example.com/audio/skipped-focus.mp3",
            created_by=self.curator,
        )
        skipped_catalog.moods.set([self.focus])
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=skipped_catalog,
            event_type=ListeningEvent.EventType.EARLY_SKIP,
            listened_seconds=2,
        )

        negated_sad = Track.objects.create(
            title="Heartbreak Study Piano",
            artist="Sad Artist",
            preview_url="https://example.com/audio/heartbreak-study.mp3",
            created_by=self.curator,
        )
        negated_sad.moods.set([self.focus, self.sad])

        negated_hype_note = Track.objects.create(
            title="Hidden Hype Track",
            artist="Party Artist",
            preview_url="https://example.com/audio/hidden-hype.mp3",
            created_by=self.curator,
        )
        negated_hype_note.moods.set([self.focus])
        SongFeeling.objects.create(
            listener=self.listener_a,
            track=negated_hype_note,
            note="Super hyped gym workout party anthem",
        )

        self.client.force_login(self.listener_a)
        chat_url = reverse("music:api_mood_chat")

        # English prompt with dual negations
        en_resp = self.client.post(
            chat_url,
            data=json.dumps(
                {
                    "prompt": "I'm stressed, don't play sad songs and avoid party workout hype, help me focus for my exam"
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(en_resp.status_code, 200)
        en_data = en_resp.json()
        self.assertFalse(en_data["needs_clarification"])
        self.assertIn("sad", en_data["interpretation"]["avoided_moods"])
        self.assertIn("energy", en_data["interpretation"]["avoided_moods"])
        self.assertEqual(en_data["autoplay_track"]["id"], personal_focus.pk)

        q_by_id = {item["id"]: item for item in en_data["playable_queue"]}
        q_ids = [item["id"] for item in en_data["playable_queue"]]
        self.assertNotIn(negated_sad.pk, q_ids)
        self.assertNotIn(negated_hype_note.pk, q_ids)
        self.assertGreater(q_by_id[personal_focus.pk]["score"], q_by_id[completed_catalog.pk]["score"])
        self.assertGreater(q_by_id[completed_catalog.pk]["score"], q_by_id[neutral_catalog.pk]["score"])
        self.assertGreater(q_by_id[neutral_catalog.pk]["score"], q_by_id[skipped_catalog.pk]["score"])

        # Taglish prompt with clause pivot + negation ("pero ayoko ng malungkot, gusto ko ng kalmado")
        tl_resp = self.client.post(
            chat_url,
            data=json.dumps(
                {
                    "prompt": "Malungkot at pagod ako pero ayoko ng malungkot o hype, gusto kong maging kalmado"
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(tl_resp.status_code, 200)
        tl_data = tl_resp.json()
        self.assertFalse(tl_data["needs_clarification"])
        self.assertIn("calm", tl_data["interpretation"]["target_moods"])
        self.assertIn("sad", tl_data["interpretation"]["avoided_moods"])
        tl_ids = [item["id"] for item in tl_data["playable_queue"]]
        self.assertIn(self.playable_track.pk, tl_ids)
        self.assertNotIn(negated_sad.pk, tl_ids)
        self.assertNotIn(negated_hype_note.pk, tl_ids)

    def test_provider_fallbacks_preview_unavailable_and_clarification_resilience(self):
        """3. Provider timeouts/HTTP errors degrade cleanly, missing preview_url never fakes audio, and vague prompts clarify."""
        from urllib.error import HTTPError

        no_preview_track = Track.objects.create(
            title="Unplayable Acoustic Sketch",
            artist="Silent Performer",
            preview_url="",
            created_by=self.curator,
        )
        no_preview_track.moods.set([self.love])

        itunes_missing_store = Track.objects.create(
            title="Unattributed Clip",
            artist="Clip Artist",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/clip.m4a",
            store_url="",
            source_provider=Track.SOURCE_ITUNES,
            external_id="qa-unattributed-1",
            created_by=self.curator,
        )

        self.client.force_login(self.listener_a)

        # Missing preview renders "Preview unavailable" cleanly without fake audio URLs
        discover_html = self.client.get(reverse("music:track_discover")).content.decode("utf-8")
        self.assertIn("Unplayable Acoustic Sketch", discover_html)
        self.assertIn("Preview unavailable", discover_html)
        self.assertEqual(no_preview_track.safe_preview_url, "")

        # Queue retriever excludes both empty preview_url and unattributed iTunes tracks
        queue_ids = [t["id"] for t in retrieve_dynamic_queue(self.listener_a, limit=25)]
        self.assertNotIn(no_preview_track.pk, queue_ids)
        self.assertNotIn(itunes_missing_store.pk, queue_ids)

        # Provider TimeoutError, HTTPError(503), and malformed JSON return controlled 200 error envelopes
        search_url = reverse("music:api_search")
        for exc in (
            TimeoutError("provider timed out"),
            URLError("DNS lookup failed"),
            HTTPError(url="https://itunes.apple.com/search", code=503, msg="Unavailable", hdrs=None, fp=None),
        ):
            with patch("music.services.itunes.urlopen", side_effect=exc):
                resp = self.client.get(search_url, {"q": "Laufey"})
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertEqual(body["status"], "error")
                self.assertEqual(body["results"], [])

        with patch("music.services.itunes.urlopen", return_value=_MockHTTPResponse(b"<<<not-json>>>")):
            bad_provider_resp = self.client.get(search_url, {"q": "Laufey"})
            self.assertEqual(bad_provider_resp.status_code, 200)
            self.assertEqual(bad_provider_resp.json()["status"], "error")

        # Empty query, unknown target_mood, and low-confidence prompts never crash
        empty_search = self.client.get(search_url, {"q": "   "}).json()
        self.assertEqual(empty_search["status"], "empty")
        self.assertEqual(empty_search["results"], [])

        unknown_mood_refill = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"target_mood": "unknown_nonexistent_mood", "strict_mood": True}),
            content_type="application/json",
        )
        self.assertEqual(unknown_mood_refill.status_code, 200)
        self.assertEqual(unknown_mood_refill.json()["tracks"], [])

        for vague_prompt in ("", "   ", "asdfghjkl qwerty", "play something"):
            clarify = self.client.post(
                reverse("music:api_mood_chat"),
                data=json.dumps({"prompt": vague_prompt}),
                content_type="application/json",
            ).json()
            self.assertTrue(clarify["needs_clarification"])
            self.assertEqual(len(clarify["clarification_choices"]), 4)
            self.assertIsNone(clarify["autoplay_track"])

    def test_atomic_rollback_csrf_enforcement_rbac_idor_and_xss_hygiene(self):
        """4 & 5. Atomic DB rollback, CSRF enforcement, bidirectional 403/302 RBAC, IDOR isolation, scheme checks, & XSS escaping."""
        # 1. Atomic rollback: failure during save_m2m() leaves zero orphan Track rows
        self.client.force_login(self.curator)
        before_track_count = Track.objects.count()
        with patch.object(TrackForm, "_save_m2m", side_effect=IntegrityError("Simulated M2M failure")):
            with self.assertRaises(IntegrityError):
                self.client.post(
                    reverse("music:curator_track_create"),
                    {
                        "title": "Rollback Test Track",
                        "artist": "Atomic Guard",
                        "preview_url": "https://example.com/rollback.mp3",
                        "moods": [self.calm.pk],
                    },
                )
        self.assertEqual(Track.objects.count(), before_track_count)
        self.assertFalse(Track.objects.filter(title="Rollback Test Track").exists())

        # 2. Enforce CSRF checks across anonymous, listener, and curator clients
        anon_csrf = Client(enforce_csrf_checks=True, raise_request_exception=False)
        listener_a_csrf = Client(enforce_csrf_checks=True, raise_request_exception=False)
        listener_b_csrf = Client(enforce_csrf_checks=True, raise_request_exception=False)
        curator_csrf = Client(enforce_csrf_checks=True, raise_request_exception=False)

        listener_a_csrf.force_login(self.listener_a)
        listener_b_csrf.force_login(self.listener_b)
        curator_csrf.force_login(self.curator)

        # Missing CSRF token on POST is rejected with 403 Forbidden
        for protected_post in (
            reverse("music:api_queue_refill"),
            reverse("music:api_mood_chat"),
            reverse("music:api_listening_events"),
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            reverse("music:api_track_toggle_favorite", args=[self.playable_track.pk]),
        ):
            self.assertEqual(
                listener_a_csrf.post(
                    protected_post,
                    data=json.dumps({}),
                    content_type="application/json",
                ).status_code,
                403,
            )

        # Fetch valid CSRF tokens via GET
        listener_a_csrf.get(reverse("dashboard:listener"))
        listener_b_csrf.get(reverse("dashboard:listener"))
        curator_csrf.get(reverse("dashboard:curator"))
        a_token = listener_a_csrf.cookies["csrftoken"].value
        b_token = listener_b_csrf.cookies["csrftoken"].value
        c_token = curator_csrf.cookies["csrftoken"].value

        # Bidirectional RBAC: Listener receives 403 on JSON requests (and 302 on HTML) to curator-only routes;
        # Curator receives 403 on Listener APIs & JSON requests to listener-only routes.
        for curator_route in (
            reverse("dashboard:curator"),
            reverse("music:curator_track_list"),
            reverse("music:curator_track_create"),
            reverse("music:curator_track_update", args=[self.playable_track.pk]),
            reverse("music:curator_track_delete", args=[self.playable_track.pk]),
        ):
            json_rbac = listener_a_csrf.get(curator_route, HTTP_ACCEPT="application/json")
            self.assertEqual(json_rbac.status_code, 403)
            html_rbac = listener_a_csrf.get(curator_route)
            self.assertEqual(html_rbac.status_code, 302)

        # Listener POST attempt to delete Curator's track with valid CSRF is rejected (403 JSON / 302 HTML) and does NOT delete
        del_attempt = listener_a_csrf.post(
            reverse("music:curator_track_delete", args=[self.playable_track.pk]),
            HTTP_ACCEPT="application/json",
            HTTP_X_CSRFTOKEN=a_token,
        )
        self.assertEqual(del_attempt.status_code, 403)
        self.assertTrue(Track.objects.filter(pk=self.playable_track.pk).exists())

        for listener_route in (
            reverse("dashboard:listener"),
            reverse("music:track_discover"),
            reverse("music:my_feelings_list"),
            reverse("music:sound_profile"),
            reverse("music:listening_history"),
        ):
            c_json_rbac = curator_csrf.get(listener_route, HTTP_ACCEPT="application/json")
            self.assertEqual(c_json_rbac.status_code, 403)

        for listener_api in (
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            reverse("music:api_track_toggle_favorite", args=[self.playable_track.pk]),
            reverse("music:api_mood_chat"),
        ):
            c_api_rbac = curator_csrf.post(
                listener_api,
                data=json.dumps({"mood_slugs": ["calm"], "prompt": "calm"}),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=c_token,
            )
            self.assertEqual(c_api_rbac.status_code, 403)

        # IDOR Isolation: Listener B cannot read/delete Listener A's SongFeeling, ListeningEvent, or personal queue boost
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=self.playable_track,
            event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN,
            listened_seconds=18,
        )
        idor_del = listener_b_csrf.post(
            reverse("music:song_feeling_delete", args=[self.feeling_a.pk]),
            HTTP_X_CSRFTOKEN=b_token,
        )
        self.assertEqual(idor_del.status_code, 404)
        self.assertTrue(SongFeeling.objects.filter(pk=self.feeling_a.pk).exists())

        b_refill = listener_b_csrf.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"target_mood": "calm", "limit": 5}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=b_token,
        )
        self.assertEqual(b_refill.status_code, 200)
        for item in b_refill.json()["tracks"]:
            self.assertNotEqual(item["reason"], REASON_SAVED_FEELING)

        # Dangerous URL schemes rejected across TrackForm, import API, and Track.safe_preview_url
        for bad_url in (
            "javascript:alert(1)",
            "data:audio/mpeg;base64,AAAA",
            "ftp://files.example.com/song.mp3",
            "file:///etc/passwd",
        ):
            form = TrackForm(data={"title": "Scheme Test", "artist": "Tester", "preview_url": bad_url})
            self.assertFalse(form.is_valid())
            self.assertIn("preview_url", form.errors)

            imp_resp = listener_a_csrf.post(
                reverse("music:api_track_import"),
                data=json.dumps(
                    {
                        "external_id": "scheme-99",
                        "title": "Scheme Test",
                        "artist": "Tester",
                        "preview_url": bad_url,
                        "store_url": "https://music.apple.com/ph/album/test/1",
                        "source_provider": "itunes",
                    }
                ),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=a_token,
            )
            self.assertEqual(imp_resp.status_code, 400)

        # Stored & reflected XSS payloads are escaped in HTML templates and safely serialized in JSON
        xss_note = "<script>alert('xss')</script><img src=x onerror=alert(1)>"
        xss_save = listener_a_csrf.post(
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            data=json.dumps({"mood_slugs": ["calm"], "note": xss_note}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=a_token,
        )
        self.assertEqual(xss_save.status_code, 200)

        for html_url in (
            reverse("music:my_feelings_list"),
            reverse("dashboard:listener"),
            reverse("music:sound_profile"),
            reverse("music:track_discover") + "?q=" + "<script>alert(1)</script>",
        ):
            rendered = listener_a_csrf.get(html_url).content.decode("utf-8")
            self.assertNotIn("<script>alert('xss')</script>", rendered)
            self.assertNotIn("<script>alert(1)</script>", rendered)
            self.assertNotIn("<img src=x onerror=alert(1)>", rendered)
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", listener_a_csrf.get(reverse("music:my_feelings_list")).content.decode("utf-8"))

        xss_chat = listener_a_csrf.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "calm <script>alert(9)</script>"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=a_token,
        )
        self.assertEqual(xss_chat.status_code, 200)
        self.assertTrue(xss_chat["Content-Type"].startswith("application/json"))

    def test_frontend_js_manual_queue_priority_race_guards_10s_checkin_and_ux_contracts(self):
        """4 & 6. Execute player.js + mood_chat.js in Node VM to verify manual queue pinning, async race guards, 10s check-in vs scrubbing, and focus/Escape UX."""
        from pathlib import Path
        import shutil
        import subprocess
        from django.conf import settings

        base_dir = Path(settings.BASE_DIR)
        player_js = (base_dir / "static" / "js" / "player.js").read_text(encoding="utf-8")
        mood_chat_js = (base_dir / "static" / "js" / "mood_chat.js").read_text(encoding="utf-8")
        discover_js = (base_dir / "static" / "js" / "discover.js").read_text(encoding="utf-8")
        base_html = (base_dir / "templates" / "base.html").read_text(encoding="utf-8")

        # Verify X-CSRFToken header presence across all mutating fetch modules
        for src_name, src_text in (
            ("player.js", player_js),
            ("mood_chat.js", mood_chat_js),
            ("discover.js", discover_js),
            ("base.html", base_html),
        ):
            self.assertIn("X-CSRFToken", src_text, f"Missing X-CSRFToken header in {src_name}")

        node_bin = shutil.which("node")
        if not node_bin:
            return

        harness = r"""
const fs = require("fs");
const vm = require("vm");

class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...c) { c.forEach(x => x && this.set.add(x)); }
  remove(...c) { c.forEach(x => this.set.delete(x)); }
  toggle(c, force) {
    const next = force === undefined ? !this.set.has(c) : Boolean(force);
    if (next) this.set.add(c); else this.set.delete(c);
    return next;
  }
  contains(c) { return this.set.has(c); }
}

class FakeElement {
  constructor(tagName, id = "") {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this.id = id;
    this.attrs = Object.create(null);
    if (id) this.attrs.id = id;
    this.children = [];
    this.parentNode = null;
    this.listeners = Object.create(null);
    this.classList = new FakeClassList();
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = true;
    this.value = "";
    this._text = "";
    this.currentTime = 0;
    this.duration = 30;
    this.paused = true;
    this.ended = false;
    this.seeking = false;
    this.muted = false;
    this.volume = 1;
    this.src = "";
  }
  get textContent() { return this._text; }
  set textContent(v) {
    this._text = String(v == null ? "" : v);
    if (this._text === "") this.children = [];
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === "id") { this.id = String(v); byId[this.id] = this; }
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
  removeAttribute(k) { delete this.attrs[k]; if (k === "src") this.src = ""; }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) {
    if (!this.listeners[type]) return;
    this.listeners[type] = this.listeners[type].filter(f => f !== fn);
  }
  dispatchEvent(ev) {
    const list = (this.listeners[ev.type] || []).slice();
    list.forEach(fn => fn.call(this, ev));
    return !ev.defaultPrevented;
  }
  contains(other) {
    let cur = other;
    while (cur) { if (cur === this) return true; cur = cur.parentNode; }
    return false;
  }
  matches(sel) {
    if (sel.startsWith("#")) return this.id === sel.slice(1);
    const attrMatch = sel.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
    if (attrMatch) {
      if (!this.hasAttribute(attrMatch[1])) return false;
      return attrMatch[2] === undefined || this.getAttribute(attrMatch[1]) === attrMatch[2];
    }
    return false;
  }
  closest(sel) {
    let cur = this;
    while (cur && cur.matches) { if (cur.matches(sel)) return cur; cur = cur.parentNode; }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = node => {
      for (const ch of node.children) {
        if (ch.matches && ch.matches(sel)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  focus() { document.activeElement = this; }
  pause() {
    this.paused = true;
    this.dispatchEvent({ type: "pause" });
  }
  load() {}
  play() {
    this.paused = false;
    this.ended = false;
    this.dispatchEvent({ type: "play" });
    this.dispatchEvent({ type: "playing" });
    return Promise.resolve();
  }
}

const byId = Object.create(null);
function makeEl(tag, id, attrs = {}) {
  const el = new FakeElement(tag, id);
  if (id) byId[id] = el;
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  return el;
}

const body = makeEl("body", "");
let intervalCb = null;
let fakeNow = 1000000;
const fetchCalls = [];
let pendingMoodResolver = null;

const document = {
  readyState: "complete",
  cookie: "csrftoken=test-csrf-token-123",
  body,
  activeElement: body,
  listeners: Object.create(null),
  getElementById: id => byId[id] || null,
  createElement: tag => new FakeElement(tag),
  querySelectorAll: sel => body.querySelectorAll(sel),
  querySelector: sel => body.querySelector(sel),
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
  dispatchEvent(ev) { (this.listeners[ev.type] || []).slice().forEach(fn => fn(ev)); return true; },
};

// Mount player DOM elements
const playerBar = body.appendChild(makeEl("section", "empath-player-bar", {
  "data-events-url": "/music/api/listening-events/",
  "data-queue-refill-url": "/music/api/queue/refill/",
  "data-checkin-status-template": "/music/api/tracks/0/check-in-status/",
  "data-quick-feeling-template": "/music/api/tracks/0/quick-feeling/",
  "data-csrf-token": "test-csrf-token-123",
}));
const audio = playerBar.appendChild(makeEl("audio", "empath-audio"));
[
  "empath-track-title", "empath-track-artist", "empath-artwork-wrap",
  "empath-attribution-row", "empath-attribution-text", "empath-store-link",
  "empath-prev-btn", "empath-play-btn", "empath-next-btn", "empath-replay-btn",
  "empath-player-status", "empath-current-time", "empath-duration", "empath-seek",
  "empath-queue-toggle-btn", "empath-queue-count", "empath-mute-btn",
  "empath-volume", "empath-volume-value", "empath-quick-feeling-btn"
].forEach(id => playerBar.appendChild(makeEl("button", id)));

const queuePanel = body.appendChild(makeEl("section", "empath-queue-panel"));
queuePanel.hidden = true;
["empath-queue-list", "empath-queue-summary", "empath-queue-refill-status",
 "empath-queue-clear-btn", "empath-queue-close-btn", "empath-queue-now-playing",
 "empath-queue-now-art", "empath-queue-now-title", "empath-queue-now-artist",
 "empath-queue-now-time", "empath-autoplay-toggle", "empath-checkins-toggle"
].forEach(id => queuePanel.appendChild(makeEl("div", id)));

const checkinCard = body.appendChild(makeEl("section", "gentle-check-in"));
checkinCard.hidden = true;
["empath-checkin-track", "empath-checkin-note", "empath-checkin-feedback",
 "empath-checkin-save-btn", "empath-checkin-later-btn", "empath-checkin-dismiss-btn"
].forEach(id => checkinCard.appendChild(makeEl("button", id)));

// Mount Mood Chat widget
const moodWidget = body.appendChild(makeEl("section", "mood-chat", {
  "data-mood-chat-widget": "",
  "data-mood-chat-url": "/music/api/mood-chat/",
}));
const moodForm = moodWidget.appendChild(makeEl("form", "", { "data-mood-chat-form": "" }));
const moodInput = moodForm.appendChild(makeEl("textarea", "", { "data-mood-chat-input": "" }));
const moodSubmit = moodForm.appendChild(makeEl("button", "", { "data-mood-chat-submit": "" }));
const moodStatus = moodWidget.appendChild(makeEl("div", "", { "data-mood-chat-status": "" }));
const moodResultsWrap = moodWidget.appendChild(makeEl("div", "", { "data-mood-chat-results-wrap": "" }));
moodResultsWrap.appendChild(makeEl("div", "", { "data-mood-chat-results": "" }));

const storage = Object.create(null);
function fakeFetch(url, opts = {}) {
  fetchCalls.push({ url, opts });
  if (url.includes("/check-in-status/")) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ has_feeling: false }), text: () => Promise.resolve(JSON.stringify({ has_feeling: false })) });
  }
  if (url.includes("/queue/refill/")) {
    const payload = { status: "ok", tracks: [
      { id: 301, title: "Auto Calm 1", artist: "Artist C", preview_url: "https://example.com/auto1.mp3", reason: "Matches your saved feeling" },
      { id: 302, title: "Auto Calm 2", artist: "Artist D", preview_url: "https://example.com/auto2.mp3", reason: "Fresh catalog discovery" },
    ]};
    return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve(JSON.stringify(payload)), json: () => Promise.resolve(payload) });
  }
  if (url.includes("/mood-chat/")) {
    return new Promise(resolve => { pendingMoodResolver = resolve; });
  }
  return Promise.resolve({ ok: true, status: 201, text: () => Promise.resolve('{"status":"ok"}'), json: () => Promise.resolve({ status: "ok" }) });
}

const sandbox = {
  window: null,
  document,
  navigator: {},
  URL,
  URLSearchParams,
  CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
  Date: Object.assign(function() {}, { now: () => fakeNow }),
  fetch: fakeFetch,
  addEventListener: () => {},
  removeEventListener: () => {},
  scrollTo: () => {},
  history: { pushState: () => {}, replaceState: () => {} },
  setTimeout: (fn) => { return 1; },
  clearTimeout: () => {},
  setInterval: (fn) => { intervalCb = fn; return 1; },
  sessionStorage: {
    getItem: k => storage[k] || null,
    setItem: (k, v) => { storage[k] = String(v); },
  },
  console,
};
sandbox.window = sandbox;
sandbox.window.location = new URL("http://localhost:8000/music/discover/");

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), sandbox);

(async () => {
  const player = sandbox.window.EmpathPlayer;

  // 1. Manual Queue Priority: + Queue & Play Next stay pinned ahead of auto-queued mood/refill tracks
  player.enqueueTrack({ id: 101, title: "Manual Queue Song", artist: "Artist A", previewUrl: "https://example.com/m1.mp3" }, { next: false });
  player.enqueueTrack({ id: 102, title: "Play Next Priority", artist: "Artist B", previewUrl: "https://example.com/m2.mp3" }, { next: true });
  player.applyMoodSession({
    autoplayTrack: { id: 200, title: "Mood Lead", artist: "Lead Artist", preview_url: "https://example.com/lead.mp3" },
    tracks: [
      { id: 200, title: "Mood Lead", artist: "Lead Artist", preview_url: "https://example.com/lead.mp3" },
      { id: 201, title: "Mood Auto 1", artist: "Mood Artist 1", preview_url: "https://example.com/ma1.mp3" },
      { id: 202, title: "Mood Auto 2", artist: "Mood Artist 2", preview_url: "https://example.com/ma2.mp3" },
    ],
    targetMood: "calm",
    avoidedMoods: ["sad"],
  });
  let st = player.getState();
  if (st.activeTrack.id !== 200) throw new Error("Expected Mood Lead #200 playing");
  const qIds = st.queue.map(t => t.id);
  if (JSON.stringify(qIds) !== JSON.stringify([102, 101, 201, 202])) {
    throw new Error("Manual queue order broken: " + JSON.stringify(qIds));
  }

  // 2. Focus Retention Across Queue Reorder & Escape Dismissal
  queuePanel.hidden = false;
  const secondRowUpBtn = byId["empath-queue-list"].children[1].querySelector('[data-queue-control="up"]');
  secondRowUpBtn.focus();
  player.moveQueueItem(1, -1);
  if (!document.activeElement || !byId["empath-queue-list"].contains(document.activeElement)) {
    throw new Error("Focus lost after queue reorder");
  }
  document.dispatchEvent({ type: "keydown", key: "Escape", target: document.activeElement });
  if (!queuePanel.hidden || document.activeElement !== byId["empath-queue-toggle-btn"]) {
    throw new Error("Escape did not close queue drawer and restore toggle focus");
  }

  // 3. 10-Second Gentle Check-In Clock: ignores seek scrubbing and never pauses audio
  audio.seeking = true;
  audio.currentTime = 25;
  fakeNow += 1000;
  intervalCb();
  if (player.getState().actualListenedSeconds !== 0 || !checkinCard.hidden) {
    throw new Error("Seek scrubbing falsely advanced actualListenedSeconds");
  }
  audio.seeking = false;
  for (let step = 0; step < 12; step += 1) {
    fakeNow += 1000;
    intervalCb();
  }
  await new Promise(r => setImmediate(r));
  if (player.getState().actualListenedSeconds < 10) {
    throw new Error("Active playback did not accumulate 10s");
  }
  if (checkinCard.hidden || audio.paused) {
    throw new Error("Gentle check-in did not open or paused active audio");
  }

  // 4. Async Race Guard: skipping/playing a new track while Mood Chat fetch is in-flight prevents stale overwrite
  moodInput.value = "Lift me up";
  moodForm.dispatchEvent({ type: "submit", target: moodForm, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {} });
  // User manually plays Track #555 before /mood-chat/ responds
  player.playTrack({ id: 555, title: "Newer User Choice", artist: "Chosen Artist", previewUrl: "https://example.com/555.mp3" });
  const stalePayload = {
    status: "ok",
    needs_clarification: false,
    interpretation: { target_moods: ["happy"], avoided_moods: [] },
    recommendations: [{ id: 999, title: "Stale Mood Song", artist: "Stale", preview_url: "https://example.com/999.mp3" }],
    playable_queue: [{ id: 999, title: "Stale Mood Song", artist: "Stale", preview_url: "https://example.com/999.mp3" }],
    autoplay_track: { id: 999, title: "Stale Mood Song", artist: "Stale", preview_url: "https://example.com/999.mp3" },
  };
  pendingMoodResolver({ ok: true, status: 200, text: () => Promise.resolve(JSON.stringify(stalePayload)), json: () => Promise.resolve(stalePayload) });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  if (player.getState().activeTrack.id !== 555) {
    throw new Error("Stale mood-chat response overwrote newer track #555");
  }

  // Verify all mutating fetches included X-CSRFToken
  const mutating = fetchCalls.filter(c => (c.opts.method || "GET").toUpperCase() === "POST");
  if (!mutating.length || mutating.some(c => !c.opts.headers || c.opts.headers["X-CSRFToken"] !== "test-csrf-token-123")) {
    throw new Error("Missing X-CSRFToken on mutating fetch call");
  }
  process.stdout.write("JS_HARNESS_OK\n");
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [
                node_bin,
                "-e",
                harness,
                str(base_dir / "static" / "js" / "player.js"),
                str(base_dir / "static" / "js" / "mood_chat.js"),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node JS integration harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("JS_HARNESS_OK", proc.stdout)

    def test_ssrf_private_and_loopback_hosts_blocked_across_forms_models_imports_and_itunes(self):
        """3b. SSRF defense rejects localhost, loopback, link-local metadata, private RFC1918, and obfuscated IPs."""
        from .services.itunes import normalize_itunes_item

        ssrf_urls = (
            "http://127.0.0.1/audio.mp3",
            "http://localhost:8000/admin/",
            "http://sub.localhost/preview.m4a",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/internal.mp3",
            "http://172.16.0.10/private.mp3",
            "http://192.168.1.50/lan.mp3",
            "http://[::1]/loopback.mp3",
            "http://2130706433/decimal-loopback.mp3",
            "http://0x7f000001/hex-loopback.mp3",
            "http://internal.local/audio.mp3",
        )
        self.client.force_login(self.listener_a)
        import_url = reverse("music:api_track_import")

        for bad_url in ssrf_urls:
            with self.subTest(ssrf_url=bad_url):
                form = TrackForm(
                    data={"title": "SSRF Track", "artist": "Tester", "preview_url": bad_url}
                )
                self.assertFalse(form.is_valid())
                self.assertIn("preview_url", form.errors)

                unsafe_track = Track(
                    title="SSRF Model",
                    artist="Tester",
                    preview_url=bad_url,
                    artwork_url=bad_url,
                    store_url=bad_url,
                    created_by=self.curator,
                )
                with self.assertRaises(ValidationError):
                    unsafe_track.full_clean()
                self.assertEqual(unsafe_track.safe_preview_url, "")
                self.assertEqual(unsafe_track.safe_artwork_url, "")
                self.assertEqual(unsafe_track.safe_store_url, "")

                imp_resp = self.client.post(
                    import_url,
                    data=json.dumps(
                        {
                            "external_id": "ssrf-test-1",
                            "title": "SSRF Track",
                            "artist": "Tester",
                            "preview_url": bad_url,
                            "store_url": "https://music.apple.com/ph/album/test/1",
                            "source_provider": "itunes",
                        }
                    ),
                    content_type="application/json",
                )
                self.assertEqual(imp_resp.status_code, 400)

                normalized = normalize_itunes_item(
                    {
                        "trackId": 987654,
                        "trackName": "SSRF Clip",
                        "artistName": "Tester",
                        "previewUrl": bad_url,
                        "artworkUrl100": bad_url,
                        "trackViewUrl": "https://music.apple.com/ph/album/test/1",
                    }
                )
                self.assertIsNotNone(normalized)
                self.assertEqual(normalized["preview_url"], "")
                self.assertEqual(normalized["artwork_url"], "")

        # Public HTTPS URL passes cleanly
        good_form = TrackForm(
            data={
                "title": "Public Preview",
                "artist": "Public Artist",
                "preview_url": "https://audio-ssl.itunes.apple.com/itunes-assets/valid.m4a",
            }
        )
        self.assertTrue(good_form.is_valid())

    def test_mass_assignment_payload_tampering_and_sqli_safety(self):
        """3c. Endpoints ignore injected privilege/ownership fields, clamp bounds, and resist SQLi via ORM."""
        from pathlib import Path
        from django.conf import settings

        self.client.force_login(self.listener_a)

        # ProfileUpdateView ignores injected role, is_staff, is_superuser, id
        prof_resp = self.client.post(
            reverse("dashboard:profile"),
            {
                "first_name": "Safe",
                "last_name": "Listener",
                "email": self.listener_a.email,
                "contact_number": "",
                "bio": "Normal bio",
                "role": "curator",
                "is_staff": "1",
                "is_superuser": "1",
                "id": self.curator.pk,
            },
        )
        self.assertEqual(prof_resp.status_code, 302)
        self.listener_a.refresh_from_db()
        self.assertEqual(self.listener_a.role, User.ROLE_LISTENER)
        self.assertFalse(self.listener_a.is_staff)
        self.assertFalse(self.listener_a.is_superuser)

        # Quick-feeling API ignores injected listener_id / user_id
        qf_resp = self.client.post(
            reverse("music:api_track_quick_feeling", args=[self.playable_track.pk]),
            data=json.dumps(
                {
                    "mood_slugs": ["calm"],
                    "note": "Scoped strictly to request.user",
                    "listener_id": self.listener_b.pk,
                    "user_id": self.listener_b.pk,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(qf_resp.status_code, 200)
        self.assertFalse(SongFeeling.objects.filter(listener=self.listener_b).exists())

        # ListeningEvent API ignores listener_id and clamps listened_seconds to 3600
        ev_resp = self.client.post(
            reverse("music:api_listening_events"),
            data=json.dumps(
                {
                    "track_id": self.playable_track.pk,
                    "event_type": "completion",
                    "listened_seconds": 999999,
                    "listener_id": self.listener_b.pk,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ev_resp.status_code, 201)
        self.assertEqual(ev_resp.json()["listened_seconds"], 3600)
        self.assertFalse(ListeningEvent.objects.filter(listener=self.listener_b).exists())

        # External track import ignores created_by override and clamps iTunes duration_seconds to 30
        imp_resp = self.client.post(
            reverse("music:api_track_import"),
            data=json.dumps(
                {
                    "external_id": "mass-assign-101",
                    "title": "Clamped Track",
                    "artist": "Clamped Artist",
                    "duration_seconds": 9999,
                    "created_by": self.curator.pk,
                    "created_by_id": self.curator.pk,
                    "source_provider": "itunes",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(imp_resp.status_code, 201)
        imported = Track.objects.get(external_id="mass-assign-101")
        self.assertEqual(imported.created_by_id, self.listener_a.pk)
        self.assertEqual(imported.duration_seconds, 30)

        # SQLi payloads execute safely via parameterized Django ORM without errors or data loss
        sqli_payload = "' OR 1=1; DROP TABLE music_track; --"
        for url in (
            reverse("music:track_discover") + "?q=" + sqli_payload + "&mood=" + sqli_payload,
            reverse("music:my_feelings_list") + "?q=" + sqli_payload,
            reverse("music:listening_history") + "?event=" + sqli_payload,
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
        self.assertTrue(Track.objects.filter(pk=self.playable_track.pk).exists())

        # Static ORM safety scan: zero .raw(), .extra(), or RawSQL in application Python files
        base_dir = Path(settings.BASE_DIR)
        skip_dirs = {".git", ".venv", "venv", "__pycache__", "migrations"}
        for py_path in base_dir.rglob("*.py"):
            if any(part in skip_dirs for part in py_path.parts) or py_path.name == "tests.py":
                continue
            src = py_path.read_text(encoding="utf-8")
            self.assertNotIn(".raw(", src, f"Unexpected .raw() in {py_path}")
            self.assertNotIn(".extra(", src, f"Unexpected .extra() in {py_path}")
            self.assertNotIn("RawSQL", src, f"Unexpected RawSQL in {py_path}")


class PersistentAudioPjaxSongMeaningTests(TestCase):
    """Regression tests for PJAX song-meaning create/edit/error/delete flows preserving <audio id='empath-audio'>."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="pjax_curator",
            email="pjax_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="pjax_listener_a",
            email="pjax_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="pjax_listener_b",
            email="pjax_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.calm = MoodTag.objects.get(slug="calm")
        cls.focus = MoodTag.objects.get(slug="focus")
        cls.track = Track.objects.create(
            title="Midnight PJAX Study",
            artist="Continuous Ensemble",
            preview_url="https://example.com/audio/midnight-pjax.mp3",
            created_by=cls.curator,
        )

    def test_pjax_song_feeling_create_and_update_redirects_with_empath_main_and_success_banner(self):
        """1. PJAX POST to SongFeelingUpsertView with valid CSRF creates/updates, redirects to /music/my-feelings/, and renders #empath-main."""
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.listener_a)
        upsert_url = reverse("music:song_feeling_upsert", args=[self.track.pk])

        get_resp = csrf_client.get(upsert_url)
        self.assertEqual(get_resp.status_code, 200)
        token = csrf_client.cookies["csrftoken"].value

        # Create via PJAX
        create_resp = csrf_client.post(
            upsert_url,
            {
                "csrfmiddlewaretoken": token,
                "moods": [self.calm.pk],
                "note": "Saved while audio keeps playing.",
                "is_favorite": "on",
            },
            HTTP_X_REQUESTED_WITH="EmpathTune-PJAX",
            follow=True,
        )
        self.assertRedirects(create_resp, reverse("music:my_feelings_list"))
        create_html = create_resp.content.decode("utf-8")
        self.assertIn('id="empath-main"', create_html)
        self.assertIn("has been saved.", create_html)
        self.assertIn("Saved while audio keeps playing.", create_html)

        feeling = SongFeeling.objects.get(listener=self.listener_a, track=self.track)
        self.assertTrue(feeling.is_favorite)

        # Update via PJAX
        update_resp = csrf_client.post(
            upsert_url,
            {
                "csrfmiddlewaretoken": token,
                "moods": [self.calm.pk, self.focus.pk],
                "note": "Updated seamlessly without interrupting audio.",
            },
            HTTP_X_REQUESTED_WITH="EmpathTune-PJAX",
            follow=True,
        )
        self.assertRedirects(update_resp, reverse("music:my_feelings_list"))
        update_html = update_resp.content.decode("utf-8")
        self.assertIn('id="empath-main"', update_html)
        self.assertIn("has been updated.", update_html)
        feeling.refresh_from_db()
        self.assertEqual(feeling.note, "Updated seamlessly without interrupting audio.")

    def test_pjax_song_feeling_invalid_post_returns_200_with_empath_main_and_validation_alert(self):
        """2. Invalid PJAX POST (no moods and empty note) returns 200 with #empath-main and validation alert."""
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.listener_a)
        upsert_url = reverse("music:song_feeling_upsert", args=[self.track.pk])
        csrf_client.get(upsert_url)
        token = csrf_client.cookies["csrftoken"].value

        invalid_resp = csrf_client.post(
            upsert_url,
            {
                "csrfmiddlewaretoken": token,
                "moods": [],
                "note": "   ",
            },
            HTTP_X_REQUESTED_WITH="EmpathTune-PJAX",
        )
        self.assertEqual(invalid_resp.status_code, 200)
        html = invalid_resp.content.decode("utf-8")
        self.assertIn('id="empath-main"', html)
        self.assertIn("data-pjax-form", html)
        self.assertIn("Please select at least 1 mood tag or write a non-empty personal note.", html)
        self.assertFalse(SongFeeling.objects.filter(listener=self.listener_a, track=self.track).exists())

    def test_pjax_song_feeling_delete_removes_only_owners_record_and_renders_empath_main(self):
        """3. PJAX POST to SongFeelingDeleteView deletes only request.user's record and renders #empath-main."""
        feeling_a = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track,
            note="Listener A removable reflection",
        )
        feeling_b = SongFeeling.objects.create(
            listener=self.listener_b,
            track=self.track,
            note="Listener B protected reflection",
        )

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.listener_a)
        delete_a_url = reverse("music:song_feeling_delete", args=[feeling_a.pk])
        delete_b_url = reverse("music:song_feeling_delete", args=[feeling_b.pk])
        csrf_client.get(delete_a_url)
        token = csrf_client.cookies["csrftoken"].value

        # Attempting to delete Listener B's record over PJAX returns 404 and leaves B's record intact
        idor_resp = csrf_client.post(
            delete_b_url,
            {"csrfmiddlewaretoken": token},
            HTTP_X_REQUESTED_WITH="EmpathTune-PJAX",
        )
        self.assertEqual(idor_resp.status_code, 404)
        self.assertTrue(SongFeeling.objects.filter(pk=feeling_b.pk).exists())

        # Deleting Listener A's own record succeeds via PJAX redirect and renders #empath-main
        del_resp = csrf_client.post(
            delete_a_url,
            {"csrfmiddlewaretoken": token},
            HTTP_X_REQUESTED_WITH="EmpathTune-PJAX",
            follow=True,
        )
        self.assertRedirects(del_resp, reverse("music:my_feelings_list"))
        del_html = del_resp.content.decode("utf-8")
        self.assertIn('id="empath-main"', del_html)
        self.assertIn("was removed.", del_html)
        self.assertFalse(SongFeeling.objects.filter(pk=feeling_a.pk).exists())
        self.assertTrue(SongFeeling.objects.filter(pk=feeling_b.pk).exists())

    def test_templates_and_player_js_expose_empath_main_and_pjax_form_hooks(self):
        """4. base.html, song_feeling_form.html, song_feeling_confirm_delete.html, and player.js expose PJAX hooks."""
        from pathlib import Path
        from django.conf import settings

        feeling = SongFeeling.objects.create(
            listener=self.listener_a,
            track=self.track,
            note="Hook verification",
        )
        self.client.force_login(self.listener_a)

        form_html = self.client.get(
            reverse("music:song_feeling_upsert", args=[self.track.pk])
        ).content.decode("utf-8")
        self.assertIn('id="empath-main"', form_html)
        self.assertIn('id="empath-audio"', form_html)
        self.assertIn("data-pjax-form", form_html)

        del_html = self.client.get(
            reverse("music:song_feeling_delete", args=[feeling.pk])
        ).content.decode("utf-8")
        self.assertIn('id="empath-main"', del_html)
        self.assertIn('id="empath-audio"', del_html)
        self.assertIn("data-pjax-form", del_html)

        player_js = (Path(settings.BASE_DIR) / "static" / "js" / "player.js").read_text(encoding="utf-8")
        self.assertIn("function pjaxSubmitForm(", player_js)
        self.assertIn('form.hasAttribute("data-pjax-form")', player_js)
        self.assertIn("RESUME_PERSIST_THROTTLE_MS = 500", player_js)


class AdaptiveColdStartAndCollectiveQueueTests(TestCase):
    """
    Adaptive Cold-Start & Collective Learning Queue Engine regression suite verifying:
    1. Listener maturity profiling (`cold_start` -> `maturing` -> `veteran`) & adaptive weight tapering.
    2. Cold-start immersion (`0` feelings, `0` events) via veteran `SongFeeling` consensus & seed co-occurrence.
    3. Individual meaning primacy (`+100`), personal `early_skip` (`-40`) override, & strict note/username privacy.
    4. k>=2 distinct-listener crowd consensus gating (`get_collective_mood_priors`).
    """

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="adaptive_curator",
            email="adaptive_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.veteran_1 = User.objects.create_user(
            username="hidden_veteran_alpha",
            email="vet1@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.veteran_2 = User.objects.create_user(
            username="hidden_veteran_beta",
            email="vet2@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.new_listener = User.objects.create_user(
            username="day_one_listener",
            email="dayone@example.com",
            password="StrongPassword123!",
            role="listener",
        )

        cls.calm = MoodTag.objects.get(slug="calm")
        cls.focus = MoodTag.objects.get(slug="focus")
        cls.happy = MoodTag.objects.get(slug="happy")

        cls.seed_track = Track.objects.create(
            title="Evening Rain Prelude",
            artist=" Haruka Keys",
            genre="Ambient",
            preview_url="https://example.com/audio/evening-rain-prelude.mp3",
            created_by=cls.curator,
        )
        cls.seed_track.moods.set([cls.calm])

        # Playable calm track backed by veteran SongFeeling consensus + completions (ranks #1 over plain catalog calm)
        cls.crowd_calm_track = Track.objects.create(
            title="Lanterns Over Harbor",
            artist="Coastal Strings",
            genre="Acoustic",
            preview_url="https://example.com/audio/lanterns-over-harbor.mp3",
            created_by=cls.curator,
        )
        cls.crowd_calm_track.moods.set([cls.calm])

        # Playable track WITHOUT curator MoodTags, surfaced purely via veteran SongFeeling 'calm' consensus
        cls.untagged_crowd_calm = Track.objects.create(
            title="Driftwood Lullaby",
            artist="Harbor Flute",
            genre="Folk",
            preview_url="https://example.com/audio/driftwood-lullaby.mp3",
            created_by=cls.curator,
        )

        # Playable track frequently completed/tagged right alongside seed_track by veterans
        cls.cooccur_track = Track.objects.create(
            title="Tea Steam Interlude",
            artist="Quiet Kettle",
            genre="Instrumental",
            preview_url="https://example.com/audio/tea-steam-interlude.mp3",
            created_by=cls.curator,
        )

        # Generic curator-tagged calm track with zero crowd consensus
        cls.plain_catalog_calm = Track.objects.create(
            title="Standard Calm Etude",
            artist="Studio Ensemble",
            genre="Classical",
            preview_url="https://example.com/audio/standard-calm-etude.mp3",
            created_by=cls.curator,
        )
        cls.plain_catalog_calm.moods.set([cls.calm])

        # Untouched playable discovery track
        cls.fresh_untagged = Track.objects.create(
            title="Unexplored Horizon",
            artist="Newcomer Duo",
            genre="Indie",
            preview_url="https://example.com/audio/unexplored-horizon.mp3",
            created_by=cls.curator,
        )

        # Unplayable track with strong crowd tags — must NEVER enter playable queue retrieval
        cls.unplayable_crowd_track = Track.objects.create(
            title="No Preview Consensus",
            artist="Silent Archive",
            genre="Ambient",
            preview_url="",
            created_by=cls.curator,
        )

        cls.secret_note_1 = "PRIVATE_VET1_DIARY_SECRET_991_DO_NOT_LEAK"
        cls.secret_note_2 = "PRIVATE_VET2_DIARY_SECRET_992_DO_NOT_LEAK"

        # Seed veteran consensus & session co-occurrence
        for vet, secret in ((cls.veteran_1, cls.secret_note_1), (cls.veteran_2, cls.secret_note_2)):
            ListeningEvent.objects.create(
                listener=vet,
                track=cls.seed_track,
                event_type=ListeningEvent.EventType.COMPLETION,
                listened_seconds=28,
            )
            f_calm = SongFeeling.objects.create(
                listener=vet,
                track=cls.crowd_calm_track,
                note=secret,
                is_favorite=True,
            )
            f_calm.moods.set([cls.calm])
            ListeningEvent.objects.create(
                listener=vet,
                track=cls.crowd_calm_track,
                event_type=ListeningEvent.EventType.COMPLETION,
                listened_seconds=29,
            )

            f_untagged_calm = SongFeeling.objects.create(
                listener=vet,
                track=cls.untagged_crowd_calm,
                note=secret,
            )
            f_untagged_calm.moods.set([cls.calm])
            ListeningEvent.objects.create(
                listener=vet,
                track=cls.untagged_crowd_calm,
                event_type=ListeningEvent.EventType.COMPLETION,
                listened_seconds=26,
            )

            f_co = SongFeeling.objects.create(
                listener=vet,
                track=cls.cooccur_track,
                note=f"{secret} after seed",
            )
            f_co.moods.set([cls.focus])
            ListeningEvent.objects.create(
                listener=vet,
                track=cls.cooccur_track,
                event_type=ListeningEvent.EventType.COMPLETION,
                listened_seconds=27,
            )

            f_unplayable = SongFeeling.objects.create(
                listener=vet,
                track=cls.unplayable_crowd_track,
                note=secret,
            )
            f_unplayable.moods.set([cls.calm])

    def test_listener_maturity_stage_transitions_and_adaptive_multiplier_tapering(self):
        """1. get_listener_maturity transitions cleanly from cold_start -> maturing -> veteran."""
        anon_profile = get_listener_maturity(AnonymousUser())
        self.assertEqual(anon_profile.stage, STAGE_COLD_START)
        self.assertEqual(anon_profile.exploration_bonus, 16)

        cold = get_listener_maturity(self.new_listener)
        self.assertEqual(cold.stage, STAGE_COLD_START)
        self.assertEqual(cold.feelings_count, 0)
        self.assertEqual(cold.events_count, 0)
        self.assertEqual(cold.collective_mood_multiplier, 1.0)
        self.assertEqual(cold.cooccurrence_multiplier, 1.0)
        self.assertEqual(cold.exploration_bonus, 16)

        maturing_by_feelings = get_listener_maturity(self.new_listener, feelings_count=3, events_count=1)
        maturing_by_events = get_listener_maturity(self.new_listener, feelings_count=1, events_count=5)
        self.assertEqual(maturing_by_feelings.stage, STAGE_MATURING)
        self.assertEqual(maturing_by_events.stage, STAGE_MATURING)
        self.assertLess(maturing_by_feelings.collective_mood_multiplier, cold.collective_mood_multiplier)
        self.assertLess(maturing_by_feelings.cooccurrence_multiplier, cold.cooccurrence_multiplier)
        self.assertEqual(maturing_by_feelings.exploration_bonus, 10)

        vet_by_feelings = get_listener_maturity(self.new_listener, feelings_count=8, events_count=2)
        vet_by_events = get_listener_maturity(self.new_listener, feelings_count=2, events_count=20)
        self.assertEqual(vet_by_feelings.stage, STAGE_VETERAN)
        self.assertEqual(vet_by_events.stage, STAGE_VETERAN)
        self.assertLess(vet_by_feelings.collective_mood_multiplier, maturing_by_feelings.collective_mood_multiplier)
        self.assertLess(vet_by_feelings.cooccurrence_multiplier, maturing_by_feelings.cooccurrence_multiplier)
        self.assertEqual(vet_by_feelings.exploration_bonus, 8)

    def test_cold_start_immersion_ranks_by_veteran_mood_consensus_and_seed_cooccurrence(self):
        """2. Day-1 cold-start listener receives playable tracks ranked by veteran consensus & co-occurrence."""
        self.client.force_login(self.new_listener)

        # A. Dynamic queue refill seeded from seed_track
        refill_resp = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"seed_track_id": self.seed_track.pk, "limit": 10}),
            content_type="application/json",
        )
        self.assertEqual(refill_resp.status_code, 200)
        refill_tracks = refill_resp.json()["tracks"]
        refill_by_id = {t["id"]: t for t in refill_tracks}
        refill_ids = [t["id"] for t in refill_tracks]

        # Provider boundary: unplayable crowd track never enters playable queue retrieval
        self.assertNotIn(self.unplayable_crowd_track.pk, refill_by_id)
        for item in refill_tracks:
            self.assertTrue(item["preview_url"])

        # Veteran consensus & co-occurrence tracks outrank plain/untouched tracks and expose warm badges
        self.assertIn(self.crowd_calm_track.pk, refill_by_id)
        self.assertIn(self.untagged_crowd_calm.pk, refill_by_id)
        self.assertIn(self.cooccur_track.pk, refill_by_id)
        self.assertGreater(
            refill_by_id[self.crowd_calm_track.pk]["score"],
            refill_by_id[self.plain_catalog_calm.pk]["score"],
        )
        self.assertGreater(
            refill_by_id[self.untagged_crowd_calm.pk]["score"],
            refill_by_id[self.fresh_untagged.pk]["score"],
        )
        self.assertGreater(
            refill_by_id[self.cooccur_track.pk]["score"],
            refill_by_id[self.fresh_untagged.pk]["score"],
        )
        self.assertLess(
            refill_ids.index(self.crowd_calm_track.pk),
            refill_ids.index(self.plain_catalog_calm.pk),
        )
        self.assertIn(
            refill_by_id[self.crowd_calm_track.pk]["reason"],
            (REASON_POPULAR_FOR_MOOD, REASON_COOCCURRENCE),
        )
        self.assertIn(
            refill_by_id[self.untagged_crowd_calm.pk]["reason"],
            (REASON_POPULAR_FOR_MOOD, REASON_COOCCURRENCE),
        )
        self.assertEqual(refill_by_id[self.cooccur_track.pk]["reason"], REASON_COOCCURRENCE)
        self.assertEqual(refill_by_id[self.fresh_untagged.pk]["reason"], REASON_COLD_START_DISCOVERY)

        # B. Mood chat API for cold-start listener surfaces crowd-validated calm track #1
        #    AND pulls untagged_crowd_calm into playable_queue with "Popular for this mood"
        chat_resp = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "I feel overwhelmed, play something calm and comforting"}),
            content_type="application/json",
        )
        self.assertEqual(chat_resp.status_code, 200)
        chat_data = chat_resp.json()
        self.assertFalse(chat_data["needs_clarification"])
        self.assertIsNotNone(chat_data["autoplay_track"])
        self.assertEqual(chat_data["autoplay_track"]["id"], self.crowd_calm_track.pk)
        self.assertEqual(chat_data["recommendations"][0]["id"], self.crowd_calm_track.pk)
        self.assertIn(REASON_POPULAR_FOR_MOOD, chat_data["recommendations"][0]["explanation"])
        rec_by_id = {r["id"]: r for r in chat_data["recommendations"]}
        self.assertIn(self.untagged_crowd_calm.pk, rec_by_id)
        self.assertEqual(rec_by_id[self.untagged_crowd_calm.pk]["explanation"], REASON_POPULAR_FOR_MOOD)
        playable_queue_ids = [t["id"] for t in chat_data["playable_queue"]]
        self.assertNotIn(self.unplayable_crowd_track.pk, playable_queue_ids)
        self.assertEqual(playable_queue_ids[0], self.crowd_calm_track.pk)
        self.assertIn(self.untagged_crowd_calm.pk, playable_queue_ids)

    def test_personal_meaning_and_early_skip_override_collective_signals_with_strict_note_privacy(self):
        """3. Saving personal SongFeeling (+100) & early_skip (-40) overrides crowd consensus without leaking notes/usernames."""
        personal_track = Track.objects.create(
            title="My Quiet Sanctuary",
            artist="Personal Pianist",
            genre="Acoustic",
            preview_url="https://example.com/audio/my-quiet-sanctuary.mp3",
            created_by=self.curator,
        )
        own_feeling = SongFeeling.objects.create(
            listener=self.new_listener,
            track=personal_track,
            note="Reminds me of peaceful mornings at home",
        )
        own_feeling.moods.set([self.calm])

        # Listener personally rejects crowd_calm_track via early_skip
        ListeningEvent.objects.create(
            listener=self.new_listener,
            track=self.crowd_calm_track,
            event_type=ListeningEvent.EventType.EARLY_SKIP,
            listened_seconds=2,
        )

        self.client.force_login(self.new_listener)

        refill_resp = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"seed_track_id": self.seed_track.pk, "limit": 10}),
            content_type="application/json",
        )
        self.assertEqual(refill_resp.status_code, 200)
        raw_refill_body = refill_resp.content.decode("utf-8")
        refill_tracks = refill_resp.json()["tracks"]
        refill_by_id = {t["id"]: t for t in refill_tracks}

        # Personal SongFeeling (+100) strictly outranks all collective/co-occurring tracks
        self.assertEqual(refill_tracks[0]["id"], personal_track.pk)
        self.assertEqual(refill_by_id[personal_track.pk]["reason"], REASON_SAVED_FEELING)
        self.assertGreater(
            refill_by_id[personal_track.pk]["score"],
            refill_by_id[self.cooccur_track.pk]["score"],
        )

        # Personal early_skip penalizes crowd_calm_track below unskipped candidates
        self.assertLess(
            refill_by_id[self.crowd_calm_track.pk]["score"],
            refill_by_id[self.plain_catalog_calm.pk]["score"],
        )
        self.assertLess(
            refill_by_id[self.crowd_calm_track.pk]["score"],
            refill_by_id[self.fresh_untagged.pk]["score"],
        )

        # Mood chat API likewise ranks personal_track #1 and penalizes crowd_calm_track
        chat_resp = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "Give me calm comforting songs"}),
            content_type="application/json",
        )
        self.assertEqual(chat_resp.status_code, 200)
        raw_chat_body = chat_resp.content.decode("utf-8")
        chat_data = chat_resp.json()
        self.assertEqual(chat_data["autoplay_track"]["id"], personal_track.pk)
        self.assertEqual(chat_data["recommendations"][0]["id"], personal_track.pk)
        self.assertIn("personal", chat_data["recommendations"][0]["explanation"].lower())

        rec_ids = [r["id"] for r in chat_data["recommendations"]]
        if self.crowd_calm_track.pk in rec_ids:
            self.assertLess(
                rec_ids.index(self.plain_catalog_calm.pk),
                rec_ids.index(self.crowd_calm_track.pk),
            )

        # Strict privacy: other listeners' private notes & usernames NEVER appear in API JSON payloads
        for payload_text in (raw_refill_body, raw_chat_body):
            self.assertNotIn(self.secret_note_1, payload_text)
            self.assertNotIn(self.secret_note_2, payload_text)
            self.assertNotIn(self.veteran_1.username, payload_text)
            self.assertNotIn(self.veteran_2.username, payload_text)

    def test_single_uncorroborated_user_does_not_claim_crowd_popularity_consensus(self):
        """4. k>=2 distinct-listener check prevents a single user's feeling+event from claiming crowd consensus."""
        solitary_track = Track.objects.create(
            title="Solitary Reflection",
            artist="One Listener Band",
            preview_url="https://example.com/audio/solitary.mp3",
            created_by=self.curator,
        )
        solo_feeling = SongFeeling.objects.create(
            listener=self.veteran_1,
            track=solitary_track,
            note="Only veteran 1 tagged and played this",
        )
        solo_feeling.moods.set([self.happy])
        ListeningEvent.objects.create(
            listener=self.veteran_1,
            track=solitary_track,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=25,
        )

        priors_single = get_collective_mood_priors(
            [solitary_track.pk],
            target_moods=["happy"],
            exclude_user_id=self.new_listener.pk,
        )
        self.assertIn(solitary_track.pk, priors_single)
        self.assertFalse(priors_single[solitary_track.pk].has_consensus)
        self.assertTrue(priors_single[solitary_track.pk].has_recommendation_signal)
        self.assertLessEqual(priors_single[solitary_track.pk].raw_score, 18)

        # Once a second distinct listener completes the track, k>=2 consensus unlocks (<= +28)
        ListeningEvent.objects.create(
            listener=self.veteran_2,
            track=solitary_track,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=26,
        )
        priors_corroborated = get_collective_mood_priors(
            [solitary_track.pk],
            target_moods=["happy"],
            exclude_user_id=self.new_listener.pk,
        )
        self.assertTrue(priors_corroborated[solitary_track.pk].has_consensus)
        self.assertGreater(priors_corroborated[solitary_track.pk].raw_score, 18)
        self.assertLessEqual(priors_corroborated[solitary_track.pk].raw_score, 28)

        # Seed co-occurrence stays bounded <= 24 and excludes unplayable tracks
        co_scores = get_seed_cooccurrence_scores(
            self.seed_track.pk,
            [self.cooccur_track.pk, self.unplayable_crowd_track.pk],
            exclude_user_id=self.new_listener.pk,
        )
        self.assertIn(self.cooccur_track.pk, co_scores)
        self.assertLessEqual(co_scores[self.cooccur_track.pk], 24)
        self.assertNotIn(self.unplayable_crowd_track.pk, co_scores)

    def test_per_user_session_storage_isolation_and_logout_reset_across_user_switches(self):
        """5. base.html exposes data-user-id & data-empath-logout-form, and player.js isolates sessionStorage per user & resets on logout/switch."""
        from pathlib import Path
        import shutil
        import subprocess
        from django.conf import settings

        # A. Guest page renders data-user-id="anon"
        self.client.logout()
        guest_html = self.client.get(reverse("login")).content.decode("utf-8")
        self.assertIn('data-user-id="anon"', guest_html)

        # B. Authenticated users render their exact PK in data-user-id plus data-empath-logout-form
        self.client.force_login(self.veteran_1)
        user1_html = self.client.get(reverse("music:track_discover")).content.decode("utf-8")
        self.assertIn(f'data-user-id="{self.veteran_1.pk}"', user1_html)
        self.assertIn("data-empath-logout-form", user1_html)
        self.assertIn("data-no-pjax", user1_html)

        self.client.force_login(self.new_listener)
        user2_html = self.client.get(reverse("music:track_discover")).content.decode("utf-8")
        self.assertIn(f'data-user-id="{self.new_listener.pk}"', user2_html)
        self.assertNotIn(f'<body data-user-id="{self.veteran_1.pk}"', user2_html)

        # C. Static source inspection + Node VM behavioral verification of user scoping & logout reset
        player_js_path = Path(settings.BASE_DIR) / "static" / "js" / "player.js"
        player_js_src = player_js_path.read_text(encoding="utf-8")
        self.assertIn("empath_active_user_id", player_js_src)
        self.assertIn("empath_player_state_v1:", player_js_src)
        self.assertIn("empath_player_queue_v1:", player_js_src)
        self.assertIn("data-empath-logout-form", player_js_src)

        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to execute player.js runtime isolation harness.")

        vm_script = r"""
const fs = require("fs");
const vm = require("vm");

function createSessionStore(initial = {}) {
  const map = Object.assign(Object.create(null), initial);
  const store = {
    get length() { return Object.keys(map).length; },
    key(i) { return Object.keys(map)[i] || null; },
    getItem(k) { return Object.prototype.hasOwnProperty.call(map, k) ? map[k] : null; },
    setItem(k, v) { map[k] = String(v); },
    removeItem(k) { delete map[k]; },
    dump() { return Object.assign({}, map); },
  };
  return store;
}

function mountPlayer(userId, sharedSessionStorage) {
  const byId = Object.create(null);
  class FakeEl {
    constructor(tag, id = "") {
      this.tagName = tag.toUpperCase();
      this.id = id;
      this.attrs = Object.create(null);
      this.dataset = Object.create(null);
      this.children = [];
      this.parentNode = null;
      this.hidden = false;
      this.disabled = false;
      this.checked = true;
      this.value = "";
      this.textContent = "";
      this.innerHTML = "";
      this.src = "";
      this.paused = true;
      this.ended = false;
      this.seeking = false;
      this.muted = false;
      this.volume = 1;
      this.duration = 30;
      this.currentTime = 0;
      this.listeners = Object.create(null);
      this.classList = {
        set: new Set(),
        add(...c) { c.forEach(x => this.set.add(x)); },
        remove(...c) { c.forEach(x => this.set.delete(x)); },
        toggle(c, f) {
          const on = f === undefined ? !this.set.has(c) : Boolean(f);
          if (on) this.set.add(c); else this.set.delete(c);
          return on;
        },
        contains(c) { return this.set.has(c); },
      };
    }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "id") { this.id = String(v); byId[this.id] = this; }
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }
    }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    removeAttribute(k) {
      delete this.attrs[k];
      if (k === "src") this.src = "";
    }
    appendChild(ch) { ch.parentNode = this; this.children.push(ch); return ch; }
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
    removeEventListener() {}
    dispatchEvent(ev) {
      (this.listeners[ev.type] || []).slice().forEach(fn => fn.call(this, ev));
      return !ev.defaultPrevented;
    }
    contains(other) {
      let cur = other;
      while (cur) { if (cur === this) return true; cur = cur.parentNode; }
      return false;
    }
    matches(sel) {
      if (sel.startsWith("#")) return this.id === sel.slice(1);
      const m = sel.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
      if (m) return this.hasAttribute(m[1]) && (m[2] === undefined || this.getAttribute(m[1]) === m[2]);
      return false;
    }
    closest(sel) {
      let cur = this;
      while (cur && cur.matches) { if (cur.matches(sel)) return cur; cur = cur.parentNode; }
      return null;
    }
    querySelectorAll(sel) {
      const out = [];
      const walk = n => { for (const c of n.children) { if (c.matches(sel)) out.push(c); walk(c); } };
      walk(this);
      return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    focus() {}
    pause() { this.paused = true; this.dispatchEvent({ type: "pause" }); }
    load() {}
    play() {
      this.paused = false;
      this.ended = false;
      this.dispatchEvent({ type: "play" });
      this.dispatchEvent({ type: "playing" });
      return Promise.resolve();
    }
  }

  function makeEl(tag, id, attrs = {}) {
    const el = new FakeEl(tag, id);
    if (id) byId[id] = el;
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  }

  const body = makeEl("body", "", { "data-user-id": String(userId) });
  const winListeners = Object.create(null);
  const docListeners = Object.create(null);

  const playerBar = body.appendChild(makeEl("section", "empath-player-bar", {
    "data-events-url": "/music/api/listening-events/",
    "data-queue-refill-url": "/music/api/queue/refill/",
    "data-checkin-status-template": "/music/api/tracks/0/check-in-status/",
    "data-quick-feeling-template": "/music/api/tracks/0/quick-feeling/",
    "data-user-id": String(userId),
    "data-csrf-token": "csrf-123",
  }));
  const audio = playerBar.appendChild(makeEl("audio", "empath-audio"));
  [
    "empath-track-title", "empath-track-artist", "empath-artwork-wrap",
    "empath-attribution-row", "empath-attribution-text", "empath-store-link",
    "empath-prev-btn", "empath-play-btn", "empath-next-btn", "empath-replay-btn",
    "empath-player-status", "empath-current-time", "empath-duration", "empath-seek",
    "empath-queue-toggle-btn", "empath-queue-count", "empath-mute-btn",
    "empath-volume", "empath-volume-value", "empath-quick-feeling-btn"
  ].forEach(id => playerBar.appendChild(makeEl("div", id)));
  byId["empath-track-title"].textContent = "Select a track to preview";
  byId["empath-track-artist"].textContent = "Ready to preview";
  byId["empath-player-status"].textContent = "Ready";

  const queuePanel = body.appendChild(makeEl("section", "empath-queue-panel"));
  queuePanel.hidden = true;
  ["empath-queue-list", "empath-queue-summary", "empath-queue-refill-status",
   "empath-queue-clear-btn", "empath-queue-close-btn", "empath-queue-now-playing",
   "empath-queue-now-art", "empath-queue-now-title", "empath-queue-now-artist",
   "empath-queue-now-time", "empath-autoplay-toggle", "empath-checkins-toggle"
  ].forEach(id => queuePanel.appendChild(makeEl("div", id)));

  const logoutForm = body.appendChild(makeEl("form", "logout-form", {
    action: "/accounts/logout/",
    method: "post",
    "data-empath-logout-form": "",
    "data-no-pjax": "",
  }));

  const document = {
    readyState: "complete",
    cookie: "csrftoken=csrf-123",
    body,
    activeElement: body,
    getElementById: id => byId[id] || null,
    createElement: tag => new FakeEl(tag),
    querySelectorAll: sel => body.querySelectorAll(sel),
    querySelector: sel => body.querySelector(sel),
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    dispatchEvent(ev) { (docListeners[ev.type] || []).slice().forEach(fn => fn(ev)); return !ev.defaultPrevented; },
  };

  const sandbox = {
    window: null,
    document,
    navigator: {},
    URL,
    URLSearchParams,
    CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
    Date,
    fetch: () => Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve('{"status":"ok","tracks":[]}'), json: () => Promise.resolve({ status: "ok", tracks: [] }) }),
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener() {},
    dispatchWindowEvent(ev) { (winListeners[ev.type] || []).slice().forEach(fn => fn(ev)); },
    scrollTo() {},
    history: { pushState() {}, replaceState() {} },
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    sessionStorage: sharedSessionStorage,
    console,
  };
  sandbox.window = sandbox;
  sandbox.window.location = new URL("http://localhost:8000/music/discover/");

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
  return { sandbox, byId, audio, logoutForm, document };
}

// 1. User 41 (maysilee) plays a track & queues a song -> stored under user-scoped keys
const sharedStore = createSessionStore();
const session1 = mountPlayer("41", sharedStore);
session1.sandbox.window.EmpathPlayer.playTrack({
  id: 701, title: "Maysilee Song", artist: "Artist M", previewUrl: "https://example.com/m.mp3"
});
session1.sandbox.window.EmpathPlayer.enqueueTrack({
  id: 702, title: "Maysilee Queued", artist: "Artist Q", previewUrl: "https://example.com/q.mp3"
}, { next: false });

if (sharedStore.getItem("empath_active_user_id") !== "41") {
  throw new Error("Expected empath_active_user_id=41");
}
if (!sharedStore.getItem("empath_player_state_v1:41") || !sharedStore.getItem("empath_player_queue_v1:41")) {
  throw new Error("Expected user-scoped state & queue keys for user 41");
}

// Same-user reload (user 41) preserves track & queue
const session1Reload = mountPlayer("41", sharedStore);
const stReload = session1Reload.sandbox.window.EmpathPlayer.getState();
if (!stReload.activeTrack || stReload.activeTrack.id !== 701 || stReload.queue.length !== 1) {
  throw new Error("Same-user reload failed to restore user 41 track & queue");
}

// 2. Submitting logout form clears audio, UI, queue, and storage (even after pagehide fires!)
let logoutPrevented = false;
session1Reload.document.dispatchEvent({
  type: "submit",
  target: session1Reload.logoutForm,
  preventDefault() { logoutPrevented = true; this.defaultPrevented = true; },
});
session1Reload.sandbox.dispatchWindowEvent({ type: "pagehide" });

if (logoutPrevented) {
  throw new Error("Logout form submit should not be preventDefault-blocked");
}
if (!session1Reload.audio.paused || session1Reload.audio.src !== "") {
  throw new Error("Audio element not paused and cleared on logout");
}
if (session1Reload.byId["empath-track-title"].textContent !== "Select a track to preview") {
  throw new Error("Player bar title not reset to default on logout");
}
if (session1Reload.byId["empath-player-status"].textContent !== "Ready") {
  throw new Error("Player status not reset to Ready on logout");
}
if (Object.keys(sharedStore.dump()).length !== 0) {
  throw new Error("Expected sessionStorage purged on logout, got: " + JSON.stringify(sharedStore.dump()));
}

// 3. Direct user switch (e.g. stale storage from user 41 + legacy key, then user 99 kenj logs in)
const dirtyStore = createSessionStore({
  "empath_active_user_id": "41",
  "empath_player_state_v1:41": JSON.stringify({ track: { id: 701, title: "Maysilee Leak", artist: "Leak", previewUrl: "https://example.com/m.mp3" }, queue: [{ id: 702, title: "Leak Q", artist: "Leak", previewUrl: "https://example.com/q.mp3" }] }),
  "empath_player_queue_v1:41": JSON.stringify([{ id: 702, title: "Leak Q", artist: "Leak", previewUrl: "https://example.com/q.mp3" }]),
  "empathtune_player_state_v2": JSON.stringify({ track: { id: 700, title: "Legacy Leak", artist: "Old", previewUrl: "https://example.com/old.mp3" } }),
});
const sessionKenj = mountPlayer("99", dirtyStore);
const stKenj = sessionKenj.sandbox.window.EmpathPlayer.getState();
if (stKenj.activeTrack !== null || stKenj.queue.length !== 0) {
  throw new Error("User 99 inherited previous user's track or queue!");
}
if (dirtyStore.getItem("empath_active_user_id") !== "99") {
  throw new Error("Expected empath_active_user_id updated to 99");
}
if (dirtyStore.getItem("empath_player_state_v1:41") || dirtyStore.getItem("empathtune_player_state_v2")) {
  throw new Error("Stale user 41 or legacy player keys were not purged on user switch");
}
console.log("USER_ISOLATION_VM_OK");
"""
        proc = subprocess.run(
            [node_bin, "-e", vm_script, str(player_js_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"player.js user isolation VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("USER_ISOLATION_VM_OK", proc.stdout)

    def test_two_way_collective_learning_loop_with_privacy_and_clean_client_copy(self):
        """6. User A's SongFeeling + completion immediately trains recommendations for User B with zero privacy/dev-jargon leaks, while User B's personal meaning & early_skip override."""
        from pathlib import Path
        from django.conf import settings

        energy = MoodTag.objects.get(slug="energy")
        two_way_track = Track.objects.create(
            title="Neon Pulse Runner",
            artist="Synth Horizon",
            genre="Electronic",
            preview_url="https://example.com/audio/neon-pulse-runner.mp3",
            created_by=self.curator,
        )
        user_a_secret = "USER_A_PRIVATE_JOURNAL_88421"

        # Step 1: User A saves a SongFeeling + completes two_way_track (no curator MoodTag on track)
        a_feeling = SongFeeling.objects.create(
            listener=self.veteran_1,
            track=two_way_track,
            note=user_a_secret,
        )
        a_feeling.moods.set([energy])
        ListeningEvent.objects.create(
            listener=self.veteran_1,
            track=two_way_track,
            event_type=ListeningEvent.EventType.COMPLETION,
            listened_seconds=28,
        )

        # Step 2: User B immediately receives two_way_track as an anonymized mood recommendation
        self.client.force_login(self.new_listener)
        chat_resp = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "Give me energized music"}),
            content_type="application/json",
        )
        self.assertEqual(chat_resp.status_code, 200)
        raw_chat = chat_resp.content.decode("utf-8")
        chat_data = chat_resp.json()
        self.assertEqual(chat_data["autoplay_track"]["id"], two_way_track.pk)
        self.assertEqual(chat_data["recommendations"][0]["explanation"], REASON_POPULAR_FOR_MOOD)
        self.assertEqual(REASON_POPULAR_FOR_MOOD, "Recommended for this mood")

        refill_resp = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"target_mood": "energy", "limit": 10}),
            content_type="application/json",
        )
        self.assertEqual(refill_resp.status_code, 200)
        raw_refill = refill_resp.content.decode("utf-8")
        refill_tracks = refill_resp.json()["tracks"]
        refill_by_id = {t["id"]: t for t in refill_tracks}
        self.assertEqual(refill_tracks[0]["id"], two_way_track.pk)
        self.assertEqual(refill_by_id[two_way_track.pk]["reason"], REASON_POPULAR_FOR_MOOD)

        # Zero leak of User A's private note, username, or email
        for body_text in (raw_chat, raw_refill):
            self.assertNotIn(user_a_secret, body_text)
            self.assertNotIn(self.veteran_1.username, body_text)
            self.assertNotIn(self.veteran_1.email, body_text)

        # Step 3: User B saves their own SongFeeling (+100) and early-skips two_way_track (-40) -> personal meaning overrides
        user_b_track = Track.objects.create(
            title="My Personal Anthem",
            artist="Own Favorite Band",
            genre="Pop",
            preview_url="https://example.com/audio/my-personal-anthem.mp3",
            created_by=self.curator,
        )
        b_feeling = SongFeeling.objects.create(
            listener=self.new_listener,
            track=user_b_track,
            note="My go-to morning energy boost",
        )
        b_feeling.moods.set([energy])
        ListeningEvent.objects.create(
            listener=self.new_listener,
            track=two_way_track,
            event_type=ListeningEvent.EventType.EARLY_SKIP,
            listened_seconds=2,
        )

        refill_after = self.client.post(
            reverse("music:api_queue_refill"),
            data=json.dumps({"target_mood": "energy", "limit": 10}),
            content_type="application/json",
        ).json()["tracks"]
        after_by_id = {t["id"]: t for t in refill_after}
        self.assertEqual(refill_after[0]["id"], user_b_track.pk)
        self.assertEqual(after_by_id[user_b_track.pk]["reason"], REASON_SAVED_FEELING)
        self.assertLess(
            after_by_id[two_way_track.pk]["score"],
            after_by_id[self.fresh_untagged.pk]["score"],
        )

        chat_after = self.client.post(
            reverse("music:api_mood_chat"),
            data=json.dumps({"prompt": "Give me energized music"}),
            content_type="application/json",
        ).json()
        self.assertEqual(chat_after["autoplay_track"]["id"], user_b_track.pk)
        self.assertIn("personal", chat_after["recommendations"][0]["explanation"].lower())

        # Step 4: Client-facing HTML & JS copy audit — zero dev/internal/vendor jargon leaks
        forbidden_ui_phrases = (
            "cold start",
            "seed co-occurrence",
            "heuristic",
            "seeded yet",
            "tracked event",
            "syncing to supabase",
            "synced to supabase",
            "audio preview url",
        )
        for url_name in ("dashboard:listener", "music:track_discover", "music:sound_profile", "music:listening_history"):
            rendered = self.client.get(reverse(url_name)).content.decode("utf-8").lower()
            for phrase in forbidden_ui_phrases:
                self.assertNotIn(phrase, rendered, msg=f"Internal phrase '{phrase}' leaked into {url_name}")

        for js_rel in ("static/js/player.js", "static/js/mood_chat.js", "static/js/sync_status.js"):
            js_lower = (Path(settings.BASE_DIR) / js_rel).read_text(encoding="utf-8").lower()
            for phrase in ("syncing to supabase", "synced to supabase", "audio preview url", "cold start", "seed co-occurrence"):
                self.assertNotIn(phrase, js_lower, msg=f"Internal phrase '{phrase}' leaked into {js_rel}")



