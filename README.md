# 🎵 EmpathTune — Mood-Driven Music Discovery & Personal Song Meaning Platform

- **Repository:** `EmpathTune-Balili-DirkKenji-G1`
- **Developer:** Dirk Kenji Balili (Group 1)
- **Tech Stack:** Full-Stack Django 5 (`Django ORM` + `Django Forms` + `Django Views` + Server-Rendered `Django Templates`) · Supabase PostgreSQL (`psycopg`, Session Pooler `5432`) · Midnight Indigo Dark UI (`#101522` / `#182034` / `#6366f1`)

---

## 1. Project Overview

**EmpathTune** is a full-stack Django web application backed by Supabase PostgreSQL that connects **Curator-defined emotional music taxonomy** with **Listener-authored personal song meanings**, **in-app 30-second audio previews**, **adaptive micro-feedback check-ins**, **English/Taglish conversational mood recommendations**, and **personal Sound Profile insights**. Rather than organizing tracks only by genre or popularity, EmpathTune prioritizes what each song personally means to the individual Listener across six core emotional states (`In love`, `Sad / hurt`, `Calm`, `Focused`, `Happy`, `Energized`).

---

## 2. Implemented Features

### Increment 1 (PD1) — Account & Role Management Foundation
- **Custom User Model (`accounts.User`):** Extends `AbstractUser` with `role` (`listener` or `curator`), `contact_number`, and `bio`.
- **User Registration (`/accounts/signup/`):** Validates unique username and case-insensitive unique email, enforces Django password strength validators, hashes passwords automatically, and displays Bootstrap alert messages.
- **Authentication & Role Router (`/accounts/login/`, `/accounts/logout/`, `/`):** Authenticates users and routes them automatically to their designated role workspace (`/dashboard/listener/` or `/dashboard/curator/`).
- **Role-Protected Dashboards & URL Tamper Defense:** Server-side checks (`@login_required`, `CuratorRequiredMixin`, `ListenerRequiredMixin`) block cross-role URL access attempts and redirect with clear `messages.error` feedback.
- **Self-Only Profile Management (`/profile/`):** `ProfileUpdateView` overrides `get_object()` to strictly return `self.request.user`, ensuring users can only view and edit their own account profile.

### Increment 2 (PD2) — Core Vertical Slice: Mood Catalog Management & Personal Song Meanings

#### Feature 1: Curator Mood & Track Catalog Management (`feature/mood-catalog-management`)
- **Relational Models (`music/models.py`):**
  - `MoodTag`: `slug` (`unique=True`), `label`, and `icon` seeded via data migration (`0002_seed_core_moods.py`) with 6 core moods (`love` ♡, `sad` ☂, `calm` ◌, `focus` ◎, `happy` ☀, `energy` ⚡).
  - `Track`: `title`, `artist`, `album`, `genre`, `preview_url`, `moods` (`ManyToManyField` to `MoodTag`), `created_by` (`ForeignKey` to `accounts.User`), `created_at`, and `updated_at`.
- **Curator Full CRUD (`/music/curator/tracks/`):**
  - **Create (`/music/curator/tracks/new/`):** `TrackForm` strips whitespace, rejects blank titles/artists, validates `http://`/`https://` preview URLs, assigns `created_by = request.user`, and saves mood tag associations.
  - **Read (`/music/curator/tracks/`):** Search tracks by title, artist, album, or genre (`?q=`) and filter by mood tag (`?mood=<slug>`).
  - **Update (`/music/curator/tracks/<pk>/edit/`):** Edit track metadata and assigned mood tags.
  - **Delete (`/music/curator/tracks/<pk>/delete/`):** Confirmation screen and deletion with `messages.success`.
- **Live Curator Dashboard (`/dashboard/curator/`):** Displays real-time Supabase counts (`Track.objects.count()`, `MoodTag.objects.count()`, `User.objects.filter(role="listener").count()`) and recent curated tracks.

