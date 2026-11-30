from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from music.models import ListeningEvent, Track

User = get_user_model()


class ListenerDashboardListeningActivityTests(TestCase):
    """Tests for Phase 2 Recent Listening Activity & queue controls on Listener Dashboard."""

    @classmethod
    def setUpTestData(cls):
        cls.curator = User.objects.create_user(
            username="dash_curator",
            email="dash_curator@example.com",
            password="StrongPassword123!",
            role="curator",
        )
        cls.listener_a = User.objects.create_user(
            username="dash_listener_a",
            email="dash_listener_a@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.listener_b = User.objects.create_user(
            username="dash_listener_b",
            email="dash_listener_b@example.com",
            password="StrongPassword123!",
            role="listener",
        )
        cls.track_a = Track.objects.create(
            title="ere",
            artist="juan karlos",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/ere.m4a",
            store_url="https://music.apple.com/ph/album/ere/1700001?i=1700002",
            source_provider="itunes",
            external_id="1700002",
            created_by=cls.curator,
        )
        cls.track_b = Track.objects.create(
            title="Private Listener B Track",
            artist="Secret Artist",
            preview_url="https://example.com/secret.m4a",
            source_provider="curator",
            created_by=cls.curator,
        )

    def test_listener_dashboard_renders_own_listening_activity_and_queue_controls(self):
        """Listener dashboard shows request.user's listening events, meaningful count, and queue buttons only."""
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=self.track_a,
            event_type=ListeningEvent.EventType.PLAY_START,
            listened_seconds=0,
        )
        ListeningEvent.objects.create(
            listener=self.listener_a,
            track=self.track_a,
            event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN,
            listened_seconds=15,
        )
        ListeningEvent.objects.create(
            listener=self.listener_b,
            track=self.track_b,
            event_type=ListeningEvent.EventType.MEANINGFUL_LISTEN,
            listened_seconds=22,
        )

        self.client.force_login(self.listener_a)
        resp = self.client.get(reverse("dashboard:listener"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["listener_stats"]["meaningful_listens_count"], 1)

        html = resp.content.decode("utf-8")
        self.assertIn('id="recent-listening-activity"', html)
        self.assertIn("Recent Listening Activity", html)
        self.assertIn("Meaningful Listen", html)
        self.assertIn("15s listened", html)
        self.assertIn("ere", html)
        self.assertIn(f'data-track-id="{self.track_a.pk}"', html)
        self.assertIn("data-queue-track", html)
        self.assertIn("+ Queue", html)
        self.assertIn("Up Next", html)
        self.assertNotIn("Private Listener B Track", html)

    def test_listener_dashboard_renders_mood_chat_and_gentle_checkin_ui(self):
        """GET /dashboard/listener/ renders Mood Chat prompt, quick chips, feedback bar, and #gentle-check-in."""
        self.client.force_login(self.listener_a)
        resp = self.client.get(reverse("dashboard:listener"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertIn('id="gentle-check-in"', html)
        self.assertIn("How does this song make you feel?", html)
        self.assertIn("Gentle check-ins", html)
        self.assertIn("How are you feeling?", html)
        self.assertIn("☂ In my feelings", html)
        self.assertIn("♡ Falling in love", html)
        self.assertIn("◎ Need to focus", html)
        self.assertIn("☀ Lift me up", html)
        self.assertIn("Play Now", html)
        self.assertIn("Load All into Queue", html)
        self.assertIn("Did this queue match what you wanted?", html)

