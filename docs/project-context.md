# EmpathTune — Project Context & Architecture Reference

- **Repository:** `EmpathTune-Balili-DirkKenji-G1`
- **Student / Developer:** Dirk Kenji Balili (Group 1)
- **Architecture & Required Stack:** **Python** + Full-Stack Server-Rendered **Django** (`Django ORM` + `Django Forms` + `Django Templates`) with **Tailwind CSS** in server-rendered templates, served in production on **Render** via **Gunicorn** (`gunicorn config.wsgi:application`) and **WhiteNoise** (`CompressedStaticFilesStorage`)
- **Database:** **PostgreSQL** on **Supabase** (`psycopg`, Session Pooler on port `5432` via `config/database.py` + `config/settings.py` with `CONN_HEALTH_CHECKS=True`, `sslmode="require"`, and `connect_timeout=15`; strict default `EMPATH_DB_MODE=postgres`, with optional `EMPATH_DB_MODE=local` SQLite fallback for offline workstation testing)
- **Active Gitflow Policy:** `main` is **frozen** until explicit instructor release approval; `develop` is the active integration and testing branch (all upcoming fixes, test cases, and adjustments branch from `develop` and merge back into `develop` via PR, preserving all merged branches; all Git commits/pushes are performed manually by the developer)

---

## 1. System Overview

**EmpathTune** is a mood-driven music discovery and emotional journaling web application built with Django and backed by Supabase PostgreSQL. Unlike conventional streaming catalogs that organize music solely by genre or popularity, EmpathTune bridges **Curator-defined emotional taxonomy** with **Listener-authored personal song meanings**:

1. **Curators (`role="curator"`)** maintain the canonical music catalog (`Track`) and assign emotional taxonomy tags (`MoodTag`) across six core emotional contexts (`In love`, `Sad / hurt`, `Calm`, `Focused`, `Happy`, `Energized`).
2. **Listeners (`role="listener"`)** explore the curated catalog or search live 30-second Apple Music / iTunes previews, manage an in-app `Up Next` queue, answer non-intrusive 10-second gentle check-ins, converse with an English/Taglish personal-meaning-first Mood Chat recommender, and track their private `SongFeeling` journal, `ListeningEvent` history, and Sound Profile insights.

---

## 2. Increment 1 (PD1) Baseline on `main` (Commits `2fcf341` .. `e16c5e9`)

Increment 1 established the authentication, role-based authorization, and account management foundation across `config/`, `accounts/`, `dashboard/`, and `templates/`:

- **Custom User Model (`accounts.models.User`):**
  - Extends `AbstractUser` (`AUTH_USER_MODEL = "accounts.User"`).
  - Fields: `role` (`"listener"` default or `"curator"`), `contact_number` (`CharField(max_length=20)`), and `bio` (`TextField(max_length=300)`).
  - Helper methods: `is_curator()` and `is_listener()`.
- **User Registration (`accounts.views.register_view`, `accounts.forms.UserRegistrationForm`):**
  - Validates unique username and case-insensitive unique email (`clean_email`), enforces Django's password validators, hashes passwords via `UserCreationForm`, and displays `django.contrib.messages` alerts.
- **Authentication & Role Routing (`dashboard.views.dashboard_router`):**
  - Standard login/logout views (`accounts/login/`, `accounts/logout/`) redirecting authenticated users to `dashboard:router`.
  - Dispatches Curators/Superusers to `/dashboard/curator/` and Listeners to `/dashboard/listener/`.
- **Role-Based Dashboards & URL Tamper Defense:**
  - `listener_dashboard` (`/dashboard/listener/`): Protected by `@login_required` and blocks Curators (non-superusers) with an error message redirect.
  - `curator_dashboard` (`/dashboard/curator/`): Protected by `@login_required` and blocks Listeners with an error message redirect to `dashboard:listener`.
- **Self-Only Profile Management (`dashboard.views.ProfileUpdateView`):**
  - Uses `LoginRequiredMixin`, `SuccessMessageMixin`, and `UpdateView` with `UserProfileForm`.
  - Overrides `get_object()` to strictly return `self.request.user`, preventing horizontal privilege escalation or URL tampering.

---

## 3. Increment 2 (PD2) Core Vertical Slice Architecture

Increment 2 expands EmpathTune from static role dashboards into a complete relational, database-driven application across two feature branches merged into `develop` and released to `main`.

### Feature Branch 1: `feature/mood-catalog-management` (Curator Catalog & Taxonomy — Complete & Merged via PR #1)

Implemented in the `music` app (`music/models.py`, `music/forms.py`, `music/views.py`, `music/urls.py`, `music/admin.py`) and integrated with `dashboard/views.py`:

- **Relational Models (`music/models.py`):**
  - `MoodTag`:
    - `slug`: `SlugField(max_length=30, unique=True)`
    - `label`: `CharField(max_length=50)`
    - `icon`: `CharField(max_length=10, blank=True, default="")`
    - Ordered by `label`.
  - `Track`:
    - `title`: `CharField(max_length=200)`
    - `artist`: `CharField(max_length=200)`
    - `album`: `CharField(max_length=200, blank=True, default="")`
    - `genre`: `CharField(max_length=80, blank=True, default="")`
    - `preview_url`: `URLField(blank=True, default="")`
    - `moods`: `ManyToManyField(MoodTag, related_name="tracks", blank=True)`
    - `created_by`: `ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="curated_tracks")`
    - `created_at` (`auto_now_add=True`), `updated_at` (`auto_now=True`), ordered by `-created_at`.
- **Core Mood Seeding (`music/migrations/0002_seed_core_moods.py`):**
  - Reversible `RunPython` data migration seeding EmpathTune's 6 core moods in Supabase:
    1. `love` — `In love` (`♡`)
    2. `sad` — `Sad / hurt` (`☂`)
    3. `calm` — `Calm` (`◌`)
    4. `focus` — `Focused` (`◎`)
    5. `happy` — `Happy` (`☀`)
    6. `energy` — `Energized` (`⚡`)
- **Curator Access Guard & Full CRUD (`music/views.py`, `music/forms.py`):**
  - `CuratorRequiredMixin`: Verifies authentication and `request.user.role == "curator" or request.user.is_superuser`; redirects unauthorized Listeners to `dashboard:listener` with a `messages.error` alert.
  - `TrackForm`: Validates non-blank/whitespace-stripped `title` and `artist`, validates `http://`/`https://` scheme on optional `preview_url`, and renders `moods` with `CheckboxSelectMultiple`.
  - `TrackListView` (`/music/curator/tracks/`), `TrackCreateView` (`/music/curator/tracks/new/`), `TrackUpdateView` (`/music/curator/tracks/<int:pk>/edit/`), and `TrackDeleteView` (`/music/curator/tracks/<int:pk>/delete/`).