#### Feature 2: Listener Discovery & Personal Song Meanings (`feature/personal-song-meanings`)
- **Relational Model (`SongFeeling` in `music/models.py`):**
  - Links `listener` (`ForeignKey` to `accounts.User`) and `track` (`ForeignKey` to `Track`) with `moods` (`ManyToManyField` to `MoodTag`), `note` (`max_length=240`), `is_favorite` (`BooleanField`), and `UniqueConstraint(fields=["listener", "track"], name="unique_listener_track_feeling")`.
- **Listener Discovery & Owner-Scoped Personal Meaning CRUD:**
  - **Discover (`/music/discover/`):** Search and filter curated tracks by mood tag while seeing whether the logged-in listener has already logged a personal meaning for each track.
  - **Create / Update (`/music/track/<track_id>/feeling/`):** `SongFeelingForm` validates that the listener selects **1 to 3 mood tags** or provides a **non-empty reflection note** (rejecting empty submissions and `>3` mood tags), upserting the record strictly for `request.user`.
  - **Read Personal Journal (`/music/my-feelings/`):** Displays only `SongFeeling.objects.filter(listener=request.user)` with search, mood, and favorites-only filters.
  - **Delete (`/music/feeling/<pk>/delete/`):** Strictly scopes `get_queryset()` to `listener=request.user` so URL tampering cannot view or delete another listener's records.
- **Live Listener Dashboard (`/dashboard/listener/`):** Displays live Supabase counts (saved meanings, favorites, available catalog tracks), mood filter badges, and recent personal song reflections.

### Increment 3 (PD3) — Hardening of Core Features (Zero New Features)
- **Model Integrity & Database Constraints (`accounts/models.py`, `music/models.py`):**
  - Enforced unique case-insensitive `User.email` (`unique=True` + `UniqueConstraint(Lower("email"))`), valid `User.role` choices (`listener`, `curator`) via DB `CheckConstraint`, `MinLengthValidator(1)` on `Track.title`/`Track.artist` + non-empty `CheckConstraint`, strict `URLValidator(schemes=["http", "https"])` on `Track.preview_url` + `Track.safe_preview_url` defense-in-depth rendering (`target="_blank" rel="noopener noreferrer"`), and `MaxLengthValidator(240)` on `SongFeeling.note`.
  - Audited all `ForeignKey` relations (`Track.created_by`, `SongFeeling.listener`, `SongFeeling.track`) for explicit `on_delete=models.CASCADE` and descriptive `related_name` attributes.
- **Transactional Atomicity, Safe Lookups, & Query Optimization (`music/views.py`, `dashboard/views.py`):**
  - Wrapped multi-step writes (parent record + `ManyToManyField` `save_m2m()`) and cascade deletes inside `with transaction.atomic():` with clean `IntegrityError` handling.
  - Enforced `get_object_or_404` on single-record lookups (`TrackUpdateView`, `TrackDeleteView`, `SongFeelingUpsertView`, `SongFeelingDeleteView`) so invalid or unauthorized IDs return `404` instead of `500`.
  - Prevented N+1 queries using `.select_related("created_by").prefetch_related("moods")` on catalog/discovery queries and `.select_related("track", "listener").prefetch_related("moods", "track__moods")` on personal journal and dashboard queries.
- **Validation, Role/IDOR Access Control, CSRF & Custom Error Pages:**
  - Server-side `TrackForm.clean()`, `SongFeelingForm.clean()`, `UserRegistrationForm`, and `UserProfileForm` enforce whitespace stripping, business rules (1–3 mood tags or non-empty stripped note <= 240 chars, duplicate `(listener, track)` prevention), and PRG redirects with `django.contrib.messages` alerts.
  - Strictly enforced authentication (`@login_required` / `LoginRequiredMixin`), server-side role guards (`CuratorRequiredMixin`, `ListenerRequiredMixin`), strict owner-only scoping (`listener=request.user`, `ProfileUpdateView.get_object() -> request.user`), `{% csrf_token %}` on every POST form, POST-only deletes (`GET` renders confirmation only), 100% Django ORM (zero raw SQL), and zero `|safe` filters on user inputs.
  - Configured `DJANGO_DEBUG`, `EMPATH_SECRET_KEY`, and optional `DJANGO_ALLOWED_HOSTS` via `.env` (`config/settings.py`), paired with Midnight Indigo custom `templates/404.html`, `templates/403.html`, and standalone context-free `templates/500.html` error pages.

