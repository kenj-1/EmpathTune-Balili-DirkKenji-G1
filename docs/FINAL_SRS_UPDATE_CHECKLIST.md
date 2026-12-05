# EmpathTune — Final SRS Update & PDF Export Checklist

> **Purpose:** Use this checklist to align your final Software Requirements Specification document before exporting **`docs/EmpathTune-Balili-DirkKenji-G1-SRS.pdf`**. Every model, route, security control, and deferred item below matches the verified `develop` / `deploy/production-settings` codebase.

---

## 1. Cover Page & Submission Metadata Checklist

Ensure the **first / cover page** of `docs/EmpathTune-Balili-DirkKenji-G1-SRS.pdf` includes:

- [ ] **Project Title:** EmpathTune — Mood-Driven Music Discovery & Personal Song Meaning Platform
- [ ] **Course & Group:** CSIT327 — Group 1 (G1)
- [ ] **Developer:** Dirk Kenji Balili
- [ ] **Live Deployment Link (Render HTTPS):** `https://<your-render-service>.onrender.com` *(replace placeholder with your live Render URL after deployment)*
- [ ] **GitHub Repository Link:** `https://github.com/kenj-1/EmpathTune-Balili-DirkKenji-G1`
- [ ] **Document Version / Date:** Final Release — December 2026

### Test Accounts Table (Include in SRS Appendix / Submission Notes)

| Role | Username | Email | Test Password (Demo Only) | Primary Workspace |
| :--- | :--- | :--- | :--- | :--- |
| **Curator** (`role="curator"`) | `adminme` | `curator.demo@empathtune.local` | `EmpathCurator2026!` | `/dashboard/curator/`, `/music/curator/tracks/` |
| **Listener** (`role="listener"`) | `testme` | `listener.demo@empathtune.local` | `EmpathListener2026!` | `/dashboard/listener/`, `/music/discover/`, `/music/my-feelings/`, `/music/insights/` |

---

## 2. Implemented Functional Requirements (Mark as **Implemented**)

### 2.1 Authentication, Roles & Account Management (PD1)
- **FR-01 User Registration (`/accounts/signup/`):** Registers `listener` or `curator` accounts with stripped username validation, case-insensitive unique email enforcement, Django password strength validators, PBKDF2 password hashing, and status alerts.
- **FR-02 Authentication & Role Router (`/accounts/login/`, `/accounts/logout/`, `/`):** Authenticates users and dispatches Curators/Superusers to `/dashboard/curator/` and Listeners to `/dashboard/listener/`.
- **FR-03 Self-Only Profile Management (`/profile/`):** Allows authenticated users to update their own `first_name`, `last_name`, `email`, `contact_number`, and `bio` (`<= 300` chars) via `ProfileUpdateView.get_object() -> self.request.user`.

### 2.2 Curator Mood Taxonomy & Catalog Management (PD2 — Feature 1)
- **FR-04 Canonical Mood Seeding:** Reversible migration (`0002_seed_core_moods.py`) seeds six core `MoodTag` categories: `In love` (`love`), `Sad / hurt` (`sad`), `Calm` (`calm`), `Focused` (`focus`), `Happy` (`happy`), and `Energized` (`energy`).
- **FR-05 Curator Track CRUD (`/music/curator/tracks/`):** Full Create, Read/Search/Filter (`?q=`, `?mood=`), Update, and POST-only Delete views guarded by `CuratorRequiredMixin`, validating non-empty `title`/`artist` and `http`/`https` URLs inside `transaction.atomic()`.
- **FR-06 Live Curator Dashboard (`/dashboard/curator/`):** Displays live PostgreSQL counts for curated recordings, seeded moods, and registered listeners alongside catalog status filters (`All tracks`, `Active previews`, `Missing previews`).

