# EmpathTune — Comprehensive System QA Audit & Regression Report

- **Branch:** `qa/comprehensive-system-audit`
- **Audit Date:** 2026-12-06
- **Architecture Audited:** Django 5 (`config`, `accounts`, `dashboard`, `music`) + Server-Rendered Midnight Indigo Templates + Vanilla JS (`player.js`, `mood_chat.js`, `discover.js`, `sync_status.js`) + Dual-DB Outbox (`default` Supabase PostgreSQL Session Pooler `5432` / `local_fallback` SQLite)

---

## Executive Verification Summary

| Verification Gate | Command / Mode | Result |
| :--- | :--- | :--- |
| **Django System Check** | `py manage.py check` (`EMPATH_DB_MODE=local`) | **PASS** — `0` issues |
| **Production Deploy Check (Render Env)** | `py manage.py check --deploy` (`DJANGO_DEBUG=0`, strong `EMPATH_SECRET_KEY`, `RENDER_EXTERNAL_HOSTNAME` set) | **PASS** — `0` issues (`0` warnings) |
| **Production Deploy Check (Local HTTP)** | `py manage.py check --deploy` (`DJANGO_DEBUG=0`, no `RENDER_EXTERNAL_HOSTNAME`) | **PASS** — Only expected `security.W008` (`SECURE_SSL_REDIRECT=False` locally to avoid HTTP `301` loops; auto-enables on Render HTTPS or `DJANGO_SECURE_SSL_REDIRECT=1`) |
| **Migration Drift Check** | `py manage.py makemigrations --check --dry-run` | **PASS** — `No changes detected` |
| **JavaScript Syntax Check** | `node --check static/js/*.js` | **PASS** — `0` syntax errors across all 4 modules |
| **Full Automated Test Suite** | `py manage.py test` (`EMPATH_DB_MODE=local`, `db.sqlite3` cleaned up) | **PASS** — **`76/76` tests passing in `39.926s` (`100%`)** (`51` `music`, `20` `config`, `3` `dashboard`, `2` `accounts` + Node VM JS harness) |

---

## 1. Endpoint Diagnostics: 400, 404, 405 & 500 Sweep

All URL patterns across [`config/urls.py`](../config/urls.py), [`accounts/urls.py`](../accounts/urls.py), [`dashboard/urls.py`](../dashboard/urls.py), and [`music/urls.py`](../music/urls.py) were audited and tested with `Client(raise_request_exception=False)` under both `DEBUG=True` and `DEBUG=False` (`ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1']`).

### Root-Cause Defects Diagnosed & Fixed

1. **`DEF-01` — `400 Bad Request` on Bottom-Bar Quick-Feeling Popover ([`templates/base.html`](../templates/base.html), [`music/views.py`](../music/views.py)):**
   - **Root Cause:** `#quick-feeling-popover` posted `{ moods: selectedMoods, note: noteVal }` while `track_quick_feeling_api_view` only read `raw_data.get("mood_slugs")`. Selecting 1–3 moods without a note returned `400 Bad Request`, and saving with a note silently dropped selected moods.
   - **Fix:** Updated `templates/base.html` to send `mood_slugs` and updated `track_quick_feeling_api_view` to accept both `mood_slugs` and `moods` in JSON and form-encoded payloads.
2. **`DEF-02` — Missing Zero-Context Custom `400.html` Template ([`templates/400.html`](../templates/400.html)):**
   - **Root Cause:** `403.html`, `404.html`, and `500.html` existed, but `400.html` was absent—causing `SuspiciousOperation` / `DisallowedHost` under `DEBUG=False` to fall back to Django's unstyled default response (and risking context-processor crashes if extending `base.html` before `AuthenticationMiddleware` attaches `request.user`).
   - **Fix:** Created a standalone, zero-context-safe Midnight Indigo `templates/400.html` that renders cleanly even on `DisallowedHost` or empty template context `{}`.
3. **`DEF-03` — Missing `405 Method Not Allowed` Guards on Function & Form Views ([`accounts/views.py`](../accounts/views.py), [`dashboard/views.py`](../dashboard/views.py), [`music/views.py`](../music/views.py)):**
   - **Root Cause:** `dashboard_router`, `listener_dashboard`, and `curator_dashboard` accepted `POST`/`DELETE` requests instead of returning `405`, `register_view` accepted `PUT`/`DELETE`, and `CreateView`/`UpdateView` inherited Django's default `put -> post` alias.
   - **Fix:** Added `@require_safe` to dashboard GET views, `@require_http_methods(["GET", "HEAD", "POST"])` to `register_view`, and explicit `http_method_names` across all class-based views in `dashboard/views.py` and `music/views.py`.
