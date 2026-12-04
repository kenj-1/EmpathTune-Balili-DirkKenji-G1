from dataclasses import dataclass, field
from typing import Any, Iterable

from django.db.models import Q

from music.models import ListeningEvent, SongFeeling, Track

from .mood_nlp import score_note_mood_associations

MAX_CANDIDATE_POOL = 200
DEFAULT_BATCH_SIZE = 15
RECENT_LISTENING_WINDOW = 50

POOL_PERSONAL_MEANING = "personal_meaning"
POOL_SEED_CONTEXT = "seed_context"
POOL_EXPLORATION = "exploration"
POOL_CATALOG_FALLBACK = "catalog_fallback"


@dataclass
class QueueCandidate:
    """ Playable catalog Track candidate enriched with multi-source retrieval context. """

    track: Track
    sources: set[str] = field(default_factory=set)
    catalog_mood_map: dict[str, str] = field(default_factory=dict)
    feeling: SongFeeling | None = None
    feeling_mood_map: dict[str, str] = field(default_factory=dict)
    note_mood_scores: dict[str, float] = field(default_factory=dict)
    is_unplayed_novelty: bool = False

    @property
    def catalog_mood_slugs(self) -> set[str]:
        return set(self.catalog_mood_map.keys())

    @property
    def feeling_mood_slugs(self) -> set[str]:
        return set(self.feeling_mood_map.keys())

    @property
    def note_mood_slugs(self) -> set[str]:
        return set(self.note_mood_scores.keys())


@dataclass
class CandidateRetrievalContext:
    """ Structured result of multi-source candidate retrieval for downstream scoring. """

    candidates: list[QueueCandidate]
    seed_track: Track | None
    seed_mood_slugs: set[str]
    target_mood_slugs: list[str]
    avoided_mood_slugs: set[str]
    excluded_track_ids: set[int]
    recent_interacted_track_ids: set[int]


def _normalize_positive_ids(raw_ids: Iterable[Any] | None) -> set[int]:
    if not raw_ids:
        return set()
    cleaned: set[int] = set()
    for raw in raw_ids:
        if isinstance(raw, bool) or raw in (None, ""):
            continue
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            cleaned.add(parsed)
    return cleaned


def _normalize_mood_slugs(raw_moods: Iterable[Any] | None) -> list[str]:
    if not raw_moods:
        return []
    result: list[str] = []
    for raw in raw_moods:
        if not isinstance(raw, str):
            continue
        slug = raw.strip().lower()
        if slug and slug not in result:
            result.append(slug)
    return result


def is_track_playable_for_queue(track: Track | None) -> bool:
    """
    Enforce provider & licensing eligibility:
    - Track must exist in the database (`pk` present) and not be marked `unavailable`.
    - `safe_preview_url` must be a valid `http`/`https` URL (never demo/mock audio).
    - iTunes promotional previews must also carry a valid `safe_store_url` attribution link.
    """
    if track is None or not track.pk:
        return False
    if bool(getattr(track, "unavailable", False)):
        return False
    safe_preview = track.safe_preview_url
    if not safe_preview:
        return False
    provider = (track.source_provider or "").strip().lower()
    if provider == Track.SOURCE_ITUNES and not track.safe_store_url:
        return False
    return True


def _base_playable_tracks_queryset(excluded_ids: set[int]):
    """
    Return an eager-loaded queryset over playable catalog `Track` records,
    preventing N+1 queries on `created_by` and `moods`.
    """
    qs = (
        Track.objects.exclude(preview_url="")
        .select_related("created_by")
        .prefetch_related("moods")
    )
    if excluded_ids:
        qs = qs.exclude(pk__in=excluded_ids)
    return qs


