import re
from typing import Any

from django.db.models import Count, Q
from django.urls import reverse

from music.models import ListeningEvent, SongFeeling, Track

from .mood_nlp import CANONICAL_MOOD_LABELS, score_note_mood_associations
from .queue_retriever import (
    MAX_CANDIDATE_POOL,
    RECENT_LISTENING_WINDOW,
    REASON_COLD_START_DISCOVERY,
    REASON_POPULAR_FOR_MOOD,
    STAGE_COLD_START,
    WEIGHT_MAX_COLLECTIVE_MOOD,
    get_collective_mood_priors,
    get_listener_maturity,
    is_track_playable_for_queue,
)

WEIGHT_PERSONAL_MOOD_MATCH = 100
WEIGHT_PERSONAL_NOTE_MATCH = 60
WEIGHT_CATALOG_MOOD_MATCH = 30
WEIGHT_FAVORITE_BOOST = 20
WEIGHT_COMPLETION_REPLAY_BOOST = 12
WEIGHT_EARLY_SKIP_PENALTY = -40
WEIGHT_PLAYABLE_PREVIEW_BOOST = 8

_PROMPT_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "want",
        "need",
        "feel",
        "feeling",
        "something",
        "anything",
        "music",
        "song",
        "songs",
        "track",
        "tracks",
        "play",
        "some",
        "like",
        "very",
        "more",
        "less",
        "pero",
        "kaso",
        "para",
        "gusto",
        "kailangan",
        "maging",
        "lang",
    }
)


def _extract_meaningful_tokens(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]{4,}", (text or "").lower())
    return {tok for tok in tokens if tok not in _PROMPT_STOPWORDS}


def _build_track_recommendation_dict(
    track: Track,
    score: int,
    explanation: str,
) -> dict[str, Any]:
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
        "source_provider": track.source_provider,
        "store_url": track.safe_store_url,
        "attribution": track.provider_attribution,
        "feeling_url": reverse("music:song_feeling_upsert", args=[track.pk]),
        "score": score,
        "explanation": explanation,
    }