4. **`DEF-04` — Unhandled `OverflowError` (`500`) on 64-Bit Integer PK Overflow & Non-Finite Floats ([`music/views.py`](../music/views.py), [`music/services/queue_retriever.py`](../music/services/queue_retriever.py)):**
   - **Root Cause:** Passing `"Infinity"` / `1e500` in `listened_seconds` triggered `OverflowError: cannot convert float infinity to integer` in `int(float(raw_seconds))`, and passing integers `> 9223372036854775807` (`MAX_DB_INT_PK`) in URL `<int:...>` parameters or `track_id`/`seed_track_id`/`excluded_ids` triggered SQLite/PostgreSQL integer overflow `500`s.
   - **Fix:** Added `_get_object_or_404_safe_pk(...)` raising clean `Http404` for out-of-range PKs, bounded `seed_track_id`/`excluded_ids`/`duration_seconds`/`limit` with `OverflowError` handling, and added `math.isfinite(...)` checks on `listened_seconds`.
5. **`DEF-05` — NUL-Byte (`\x00`) & Strict JSON Field Type Sanitization ([`music/views.py`](../music/views.py)):**
   - **Root Cause:** NUL bytes (`%00` / `\x00`) in GET search/filter parameters (`?q=`, `?mood=`, `?event=`) or JSON text fields can raise `ValueError` / `DataError` on PostgreSQL (`psycopg`), while non-string JSON types (`list`, `dict`, `bool`) in `import_external_track` were coerced via `str(...)`.
   - **Fix:** Added `_clean_query_text(...)` stripping `\x00` across all search/filter views and enforced strict scalar type validation in `import_external_track`, `listening_event_api_view`, `track_quick_feeling_api_view`, `mood_chat_api_view`, and `queue_refill_api_view`.

---

## 2. Queueing Engine & Recommendation Automation

Audited [`music/services/queue_retriever.py`](../music/services/queue_retriever.py), [`music/services/recommender.py`](../music/services/recommender.py), [`music/services/mood_nlp.py`](../music/services/mood_nlp.py), [`static/js/player.js`](../static/js/player.js), and [`static/js/mood_chat.js`](../static/js/mood_chat.js):

- **Multi-Signal Ranking Verified:** Personal `SongFeeling` matches (`+100` mood tag, `+60` note association) consistently outrank generic catalog `MoodTag` matches (`+35` queue / `+30` recommender); positive behavioral history (`completion` / `replay` / `is_favorite`, `+12`) boosts rank; recent `early_skip` (`-40`) penalizes rank.
- **English & Taglish Clause-Pivot + Negation Filtering:** Contrast/desire pivots (`but`, `instead`, `help me`, `pero`, `kaso`, `gusto kong`) and 24-character negation windows (`don't`, `avoid`, `without`, `ayoko`, `huwag`, `wag`) populate `avoided_moods` and strictly exclude matching tracks across catalog `MoodTag`s, personal `SongFeeling.moods`, and `SongFeeling.note` keywords.
- **Dynamic Refill, Deduplication & Artist Cooldown:** `retrieve_dynamic_queue` and `POST /music/api/queue/refill/` exclude `seed_track_id`, `excluded_ids`, and unsaved search seeds (`seed_title` + `seed_artist`), penalize same-artist repeats (`-15`), and cap consecutive same-artist runs at `<= 2` when alternatives exist.
- **Manual Queue Pinning & `Tune My Mood` Autoplay:** `+ Queue` and `Play Next` tracks (`isAuto: false`) remain pinned at the front of `Up Next` ahead of auto-queued tracks (`stripAutoQueuedTracks` + `appendAutoRefillTracks`), while `Tune My Mood` (`method="post" data-no-pjax`) immediately autoplays `autoplay_track` without GET page reloads.

---

## 3. Fallback & Resilience Testing

- **Honest Audio Preview Handling:** Tracks with blank/invalid `preview_url` or iTunes tracks missing `store_url` attribution render `"Preview unavailable"` across all templates and JS cards, never enter `playable_queue` or `retrieve_dynamic_queue`, and never substitute fake/demo audio beneath a real song's identity.
- **External Provider Resilience ([`music/services/itunes.py`](../music/services/itunes.py)):** `TimeoutError`, `socket.timeout`, `HTTPError(503)`, `URLError`, and malformed/unexpected JSON responses from Apple iTunes Search return controlled `200` JSON envelopes (`status="error"`, `results=[]`) rather than `500` errors.
- **Cold-Start & Ambiguous Prompt Safety:** Empty search queries (`status="empty"`), unknown mood slugs (`tracks=[]`), zero-data Listener accounts (`0` division guards in `SoundProfileInsightsView`), and vague prompts (`needs_clarification=True` with 4 vibe choices) degrade gracefully without interrupting active playback.