### Increment 4 (Phases 1–4) — In-App Audio Player, Queue & Tracking, Adaptive Mood Chat, & Sound Profile Insights

- **Phase 1: Live Apple Music / iTunes Search & Persistent Midnight Indigo Player (`feature/audio-player-and-search`):**
  - Extended `Track` with `artwork_url`, `duration_seconds`, `source_provider`, `external_id` (with conditional unique constraint `music_track_unique_provider_external_id`), and `store_url`.
  - Added timeout-protected stdlib iTunes search service (`music/services/itunes.py`), `GET /music/api/search/`, and atomic `POST /music/api/tracks/import/` enforcing explicit `"Preview provided by Apple Music / iTunes"` attribution + `store_url` links (`target="_blank" rel="noopener noreferrer"`) and never substituting demo audio when `preview_url` is blank.
  - Added the persistent 3-zone Midnight Indigo bottom player bar (`templates/base.html`, `static/js/player.js`, `static/css/player.css`) with race-safe `selectionId` loading, Play/Pause, Replay, Seek, Mute/Volume, `MediaSession` integration, and `sessionStorage` continuity.
- **Phase 2: User-Managed `Up Next` Queue & Listening Behavior Tracker (`feature/playback-queue-and-tracking`):**
  - Added `ListeningEvent` (`play_start`, `meaningful_listen`, `completion`, `early_skip`, `replay`) with composite index + DB `CheckConstraint` and atomic `POST /music/api/listening-events/`.
  - Upgraded `window.EmpathPlayer` with a user-managed `Up Next` queue drawer (never auto-seeded from unimported external search results) and an actual-listening-time clock (`actualListenedSeconds`, ignoring seek jumps).
- **Phase 3: Adaptive 10-Second Gentle Check-Ins & English/Taglish Mood Chat (`feature/mood-chat-and-checkins`):**
  - Added deterministic Python English/Taglish mood parser (`music/services/mood_nlp.py`) handling clause contrast pivots (`but`, `instead`, `pero`, `gusto ko maging`), 24-character lookbehind negations (`don't`, `avoid`, `ayoko`, `huwag`), free-text note signals, and low-confidence clarification prompts—with zero external neural/ML dependencies.
  - Added personal-meaning-first recommender (`music/services/recommender.py`) ranking `request.user`'s `SongFeeling` moods (`+100`) and notes (`+60`) ahead of catalog moods (`+30`), boosted by favorites (`+20`) and completions/replays (`+12`), penalized by recent early skips (`-40`), and excluding avoided moods.
  - Added `#gentle-check-in` (`GET /music/api/tracks/<id>/check-in-status/`, `POST /music/api/tracks/<id>/quick-feeling/`) with 10s actual-listen gating, 2-minute global gap, 10-minute **Later** snooze, and uninterrupted playback, plus the **"How are you feeling?"** Mood Chat UI (`POST /music/api/mood-chat/`).
- **Phase 4: Personal Sound Profile Insights, Listening History & Favorite Toggle (`feature/sound-profile-insights`):**
  - **Sound Profile Insights (`/music/insights/`):** Summarizes `request.user`'s saved meanings, favorites, meaningful/completed listens, total listening minutes, pure-CSS 6-mood distribution bars, and top resonated tracks.
  - **Listening History (`/music/history/`):** Owner-scoped paginated (`20`/page) listening log with `?event=` milestone filtering and in-app playback/queue/meaning actions.
  - **One-Click Favorite Toggle (`POST /music/api/tracks/<id>/toggle-favorite/`):** Atomically creates or flips `SongFeeling.is_favorite` for `request.user`, paired with `?favorites=1` and `?mood=` filter pills on `/music/my-feelings/`.