- **Live Curator Dashboard (`dashboard/views.py`, `templates/dashboard/curator_dashboard.html`):**
  - Displays real Supabase counts (`Track.objects.count()`, `MoodTag.objects.count()`, `User.objects.filter(role="listener").count()`) and the 5 most recent curated tracks.

---

### Feature Branch 2: `feature/personal-song-meanings` (Listener Discovery & Personal Meanings — Complete)

Implemented on `feature/personal-song-meanings` (branched from `develop` after PR #1):

- **Relational Model (`SongFeeling` in `music/models.py`, migration `0003_songfeeling.py`):**
  - `listener`: `ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="song_feelings")`
  - `track`: `ForeignKey(Track, on_delete=models.CASCADE, related_name="feelings")`
  - `moods`: `ManyToManyField(MoodTag, related_name="song_feelings", blank=True)`
  - `note`: `TextField(max_length=240, blank=True, default="")`
  - `is_favorite`: `BooleanField(default=False)`
  - `created_at` (`auto_now_add=True`), `updated_at` (`auto_now=True`)
  - Constraints & Ordering: `UniqueConstraint(fields=["listener", "track"], name="unique_listener_track_feeling")`, ordered by `-updated_at`.
- **Form Validation (`SongFeelingForm` in `music/forms.py`):**
  - Requires at least 1 selected mood tag (`moods`) **or** a non-empty stripped `note` (rejects submissions where both are empty, and rejects selections with more than 3 mood tags).
- **Listener Discovery & Owner-Scoped CRUD (`music/views.py`, `music/urls.py`, `dashboard/views.py`):**
  - `ListenerRequiredMixin`: Enforces `request.user.role == "listener" or request.user.is_superuser`, redirecting unauthorized curators to `dashboard:curator` with a `messages.error` alert.
  - `TrackDiscoverView` (`/music/discover/`): Search tracks (`q` matching title/artist/album/genre) and filter by mood (`?mood=<slug>`), annotating each track with `track.user_feeling` for `request.user`.
  - `SongFeelingUpsertView` (`/music/track/<int:track_id>/feeling/`): Creates or updates the logged-in listener's `SongFeeling` (`get_or_create` scoped strictly to `listener=request.user`) with `messages.success`.
  - `MySongFeelingsListView` (`/music/my-feelings/`): Lists only `SongFeeling.objects.filter(listener=request.user)` with optional mood, search, and favorites filters.
  - `SongFeelingDeleteView` (`/music/feeling/<int:pk>/delete/`): Confirmation and deletion strictly scoped via `get_queryset()` to `listener=request.user` so URL tampering returns `404` and never affects another user's records.
  - Live Listener Dashboard (`/dashboard/listener/`): Displays live Supabase counts (saved meanings count, favorites count, available catalog tracks), mood discovery links, and recent `SongFeeling` entries.

---

## 4. Increment 3 (PD3) — Hardening of Core Features (Zero New Features)

Increment 3 hardens existing PD1 Standard Features and PD2 Core Features without introducing new features, roles, or unrequested pages.

### Branch 1: `fix/pd2-outstanding-issues` (Branched from `develop` — Complete)

- **PD2 Audit Resolutions (`ISS-01`, `ISS-02`):**
  - `ISS-01`: Hardened `Track.preview_url` with model-level `URLValidator(schemes=["http", "https"])` and `Track.safe_preview_url` defense-in-depth rendering; all external preview links across Curator and Listener templates render with `target="_blank" rel="noopener noreferrer"`. Full-length audio streaming remains intentionally deferred because PD3 prohibits adding new features.
  - `ISS-02`: Updated `.env.example` to clearly document `EMPATH_DB_MODE` (`postgres` default via Supabase Session Pooler vs `local` offline SQLite fallback) and `DJANGO_DEBUG`.
  - Updated `AGENTS.md` to codify PD3 Gitflow branches (`fix/`, `hardening/`, `test/` from `develop`), `EMPATH_DB_MODE`, and the zero-new-features guardrail.
- **Model Constraints, Validators, & `on_delete` Audit (`accounts/models.py`, `music/models.py`):**
  - Audited all `ForeignKey` fields (`Track.created_by`, `SongFeeling.listener`, `SongFeeling.track`) for intentional `on_delete=models.CASCADE` behavior and clear `related_name` attributes (`curated_tracks`, `song_feelings`, `feelings`).
  - `accounts.User` (`accounts/migrations/0002_alter_user_bio_alter_user_email_and_more.py`): Enforced unique `email` (`unique=True` + case-insensitive `UniqueConstraint(Lower("email"))`), `CheckConstraint` restricting `role` to `("listener", "curator")`, `MaxLengthValidator(300)` on `bio`, and `clean()` normalization/validation.
  - `music.Track` & `music.SongFeeling` (`music/migrations/0004_alter_songfeeling_note_alter_track_artist_and_more.py`): Added `MinLengthValidator(1)` on `Track.title` and `Track.artist`, `URLValidator(schemes=["http", "https"])` on `Track.preview_url`, `CheckConstraint` prohibiting empty `title`/`artist`, and `MaxLengthValidator(240)` on `SongFeeling.note`.
- **Transactional Integrity, Safe Lookups, & Query Optimization (`music/views.py`, `dashboard/views.py`):**
  - Wrapped multi-step writes (parent record + `ManyToManyField` `moods` via `save_m2m()`) in `TrackCreateView`, `TrackUpdateView`, and `SongFeelingUpsertView` (plus cascade deletes in `TrackDeleteView` and `SongFeelingDeleteView`) inside `with transaction.atomic():`.
  - Enforced `get_object_or_404` across all single-record lookups (`TrackUpdateView`, `TrackDeleteView`, `SongFeelingUpsertView`, `SongFeelingDeleteView`) so invalid or unauthorized IDs return `404` instead of `500`.
  - Standardized eager loading: `.select_related("created_by").prefetch_related("moods")` on `TrackListView`, `TrackDiscoverView`, and Curator views; `.select_related("track", "listener").prefetch_related("moods", "track__moods")` on `MySongFeelingsListView`, `SongFeelingDeleteView`, `TrackDiscoverView` user feelings, and `listener_dashboard`.

### Branch 2: `hardening/validation-and-access-control` (Branched from `develop` — Complete)

- **Server-Side Validation & Business Rules (`music/forms.py`, `accounts/forms.py`, `music/views.py`, `accounts/views.py`, `dashboard/views.py`):**
  - Hardened `TrackForm.clean()`, `SongFeelingForm.clean()`, `UserRegistrationForm`, and `UserProfileForm` with strict server-side whitespace stripping, required-field enforcement, `http`/`https` `preview_url` validation, 240-char note / 3-mood-tag caps, and duplicate `(listener, track)` validation + atomic `IntegrityError` handling.
  - Verified Post/Redirect/Get (PRG) redirects and clear `django.contrib.messages` alerts across all Create, Update, and Delete flows.
- **View-Level Role, IDOR, CSRF, ORM & XSS Hygiene:**
  - Confirmed `@login_required` / `LoginRequiredMixin`, `CuratorRequiredMixin`, `ListenerRequiredMixin`, and strict `listener=request.user` / self-only profile scoping across all views.
  - Restricted delete views to `GET` confirmation + `POST` deletion only; audited 100% `{% csrf_token %}` coverage on POST forms, 100% Django ORM usage (zero raw SQL), and zero `|safe` filters on user-entered fields.
- **Environment Config & Custom Error Pages (`config/settings.py`, `templates/403.html`, `templates/404.html`, `templates/500.html`):**
  - Strictly drove `DEBUG` from `DJANGO_DEBUG`, read `SECRET_KEY` from `EMPATH_SECRET_KEY`, and configured `ALLOWED_HOSTS` with `127.0.0.1`, `localhost`, and optional `DJANGO_ALLOWED_HOSTS`.
  - Added Midnight Indigo `templates/404.html`, `templates/403.html`, and standalone zero-context-safe `templates/500.html` error pages with clear guidance and return buttons to the dashboard/home.

### Branch 3: `test/core-feature-tests` (Branched from `develop` — Complete)

- **Comprehensive Automated Test Suite (`music/tests.py`):**
  - Expanded to **13 Django `TestCase` methods** covering mood seeding, Curator CRUD, invalid track/URL validation, Listener `SongFeeling` create/update, invalid `SongFeeling` & duplicate prevention, `@login_required` redirects, Curator/Listener RBAC, cross-user IDOR `404` protection, POST-only confirmation deletes, invalid URL ID `404` handling, CSRF + custom `403`/`404`/`500` error templates, and `accounts.User` constraints/profile isolation (`13/13` passing).
- **Documentation & PD3 Hardening Evidence (`README.md`, `docs/PD3_HARDENING_NOTES.md`):**
  - Updated `README.md` with automated testing instructions (`python manage.py test`) and PD3 hardening/Gitflow documentation.
  - Created `docs/PD3_HARDENING_NOTES.md` compiling verified PD2 issue resolutions/deferrals, hardening checklist with exact file paths/methods, verbatim test output, branch/PR table, and grading test accounts (`adminme`, `testme`).

### Branch 4: `chore/supabase-connection-setup` (Branched from `develop` — Complete)

- **Database Configuration Module & Fail-Fast Validation (`config/database.py`, `config/settings.py`):**
  - Extracted `resolve_db_mode()` and `build_databases()` into `config/database.py` and wired `DB_MODE` and `DATABASES` in `config/settings.py`.
  - Enforced `EMPATH_DB_MODE="postgres"` as the strict default when unset or blank while preserving `EMPATH_DB_MODE="local"` for offline SQLite checks and unit tests.
  - Added fail-fast `ImproperlyConfigured` checks rejecting Supabase Transaction Pooler port `6543` (directing to Session Pooler `5432` or Direct Connection), invalid port numbers, missing `EMPATH_DB_*` variables, and unreplaced template placeholders (`your-project-ref`, `YOUR_ACTUAL_PROJECT_REF`, `your-database-password`) without echoing secret values.
  - Enabled `CONN_HEALTH_CHECKS=True`, `sslmode="require"`, and `connect_timeout=15` on PostgreSQL connections, verified live against Supabase PostgreSQL (`accounts` + `music` migrations applied and 6 core `MoodTag` rows confirmed).
- **Database Config Unit Tests (`config/tests.py`):**
  - Added 8 `SimpleTestCase` tests verifying `postgres` default vs `local` mode, port `6543` rejection, and missing/placeholder credential detection (`21/21` total suite tests passing).

### Branch 5: `chore/render-deployment-setup` (Branched from `develop` — Complete)

- **Production Packages & Static Asset Serving (`requirements.txt`, `config/settings.py`, `.gitignore`):**
  - Added `gunicorn>=22.0` and `whitenoise>=6.7` to `requirements.txt` alongside `Django>=5.0,<5.3`, `psycopg[binary]>=3.1`, and `python-dotenv>=1.0`.
  - Configured `WhiteNoiseMiddleware` immediately after `SecurityMiddleware`, `STATIC_ROOT = BASE_DIR / "staticfiles"`, `build_staticfiles_dirs(BASE_DIR)` (guarding `BASE_DIR / "static"` so `collectstatic` never fails or warns if `static/` is absent in clean Linux builds), and `STORAGES["staticfiles"]["BACKEND"] = "whitenoise.storage.CompressedStaticFilesStorage"`.
  - Added `staticfiles/` to `.gitignore` alongside `.env` and `db.sqlite3`.
- **Render Host, HTTPS Proxy, & CSRF Security (`config/settings.py`):**
  - Added `build_allowed_hosts()` combining `127.0.0.1`, `localhost`, comma-separated `DJANGO_ALLOWED_HOSTS`, and Render's `RENDER_EXTERNAL_HOSTNAME`.
  - Added `build_csrf_trusted_origins()` automatically registering `https://<RENDER_EXTERNAL_HOSTNAME>` plus optional comma-separated `DJANGO_CSRF_TRUSTED_ORIGINS` so login, signup, and CRUD `POST` forms work over HTTPS without `403` CSRF errors.
  - Configured `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`, `SESSION_COOKIE_SECURE = not DEBUG`, and `CSRF_COOKIE_SECURE = not DEBUG`, while keeping `EMPATH_DB_MODE` strictly defaulting to `"postgres"` (Supabase PostgreSQL Session Pooler on port `5432`).
- **Render Production Settings Unit Tests & Deployment Docs (`config/tests.py`, `.env.example`, `README.md`):**
  - Added `RenderProductionSettingsTests` (`3` `SimpleTestCase` methods; `24/24` total suite tests passing) verifying `RENDER_EXTERNAL_HOSTNAME` `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` population, `WhiteNoiseMiddleware` ordering, `STATIC_ROOT`, guarded `STATICFILES_DIRS`, and `CompressedStaticFilesStorage`.
  - Documented Render production environment variables, Build Command (`pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`), and Start Command (`gunicorn config.wsgi:application`) in `.env.example` and `README.md`.

---

## 5. Active Workflow, Branch Freeze & Manual Commit Policy

- **`main` Is Frozen:** Do **not** commit directly to `main` and do **not** open or merge any Pull Request into `main` until the instructor explicitly approves release.
- **`develop` Is the Active Integration & Testing Branch:** All upcoming fixes, test cases, hardening updates, and adjustments must branch from `develop` and merge back into `develop` via Pull Requests, preserving all merged branches locally and on GitHub for grading inspection.
- **Required Technology Stack:** Maintain **Python**, **Django**, **PostgreSQL** via **Supabase Session Pooler on port `5432`**, and **Tailwind CSS** in server-rendered Django templates (never replace server-rendered templates with a separate SPA).
- **Manual Git Operations Only:** Coding agents must **not** run `git add`, `git commit`, or `git push`. All Git staging, committing, and pushing are performed manually by the developer so commit authorship stays clean.

---

## 6. Feature Branch: `feature/audio-player-and-search` (Branched from `develop`)

### Phase 1A: Track Metadata Upgrade & Live Music Search Service (Complete)

- **Extended `Track` Metadata (`music/models.py`, migration `0005_track_artwork_url_track_duration_seconds_and_more.py`):**
  - Added backward-compatible fields: `artwork_url` (`URLField` with `http`/`https` validator), `duration_seconds` (`PositiveIntegerField(default=30)`), `source_provider` (`CharField(max_length=30, default="curator")`), `external_id` (`CharField(max_length=120, blank=True, default="")`), and `store_url` (`URLField` with `http`/`https` validator).
  - Added conditional `UniqueConstraint` (`music_track_unique_provider_external_id`) on `("source_provider", "external_id")` when `external_id != ""` so external tracks deduplicate cleanly without affecting Curator tracks.
  - Added `safe_artwork_url`, `safe_store_url`, and `provider_attribution` properties enforcing defense-in-depth URL validation and Apple Music / iTunes attribution rules.
- **Apple iTunes Search Service (`music/services/itunes.py`):**
  - Stdlib-only (`urllib.request`, `urllib.parse`, `json`), timeout-protected `search_itunes_tracks(query, limit=12, country="PH")` returning normalized 30-second promotional preview payloads (`external_id`, `title`, `artist`, `album`, `genre`, `artwork_url`, `preview_url`, `duration_seconds`, `store_url`, `source_provider="itunes"`, `attribution="Preview provided by Apple Music / iTunes"`), with zero demo-audio substitution, mandatory `store_url` check before exposing `preview_url`, and graceful structured error/empty envelopes.
- **Authenticated Search & Atomic Track Import Endpoints (`music/views.py`, `music/urls.py`, `music/tests.py`):**
  - `GET /music/api/search/?q=<term>` (`@login_required`): Returns normalized JSON (`results`, `count`, `provider`, `status`, `message`) annotated with local `catalog_track_id` and `feeling_url` when already imported.
  - `POST /music/api/tracks/import/` (`@login_required`, `import_external_track` inside `transaction.atomic()`): Validates URL schemes and Apple store attribution, gets-or-creates a canonical `Track` without duplicates, and returns `feeling_url` so Listeners can attach `SongFeeling` entries to searched tracks seamlessly.
  - Added 3 mocked `LiveMusicSearchAndImportTests` test methods in `music/tests.py` (`27/27` total suite tests passing with zero live HTTP calls).

### Phase 1B: Persistent Midnight Indigo Audio Player & Live Search UI (Complete)

- **Midnight Indigo Persistent Player Bar (`static/css/player.css`, `static/js/player.js`, `templates/base.html`):**
  - Styled fixed bottom player bar (`#101522` / `#182034` surface, `rgba(148, 163, 184, 0.2)` top border, `#6366f1` indigo controls/sliders, `body.has-empath-player` safe bottom padding) rendered for authenticated users in `templates/base.html`.
  - Implemented `window.EmpathPlayer` single-`<audio id="empath-audio" preload="none">` controller with monotonic `selectionId` race-condition protection, `loadedmetadata` duration gating, clean `NotAllowedError`/`AbortError`/`error` handling (never substituting demo audio), Play/Pause, Replay from `0:00`, Seek scrubbing, Mute/Volume controls, `navigator.mediaSession` integration, `sessionStorage` state persistence across Django page navigations, and explicit `"Preview provided by Apple Music / iTunes"` + `"Open in Apple Music ↗"` (`target="_blank" rel="noopener noreferrer"`) attribution.
- **In-App Playback Controls & Live Music Search UI (`templates/music/*.html`, `templates/dashboard/listener_dashboard.html`):**
  - Replaced raw external `preview_url` redirects across `track_discover.html`, `my_feelings_list.html`, `song_feeling_form.html`, `curator_track_list.html`, and `listener_dashboard.html` with `[data-play-track]` buttons or honest `Preview unavailable` badges.
  - Added the **Live Music Search** panel to `templates/music/track_discover.html` (`GET /music/api/search/?q=`, quick-search chips for `Taylor Swift`, `The Weeknd`, `Laufey`, and `Cup of Joe`, `role="status"` live banner, in-app `▶ Play Preview`, and CSRF-protected `POST /music/api/tracks/import/` `+ Add Feeling` button redirecting directly to `song_feeling_upsert`).
  - Added automated template/view tests in `music/tests.py` (`28/28` total suite tests passing).

---

## 7. Feature Branch: `feature/playback-queue-and-tracking` (Branched from `develop`)

### Phase 2: User-Managed Playback Queue & Listening Behavior Tracker (WBS 1.2.2 & 1.3.1 — Complete)

- **`ListeningEvent` Model & Migration (`music/models.py`, `music/admin.py`, migration `0006_listeningevent.py`):**
  - Tracks per-user listening behavior (`listener` FK, `track` FK, `event_type` restricted via `EventType.choices` + `CheckConstraint` `music_listeningevent_valid_event_type` to `play_start`, `meaningful_listen`, `completion`, `early_skip`, `replay`, `listened_seconds` `PositiveIntegerField(default=0)`, `created_at` `db_index=True`, composite index `music_listen_user_created_idx` on `["listener", "-created_at"]`, ordered by `["-created_at", "-id"]`).
- **Authenticated Listening Event Endpoint (`music/views.py`, `music/urls.py`):**
  - `POST /music/api/listening-events/` (`@login_required`, `@require_POST`, `transaction.atomic()`): Validates positive numeric `track_id` (`get_object_or_404(Track, pk=track_id)`), valid `event_type`, and clamped `listened_seconds` (`0..3600`), returning `201 Created` JSON (`id`, `event_type`, `listened_seconds`, `track_id`).
- **User-Managed `Up Next` Queue & Actual-Listening Clock (`static/js/player.js`, `static/css/player.css`, `templates/base.html`, `templates/music/*.html`):**
  - Maintains a user-managed `sessionStorage` queue (capped at `50` items, deduplicated by track `id`/`previewUrl`, never auto-seeded from search results) with `enqueueTrack`, `removeFromQueue`, `moveQueueItem`, `clearQueue`, `playNext`, and `playPrevious`, paired with Previous (`⏮`), Next (`⏭`), and slide-up **Up Next** panel (`Autoplay queued tracks` toggle, reorder `↑`/`↓`, remove `×`, clear) in the 3-zone Midnight Indigo player bar.
  - Accumulates `actualListenedSeconds` strictly during active playback (`!audio.paused && !audio.ended && !audio.seeking`, ignoring seek jumps) and posts `play_start`, `meaningful_listen` (`>= 10s`), `completion` (`ended` or `>= 85%` duration), `early_skip` (Next while `< 8s` before completion), and `replay` events for database-backed tracks.
  - Added `Play Next` / `+ Queue` controls across catalog, journal, feeling form, dashboard, and live search cards (importing searched tracks via `POST /music/api/tracks/import/` before queueing).
- **Listener Dashboard Activity & Automated Tests (`dashboard/views.py`, `templates/dashboard/listener_dashboard.html`, `music/tests.py`, `dashboard/tests.py`):**
  - Added `Meaningful Listens` metric and `select_related("track")` **Recent Listening Activity** card with in-app `▶ Play Preview` and `+ Queue` controls.
  - Added 4 new Phase 2 test methods across `music/tests.py` and `dashboard/tests.py` (`32/32` total suite tests passing).

---

## 8. Feature Branch: `feature/mood-chat-and-checkins` (Branched from `develop`)

### Phase 3: Adaptive Micro-Feedback Check-Ins & English/Taglish Mood Chat (WBS 1.3.2 & 1.4.2–1.4.3 — Complete)

- **Deterministic English/Taglish Mood Intent Parser (`music/services/mood_nlp.py`):**
  - Pure-Python `interpret_listening_intent(prompt_text)` (zero external ML/neural dependencies) splitting clauses on contrast/intent pivots (`but`, `instead`, `however`, `yet`, `though`, `help me`, `want to feel`, `need to feel`, `make me`, `music to`, `pero`, `kaso`, `gusto kong`, `gusto ko maging`), detecting 24-character lookbehind negations (`not`, `no`, `don't`, `dont`, `isn't`, `isnt`, `without`, `avoid`, `less`, `ayoko`, `huwag`, `wag`) into `avoided_moods` (superseded by later positive clauses), mapping English/Taglish keywords into the 6 core moods (`love`, `sad`, `calm`, `focus`, `happy`, `energy`), `energy` (`low`/`medium`/`high`), `activity`, and `confidence`, and returning `needs_clarification=True` + follow-up choices on empty/vague prompts.
  - Includes `score_note_mood_associations(note_text)` to extract positive mood signals from free-text `SongFeeling.note` entries while ignoring negated mood words.
- **Personal-Meaning-First Recommendation Engine (`music/services/recommender.py`):**
  - `recommend_tracks_for_user(user, intent, limit=15)` scoped strictly to `request.user` over EmpathTune's catalog and user-saved `Track` records (`prefetch_related("moods")`), excluding avoided moods and scoring personal `SongFeeling` mood matches (`+100`), personal `SongFeeling.note` matches (`+60`), catalog `MoodTag` matches (`+30`), favorites (`+20`), `completion`/`replay` events (`+12`), and recent `early_skip` penalties (`-40`) with human-readable `explanation` badges and zero demo-audio substitution.
- **Micro-Feedback & Mood Chat Endpoints & UI (`music/views.py`, `music/urls.py`, `templates/base.html`, `templates/music/partials/mood_chat_card.html`, `static/js/player.js`, `static/js/mood_chat.js`, `static/css/player.css`):**
  - Added `GET /music/api/tracks/<int:track_id>/check-in-status/`, `POST /music/api/tracks/<int:track_id>/quick-feeling/` (`transaction.atomic()`, 1–3 valid `MoodTag` slugs and/or `<=240`-char note), and `POST /music/api/mood-chat/` (with `session_feedback` `yes`/`somewhat`/`no` support).
  - Added the non-intrusive `#gentle-check-in` card (`role="region" aria-label="Listening check-in"`) + `"Gentle check-ins"` toggle above the player bar enforcing numeric DB `track.id`, `actualListenedSeconds >= 10`, `/check-in-status/` deduplication, 2-minute global gap, 10-minute per-track **Later** snooze, and uninterrupted playback.
  - Added the **"How are you feeling?"** conversational Mood Chat card on `/dashboard/listener/` and `/music/discover/` with quick chips, interpretation pills, clarification prompt, personal-meaning explanation badges, **Play Now** / **Load All into Queue** player integration, and session alignment feedback bar (`38/38` total suite tests passing).

---

## 9. Feature Branch: `feature/sound-profile-insights` (Branched from `develop`)

### Phase 4: Sound Profile Insights, Listening History & UI Polish (WBS 1.5 — Complete)

- **Personal Sound Profile Insights (`SoundProfileInsightsView` at `/music/insights/`, `music:sound_profile`, `templates/music/sound_profile.html`):**
  - Enforces `ListenerRequiredMixin` and scopes all queries strictly to `request.user` (`SongFeeling` with `select_related("track").prefetch_related("moods", "track__moods")` and `ListeningEvent` with `select_related("track").prefetch_related("track__moods")`).
  - Computes total saved meanings, favorite count, meaningful listens, completed listens, total listening minutes, pure-CSS 6-mood distribution progress bars (`count` and `percentage`), and top resonated tracks with in-app **▶ Play Preview**, **+ Queue**, one-click **★ Favorite** toggle, and **Edit Feeling** actions.
- **Paginated Listening History (`ListeningHistoryListView` at `/music/history/`, `music:listening_history`, `templates/music/listening_history.html`):**
  - Enforces `ListenerRequiredMixin` and scopes queries strictly to `ListeningEvent.objects.filter(listener=request.user).select_related("track").prefetch_related("track__moods")` with optional `?event=<event_type>` filtering (`play_start`, `meaningful_listen`, `completion`, `early_skip`, `replay`) and `paginate_by = 20`.
- **One-Click Favorite Toggle & Journal Filter Pills (`music/views.py`, `music/urls.py`, `templates/music/my_feelings_list.html`, `static/js/player.js`):**
  - Added `POST /music/api/tracks/<int:track_id>/toggle-favorite/` (`api_track_toggle_favorite`, `@login_required`, `transaction.atomic()`) creating or flipping `SongFeeling.is_favorite` for `request.user` and returning JSON (`track_id`, `is_favorite`, `favorites_count`).
  - Added `?favorites=1` and `?mood=<slug>` quick filter pills and inline `[data-toggle-favorite]` buttons on `/music/my-feelings/`, wired **Sound Profile** and **History** navigation links in `templates/base.html` and `templates/dashboard/listener_dashboard.html`, refined the 3-zone Midnight Indigo player bar (`Previous` / `Replay` / `Play-Pause` / `Next` + status pill above `0:00` — Seek — `0:30`) while preserving `#gentle-check-in` and `#empath-queue-panel`, updated `README.md`, and added 4 Phase 4 automated test methods (`42/42` total suite tests passing).

---

## 10. Chore Branch: `chore/final-qa-and-release-readiness` (Branched from `develop`)

### Phase 5: End-to-End QA, Security Audit & Release Readiness (WBS 1.6 — Complete)

- **Endpoint Security, Role Boundary & Cold-Start Audit (`music/views.py`, `templates/base.html`, `templates/music/curator_track_list.html`):**
  - Audited all Phase 1–4 HTML views and JSON endpoints for `@login_required`, `@require_GET` / `@require_POST`, `get_object_or_404`, and strict `request.user` ownership isolation.
  - Added `_has_listener_privileges(user)` server-side enforcement (`403 Forbidden` JSON for Curators) on Listener-personal JSON endpoints (`/music/api/tracks/<id>/check-in-status/`, `/music/api/tracks/<id>/quick-feeling/`, `/music/api/tracks/<id>/toggle-favorite/`, `/music/api/mood-chat/`) and scoped `#gentle-check-in` rendering in `templates/base.html` to Listeners/Superusers.
  - Verified cold-start zero-division safety (`0` tracks, `0` feelings, `0` events) across `/dashboard/listener/`, `/music/insights/`, `/music/history/`, and `/music/api/mood-chat/`, and confirmed `target="_blank" rel="noopener noreferrer"` on every external `store_url` link across all templates (including `curator_track_list.html`).
- **End-to-End Lifecycle & Security Integration Tests + Release Walkthrough (`music/tests.py`, `dashboard/tests.py`, `docs/RELEASE_QA_CHECKLIST.md`, `README.md`):**
  - Added `EndToEndLifecycleAndSecurityPhase5Tests` (`2` integration/security test methods in `music/tests.py`) and `test_cold_start_new_listener_zero_state_and_curator_rbac_on_dashboard` (`1` test method in `dashboard/tests.py`), bringing the total automated suite to **`45/45` passing tests**.
  - Created `docs/RELEASE_QA_CHECKLIST.md` with stack verification, complete PD1–PD3 + Phases 1–5 feature matrix, Curator & Listener live demo walkthrough, and pre-release Gitflow/security checklist.

---

## 11. Feature Branch: `feature/db-auto-fallback-and-bootstrap-admin` (Branched from `develop`)

### Automatic Database Fallback (`network` Supabase → `local` SQLite) & Superuser Bootstrap (Complete)

- **Automatic Database Fallback & Backend Diagnostics (`config/database.py`, `config/settings.py`):**
  - Updated `resolve_db_mode()` and `resolve_database_configuration()` (`DatabaseResolution` dataclass) to support case-insensitive `EMPATH_DB_MODE`:
    - `"auto"` (new default when unset, blank, or `"auto"`): Attempts **Supabase PostgreSQL** first (supporting `EMPATH_DB_HOST`/`PORT`/`NAME`/`USER`/`PASSWORD` or `DATABASE_URL` on Session Pooler port `5432`, strictly rejecting Transaction Pooler port `6543`) via `check_postgres_reachability()` (`EMPATH_DB_FALLBACK_TIMEOUT`, default `3` seconds). When configured and reachable, uses `django.db.backends.postgresql` (`CONN_HEALTH_CHECKS=True`, `sslmode="require"`); when credentials are missing/placeholders or the TCP/PostgreSQL handshake fails/times out, prints a non-secret warning and automatically falls back to `django.db.backends.sqlite3` (`BASE_DIR / "db.sqlite3"`).
    - `"postgres"` / `"postgresql"` / `"supabase"`: Strict Supabase PostgreSQL mode with fail-fast `ImproperlyConfigured` validation and no silent fallback.
    - `"local"` / `"sqlite"` / `"sqlite3"`: Immediate offline SQLite mode without network connection probes.
  - Exposed `DB_MODE`, `ACTIVE_DB_BACKEND` (`"postgresql"` vs `"sqlite3"`), `DB_FALLBACK_ACTIVE`, and `DB_FALLBACK_REASON` on `config/settings.py` alongside `get_active_database_summary()`.
- **Environment-Driven Superuser Bootstrap & Retrieval (`accounts/management/commands/bootstrap_superuser.py`, `accounts/apps.py`):**
  - Added `py manage.py bootstrap_superuser` reading `EMPATH_BOOTSTRAP_ADMIN_USERNAME` (`BOOTSTRAP_ADMIN_USERNAME`, default `"admin"`), `EMPATH_BOOTSTRAP_ADMIN_EMAIL` (`BOOTSTRAP_ADMIN_EMAIL`, default `"admin@empathtune.local"`), and `EMPATH_BOOTSTRAP_ADMIN_PASSWORD` (`BOOTSTRAP_ADMIN_PASSWORD`).
  - Idempotently creates or syncs the `accounts.User` superuser (`role="curator"`, `is_superuser=True`, `is_staff=True`, `is_active=True`) inside `transaction.atomic()` and prints a secret-free status summary (active DB engine, fallback state, username, email, role, `is_superuser`, and stored `User` / `MoodTag` / `Track` counts).
  - Connected a `post_migrate` signal in `AccountsConfig.ready()` (skipping `test` runs automatically) so `py manage.py migrate` runs the idempotent superuser bootstrap whenever `EMPATH_BOOTSTRAP_ADMIN_PASSWORD` (or `BOOTSTRAP_ADMIN_PASSWORD`) is configured.
- **Documentation & Automated Tests (`.env.example`, `README.md`, `config/tests.py`, `accounts/tests.py`):**
  - Documented `EMPATH_DB_MODE=auto`, `EMPATH_DB_FALLBACK_TIMEOUT=3`, and blank `EMPATH_BOOTSTRAP_ADMIN_*` placeholders in `.env.example` and `README.md`.
  - Expanded automated unit tests to **`50/50` passing tests** (`14` in `config/tests.py` + `2` in `accounts/tests.py` + `3` in `dashboard/tests.py` + `31` in `music/tests.py`).

---

## 12. Feature Branch: `feature/figma-ui-sync` (Branched from `develop`)

### Figma Design System Sync: Midnight Indigo Streaming Layout & Components (Complete)

- **Midnight Indigo Design Tokens & Selective Floating-Chrome Glassmorphism (`static/css/theme.css`, `static/css/player.css`):**
  - Synced surface hierarchy (`#101522` canvas, `#182034` solid content cards & left sidebar, `#1E293B` hover/active pills, `#6366F1` primary indigo, `#818CF8` soft glow, `1px solid rgba(148, 163, 184, 0.14)` hairline borders) and 8pt spacing/scaling (`20px–24px` card padding, `16px–20px` gutters, `16px` card radius, `12px` inputs/art, `9999px` pills, `max-width: 1360px` container).
  - Restricted translucent glassmorphism (`rgba(24, 32, 52, 0.78)`, `backdrop-filter: blur(16px)`) strictly to floating chrome: sticky top search header, fixed 3-zone bottom audio player bar, slide-over `Up Next` queue drawer, `#gentle-check-in`, and `#quick-feeling-popover`.
- **Figma Screen Alignment Across Shell, Listener, Curator, Auth & Error Views (`templates/base.html`, `templates/dashboard/*.html`, `templates/music/*.html`, `templates/registration/*.html`, `templates/403.html`, `templates/404.html`, `templates/500.html`):**
  - **App Shell & Slide-Over Drawer (`base.html`):** Left sidebar rail with four-bar `EmpathTune.` brandmark, active left-accent pill bar, *"It starts with you"* explainer card, user footer + `Log out`, sticky search header (`/` shortcut), `#quick-feeling-popover`, and right-side glassmorphic slide-over `Up Next` drawer.
  - **Listener Dashboard (`listener_dashboard.html`, `mood_chat_card.html`):** Editorial hero banner, streamlined `"How are you feeling?"` card with 4 vibe pills, 4-card KPI stat row with subtle icons, and balanced `"Browse by Mood"` + `"Recent Song Meanings"` split.
  - **Discover Music (`track_discover.html`):** Horizontal `All` / `Catalog` / `iTunes Previews` + 6 mood filter pills and equal-height 4-column (`repeat(auto-fill, minmax(220px, 1fr))`) square-artwork vertical track cards (`Play Preview`, `Play Next`, `+ Queue`, `+ Feeling`, 1-line Apple attribution + `target="_blank" rel="noopener noreferrer"`, and `Preview unavailable` overlay/badge).
  - **Sound Profile, Library, History, Curator, Auth & Errors:** Synced horizontal indigo Sound Profile mood bars & resonated rows (`sound_profile.html`), `440px` Login/Sign Up cards with segmented Listener/Curator role selector pills (`login.html`, `signup.html`), Curator CRUD views, and `403`/`404`/`500` error stage cards (`50/50` automated tests passing).

---

## 13. Feature Branch: `feature/async-outbox-supabase-sync`

### Asynchronous SQLite Outbox & Throttled Supabase Recovery Sync (Complete)

- **Dual DB Alias & Exclusive Outbox Router (`config/database.py`, `config/settings.py`, `music/migrations/0002_seed_core_moods.py`):**
  - Preserved `default` as Supabase PostgreSQL (Session Pooler port `5432`, `CONN_HEALTH_CHECKS=True`, `sslmode="require"`, `connect_timeout=15`) and registered `local_fallback` SQLite (`BASE_DIR / "db.sqlite3"`) across all DB modes (`auto`, `postgres`, `local`).
  - Added `OutboxDatabaseRouter` (`DATABASE_ROUTERS = ["config.database.OutboxDatabaseRouter"]`) routing `music.SyncOutbox` reads, writes, and migrations exclusively to `local_fallback`, and updated `0002_seed_core_moods.py` to check `router.allow_migrate_model` so `local_fallback` migrations never seed or query `MoodTag`.
- **`SyncOutbox` Model & `enqueue_or_write(...)` Fallback Service (`music/models.py`, `music/migrations/0007_syncoutbox.py`, `music/admin.py`, `music/services/outbox_sync.py`, `music/views.py`):**
  - Added `SyncOutbox` (`event_type`, `natural_key`, `payload` JSON, `status` `pending`/`synced`/`failed`, `retry_count`, `last_error`, `created_at`, `updated_at`, `synced_at`).
  - Wired `enqueue_or_write(...)` into `SongFeelingUpsertView`, `listening_event_api_view`, `track_quick_feeling_api_view`, and `track_toggle_favorite_api_view` so writes try `default` first and seamlessly buffer into `local_fallback` on `OperationalError` / `InterfaceError` (returning `202` JSON for API endpoints or a clean PRG redirect with status alert for `SongFeelingUpsertView`).
- **Throttled Recovery Worker & Management Command (`music/management/commands/sync_outbox.py`, `music/apps.py`):**
  - Added `py manage.py sync_outbox` (`--once` and continuous daemon mode, configurable `--interval`, `--batch-size`, `--delay`) plus an auto-starting daemon thread in `MusicConfig.ready()` (disabled during `test` runs, short-lived CLI commands, and outer `runserver` reloader process).
  - Polls `default` connectivity (`SELECT 1`) every `20` seconds and drains `pending` rows in small batches (`max 5` per batch, `0.3s` delay between writes) using idempotent `update_or_create` lookups by natural keys (`username`, `track_id`).
- **Navbar Sync Status Endpoint & Midnight Indigo Indicator (`music/views.py`, `music/urls.py`, `templates/base.html`, `static/css/theme.css`, `static/js/sync_status.js`, `static/js/player.js`):**
  - Added authenticated `GET /music/api/sync-status/` returning `pending_count`, `failed_count`, `synced_count`, `is_syncing`, `db_healthy`, and `db_backend`.
  - Added `#empath-sync-status-pill` in the `templates/base.html` navbar (hidden when idle, visible in Midnight Indigo when queued or syncing) driven by `static/js/sync_status.js`.
- **Automated Tests (`config/tests.py`, `music/tests.py`):**
  - Added `test_dual_db_alias_registers_local_fallback_and_outbox_router` (`config/tests.py`) and 5 `AsyncOutboxSupabaseSyncTests` methods (`music/tests.py`) covering `OperationalError`/`InterfaceError` outbox buffering, `sync_outbox --once` idempotent recovery replay, 5-row/0.3s throttled batching & offline deferral, `/music/api/sync-status/` + navbar pill rendering, and worker test-run guard (`56/56` tests passing).

---

## 14. Dynamic Queue Retrieval & Mood Auto-Play (`feature/dynamic-queue-retrieval`, `feature/mood-autoplay-and-search-queue`, `fix/mood-tune-autoplay`)

- **Local Catalog Queue Retriever & Unsaved Search Seed Bridging (`music/services/queue_retriever.py`, `music/views.py`, `music/urls.py`):**
  - Added `POST /music/api/queue/refill/` (`music:api_queue_refill`) and `retrieve_dynamic_queue(...)` drawing strictly from playable local catalog `Track` records (`preview_url` valid HTTP/HTTPS, `unavailable=False`, zero remote iTunes API calls for background queue auto-fill, zero demo-audio substitution).
  - Supports both saved catalog seeds (`seed_track_id`) and unsaved live search previews (`seed_title`, `seed_artist`, `seed_genre`), scoring personal `SongFeeling` matches (`+100`), mood/genre overlap (`+30`/`+35`), artist continuity (`+20`/`+25`), behavioral favorites/completions (`+12`), unplayed novelty (`+8`), and recent `early_skip` penalties (`-40`) with greedy artist diversity (`<= 2` consecutive same-artist tracks) and `"Queued because..."` reason pills.
- **Immediate Mood Autoplay & Manual Queue Protection (`static/js/mood_chat.js`, `static/js/player.js`, `static/js/discover.js`, `templates/music/partials/mood_chat_card.html`, `templates/music/track_discover.html`):**
  - Submitting *"How are you feeling?"* (`Tune My Mood`) or clicking quick mood chips posts via AJAX (`data-no-pjax`, preventing native GET reloads across PJAX swaps), unlocks browser audio inside the gesture, immediately plays `#1` (`autoplay_track`), and appends remaining ranked matches behind any manually queued (`Play Next` / `+ Queue`) items (`64/64` tests passing).

---

## 15. Deployment Branch: `deploy/production-settings` (Branched from `develop`)

### Production Settings Hardening, Static Build Verification, SRS Checklist & `README.md` Readiness (Complete)

- **Fail-Fast Production Configuration (`config/settings.py`, `config/database.py`, `.env.example`):**
  - `resolve_debug(environ)` defaults `DEBUG` safely to `False` when `DJANGO_DEBUG` is `"0"` or unset (`DJANGO_DEBUG=1` enables local debug mode).
  - `resolve_secret_key(environ, debug=DEBUG)` reads `EMPATH_SECRET_KEY` (with `SECRET_KEY` alias fallback) and raises `ImproperlyConfigured` when `DEBUG=False` if missing, blank, prefixed with `"django-insecure-"`, or matching known placeholder strings (`DEV_FALLBACK_SECRET_KEY` allowed strictly when `DEBUG=True`).
  - `build_allowed_hosts(environ)` and `build_csrf_trusted_origins(environ)` automatically include `RENDER_EXTERNAL_HOSTNAME` (`https://<RENDER_EXTERNAL_HOSTNAME>`) alongside comma-separated `DJANGO_ALLOWED_HOSTS` / `ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` / `CSRF_TRUSTED_ORIGINS`.
  - Enforced `WhiteNoiseMiddleware` (`CompressedManifestStaticFilesStorage`, `STATIC_ROOT = BASE_DIR / "staticfiles"`), `gunicorn>=22.0`, `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`, `SESSION_COOKIE_SECURE = not DEBUG`, `CSRF_COOKIE_SECURE = not DEBUG`, `SECURE_CONTENT_TYPE_NOSNIFF = True`, `X_FRAME_OPTIONS = "DENY"`, and Midnight Indigo custom `403.html` / `404.html` / `500.html` error templates.
- **SRS & Deployment Documentation (`docs/FINAL_SRS_UPDATE_CHECKLIST.md`, `README.md`, `config/tests.py`):**
  - Created `docs/FINAL_SRS_UPDATE_CHECKLIST.md` cataloging implemented PD1–PD3 features, all 6 database models (`User`, `MoodTag`, `Track`, `SongFeeling`, `ListeningEvent`, `SyncOutbox`), security/hardening controls, and Future Work items for exporting `docs/EmpathTune-Balili-DirkKenji-G1-SRS.pdf`.
  - Updated `README.md` with Live Deployment Link placeholder, GitHub Repository Link, Test Accounts per Role (`curator` + `listener`), and exact Render + Supabase Session Pooler (`5432`) deployment steps (`Build Command`: `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`, `Start Command`: `gunicorn config.wsgi:application`).
  - Verified `manage.py check`, `manage.py collectstatic --noinput` (`133` static files copied & post-processed, `staticfiles/` cleaned afterward), and **`66/66` passing automated tests** (`17` in `config.tests`, `2` in `accounts.tests`, `3` in `dashboard.tests`, `44` in `music.tests`), including `DEBUG=False` custom `404.html` rendering and `SECRET_KEY` fail-fast validation.


---

## 16. QA Branch: `qa/comprehensive-system-audit` (Branched from `develop`)

### Comprehensive QA Audit, Root-Cause Hardening & Automated Regression Expansion (Complete)

- **Endpoint Diagnostics, Method Guards & Overflow/NUL Hardening (`music/views.py`, `music/services/queue_retriever.py`, `accounts/views.py`, `dashboard/views.py`, `templates/400.html`, `templates/base.html`):**
  - Fixed `#quick-feeling-popover` JSON key mismatch (`DEF-01`: `templates/base.html` now sends `mood_slugs` and `track_quick_feeling_api_view` accepts both `mood_slugs` and `moods`).
  - Added standalone zero-context-safe Midnight Indigo `templates/400.html` (`DEF-02`), preventing `DisallowedHost` / `SuspiciousOperation` context-processor crashes when `DEBUG=False`.
  - Added `@require_safe` on GET-only dashboard views, `@require_http_methods(["GET", "HEAD", "POST"])` on `register_view`, and explicit `http_method_names` across all class-based views (`DEF-03`) so unsupported HTTP methods return `405`.
  - Added 64-bit `MAX_DB_INT_PK` bounds (`_get_object_or_404_safe_pk` + `_normalize_positive_ids`), `math.isfinite` / `OverflowError` handling on numeric JSON fields (`DEF-04`), and NUL-byte (`\x00`) + scalar type sanitization across search/filter queries and JSON APIs (`DEF-05`).
  - Updated `CuratorRequiredMixin`, `ListenerRequiredMixin`, `listener_dashboard`, and `curator_dashboard` to return `403 Forbidden` JSON on `Accept: application/json` requests while preserving `302` redirects with `messages.error` alerts on HTML navigation.
- **WSGI/ASGI, Production Transport Headers, Async Race Protection & UX Focus Retention (`config/settings.py`, `static/js/player.js`, `static/js/mood_chat.js`, `static/js/discover.js`, `templates/base.html`):**
  - Added `ASGI_APPLICATION = "config.asgi.application"`, `resolve_hsts_seconds` (`SECURE_HSTS_SECONDS = 31536000` when `DEBUG=False`), `resolve_ssl_redirect` (auto-enabled on Render HTTPS when `DEBUG=False`), `SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, and `SESSION_COOKIE_HTTPONLY = True` (`0` issues on `manage.py check --deploy`).
  - Replaced bare `resp.json()` calls with safe `readJsonResponse` / `parseJsonSafe` helpers, added `capturedPlayerSelection` / `checkInSaveSeq` / `popoverSaveSeq` async race guards, preserved keyboard focus across `renderQueueUI` reorder/remove rebuilds, and restored trigger focus on `Escape` dismissal across drawers/popovers.
- **Expanded Regression Suite & QA Report (`config/tests.py`, `music/tests.py`, `docs/QA_AUDIT_REPORT.md`):**
  - Added `+10` comprehensive test methods (including a sandboxed Node.js VM harness executing `player.js` and `mood_chat.js`), bringing the automated test suite to **`76/76` passing tests (`39.926s`)**, and published `docs/QA_AUDIT_REPORT.md`.
