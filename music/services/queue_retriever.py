from dataclasses import dataclass, field
import re
from typing import Any, Iterable

from django.db.models import Q

from music.models import ListeningEvent, SongFeeling, Track

from .mood_nlp import CANONICAL_MOOD_LABELS, score_note_mood_associations

MAX_CANDIDATE_POOL = 200
DEFAULT_BATCH_SIZE = 15
RECENT_LISTENING_WINDOW = 50
MAX_DB_INT_PK = 9_223_372_036_854_775_807

# Deterministic Heuristic Scoring Weights & Diversity Guards
WEIGHT_PERSONAL_FEELING = 100
WEIGHT_SEED_MOOD_OVERLAP = 35
WEIGHT_GENRE_VIBE_AFFINITY = 30
WEIGHT_SEARCH_SEED_ARTIST = 25
WEIGHT_SAME_ARTIST_OR_ALBUM = 20
WEIGHT_POSITIVE_BEHAVIOR = 12
WEIGHT_UNPLAYED_NOVELTY = 8
PENALTY_EARLY_SKIP = -40
PENALTY_ARTIST_REPEAT = -15
MAX_CONSECUTIVE_SAME_ARTIST = 2

REASON_SAVED_FEELING = "Matches your saved feeling"
REASON_FAVORITE = "One of your favorites"
REASON_SIMILAR_VIBE = "Similar vibe to current track"
REASON_MOOD_MATCH = "Matches your selected mood"
REASON_GENRE_AFFINITY = "Similar genre & vibe"
REASON_SAME_ARTIST = "More from this artist"
REASON_NOVELTY = "Fresh catalog discovery"
REASON_REPLAYED = "Played & replayed by you"

_GENRE_MOOD_AFFINITY_MAP: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("k-pop", "kpop", "pop", "dance", "disco", "funk", "teen pop"), ("happy", "energy")),
    (
        ("electronic", "edm", "house", "hip-hop", "hip hop", "rap", "rock", "punk", "metal", "workout"),
        ("energy",),
    ),
    (
        ("classical", "instrumental", "ambient", "lo-fi", "lofi", "new age", "soundtrack", "study"),
        ("calm", "focus"),
    ),
    (("jazz", "acoustic", "folk", "singer/songwriter", "chill", "easy listening", "bossa"), ("calm",)),
    (("r&b", "rnb", "soul", "romance", "ballad", "opm"), ("love", "calm")),
    (("blues", "emo", "melancholy"), ("sad",)),
    (("indie", "alternative"), ("calm", "happy")),
)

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
    inferred_seed_mood_slugs: set[str]
    target_mood_slugs: list[str]
    avoided_mood_slugs: set[str]
    excluded_track_ids: set[int]
    recent_interacted_track_ids: set[int]
    seed_title: str = ""
    seed_artist: str = ""
    seed_genre: str = ""