---

## 3. Local Setup & Execution (Windows PowerShell)

### Prerequisites
- Python 3.11+
- Access to the project's Supabase PostgreSQL instance (Session Pooler on port `5432`)

### Step-by-Step Setup

1. **Clone the repository and navigate to the project root:**
   ```powershell
   git clone https://github.com/kenj-1/EmpathTune-Balili-DirkKenji-G1.git
   cd EmpathTune-Balili-DirkKenji-G1
   ```

2. **Create and activate a Python virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Configure environment variables (`.env`):**
   Copy `.env.example` to `.env` and fill in your **Supabase Session Pooler (`5432`)** credentials:
   ```powershell
   Copy-Item .env.example .env
   ```
   Key settings in `.env`:
   ```env
   EMPATH_SECRET_KEY=your-dev-secret-key
   DJANGO_DEBUG=1
   # DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
   EMPATH_DB_MODE=auto
   EMPATH_DB_FALLBACK_TIMEOUT=3
   EMPATH_DB_HOST=aws-0-ap-southeast-1.pooler.supabase.com
   EMPATH_DB_PORT=5432
   EMPATH_DB_NAME=postgres
   EMPATH_DB_USER=postgres.your-project-ref
   EMPATH_DB_PASSWORD=your-database-password
   EMPATH_BOOTSTRAP_ADMIN_USERNAME=
   EMPATH_BOOTSTRAP_ADMIN_EMAIL=
   EMPATH_BOOTSTRAP_ADMIN_PASSWORD=
   ```
   > **Automatic Database Fallback (`EMPATH_DB_MODE`) & Superuser Bootstrap (`config/database.py`, `accounts`):**
   > - **`EMPATH_DB_MODE=auto` (default when unset or `"auto"`):** Attempts **Supabase PostgreSQL** first (`EMPATH_DB_*` or `DATABASE_URL` on Session Pooler port `5432`, rejecting Transaction Pooler port `6543`) using a fast reachability check (`EMPATH_DB_FALLBACK_TIMEOUT=3` seconds). If Supabase is reachable, Django uses `django.db.backends.postgresql` (`CONN_HEALTH_CHECKS=True`, `sslmode="require"`); if credentials are missing/placeholders or the network handshake fails/times out, Django prints a clear non-secret console warning and automatically falls back to local SQLite (`db.sqlite3`).
   > - **`EMPATH_DB_MODE=postgres` (`postgresql` / `supabase`):** Strict Supabase PostgreSQL mode (recommended on Render production)—raises `ImproperlyConfigured` or `OperationalError` with no silent fallback.
   > - **`EMPATH_DB_MODE=local` (`sqlite` / `sqlite3`):** Immediate offline SQLite mode without attempting a network connection. Never commit or stage `db.sqlite3` in git.
   > - **Superuser Bootstrap & Retrieval (`python manage.py bootstrap_superuser`):** Configure `EMPATH_BOOTSTRAP_ADMIN_PASSWORD` (plus optional `EMPATH_BOOTSTRAP_ADMIN_USERNAME`, default `"admin"`, and `EMPATH_BOOTSTRAP_ADMIN_EMAIL`, default `"admin@empathtune.local"`) in `.env`. Running `python manage.py migrate` automatically creates or syncs the `curator` superuser via `post_migrate`, and running `python manage.py bootstrap_superuser` at any time idempotently syncs/retrieves the account and prints a secret-free summary of the active database engine (`postgresql` vs `sqlite3`), superuser metadata, and stored `User` / `MoodTag` / `Track` counts.
   > - **`DJANGO_DEBUG`:** Set `DJANGO_DEBUG=0` in `.env` to verify production-like custom `403`/`404`/`500` error pages.

5. **Verify database connectivity, apply migrations, and inspect/bootstrap the Curator superuser:**
   ```powershell
   python manage.py check --database default
   python manage.py showmigrations
   python manage.py migrate
   python manage.py bootstrap_superuser
   ```