---

## 4. Synchronous vs. Asynchronous Flow Integrity

- **Synchronous Integrity & WSGI/ASGI Compatibility ([`config/settings.py`](../config/settings.py), [`config/wsgi.py`](../config/wsgi.py), [`config/asgi.py`](../config/asgi.py)):**
  - Added `ASGI_APPLICATION = "config.asgi.application"` alongside `WSGI_APPLICATION = "config.wsgi.application"` and verified both callables load cleanly.
  - Verified `transaction.atomic()` rollback in `TrackCreateView` (simulated `_save_m2m` `IntegrityError` leaves zero orphan `Track` rows) and verified dual-DB `enqueue_or_write(...)` local SQLite outbox buffering on `OperationalError`/`InterfaceError`.
- **Asynchronous JS Hardening ([`static/js/player.js`](../static/js/player.js), [`static/js/mood_chat.js`](../static/js/mood_chat.js), [`static/js/discover.js`](../static/js/discover.js), [`templates/base.html`](../templates/base.html)):**
  - Confirmed `"X-CSRFToken"` headers on 100% of mutating `fetch()` calls.
  - **`DEF-07a` Fixed (Safe Non-JSON Error Parsing):** Replaced bare `resp.json()` calls with `readJsonResponse` / `parseJsonSafe` so HTML `403`/`502`/`500` responses never throw unhandled `SyntaxError` exceptions.
  - **`DEF-07b` Fixed (Stale Async Race Guards):** Added `capturedPlayerSelection` checks in `mood_chat.js` (`submitMoodPrompt`) and `player.js` (`triggerMoodChipPlayback`), plus `checkInSaveSeq` and `popoverSaveSeq` guards, ensuring that skipping/selecting a new track or reopening a popover mid-fetch never lets a stale response overwrite newer playback or UI state.
  - **10-Second Gentle Check-In Clock Verified:** `tickActualListeningClock()` pauses accumulation whenever `audio.paused || audio.ended || audio.seeking || isScrubbing` and bounds deltas to `<= 1.5s`, preventing seek-bar scrubbing to `0:25` from prematurely triggering `meaningful_listen` or `#gentle-check-in`.

---

## 5. Security & Data Security Audit