def _normalize_positive_ids(raw_ids: Iterable[Any] | None) -> set[int]:
    if not raw_ids:
        return set()
    cleaned: set[int] = set()
    for raw in raw_ids:
        if isinstance(raw, bool) or raw in (None, ""):
            continue
        try:
            parsed = int(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 < parsed <= MAX_DB_INT_PK:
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


def _normalize_text_key(raw_value: Any) -> str:
    if not isinstance(raw_value, str):
        return ""
    return " ".join(raw_value.strip().lower().split())


def _extract_genre_tokens(raw_genre: Any) -> set[str]:
    normalized = _normalize_text_key(raw_genre)
    if not normalized:
        return set()
    parts = re.split(r"[\s/,&+|()-]+", normalized)
    tokens = {part for part in parts if len(part) >= 3}
    tokens.add(normalized)
    return tokens


def _infer_seed_vibe_moods(
    seed_genre: str,
    seed_title: str = "",
    avoided_set: set[str] | None = None,
) -> set[str]:
    """
    Deterministically map an unsaved search track's genre and title keywords onto
    EmpathTune's 6 canonical mood slugs without fabricating audio features.
    """
    blocked = avoided_set or set()
    inferred: set[str] = set()
    normalized_genre = _normalize_text_key(seed_genre)

    if normalized_genre:
        for genre_cues, mood_slugs in _GENRE_MOOD_AFFINITY_MAP:
            if any(cue in normalized_genre for cue in genre_cues):
                for slug in mood_slugs:
                    if slug not in blocked:
                        inferred.add(slug)

    combined_text = f"{seed_genre or ''} {seed_title or ''}".strip()
    if combined_text:
        for slug in score_note_mood_associations(combined_text).keys():
            if slug not in blocked:
                inferred.add(slug)

    return inferred


def _artists_match_or_relate(candidate_artist: Any, seed_artist: Any) -> bool:
    cand_key = _normalize_text_key(candidate_artist)
    seed_key = _normalize_text_key(seed_artist)
    if not cand_key or not seed_key:
        return False
    if cand_key == seed_key:
        return True
    if len(seed_key) >= 3 and re.search(r"\b" + re.escape(seed_key) + r"\b", cand_key):
        return True
    if len(cand_key) >= 3 and re.search(r"\b" + re.escape(cand_key) + r"\b", seed_key):
        return True
    return False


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
    seed_title: str | None = None,
    seed_artist: str | None = None,
    seed_genre: str | None = None,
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
    2. Seed & Session Context Pool (shared `MoodTag`s, artist, or genre with `seed_track`,
       unsaved search metadata `seed_title`/`seed_artist`/`seed_genre`, and/or active mood).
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

    effective_seed_title = (
        (resolved_seed.title if resolved_seed is not None else "")
        or (seed_title if isinstance(seed_title, str) else "")
    ).strip()[:200]
    effective_seed_artist = (
        (resolved_seed.artist if resolved_seed is not None else "")
        or (seed_artist if isinstance(seed_artist, str) else "")
    ).strip()[:200]
    effective_seed_genre = (
        (resolved_seed.genre if resolved_seed is not None else "")
        or (seed_genre if isinstance(seed_genre, str) else "")
    ).strip()[:80]

    norm_seed_title = _normalize_text_key(effective_seed_title)
    norm_seed_artist = _normalize_text_key(effective_seed_artist)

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

    inferred_seed_mood_slugs: set[str] = set()
    if resolved_seed is None and (effective_seed_genre or effective_seed_title):
        inferred_seed_mood_slugs = _infer_seed_vibe_moods(
            effective_seed_genre,
            effective_seed_title,
            avoided_set=avoided_set,
        )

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
    for slug in sorted(seed_mood_slugs | inferred_seed_mood_slugs):
        if slug not in active_context_moods:
            active_context_moods.append(slug)
    active_context_mood_set = set(active_context_moods)

    candidates_by_id: dict[int, QueueCandidate] = {}

    def _register_candidate(track: Track, pool_name: str) -> bool:
        if track is None or not track.pk or track.pk in hard_excluded_ids:
            return False
        if not is_track_playable_for_queue(track):
            return False
        # Exclude any catalog track matching the currently playing unsaved search song (title + artist)
        if (
            norm_seed_title
            and norm_seed_artist
            and _normalize_text_key(track.title) == norm_seed_title
            and _normalize_text_key(track.artist) == norm_seed_artist
        ):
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

        if effective_seed_artist:
            context_query |= Q(artist__iexact=effective_seed_artist)
            if len(effective_seed_artist) >= 3:
                context_query |= Q(artist__icontains=effective_seed_artist)
            has_context_filter = True

        if effective_seed_genre:
            context_query |= Q(genre__iexact=effective_seed_genre)
            for g_tok in _extract_genre_tokens(effective_seed_genre):
                if len(g_tok) >= 3:
                    context_query |= Q(genre__icontains=g_tok)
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
        inferred_seed_mood_slugs=inferred_seed_mood_slugs,
        target_mood_slugs=explicit_targets,
        avoided_mood_slugs=avoided_set,
        excluded_track_ids=hard_excluded_ids,
        recent_interacted_track_ids=recent_interacted_ids,
        seed_title=effective_seed_title,
        seed_artist=effective_seed_artist,
        seed_genre=effective_seed_genre,
    )


@dataclass
class ScoredQueueCandidate:
    """ Candidate annotated with multi-signal base score, artist key, and reason label. """

    candidate: QueueCandidate
    base_score: int
    artist_key: str
    reason: str
    has_personal_match: bool = False


def _normalize_artist_key(raw_artist: Any) -> str:
    if not isinstance(raw_artist, str):
        return ""
    return " ".join(raw_artist.strip().lower().split())


def _normalize_album_key(raw_album: Any) -> str:
    if not isinstance(raw_album, str):
        return ""
    return " ".join(raw_album.strip().lower().split())


