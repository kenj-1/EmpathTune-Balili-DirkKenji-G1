import json
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

ITUNES_SEARCH_ENDPOINT = "https://itunes.apple.com/search"
ITUNES_PROVIDER = "itunes"
ITUNES_ATTRIBUTION = "Preview provided by Apple Music / iTunes"
DEFAULT_PREVIEW_DURATION_SECONDS = 30
DEFAULT_SEARCH_LIMIT = 12
MAX_SEARCH_LIMIT = 25
DEFAULT_TIMEOUT_SECONDS = 6.0

_http_url_validator = URLValidator(schemes=["http", "https"])


def _clean_http_url(value: Any) -> str:
    """Validate and return an http/https URL string, or '' if invalid/absent."""
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    if not candidate:
        return ""
    try:
        _http_url_validator(candidate)
    except ValidationError:
        return ""
    return candidate


def _resolve_preview_duration_seconds(raw_track_time_millis: Any) -> int:
    """Resolve promotional preview clip duration (30s cap; shorter only if full song < 30s)."""
    if isinstance(raw_track_time_millis, (int, float)) and raw_track_time_millis > 0:
        full_seconds = max(1, round(raw_track_time_millis / 1000))
        return min(DEFAULT_PREVIEW_DURATION_SECONDS, full_seconds)
    return DEFAULT_PREVIEW_DURATION_SECONDS


def normalize_itunes_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """
    Normalize a raw Apple iTunes Search API track dictionary.

    Enforces provider capability rules:
    - Never substitutes demo/fallback audio beneath a real recording's identity.
    - Requires a valid store_url whenever an iTunes preview_url is exposed.
    """
    if not isinstance(item, dict):
        return None

    raw_id = item.get("trackId")
    external_id = str(raw_id).strip() if raw_id is not None else ""
    title = str(item.get("trackName") or "").strip()[:200]
    artist = str(item.get("artistName") or "").strip()[:200]

    if not external_id or not title or not artist:
        return None

    album = str(item.get("collectionName") or "").strip()[:200]
    genre = str(item.get("primaryGenreName") or "").strip()[:80]
    artwork_url = _clean_http_url(item.get("artworkUrl100") or item.get("artworkUrl60"))
    store_url = _clean_http_url(item.get("trackViewUrl") or item.get("collectionViewUrl"))

    # Never substitute fallback audio, and only expose preview_url when store_url attribution exists.
    preview_url = _clean_http_url(item.get("previewUrl")) if store_url else ""
    duration_seconds = _resolve_preview_duration_seconds(item.get("trackTimeMillis"))

    return {
        "external_id": external_id,
        "title": title,
        "artist": artist,
        "album": album,
        "genre": genre,
        "artwork_url": artwork_url,
        "preview_url": preview_url,
        "duration_seconds": duration_seconds,
        "store_url": store_url,
        "source_provider": ITUNES_PROVIDER,
        "attribution": ITUNES_ATTRIBUTION,
    }


def search_itunes_tracks(
    query: str,
    limit: int = DEFAULT_SEARCH_LIMIT,
    country: str = "PH",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """
    Query the Apple iTunes Search API for 30-second song previews using stdlib urllib.

    Always returns a structured dictionary (`results`, `count`, `provider`, `status`, `message`)
    and never raises unhandled network or JSON parsing exceptions.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return {
            "results": [],
            "count": 0,
            "provider": ITUNES_PROVIDER,
            "status": "empty",
            "message": "Enter a song title, artist, or album to search.",
        }

    try:
        clamped_limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    except (TypeError, ValueError):
        clamped_limit = DEFAULT_SEARCH_LIMIT

    normalized_country = (country or "PH").strip().upper()
    if len(normalized_country) != 2 or not normalized_country.isalpha():
        normalized_country = "PH"

    params = urlencode(
        {
            "term": cleaned_query,
            "media": "music",
            "entity": "song",
            "limit": clamped_limit,
            "country": normalized_country,
        }
    )
    request = Request(
        f"{ITUNES_SEARCH_ENDPOINT}?{params}",
        headers={
            "Accept": "application/json",
            "User-Agent": "EmpathTune/1.0 (Django Server-Rendered Music Discovery)",
        },
        method="GET",
    )

    try:
        with urlopen(request, timeout=timeout) as response:
            raw_body = response.read()
        payload = json.loads(raw_body.decode("utf-8", errors="replace"))
    except (HTTPError, URLError, TimeoutError, socket.timeout, OSError, ValueError, json.JSONDecodeError):
        return {
            "results": [],
            "count": 0,
            "provider": ITUNES_PROVIDER,
            "status": "error",
            "message": "Live music search is temporarily unavailable. Please try again or browse the curated catalog.",
        }

    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return {
            "results": [],
            "count": 0,
            "provider": ITUNES_PROVIDER,
            "status": "error",
            "message": "Received an unexpected response from the music search provider.",
        }

    seen_ids: set[str] = set()
    normalized_results: list[dict[str, Any]] = []
    for raw_item in payload["results"]:
        normalized = normalize_itunes_item(raw_item)
        if normalized is None or normalized["external_id"] in seen_ids:
            continue
        seen_ids.add(normalized["external_id"])
        normalized_results.append(normalized)

    if not normalized_results:
        return {
            "results": [],
            "count": 0,
            "provider": ITUNES_PROVIDER,
            "status": "empty",
            "message": f'No matching tracks found for "{cleaned_query}".',
        }

    return {
        "results": normalized_results,
        "count": len(normalized_results),
        "provider": ITUNES_PROVIDER,
        "status": "ok",
        "message": f"Found {len(normalized_results)} track(s) from Apple Music / iTunes.",
    }