- **CSRF, RBAC & IDOR Isolation:**
  - Verified with `Client(enforce_csrf_checks=True)` across anonymous, `listener_a`, `listener_b`, and `curator` sessions: unauthenticated requests redirect (`302`) on views and fail (`403`) on unverified POSTs.
  - Updated `CuratorRequiredMixin`, `ListenerRequiredMixin`, `listener_dashboard`, and `curator_dashboard` to return `403 Forbidden` JSON on `Accept: application/json` / JSON requests while preserving `302` dashboard redirects with `messages.error` alerts on standard browser navigation.
  - Confirmed strict `listener=request.user` scoping across `SongFeeling`, `ListeningEvent`, `SoundProfileInsightsView`, `ListeningHistoryListView`, `recommend_tracks_for_user`, and `retrieve_dynamic_queue` (cross-user delete attempts return `404` and User B never sees User A's `SongFeeling` reasons or boosts).
- **URL Scheme, XSS & Secret Hygiene:**
  - Confirmed `javascript:`, `data:`, `ftp:`, and `file:` URLs are rejected across `TrackForm`, `POST /music/api/tracks/import/`, and `Track.safe_preview_url` / `safe_artwork_url` / `safe_store_url`, and all external links include `target="_blank" rel="noopener noreferrer"`.
  - Confirmed stored and reflected `<script>` / `onerror=` payloads in `SongFeeling.note`, `Track.title`, `?q=`, and Mood Chat prompts are HTML-escaped (`&lt;script&gt;`) with zero `|safe`, `mark_safe`, or `@csrf_exempt` usages anywhere in application code.
  - **`DEF-06` Fixed (Production Transport Headers):** Added `resolve_hsts_seconds` (`SECURE_HSTS_SECONDS = 31536000` + `INCLUDE_SUBDOMAINS` + `PRELOAD` when `DEBUG=False`), `resolve_ssl_redirect` (auto-enabled on Render HTTPS when `DEBUG=False`), `SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, and `SESSION_COOKIE_HTTPONLY = True`.
  - Confirmed `.gitignore` excludes `.env`, `db.sqlite3`, `*.sqlite3`, and `staticfiles/`, `.env.example` contains only non-secret placeholders, and `400.html` / `500.html` leak zero secrets or tracebacks.

---

## 6. User Experience (UX) & Accessibility Checks

- **Focus Retention Across Queue Re-Renders (`DEF-08` Fixed in [`static/js/player.js`](../static/js/player.js)):** `renderQueueUI(focusTarget)` now preserves keyboard focus on the corresponding queue item control (`up`, `down`, `remove`, or `main`) across `moveQueueItem` and `removeFromQueue` DOM rebuilds (and moves focus cleanly to `#empath-queue-close-btn` when removing the final item).
- **`Escape` Key Dismissal & Trigger Focus Restoration:** Pressing `Escape` closes `#empath-queue-panel`, `#gentle-check-in` (snoozing for 10 minutes), `#quick-feeling-popover`, and `#empath-sidebar`, restoring focus to the originating trigger button whenever focus was inside the dismissed surface.
- **Compact Favorite Icon Consistency:** Updated `[data-toggle-favorite]` in `player.js` so `.empath-fav-toggle` icon buttons retain their compact `♥` / `♡` glyphs without stretching card subaction rows.
- **Non-Blocking Check-Ins & Persistent Player:** Confirmed `#gentle-check-in` never calls `audio.pause()` and `<audio id="empath-audio">` persists seamlessly across PJAX `<main id="empath-main">` swaps.

---

## 7. Automated Test Coverage Added (`+10` Comprehensive Test Methods -> `76` Total)

- **[`config/tests.py`](../config/tests.py) (`+3` methods -> `20` total in `config`):**
  1. `RenderProductionSettingsTests.test_wsgi_asgi_entrypoints_and_production_hsts_ssl_settings`
  2. `RenderProductionSettingsTests.test_repository_secret_hygiene_and_gitignore_protections`
  3. `ProductionCustomErrorPageTests.test_custom_400_403_404_500_handlers_render_without_context_crashes_or_secret_leaks`
- **[`music/tests.py`](../music/tests.py) — `ComprehensiveSystemQAAuditTests` (`+7` methods -> `51` total in `music`):**
  1. `test_endpoint_400_and_500_sweep_under_debug_true_and_false`
  2. `test_unsupported_http_methods_return_clean_405`
  3. `test_quick_feeling_popover_accepts_both_moods_and_mood_slugs_keys`
  4. `test_queue_multi_signal_scoring_behavioral_boosts_and_bilingual_negation_filtering`
  5. `test_provider_fallbacks_preview_unavailable_and_clarification_resilience`
  6. `test_atomic_rollback_csrf_enforcement_rbac_idor_and_xss_hygiene`
  7. `test_frontend_js_manual_queue_priority_race_guards_10s_checkin_and_ux_contracts` *(executes `player.js` + `mood_chat.js` inside a sandboxed Node.js VM)*

---

## 8. Manual Browser & Live Provider Smoke-Test Checklist

> **Scope Distinction:** All `76` tests above run deterministically offline in isolated SQLite + Node VM sandboxes (`urlopen` mocked; zero live network/audio hardware dependency). Run the checklist below in a real browser against live Render/Supabase/iTunes before final submission:

- [ ] **Live Apple Music / iTunes Preview Search & Playback:** Log in as `listener`, open `/music/discover/`, search `"Laufey"` in **iTunes Previews Search**, click **Play Preview**, verify real 30-second audio output, `"Preview provided by Apple Music / iTunes"` copy, and external `Apple Music ↗` link opening in a new tab.
- [ ] **Cross-Page PJAX Audio Continuity:** While a preview is actively playing, click sidebar links (**Dashboard** → **Discover** → **My Meanings** → **Sound Profile** → **History**) and verify uninterrupted audio playback without glitches.
- [ ] **`Tune My Mood` Gesture Autoplay & Manual Queue Priority:** Queue 1 track via `+ Queue`, submit *"Pagod ako pero ayoko ng malungkot, gusto ko ng kalmado"* in **How are you feeling?**, and verify `#1` starts playing immediately while the manually queued track remains pinned at position `1` in **Up Next**.
- [ ] **10-Second Gentle Check-In & Bottom-Bar `Tag Feeling` Popover:** Let a catalog track play actively past `0:10` (verify scrubbing directly to `0:20` does *not* trigger early), save a mood from `#gentle-check-in` or **Tag Feeling**, and confirm it appears in `/music/my-feelings/` without pausing audio.
- [ ] **Curator CRUD & Role Isolation on Hosted Supabase:** Log in as `curator`, create/edit/delete a test track on `/music/curator/tracks/`, and confirm changes persist in Supabase PostgreSQL (`port 5432`) and reflect on Listener Discover.