def score_queue_candidates(
    user: Any,
    context: CandidateRetrievalContext,
) -> list[ScoredQueueCandidate]:
    """
    Deterministically score retrieved `QueueCandidate` items across personal meanings,
    seed/mood overlap, artist/album continuity, behavioral history, novelty, and skips.
    """
    if not context.candidates:
        return []

    is_authenticated_user = bool(user is not None and getattr(user, "is_authenticated", False))
    candidate_ids = [c.track.pk for c in context.candidates if c.track.pk]
    events_by_track: dict[int, list[str]] = {}

    if is_authenticated_user and candidate_ids:
        relevant_events = (
            ListeningEvent.objects.filter(
                listener=user,
                track_id__in=candidate_ids,
                event_type__in=[
                    ListeningEvent.EventType.COMPLETION,
                    ListeningEvent.EventType.REPLAY,
                    ListeningEvent.EventType.EARLY_SKIP,
                ],
            )
            .order_by("-created_at", "-id")
            .values_list("track_id", "event_type")
        )
        for track_id, event_type in relevant_events:
            events_by_track.setdefault(track_id, []).append(event_type)

    explicit_and_seed_mood_set = set(context.target_mood_slugs) | context.seed_mood_slugs
    active_mood_set = explicit_and_seed_mood_set | context.inferred_seed_mood_slugs
    is_unsaved_search_seed = bool(
        context.seed_track is None
        and (context.seed_title or context.seed_artist or context.seed_genre)
    )
    has_any_seed = bool(
        context.seed_track is not None or context.seed_title or context.seed_artist
    )
    seed_artist_key = _normalize_artist_key(
        context.seed_track.artist if context.seed_track is not None else context.seed_artist
    )
    seed_album_key = (
        _normalize_album_key(context.seed_track.album)
        if context.seed_track is not None
        else ""
    )
    seed_genre_tokens = (
        _extract_genre_tokens(context.seed_genre)
        if is_unsaved_search_seed and context.seed_genre
        else set()
    )

    scored: list[ScoredQueueCandidate] = []
    for item in context.candidates:
        track = item.track
        feeling = item.feeling
        score = 0

        # 1. Personal Song Meaning (`SongFeeling` match): +100
        has_personal_match = False
        if feeling is not None:
            combined_personal_slugs = (
                item.feeling_mood_slugs
                | item.note_mood_slugs
                | item.catalog_mood_slugs
            )
            has_explicit_personal_moods = bool(
                item.feeling_mood_slugs or item.note_mood_slugs
            )
            if (
                not active_mood_set
                or bool(active_mood_set & combined_personal_slugs)
                or not has_explicit_personal_moods
            ):
                has_personal_match = True
                score += WEIGHT_PERSONAL_FEELING

        # 2. Seed Mood / Explicit Target Mood Overlap: +35
        all_item_moods = (
            item.catalog_mood_slugs
            | item.feeling_mood_slugs
            | item.note_mood_slugs
        )
        has_mood_overlap = bool(
            explicit_and_seed_mood_set and (explicit_and_seed_mood_set & all_item_moods)
        )
        if has_mood_overlap:
            score += WEIGHT_SEED_MOOD_OVERLAP

        # 2b. Unsaved Search Seed Genre / Vibe Affinity: +30
        has_genre_vibe_affinity = False
        if is_unsaved_search_seed and not has_mood_overlap:
            cand_genre_tokens = _extract_genre_tokens(track.genre)
            genre_token_match = bool(seed_genre_tokens and (seed_genre_tokens & cand_genre_tokens))
            inferred_mood_match = bool(
                context.inferred_seed_mood_slugs
                and (context.inferred_seed_mood_slugs & all_item_moods)
            )
            if genre_token_match or inferred_mood_match:
                has_genre_vibe_affinity = True
                score += WEIGHT_GENRE_VIBE_AFFINITY

        # 3. Artist / Album Continuity (+25 for unsaved search seed artist, +20 for DB seed track)
        cand_artist_key = _normalize_artist_key(track.artist)
        cand_album_key = _normalize_album_key(track.album)
        has_seed_continuity = False
        if is_unsaved_search_seed:
            if context.seed_artist and _artists_match_or_relate(track.artist, context.seed_artist):
                has_seed_continuity = True
                score += WEIGHT_SEARCH_SEED_ARTIST
        else:
            has_seed_continuity = bool(
                (seed_artist_key and cand_artist_key == seed_artist_key)
                or (seed_album_key and cand_album_key == seed_album_key)
            )
            if has_seed_continuity:
                score += WEIGHT_SAME_ARTIST_OR_ALBUM

        # 4. Positive Behavioral History (`completion` / `replay` or `is_favorite=True`): +12
        track_events = events_by_track.get(track.pk, [])
        is_favorite = bool(feeling and feeling.is_favorite)
        has_completion_or_replay = any(
            ev in (ListeningEvent.EventType.COMPLETION, ListeningEvent.EventType.REPLAY)
            for ev in track_events
        )
        if is_favorite or has_completion_or_replay:
            score += WEIGHT_POSITIVE_BEHAVIOR

        # 5. Unplayed Catalog Novelty Bonus: +8
        is_novel = item.is_unplayed_novelty and (track.pk not in events_by_track)
        if is_novel:
            score += WEIGHT_UNPLAYED_NOVELTY

        # 6. Recent / Early-Skip Penalty (`early_skip` in `ListeningEvent`): -40
        has_recent_early_skip = bool(
            track_events and track_events[0] == ListeningEvent.EventType.EARLY_SKIP
        )
        if has_recent_early_skip:
            score += PENALTY_EARLY_SKIP

        # Concise, transparent reason badge copy
        has_saved_reflection = bool(
            feeling
            and (item.feeling_mood_slugs or (feeling.note and feeling.note.strip()))
        )
        if has_personal_match and is_favorite and not has_saved_reflection:
            reason = REASON_FAVORITE
        elif has_personal_match:
            reason = REASON_SAVED_FEELING
        elif is_favorite:
            reason = REASON_FAVORITE
        elif has_mood_overlap:
            if has_any_seed:
                reason = REASON_SIMILAR_VIBE
            else:
                lead_mood = context.target_mood_slugs[0] if context.target_mood_slugs else ""
                mood_label = CANONICAL_MOOD_LABELS.get(lead_mood, "")
                reason = (
                    f"Matches your '{mood_label}' mood"
                    if mood_label
                    else REASON_MOOD_MATCH
                )
        elif has_seed_continuity:
            reason = REASON_SAME_ARTIST
        elif has_genre_vibe_affinity:
            reason = (
                f"Queued because it fits {context.seed_genre}"
                if context.seed_genre
                else REASON_GENRE_AFFINITY
            )
        elif has_completion_or_replay:
            reason = REASON_REPLAYED
        else:
            reason = REASON_NOVELTY

        scored.append(
            ScoredQueueCandidate(
                candidate=item,
                base_score=score,
                artist_key=cand_artist_key,
                reason=reason,
                has_personal_match=has_personal_match,
            )
        )

    scored.sort(
        key=lambda s: (
            s.base_score,
            1 if s.has_personal_match else 0,
            s.candidate.track.pk or 0,
        ),
        reverse=True,
    )
    return scored