### 2.3 Listener Discovery & Personal Song Meanings (PD2 — Feature 2)
- **FR-07 Catalog Discovery (`/music/discover/`):** Search tracks by title/artist/album/genre and filter by mood tag while annotating each track with the logged-in listener's saved `SongFeeling`.
- **FR-08 Personal Song Meaning Upsert & Journal (`/music/track/<id>/feeling/`, `/music/my-feelings/`, `/music/feeling/<pk>/delete/`):** Owner-scoped CRUD (`listener=request.user`) enforcing 1–3 mood tags and/or a reflection note (`<= 240` chars), one-click `is_favorite` toggling (`POST /music/api/tracks/<id>/toggle-favorite/`), and `?favorites=1` / `?mood=` filters.

### 2.4 Audio Preview Player, Dynamic Queue, Mood Chat & Insights (Increment 4)
- **FR-09 Live Apple Music / iTunes Preview Search & Import (`GET /music/api/search/`, `POST /music/api/tracks/import/`):** Searches 30-second promotional previews via Python `urllib` (timeout-guarded), requires official `store_url` + `"Preview provided by Apple Music / iTunes"` attribution, never substitutes fake/demo audio, and atomically deduplicates imported tracks.
- **FR-10 Persistent 3-Zone Audio Player & Cross-Page Continuity (`templates/base.html`, `static/js/player.js`):** Single-`<audio>` Midnight Indigo player bar with Play/Pause, Replay, Previous/Next, Seek, Mute/Volume, `MediaSession` metadata, `sessionStorage` resume, and PJAX `<main id="empath-main">` swaps so audio plays uninterrupted across navigation.
- **FR-11 Dynamic `Up Next` Queue & Auto-Refill (`POST /music/api/queue/refill/`):** Pins manual `Play Next` / `+ Queue` items at the front while dynamically retrieving playable catalog tracks (personal `SongFeeling` priority `+100`, mood overlap `+35`, genre/vibe affinity `+30`, search-seed artist continuity `+25`, artist diversity cap `<= 2` consecutive, and `"Queued because..."` reason pills)—including when playing unimported iTunes search previews.
- **FR-12 Actual-Listening Behavior Tracker & Gentle Check-Ins (`POST /music/api/listening-events/`, `#gentle-check-in`):** Records `play_start`, `meaningful_listen` (`>= 10s`), `completion` (`>= 85%`), `early_skip` (`< 8s`), and `replay` events, and surfaces a non-intrusive check-in card after 10s of active listening without pausing audio.
- **FR-13 English / Taglish Mood Chat & Auto-Play (`POST /music/api/mood-chat/`):** Deterministic clause-splitting & negation-aware NLP (`but`, `instead`, `pero`, `ayoko`, `huwag`) that immediately auto-plays the `#1` matched playable track, loads remaining mood matches into `Up Next`, and prompts gently for clarification on ambiguous inputs without interrupting playback.
- **FR-14 Sound Profile Insights & Listening History (`/music/insights/`, `/music/history/`):** Owner-scoped emotional distribution bars across all 6 moods, total listening minutes, top resonated tracks, and paginated (`20`/page) event history.

---

## 3. Data Models & Relational Schema (Update SRS Data Dictionary / ERD)