def retrieve_queue_candidates(
    user: Any,
    *,
    seed_track: Track | None = None,
    seed_track_id: int | None = None,
    excluded_ids: Iterable[Any] | None = None,
    target_mood: str | None = None,
    target_moods: Iterable[str] | None = None,
    avoided_moods: Iterable[str] | None = None,
    max_pool_size: int = MAX_CANDIDATE_POOL,
) -> CandidateRetrievalContext:
    """
    Retrieve up to `max_pool_size` (`MAX_CANDIDATE_POOL = 200`) unique, playable catalog
    `Track` candidates across three bounded pools without making any external API calls:

    1. Personal Meaning Pool (`SongFeeling` matches for `user`).
    2. Seed & Session Context Pool (shared `MoodTag`s, artist, or genre with `seed_track`
       and/or active mood filter).
    3. Exploration / Novelty Pool (playable catalog tracks not recently played or skipped
       by `user`, followed by remaining eligible catalog tracks when the catalog is small).
    """
    try:
        clamped_pool_size = max(1, min(MAX_CANDIDATE_POOL, int(max_pool_size or MAX_CANDIDATE_POOL)))
    except (TypeError, ValueError):
        clamped_pool_size = MAX_CANDIDATE_POOL

    resolved_seed = seed_track
    parsed_seed_ids = _normalize_positive_ids([seed_track_id] if seed_track_id is not None else [])
    resolved_seed_id = resolved_seed.pk if (resolved_seed and resolved_seed.pk) else (
        next(iter(parsed_seed_ids), None)
    )
    if resolved_seed is None and resolved_seed_id is not None:
        resolved_seed = (
            Track.objects.select_related("created_by")
            .prefetch_related("moods")
            .filter(pk=resolved_seed_id)
            .first()
        )

    hard_excluded_ids = _normalize_positive_ids(excluded_ids)
    if resolved_seed_id is not None:
        hard_excluded_ids.add(resolved_seed_id)
    if resolved_seed is not None and resolved_seed.pk:
        hard_excluded_ids.add(resolved_seed.pk)

    avoided_set = set(_normalize_mood_slugs(avoided_moods))

    explicit_targets: list[str] = []
    if isinstance(target_mood, str) and target_mood.strip():
        explicit_targets.extend(_normalize_mood_slugs([target_mood]))
    if target_moods:
        for slug in _normalize_mood_slugs(target_moods):
            if slug not in explicit_targets:
                explicit_targets.append(slug)
    explicit_targets = [slug for slug in explicit_targets if slug not in avoided_set]

    seed_mood_slugs: set[str] = set()
    if resolved_seed is not None and resolved_seed.pk:
        seed_mood_slugs = {
            m.slug for m in resolved_seed.moods.all() if m.slug not in avoided_set
        }

    is_authenticated_user = bool(user is not None and getattr(user, "is_authenticated", False))
    feelings_by_track: dict[int, SongFeeling] = {}
    ordered_user_feelings: list[SongFeeling] = []
    recent_interacted_ids: set[int] = set()

    if is_authenticated_user:
        ordered_user_feelings = list(
            SongFeeling.objects.filter(listener=user)
            .select_related("track", "track__created_by")
            .prefetch_related("moods", "track__moods")
            .order_by("-is_favorite", "-updated_at", "-id")
        )
        for feeling in ordered_user_feelings:
            feelings_by_track[feeling.track_id] = feeling

        if resolved_seed is not None and resolved_seed.pk in feelings_by_track:
            seed_feeling = feelings_by_track[resolved_seed.pk]
            for m in seed_feeling.moods.all():
                if m.slug not in avoided_set:
                    seed_mood_slugs.add(m.slug)

        recent_interacted_ids = set(
            ListeningEvent.objects.filter(listener=user)
            .order_by("-created_at", "-id")
            .values_list("track_id", flat=True)[:RECENT_LISTENING_WINDOW]
        )

    active_context_moods: list[str] = list(explicit_targets)
    for slug in sorted(seed_mood_slugs):
        if slug not in active_context_moods:
            active_context_moods.append(slug)
    active_context_mood_set = set(active_context_moods)

    candidates_by_id: dict[int, QueueCandidate] = {}

    def _register_candidate(track: Track, pool_name: str) -> bool:
        if track is None or not track.pk or track.pk in hard_excluded_ids:
            return False
        if not is_track_playable_for_queue(track):
            return False

        existing = candidates_by_id.get(track.pk)
        if existing is not None:
            existing.sources.add(pool_name)
            return True

        if len(candidates_by_id) >= clamped_pool_size:
            return False

        catalog_mood_map = {m.slug: m.label for m in track.moods.all()}
        feeling = feelings_by_track.get(track.pk)
        feeling_mood_map = {m.slug: m.label for m in feeling.moods.all()} if feeling else {}
        note_scores = (
            score_note_mood_associations(feeling.note)
            if (feeling and feeling.note)
            else {}
        )

        combined_slugs = (
            set(catalog_mood_map.keys())
            | set(feeling_mood_map.keys())
            | set(note_scores.keys())
        )
        if avoided_set and (avoided_set & combined_slugs):
            return False

        candidates_by_id[track.pk] = QueueCandidate(
            track=track,
            sources={pool_name},
            catalog_mood_map=catalog_mood_map,
            feeling=feeling,
            feeling_mood_map=feeling_mood_map,
            note_mood_scores=note_scores,
            is_unplayed_novelty=(track.pk not in recent_interacted_ids),
        )
        return True

    # 1. Personal Meaning Pool: user's saved SongFeelings (mood-aligned first, then general)
    if ordered_user_feelings:
        unmatched_feelings: list[SongFeeling] = []
        for feeling in ordered_user_feelings:
            if len(candidates_by_id) >= clamped_pool_size:
                break
            feeling_slugs = {m.slug for m in feeling.moods.all()}
            note_slugs = (
                set(score_note_mood_associations(feeling.note).keys())
                if feeling.note
                else set()
            )
            track_slugs = {m.slug for m in feeling.track.moods.all()}
            if not active_context_mood_set or (
                active_context_mood_set & (feeling_slugs | note_slugs | track_slugs)
            ):
                _register_candidate(feeling.track, POOL_PERSONAL_MEANING)
            else:
                unmatched_feelings.append(feeling)

        for feeling in unmatched_feelings:
            if len(candidates_by_id) >= clamped_pool_size:
                break
            _register_candidate(feeling.track, POOL_PERSONAL_MEANING)

    # 2. Seed & Session Context Pool: tracks sharing MoodTags, artist, or genre context
    if len(candidates_by_id) < clamped_pool_size:
        context_query = Q()
        has_context_filter = False

        if active_context_moods:
            context_query |= Q(moods__slug__in=active_context_moods)
            has_context_filter = True

        if resolved_seed is not None:
            seed_artist = (resolved_seed.artist or "").strip()
            seed_genre = (resolved_seed.genre or "").strip()
            if seed_artist:
                context_query |= Q(artist__iexact=seed_artist)
                has_context_filter = True
            if seed_genre:
                context_query |= Q(genre__iexact=seed_genre)
                has_context_filter = True

        if has_context_filter:
            seed_qs = _base_playable_tracks_queryset(hard_excluded_ids).filter(context_query)
            if avoided_set:
                seed_qs = seed_qs.exclude(moods__slug__in=avoided_set)
            for track in seed_qs.distinct().order_by("-created_at", "-id")[:clamped_pool_size]:
                if len(candidates_by_id) >= clamped_pool_size:
                    break
                _register_candidate(track, POOL_SEED_CONTEXT)

    # 3. Exploration / Novelty Pool: playable catalog tracks not recently played or skipped
    if len(candidates_by_id) < clamped_pool_size:
        novelty_excluded = hard_excluded_ids | recent_interacted_ids | set(candidates_by_id.keys())
        novelty_qs = _base_playable_tracks_queryset(novelty_excluded)
        if avoided_set:
            novelty_qs = novelty_qs.exclude(moods__slug__in=avoided_set)
        remaining_slots = clamped_pool_size - len(candidates_by_id)
        for track in novelty_qs.order_by("-created_at", "-id")[:remaining_slots]:
            if len(candidates_by_id) >= clamped_pool_size:
                break
            _register_candidate(track, POOL_EXPLORATION)

    # Bounded small-catalog backfill if pool still has room (allows previously played/skipped
    # tracks not in excluded_ids to be evaluated by behavioral scoring rather than starving)
    if len(candidates_by_id) < clamped_pool_size:
        fallback_excluded = hard_excluded_ids | set(candidates_by_id.keys())
        fallback_qs = _base_playable_tracks_queryset(fallback_excluded)
        if avoided_set:
            fallback_qs = fallback_qs.exclude(moods__slug__in=avoided_set)
        remaining_slots = clamped_pool_size - len(candidates_by_id)
        for track in fallback_qs.order_by("-created_at", "-id")[:remaining_slots]:
            if len(candidates_by_id) >= clamped_pool_size:
                break
            _register_candidate(track, POOL_CATALOG_FALLBACK)

    return CandidateRetrievalContext(
        candidates=list(candidates_by_id.values()),
        seed_track=resolved_seed,
        seed_mood_slugs=seed_mood_slugs,
        target_mood_slugs=explicit_targets,
        avoided_mood_slugs=avoided_set,
        excluded_track_ids=hard_excluded_ids,
        recent_interacted_track_ids=recent_interacted_ids,
    )