def select_diverse_queue_tracks(
    scored_candidates: list[ScoredQueueCandidate],
    *,
    limit: int = DEFAULT_BATCH_SIZE,
    existing_artists: Iterable[Any] | None = None,
    seed_track: Track | None = None,
    seed_artist: str | None = None,
) -> list[tuple[ScoredQueueCandidate, int]]:
    """
    Greedy diversity re-ranker selecting up to `limit` tracks:
    - Applies `-15` (`PENALTY_ARTIST_REPEAT`) per already-selected track by the same artist in the batch.
    - Prevents >2 (`MAX_CONSECUTIVE_SAME_ARTIST`) consecutive tracks by the same artist whenever
      alternative artists exist in the remaining pool.
    """
    try:
        clamped_limit = max(1, min(50, int(limit or DEFAULT_BATCH_SIZE)))
    except (TypeError, ValueError):
        clamped_limit = DEFAULT_BATCH_SIZE

    if not scored_candidates:
        return []

    normalized_tail: list[str] = []
    if existing_artists:
        for raw_artist in existing_artists:
            key = _normalize_artist_key(raw_artist)
            if key:
                normalized_tail.append(key)

    if normalized_tail:
        trailing_artists = normalized_tail[-MAX_CONSECUTIVE_SAME_ARTIST:]
    elif seed_track is not None and _normalize_artist_key(seed_track.artist):
        trailing_artists = [_normalize_artist_key(seed_track.artist)]
    elif seed_artist and _normalize_artist_key(seed_artist):
        trailing_artists = [_normalize_artist_key(seed_artist)]
    else:
        trailing_artists = []

    remaining = list(scored_candidates)
    batch_artist_counts: dict[str, int] = {}
    selected: list[tuple[ScoredQueueCandidate, int]] = []

    while remaining and len(selected) < clamped_limit:
        blocked_artist: str | None = None
        if (
            len(trailing_artists) >= MAX_CONSECUTIVE_SAME_ARTIST
            and trailing_artists[-1]
            and all(
                art == trailing_artists[-1]
                for art in trailing_artists[-MAX_CONSECUTIVE_SAME_ARTIST:]
            )
        ):
            blocked_artist = trailing_artists[-1]

        has_alternative = bool(
            blocked_artist
            and any(item.artist_key != blocked_artist for item in remaining)
        )

        best_index = -1
        best_sort_key: tuple[int, int, int, int] | None = None
        best_effective_score = 0

        for idx, item in enumerate(remaining):
            if has_alternative and item.artist_key == blocked_artist:
                continue

            prior_count = (
                batch_artist_counts.get(item.artist_key, 0)
                if item.artist_key
                else 0
            )
            effective_score = item.base_score + (PENALTY_ARTIST_REPEAT * prior_count)
            sort_key = (
                effective_score,
                item.base_score,
                1 if item.has_personal_match else 0,
                item.candidate.track.pk or 0,
            )
            if best_sort_key is None or sort_key > best_sort_key:
                best_sort_key = sort_key
                best_index = idx
                best_effective_score = effective_score

        chosen = remaining.pop(best_index)
        selected.append((chosen, best_effective_score))

        if chosen.artist_key:
            batch_artist_counts[chosen.artist_key] = (
                batch_artist_counts.get(chosen.artist_key, 0) + 1
            )
        trailing_artists = (trailing_artists + [chosen.artist_key])[
            -MAX_CONSECUTIVE_SAME_ARTIST:
        ]

    return selected