def recommend_tracks_for_user(
    user: Any,
    intent: dict[str, Any],
    limit: int = 15,
) -> list[dict[str, Any]]:
    """
    Rank EmpathTune catalog & user-saved `Track` records for `user` using personal
    `SongFeeling` associations first, catalog `MoodTag` metadata second, and listening
    behavior signals (`completion`/`replay` vs `early_skip`) third.

    Never makes external API calls and never substitutes demo audio when `preview_url` is blank.
    """
    try:
        clamped_limit = max(1, min(50, int(limit or 15)))
    except (TypeError, ValueError):
        clamped_limit = 15

    if not isinstance(intent, dict) or intent.get("needs_clarification"):
        return []

    target_moods: list[str] = [
        str(m).strip().lower() for m in (intent.get("target_moods") or []) if str(m).strip()
    ]
    avoided_moods: set[str] = {
        str(m).strip().lower() for m in (intent.get("avoided_moods") or []) if str(m).strip()
    }
    prompt_tokens = _extract_meaningful_tokens(str(intent.get("prompt") or ""))
    activity = str(intent.get("activity") or "").strip().lower()
    if activity and len(activity) >= 4:
        prompt_tokens.add(activity)

    feelings_by_track: dict[int, SongFeeling] = {}
    events_by_track: dict[int, list[str]] = {}
    recent_interacted_ids: set[int] = set()
    is_authenticated_user = bool(user is not None and getattr(user, "is_authenticated", False))
    user_pk = getattr(user, "pk", None) if is_authenticated_user else None

    if is_authenticated_user:
        user_feelings = (
            SongFeeling.objects.filter(listener=user)
            .select_related("track", "track__created_by")
            .prefetch_related("moods", "track__moods")
        )
        for feeling in user_feelings:
            feelings_by_track[feeling.track_id] = feeling

        user_events = (
            ListeningEvent.objects.filter(
                listener=user,
                event_type__in=[
                    ListeningEvent.EventType.COMPLETION,
                    ListeningEvent.EventType.REPLAY,
                    ListeningEvent.EventType.EARLY_SKIP,
                ],
            )
            .order_by("-created_at", "-id")
            .values_list("track_id", "event_type")
        )
        for track_id, event_type in user_events:
            events_by_track.setdefault(track_id, []).append(event_type)

        recent_interacted_ids = set(
            ListeningEvent.objects.filter(listener=user)
            .order_by("-created_at", "-id")
            .values_list("track_id", flat=True)[:RECENT_LISTENING_WINDOW]
        )

    candidates_by_id: dict[int, Track] = {}
    for feeling in feelings_by_track.values():
        if feeling.track_id and len(candidates_by_id) < MAX_CANDIDATE_POOL:
            candidates_by_id[feeling.track_id] = feeling.track

    base_qs = Track.objects.select_related("created_by").prefetch_related("moods")
    if target_moods and len(candidates_by_id) < MAX_CANDIDATE_POOL:
        crowd_q = SongFeeling.objects.filter(moods__slug__in=target_moods)
        if user_pk is not None:
            crowd_q = crowd_q.exclude(listener_id=user_pk)
        crowd_track_ids = [
            row["track_id"]
            for row in crowd_q.values("track_id")
            .annotate(listener_count=Count("listener_id", distinct=True))
            .order_by("-listener_count", "-track_id")[:MAX_CANDIDATE_POOL]
        ]
        mood_filter = Q(moods__slug__in=target_moods)
        if crowd_track_ids:
            mood_filter |= Q(pk__in=crowd_track_ids)
        remaining_slots = MAX_CANDIDATE_POOL - len(candidates_by_id)
        for track in (
            base_qs.exclude(pk__in=candidates_by_id.keys())
            .filter(mood_filter)
            .distinct()
            .order_by("-created_at", "-id")[:remaining_slots]
        ):
            candidates_by_id[track.pk] = track

    if len(candidates_by_id) < MAX_CANDIDATE_POOL:
        remaining_slots = MAX_CANDIDATE_POOL - len(candidates_by_id)
        for track in base_qs.exclude(pk__in=candidates_by_id.keys()).order_by("-created_at", "-id")[
            :remaining_slots
        ]:
            candidates_by_id[track.pk] = track

    candidates = list(candidates_by_id.values())
    if not candidates:
        return []

    maturity = get_listener_maturity(
        user,
        feelings_count=len(feelings_by_track) if is_authenticated_user else 0,
    )
    is_day_one_cold_start = bool(
        maturity.stage == STAGE_COLD_START
        and maturity.feelings_count == 0
        and maturity.events_count == 0
    )
    collective_priors = get_collective_mood_priors(
        [t.pk for t in candidates if t.pk],
        target_moods=target_moods,
        exclude_user_id=user_pk,
    )

    matched_entries: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
    fallback_entries: list[tuple[tuple[int, int, int], dict[str, Any]]] = []

    for track in candidates:
        catalog_mood_map = {m.slug: m.label for m in track.moods.all()}
        catalog_slugs = set(catalog_mood_map.keys())

        feeling = feelings_by_track.get(track.pk)
        feeling_mood_map = {m.slug: m.label for m in feeling.moods.all()} if feeling else {}
        feeling_slugs = set(feeling_mood_map.keys())

        note_text = feeling.note if feeling else ""
        note_mood_scores = score_note_mood_associations(note_text) if note_text else {}
        note_slugs = set(note_mood_scores.keys())

        # Strict exclusion if personal feeling tags, personal note moods, or catalog moods match avoided_moods.
        if avoided_moods and (avoided_moods & (feeling_slugs | note_slugs | catalog_slugs)):
            continue

        score = 0
        primary_reasons: list[str] = []
        secondary_reasons: list[str] = []
        has_mood_or_note_match = False
        has_personal_match = False

        track_events = events_by_track.get(track.pk, [])
        has_positive_listen = any(
            ev in (ListeningEvent.EventType.COMPLETION, ListeningEvent.EventType.REPLAY)
            for ev in track_events
        )
        has_recent_early_skip = bool(
            track_events and track_events[0] == ListeningEvent.EventType.EARLY_SKIP
        )

        # 1. Personal SongFeeling mood tag match (+100)
        matched_personal = [slug for slug in target_moods if slug in feeling_slugs]
        if matched_personal:
            has_mood_or_note_match = True
            has_personal_match = True
            score += WEIGHT_PERSONAL_MOOD_MATCH + 15 * (len(matched_personal) - 1)
            lead_slug = matched_personal[0]
            lead_label = feeling_mood_map.get(lead_slug) or CANONICAL_MOOD_LABELS.get(
                lead_slug, lead_slug.title()
            )
            primary_reasons.append(f"Matches your personal '{lead_label}' meaning")

        # 2. Personal SongFeeling.note mood or keyword match (+60)
        if note_text:
            matched_note_moods = [slug for slug in target_moods if slug in note_mood_scores]
            note_tokens = _extract_meaningful_tokens(note_text)
            keyword_overlap = bool(prompt_tokens and (prompt_tokens & note_tokens))
            if matched_note_moods or keyword_overlap:
                has_mood_or_note_match = True
                has_personal_match = True
                score += WEIGHT_PERSONAL_NOTE_MATCH
                if matched_note_moods:
                    note_slug = matched_note_moods[0]
                    note_label = CANONICAL_MOOD_LABELS.get(note_slug, note_slug.title())
                    primary_reasons.append(f"Matches your note ('{note_label}')")
                else:
                    primary_reasons.append("Matches your personal note")

        # 3. Catalog MoodTag match (+30) for cold-start / discovery
        matched_catalog = [slug for slug in target_moods if slug in catalog_slugs]
        if matched_catalog:
            has_mood_or_note_match = True
            score += WEIGHT_CATALOG_MOOD_MATCH + 5 * (len(matched_catalog) - 1)
            cat_slug = matched_catalog[0]
            cat_label = catalog_mood_map.get(cat_slug) or CANONICAL_MOOD_LABELS.get(
                cat_slug, cat_slug.title()
            )
            if not primary_reasons:
                primary_reasons.append(f"Catalog mood: {cat_label}")
            else:
                secondary_reasons.append(f"Catalog: {cat_label}")

        # 3b. Adaptive Collective Crowd Consensus (`<= +28` on cold-start, tapered for maturing/veteran;
        #     playable tracks only, suppressed when personally early-skipped)
        prior = collective_priors.get(track.pk) if track.pk else None
        is_queue_playable = is_track_playable_for_queue(track)
        if prior is not None and is_queue_playable and not has_recent_early_skip:
            collective_boost = min(
                WEIGHT_MAX_COLLECTIVE_MOOD,
                int(round(prior.raw_score * maturity.collective_mood_multiplier)),
            )
            score += collective_boost
            if (
                (prior.has_consensus or prior.has_recommendation_signal)
                and collective_boost >= 5
                and (not target_moods or bool(prior.matched_mood_slugs))
            ):
                has_mood_or_note_match = True
                if not has_personal_match and not primary_reasons:
                    primary_reasons.append(REASON_POPULAR_FOR_MOOD)
                elif (
                    not has_personal_match
                    and maturity.stage == STAGE_COLD_START
                    and collective_boost >= 16
                ):
                    secondary_reasons.insert(0, primary_reasons[0])
                    primary_reasons[0] = REASON_POPULAR_FOR_MOOD
                else:
                    secondary_reasons.append(REASON_POPULAR_FOR_MOOD)

        # 4. Favorite boost (+20)
        if feeling and feeling.is_favorite:
            score += WEIGHT_FAVORITE_BOOST
            secondary_reasons.append("★ Favorite")

        # 5. ListeningEvent history (+12 completion/replay, -40 recent early_skip)
        if has_positive_listen:
            score += WEIGHT_COMPLETION_REPLAY_BOOST
            secondary_reasons.append("Frequently completed")
        if has_recent_early_skip:
            score += WEIGHT_EARLY_SKIP_PENALTY

        # 6. Playable preview & adaptive cold-start exploration boost (+16 cold-start, +10 maturing, +8 veteran)
        playable_flag = 1 if is_queue_playable else (1 if track.safe_preview_url else 0)
        if playable_flag:
            score += WEIGHT_PLAYABLE_PREVIEW_BOOST
            if (
                is_queue_playable
                and not has_recent_early_skip
                and feeling is None
                and (track.pk not in recent_interacted_ids)
                and (track.pk not in events_by_track)
            ):
                extra_exploration = max(0, maturity.exploration_bonus - WEIGHT_PLAYABLE_PREVIEW_BOOST)
                score += extra_exploration

        if primary_reasons:
            explanation = primary_reasons[0]
            if feeling and feeling.is_favorite and "Favorite" not in explanation:
                explanation = f"{explanation} · ★ Favorite"
        elif secondary_reasons:
            explanation = " · ".join(secondary_reasons[:2])
        elif is_day_one_cold_start and is_queue_playable and not has_recent_early_skip:
            explanation = REASON_COLD_START_DISCOVERY
        else:
            explanation = "Available in your EmpathTune catalog"

        sort_key = (score, playable_flag, track.pk or 0)
        serialized = _build_track_recommendation_dict(track, score=score, explanation=explanation)

        if has_mood_or_note_match:
            matched_entries.append((sort_key, serialized))
        elif score >= 0:
            fallback_entries.append((sort_key, serialized))

    ranked_pool = matched_entries if matched_entries else fallback_entries
    ranked_pool.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _key, item in ranked_pool[:clamped_limit]]