6. **Run system checks and the automated test suite:**
   ```powershell
   python manage.py check
   ```
   To run the full test suite offline in an isolated in-memory SQLite test database (without touching live Supabase data or leaving a `db.sqlite3` file):
   ```powershell
   $env:EMPATH_DB_MODE="local"
   python manage.py test --verbosity=2
   Remove-Item Env:EMPATH_DB_MODE -ErrorAction SilentlyContinue
   ```
   The automated suite contains **50 tests** across `music/tests.py` (**31 Django `TestCase` methods** covering mood seeding, Curator CRUD, invalid Track input & `preview_url` scheme rejection, Listener `SongFeeling` CRUD & duplicate prevention, login-required & RBAC guards, cross-user IDOR `404` isolation, POST-only deletes, custom `403`/`404`/`500` pages, mocked iTunes search & track import deduplication, `ListeningEvent` constraints & telemetry API, English/Taglish NLP intent parsing, personal-meaning recommender ranking, gentle check-in & Mood Chat APIs, Sound Profile insights, paginated Listening History, one-click favorite toggling, and end-to-end Listener lifecycle + cross-role security audits), `dashboard/tests.py` (**3 `TestCase` methods**), `accounts/tests.py` (**2 `TestCase` methods** covering idempotent `curator` superuser bootstrap, secret-free summary retrieval, and `post_migrate` behavior), and `config/tests.py` (**14 `SimpleTestCase` methods** covering `EMPATH_DB_MODE=auto` fallback & reachability, strict `postgres` vs `local` modes, `DATABASE_URL` parsing, port `6543` rejection, credential validation, and Render WhiteNoise/HTTPS production settings).

7. **Start the Django development server:**
   ```powershell
   python manage.py runserver
   ```
   Open `http://127.0.0.1:8000/` in your browser.

---

## 4. Deploying to Render

EmpathTune is configured for production deployment as a **Render Web Service** (Python runtime) backed by **Supabase PostgreSQL (Session Pooler on port `5432`)**, **Gunicorn**, and **WhiteNoise** (`CompressedStaticFilesStorage`).

### Build & Start Commands

Configure the following commands in your Render Web Service settings:

- **Build Command:**
  ```bash
  pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate
  ```
- **Start Command:**
  ```bash
  gunicorn config.wsgi:application
  ```

### Render Production Environment Variables

In **Render Dashboard -> Your Web Service -> Environment**, configure:

| Variable | Production Value / Description |
| :--- | :--- |
| `EMPATH_SECRET_KEY` | Strong cryptographically random secret key (never commit or reuse dev key) |
| `DJANGO_DEBUG` | `0` (disables debug tracebacks and enables `SESSION_COOKIE_SECURE` & `CSRF_COOKIE_SECURE`) |
| `EMPATH_DB_MODE` | `postgres` (connects to Supabase PostgreSQL with `sslmode="require"` and `CONN_HEALTH_CHECKS=True`) |
| `EMPATH_DB_HOST` | Supabase Session Pooler host (e.g., `aws-0-ap-southeast-1.pooler.supabase.com`) |
| `EMPATH_DB_PORT` | `5432` (**Session Pooler**; Transaction Pooler `6543` is rejected at startup) |
| `EMPATH_DB_NAME` | `postgres` |
| `EMPATH_DB_USER` | `postgres.<your-supabase-project-ref>` |
| `EMPATH_DB_PASSWORD` | Your Supabase database password |
| `DJANGO_ALLOWED_HOSTS` | *(Optional)* Comma-separated custom domains (`RENDER_EXTERNAL_HOSTNAME` is added automatically) |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | *(Optional)* Comma-separated custom `https://` origins (`https://<RENDER_EXTERNAL_HOSTNAME>` is added automatically) |

> **Automatic Render HTTPS & Static Asset Handling (`config/settings.py`):**
> - Render automatically injects `RENDER_EXTERNAL_HOSTNAME`, which `config/settings.py` appends to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` (`https://<RENDER_EXTERNAL_HOSTNAME>`) so login, signup, and CRUD `POST` forms work over HTTPS without `403` CSRF errors.
> - `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")` trusts Render's TLS-terminating reverse proxy, while `WhiteNoiseMiddleware` and `CompressedStaticFilesStorage` serve collected static assets directly from `STATIC_ROOT` (`staticfiles/`).