def serialize_queue_track(
    track: Track,
    *,
    reason: str,
    score: int,
) -> dict[str, Any]:
    """Serialize an eligible `Track` into the dynamic queue refill JSON contract."""
    return {
        "id": track.pk,
        "external_id": track.external_id,
        "title": track.title,
        "artist": track.artist,
        "album": track.album,
        "genre": track.genre,
        "preview_url": track.safe_preview_url,
        "artwork_url": track.safe_artwork_url,
        "duration_seconds": track.duration_seconds,
        "source_provider": track.source_provider,
        "store_url": track.safe_store_url,
        "attribution": track.provider_attribution,
        "moods": [m.slug for m in track.moods.all()],
        "reason": reason,
        "score": score,
        "is_auto": True,
    }


def retrieve_dynamic_queue(
    user: Any,
    *,
    seed_track: Track | None = None,
    seed_track_id: int | None = None,
    seed_title: str | None = None,
    seed_artist: str | None = None,
    seed_genre: str | None = None,
    excluded_ids: Iterable[Any] | None = None,
    existing_artists: Iterable[Any] | None = None,
    target_mood: str | None = None,
    target_moods: Iterable[str] | None = None,
    avoided_moods: Iterable[str] | None = None,
    limit: int = DEFAULT_BATCH_SIZE,
    max_pool_size: int = MAX_CANDIDATE_POOL,
) -> list[dict[str, Any]]:
    """
    End-to-end dynamic queue retrieval pipeline:
    1. Multi-source bounded candidate retrieval & eligibility filtering (`<= 200` candidates).
    2. Multi-signal deterministic scoring (`SongFeeling`, mood overlap, seed/search continuity,
       genre/vibe affinity, behavioral history, novelty, and skip penalties).
    3. Greedy artist-diversity re-ranking (`-15` repeat penalty, `<= 2` consecutive per artist).
    """
    try:
        clamped_limit = max(1, min(50, int(limit or DEFAULT_BATCH_SIZE)))
    except (TypeError, ValueError):
        clamped_limit = DEFAULT_BATCH_SIZE

    context = retrieve_queue_candidates(
        user,
        seed_track=seed_track,
        seed_track_id=seed_track_id,
        seed_title=seed_title,
        seed_artist=seed_artist,
        seed_genre=seed_genre,
        excluded_ids=excluded_ids,
        target_mood=target_mood,
        target_moods=target_moods,
        avoided_moods=avoided_moods,
        max_pool_size=max_pool_size,
    )
    if not context.candidates:
        return []

    scored_candidates = score_queue_candidates(user, context)
    diversified = select_diverse_queue_tracks(
        scored_candidates,
        limit=clamped_limit,
        existing_artists=existing_artists,
        seed_track=context.seed_track,
        seed_artist=context.seed_artist,
    )
    return [
        serialize_queue_track(
            scored_item.candidate.track,
            reason=scored_item.reason,
            score=effective_score,
        )
        for scored_item, effective_score in diversified
    ]