| Model | Table / App | Key Fields | Constraints & Policies |
| :--- | :--- | :--- | :--- |
| **`User`** | `accounts.User` | `username`, `email` (`unique=True`), `role` (`listener` \| `curator`), `contact_number`, `bio` (`<= 300`) | `accounts_user_unique_lower_email` (case-insensitive unique email), `accounts_user_valid_role` `CheckConstraint` |
| **`MoodTag`** | `music.MoodTag` | `slug` (`unique=True`), `label`, `icon` | Ordered by `label`; 6 canonical rows seeded via migration `0002` |
| **`Track`** | `music.Track` | `title`, `artist`, `album`, `genre`, `preview_url`, `artwork_url`, `duration_seconds` (`30`), `source_provider`, `external_id`, `store_url`, `moods` (M2M `MoodTag`), `created_by` (FK `User`, `CASCADE`) | `music_track_non_empty_title_artist` `CheckConstraint`; conditional `music_track_unique_provider_external_id`; `http`/`https` `URLValidator` + `safe_*_url` |
| **`SongFeeling`** | `music.SongFeeling` | `listener` (FK `User`, `CASCADE`), `track` (FK `Track`, `CASCADE`), `moods` (M2M `MoodTag`), `note` (`<= 240`), `is_favorite`, `created_at`, `updated_at` | `unique_listener_track_feeling` on `(listener, track)`; ordered by `-updated_at` |
| **`ListeningEvent`** | `music.ListeningEvent` | `listener` (FK `User`, `CASCADE`), `track` (FK `Track`, `CASCADE`), `event_type`, `listened_seconds`, `created_at` | `music_listeningevent_valid_event_type` `CheckConstraint`; composite index `music_listen_user_created_idx` on `(listener, -created_at)` |
| **`SyncOutbox`** | `music.SyncOutbox` | `event_type`, `natural_key`, `payload` (JSON), `status` (`pending` \| `synced` \| `failed`), `retry_count`, `synced_at` | Routed exclusively to `local_fallback` SQLite via `OutboxDatabaseRouter` for offline write buffering & throttled recovery |

---

## 4. Non-Functional & Security Requirements (PD3 + Production Hardening)

- **NFR-01 Role-Based Access Control & IDOR Prevention:** `@login_required`, `CuratorRequiredMixin`, `ListenerRequiredMixin`, and `_has_listener_privileges` enforce strict role separation; all personal queries scope to `request.user`, returning `404` on cross-user ID tampering.
- **NFR-02 Production Secret & Transport Hardening (`config/settings.py`):** `DEBUG` defaults to `False` when `DJANGO_DEBUG` is `"0"` or unset; `resolve_secret_key()` raises `ImproperlyConfigured` if `DEBUG=False` and `EMPATH_SECRET_KEY` is missing or a dev placeholder; `SECURE_PROXY_SSL_HEADER`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_CONTENT_TYPE_NOSNIFF`, and `X_FRAME_OPTIONS = "DENY"` are active in production.
- **NFR-03 Database Connection Hygiene (`config/database.py`):** Connects to Supabase PostgreSQL Session Pooler on port `5432` with `sslmode="require"` and `CONN_HEALTH_CHECKS=True`, rejecting Transaction Pooler port `6543` at startup.
- **NFR-04 Static Asset Serving & Custom Error Pages:** WhiteNoise (`CompressedStaticFilesStorage`) serves compiled assets under Gunicorn; Midnight Indigo `403.html`, `404.html`, and zero-context-safe `500.html` render cleanly when `DEBUG=False`.
- **NFR-05 Automated Verification:** Verified by **66 automated tests** (`music`, `dashboard`, `accounts`, `config`) passing in isolated SQLite test runs with zero external network dependencies.

---

## 5. Items to Mark as **Future Work** in the SRS

Move or label the following items under **Section: Future Enhancements / Out of Current Scope** so the SRS accurately matches the deployed increment:

1. **Full-Length Licensed Audio Streaming & Subscriber OAuth SDKs:** Full-track playback via Spotify Web Playback SDK / Apple MusicKit subscriber tokens or self-hosted audio file uploads (`FileField` / object storage) is deferred due to licensing boundaries; EmpathTune intentionally uses official 30-second Apple Music / iTunes promotional previews with store attribution links.
2. **Heavy Neural / Deep-Learning Audio Feature Extraction:** Waveform BPM/valence extraction and external LLM APIs are deferred in favor of fast, explainable, zero-dependency Python English/Taglish NLP and personal `SongFeeling`-first ranking.
3. **Public Social Sharing & Collaborative Playlists:** Following other listeners, public `SongFeeling` feeds, and multi-user shared playlists are deferred to preserve EmpathTune's private emotional journal sanctuary model.
4. **Transactional Email Password Reset & Third-Party Social Login:** SMTP password-reset delivery and Google/Apple OAuth login flows are deferred for a future release.
5. **Native Mobile Applications (iOS / Android):** Native app wrappers are deferred; mobile users are supported via the responsive `390×844` Midnight Indigo web interface.