---

## 5. Gitflow Branching Structure

This repository strictly follows the Gitflow workflow across **PD1**, **PD2**, and **PD3** (all merged branches are preserved for grading inspection):

- `main` — Stable production release branch (no direct commits; updated only via release Pull Requests).
- `develop` — Integration branch created from `main` where all feature, fix, hardening, and test branches merge via Pull Requests.
- **PD2 Feature Branches:**
  - `feature/mood-catalog-management` — Curator `MoodTag` + `Track` CRUD, 6-mood seed migration, and live Curator dashboard (merged into `develop` via **PR #1**).
  - `feature/personal-song-meanings` — `SongFeeling` model, Listener discovery, owner-scoped CRUD, and live Listener dashboard (merged into `develop` via **PR #2**).
- **PD3 Hardening & Deployment Branches:**
  - `fix/pd2-outstanding-issues` — Resolved PD2 audit items (`ISS-01`, `ISS-02`), updated `AGENTS.md`, hardened model validators/constraints/`on_delete`, enforced `transaction.atomic()`/`get_object_or_404`, and added `select_related`/`prefetch_related` query optimization (merged into `develop` via **PR #3**).
  - `hardening/validation-and-access-control` — Server-side form/view validation hardening, role & IDOR guards, CSRF/POST-only/ORM/XSS hygiene audit, `.env`-driven `DEBUG`/`ALLOWED_HOSTS`, and custom Midnight Indigo `403`/`404`/`500` pages (merged into `develop` via **PR #4**).
  - `test/core-feature-tests` — 13 automated Django `TestCase` tests (`music/tests.py`), updated `README.md`, and PD3 hardening report evidence (`docs/PD3_HARDENING_NOTES.md`) (merged into `develop` via **PR #5**).
  - `chore/supabase-connection-setup` — Hardened Supabase Session Pooler (`5432`) configuration & fail-fast `EMPATH_DB_*` validation (`config/database.py`, `config/settings.py`), database config unit tests (`config/tests.py`), and verified live Supabase PostgreSQL migrations (merged into `develop` via **PR #7**).
  - `chore/render-deployment-setup` — Production deployment setup for Render (`gunicorn`, `whitenoise`, `RENDER_EXTERNAL_HOSTNAME` host/CSRF auto-configuration, proxy SSL & secure cookie flags, `STATIC_ROOT` + guarded `STATICFILES_DIRS` + `CompressedStaticFilesStorage`, and Render production config unit tests) (merged into `develop` via **PR #8**).
- **Increment 4 Feature Branches (Branched from `develop` while `main` remains frozen):**
  - `feature/audio-player-and-search` — Extended `Track` external metadata, Apple Music / iTunes 30-second preview search & import endpoints, and persistent Midnight Indigo bottom player bar (merged into `develop` via **PR #10**).
  - `feature/playback-queue-and-tracking` — User-managed `Up Next` queue drawer, `ListeningEvent` model/migration/API, and Listener Dashboard activity log (merged into `develop` via **PR #11**).
  - `feature/mood-chat-and-checkins` — Deterministic English/Taglish mood NLP, personal-meaning-first recommender, 10-second `#gentle-check-in` card, and conversational Mood Chat UI (merged into `develop` via **PR #13**).
  - `feature/sound-profile-insights` — Personal Sound Profile Insights (`/music/insights/`), paginated Listening History (`/music/history/`), atomic one-click favorite toggle (`POST /music/api/tracks/<id>/toggle-favorite/`), and conflict-free UI polish (merged into `develop` via **PR #14**).
  - `chore/final-qa-and-release-readiness` — End-to-end Listener lifecycle & cross-role security integration tests, cold-start & external link audit, and `docs/RELEASE_QA_CHECKLIST.md` walkthrough guide.
