# 🎵 EmpathTune — Mood-Driven Music Discovery & Personal Song Meaning Platform

- **Repository:** `EmpathTune-Balili-DirkKenji-G1`
- **Developer:** Dirk Kenji Balili (Group 1)
- **Tech Stack:** Full-Stack Django 5 (`Django ORM` + `Django Forms` + `Django Templates`) · Supabase PostgreSQL (`psycopg`) · Bootstrap 5.3 (Midnight Indigo Dark Theme)

---

## 1. Project Overview

**EmpathTune** is a full-stack Django web application backed by Supabase PostgreSQL that connects **Curator-defined emotional music taxonomy** with **Listener-authored personal song meanings**. Rather than organizing tracks only by genre or popularity, EmpathTune allows Curators to maintain a mood-tagged catalog across six core emotional states (`In love`, `Sad / hurt`, `Calm`, `Focused`, `Happy`, `Energized`) while giving Listeners a private space to discover songs by mood and record their own personal feelings, memories, and favorite tracks.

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
   EMPATH_DB_MODE=postgres
   EMPATH_DB_HOST=aws-0-ap-southeast-1.pooler.supabase.com
   EMPATH_DB_PORT=5432
   EMPATH_DB_NAME=postgres
   EMPATH_DB_USER=postgres.your-project-ref
   EMPATH_DB_PASSWORD=your-database-password
   ```
   > **Supabase Session Pooler (`5432`) & `EMPATH_DB_MODE` Switch (`config/database.py`):**
   > - **`EMPATH_DB_MODE=postgres` (strict default when unset or blank):** Connects to **Supabase PostgreSQL** with `CONN_HEALTH_CHECKS=True`, `sslmode="require"`, and `connect_timeout=15`. Always use **Session Pooler on port `5432`** (or Direct Connection on port `5432`); Supabase Transaction Pooler port `6543`, missing `EMPATH_DB_*` variables, and unreplaced placeholders (`your-project-ref`, `YOUR_ACTUAL_PROJECT_REF`, `your-database-password`) fail fast with `ImproperlyConfigured`.
   > - **`EMPATH_DB_MODE=local` (offline fallback):** Switches to local SQLite solely for offline workstation checks and unit test runs (`$env:EMPATH_DB_MODE="local"`). Always clear `Env:EMPATH_DB_MODE` afterward and never commit or leave `db.sqlite3` in the working tree.
   > - **`DJANGO_DEBUG`:** Set `DJANGO_DEBUG=0` in `.env` to verify production-like custom `403`/`404`/`500` error pages.

5. **Verify database connectivity and apply migrations (creates tables, constraints, and seeds the 6 core moods):**
   ```powershell
   python manage.py check --database default
   python manage.py showmigrations
   python manage.py migrate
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
   The automated suite contains **24 tests** across `music/tests.py` (**13 Django `TestCase` methods** covering mood seeding, Curator CRUD, invalid Track input & `preview_url` scheme rejection, Listener `SongFeeling` create/update, invalid `SongFeeling` input & duplicate prevention, login-required redirects, Curator/Listener RBAC, cross-user IDOR `404` protection, POST-only confirmation deletes, invalid URL ID `404` handling, CSRF + custom `403`/`404`/`500` pages, and `User` model/profile isolation) and `config/tests.py` (**11 `SimpleTestCase` methods** covering `EMPATH_DB_MODE` default `postgres` vs `local`, port `6543` rejection, missing/placeholder credential validation, `RENDER_EXTERNAL_HOSTNAME` `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` population, `WhiteNoiseMiddleware` ordering, `STATIC_ROOT`, guarded `STATICFILES_DIRS`, and `CompressedStaticFilesStorage`).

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
  - `chore/render-deployment-setup` — Production deployment setup for Render (`gunicorn`, `whitenoise`, `RENDER_EXTERNAL_HOSTNAME` host/CSRF auto-configuration, proxy SSL & secure cookie flags, `STATIC_ROOT` + guarded `STATICFILES_DIRS` + `CompressedStaticFilesStorage`, and Render production config unit tests).
