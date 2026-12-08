# 🎵 EmpathTune — Mood-Driven Music Discovery & Personal Song Meaning Platform

- **Live Deployment Link (Render):** https://empathtune-balili-dirkkenji-g1.onrender.com
- **GitHub Repository Link:** https://github.com/kenj-1/EmpathTune-Balili-DirkKenji-G1
- **Developer:** Dirk Kenji Balili (Group 1 — CSIT327)
- **Tech Stack:** Python 3 · Full-Stack Server-Rendered **Django 5** (`Django ORM` + `Django Forms` + `Django Views` + `Django Templates`) · **Supabase PostgreSQL** (`psycopg`, Session Pooler `5432`) · **Gunicorn** & **WhiteNoise** · Midnight Indigo UI (`#101522` / `#182034` / `#6366F1`)

---

## 1. Project Overview

**EmpathTune** is a full-stack Django web application backed by Supabase PostgreSQL that bridges **Curator-defined emotional music taxonomy** with **Listener-authored personal song meanings**, **in-app 30-second audio previews**, **Spotify-style dynamic queue retrieval**, **10-second gentle check-ins**, **English/Taglish conversational mood recommendations**, and **personal Sound Profile insights**. Rather than organizing music solely by genre or global popularity, EmpathTune prioritizes what each track personally means to the individual Listener across six core emotional states (`In love`, `Sad / hurt`, `Calm`, `Focused`, `Happy`, `Energized`).

---

## 2. Test Accounts per Role (Grading & Demo Verification)

> **Security Note:** The credentials below are dedicated **non-sensitive test accounts** for grading and live demo verification only. Never reuse personal or administrative production passwords.

| Role | Username | Email | Test Password | Primary Routes to Verify |
| :--- | :--- | :--- | :--- | :--- |
| **Curator** (`curator`) | `adminme` | `curator.demo@empathtune.local` | `newadmin456` | `/dashboard/curator/`, `/music/curator/tracks/`, `/music/curator/tracks/new/` |
| **Listener** (`listener`) | `testme` | `listener.demo@empathtune.local` | `newme456` | `/dashboard/listener/`, `/music/discover/`, `/music/my-feelings/`, `/music/insights/`, `/music/history/` |

*(You can also register additional `Listener` or `Curator` accounts directly at `/accounts/signup/`.)*

---

## 3. Implemented Features

### Increment 1 (PD1) — Authentication, Roles & Self-Only Profile
- **Custom User Model (`accounts.User`):** Extends `AbstractUser` with `role` (`listener` or `curator`), case-insensitive unique `email`, `contact_number`, and `bio` (`<= 300` chars).
- **Registration, Login/Logout & Role Router (`/accounts/signup/`, `/accounts/login/`, `/`):** Enforces Django password validators, hashes passwords automatically, and routes Curators to `/dashboard/curator/` and Listeners to `/dashboard/listener/`.
- **Self-Only Profile Management (`/profile/`):** `ProfileUpdateView.get_object()` strictly returns `self.request.user`, preventing URL/ID tampering.

### Increment 2 (PD2) — Mood Catalog Management & Personal Song Meanings
- **Curator Catalog & Taxonomy (`MoodTag`, `Track`):**
  - Seeds 6 canonical moods (`love` ♡, `sad` ☂, `calm` ◌, `focus` ◎, `happy` ☀, `energy` ⚡) via migration `0002_seed_core_moods.py`.
  - Full Curator CRUD (`/music/curator/tracks/`) guarded by `CuratorRequiredMixin` with whitespace stripping, `http`/`https` URL validation, atomic M2M saves, and live Curator Dashboard counts.
- **Listener Discovery & Personal Journal (`SongFeeling`):**
  - Owner-scoped personal meanings (`UniqueConstraint` on `(listener, track)`, 1–3 mood tags and/or `<= 240`-char note, `is_favorite` flag) across `/music/discover/`, `/music/track/<id>/feeling/`, `/music/my-feelings/`, and `/music/feeling/<pk>/delete/`.

### Increment 3 (PD3) — Security, Validation & Production Hardening
- **Database Constraints & Atomic Queries:** Model-level validators + DB `CheckConstraint` / `UniqueConstraint` rules, `transaction.atomic()` writes, `get_object_or_404` single-record lookups, and `select_related` / `prefetch_related` eager loading.
- **RBAC, IDOR, CSRF & Custom Error Pages:** `@login_required`, `CuratorRequiredMixin`, `ListenerRequiredMixin`, strict `listener=request.user` `404` isolation, POST-only deletes, 100% ORM queries, `target="_blank" rel="noopener noreferrer"` external links, and Midnight Indigo `templates/403.html`, `404.html`, and standalone zero-context `500.html`.

### Increment 4 — Audio Preview Player, Adaptive Cold-Start & Collective Queue, Mood Chat, Insights & Resilient Sync
- **Live Apple Music / iTunes 30s Preview Search & Persistent PJAX Player:** Timeout-protected iTunes Search API service (`GET /music/api/search/`, `POST /music/api/tracks/import/`) with mandatory Apple Music store attribution (`Preview provided by Apple Music / iTunes`) and zero fake/demo audio substitution, paired with a persistent 3-zone player bar, PJAX `<main id="empath-main">` cross-page & form-submit audio continuity, and per-user isolated `sessionStorage` state cleared on logout.
- **Adaptive Cold-Start & Collective Learning Queue Engine (`POST /music/api/queue/refill/`):** Preserves manually queued (`Play Next` / `+ Queue`) tracks at the front while dynamically ranking playable catalog `Track`s using listener maturity profiling (`cold_start` -> `maturing` -> `veteran`), personal `SongFeeling` primacy (`+100`), anonymized cross-listener mood priors (`<= +28`) and seed co-occurrence (`<= +24`) with zero private `note`/username leaks, personal `early_skip` override (`-40`), unsaved search-seed bridging, and greedy artist diversity (`<= 2` consecutive per artist).
- **Actual-Listening Tracker, 10s Gentle Check-Ins & English/Taglish Mood Chat:** Tracks `play_start`, `meaningful_listen` (`>= 10s`), `completion`, `early_skip`, and `replay` (`ListeningEvent`), prompts non-intrusively at 10s (`#gentle-check-in`), and auto-plays the `#1` matched playable track + loads `Up Next` on English/Taglish `Tune My Mood` prompts or mood chips (`POST /music/api/mood-chat/`).
- **Sound Profile Insights, History & Async Outbox Recovery:** 6-mood distribution bars and top resonated tracks (`/music/insights/`), paginated listening history (`/music/history/`), and a local SQLite `SyncOutbox` recovery worker (`python manage.py sync_outbox`, `GET /music/api/sync-status/`).

### Future Work (Intentionally Out of Current Scope)
- **Full-Length Licensed Commercial Audio Streaming:** Deferred due to third-party licensing boundaries; EmpathTune uses official 30-second Apple Music / iTunes promotional previews with direct store links.
- **External OAuth Social Login & Transactional SMTP Password Reset:** Google/Apple OAuth sign-in and automated email password reset flows are reserved for future releases.
- **Deep Neural Audio Embeddings:** Heavy waveform/BPM neural extraction and external LLM dependencies are deferred in favor of fast, explainable Python English/Taglish NLP and personal-meaning-first ranking.

---

## 4. Local Setup & Execution (Windows PowerShell)

1. **Clone the repository and enter the workspace:**
   ```powershell
   git clone https://github.com/kenj-1/EmpathTune-Balili-DirkKenji-G1.git
   cd EmpathTune-Balili-DirkKenji-G1
   ```

2. **Create and activate a virtual environment, then install dependencies:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. **Create `.env` from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in your local `EMPATH_SECRET_KEY`, `DJANGO_DEBUG=1`, and Supabase Session Pooler (`5432`) credentials (or set `EMPATH_DB_MODE=local` for offline SQLite development; never commit `.env` or `db.sqlite3`).

4. **Apply migrations and run the development server:**
   ```powershell
   python manage.py check
   python manage.py migrate
   python manage.py runserver
   ```

5. **Run the automated test suite (offline isolated in-memory SQLite):**
   ```powershell
   $env:EMPATH_DB_MODE="local"
   python manage.py test --verbosity=2
   Remove-Item Env:EMPATH_DB_MODE -ErrorAction SilentlyContinue
   Remove-Item db.sqlite3 -ErrorAction SilentlyContinue
   ```
   The suite executes **89 automated tests** across `music`, `dashboard`, `accounts`, and `config`.

---

## 5. Deployment Steps Followed (Supabase PostgreSQL + Render Web Service)

### Step 1 — Configure Supabase PostgreSQL (Session Pooler on Port `5432`)
1. Create or open your **Supabase** project and navigate to **Connect -> Connection String -> Transaction / Session Pooler**.
2. Select **Session Pooler** on port **`5432`** (`sslmode="require"` and `CONN_HEALTH_CHECKS=True` are enforced automatically in `config/database.py`).
   - Do **not** use Transaction Pooler port `6543` (`config/database.py` rejects port `6543` with `ImproperlyConfigured` because Django migrations and session state require session pooling).
3. Copy the pooler host (`aws-0-<region>.pooler.supabase.com`), database name (`postgres`), pooler user (`postgres.<project-ref>`), and database password for Render's environment settings.

### Step 2 — Create & Configure the Render Web Service
1. Sign in to **Render** (`https://dashboard.render.com`), click **New + -> Web Service**, and connect the GitHub repository `https://github.com/kenj-1/EmpathTune-Balili-DirkKenji-G1`.
2. Configure the service build and runtime settings:
   - **Runtime:** `Python 3`
   - **Region:** `Singapore (Southeast Asia)`
   - **Branch:** `main` (instructor-approved production release branch)
   - **Build Command:**
     ```bash
     pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate
     ```
   - **Start Command:**
     ```bash
     gunicorn config.wsgi:application
     ```

### Step 3 — Configure Required Render Environment Variables
In **Render Dashboard -> Your Web Service -> Environment**, add the following variables (never commit secret values to Git):

| Environment Variable | Production Value / Purpose |
| :--- | :--- |
| `EMPATH_SECRET_KEY` | Strong cryptographically random secret key (required when `DJANGO_DEBUG=0`; startup fails fast if missing or placeholder) |
| `DJANGO_DEBUG` | `0` (sets `DEBUG = False` and enables `SESSION_COOKIE_SECURE` & `CSRF_COOKIE_SECURE`) |
| `EMPATH_DB_MODE` | `postgres` (strict Supabase PostgreSQL mode with `sslmode="require"` and `CONN_HEALTH_CHECKS=True`) |
| `EMPATH_DB_HOST` | Supabase Session Pooler hostname (`aws-0-<region>.pooler.supabase.com`) |
| `EMPATH_DB_PORT` | `5432` (Supabase Session Pooler port) |
| `EMPATH_DB_NAME` | `postgres` |
| `EMPATH_DB_USER` | `postgres.<your-project-ref>` |
| `EMPATH_DB_PASSWORD` | Your Supabase PostgreSQL password |
| `ALLOWED_HOSTS` / `DJANGO_ALLOWED_HOSTS` | *(Optional)* Comma-separated custom domains (`RENDER_EXTERNAL_HOSTNAME` is added automatically) |
| `CSRF_TRUSTED_ORIGINS` / `DJANGO_CSRF_TRUSTED_ORIGINS` | *(Optional)* Comma-separated `https://` origins (`https://<RENDER_EXTERNAL_HOSTNAME>` is added automatically) |
| `EMPATH_BOOTSTRAP_ADMIN_USERNAME` | *(Optional)* `adminme` (idempotently bootstrapped as `curator` superuser during `migrate` when password is set) |
| `EMPATH_BOOTSTRAP_ADMIN_EMAIL` | *(Optional)* `curator.demo@empathtune.local` |
| `EMPATH_BOOTSTRAP_ADMIN_PASSWORD` | *(Optional)* Dedicated demo password for initial Curator account bootstrap |

### Step 4 — Verify Public HTTPS Deployment
1. Trigger **Deploy latest commit** on Render and confirm `collectstatic --noinput`, `migrate`, and `gunicorn config.wsgi:application` succeed in Render logs.
2. Open https://empathtune-balili-dirkkenji-g1.onrender.com, verify Midnight Indigo CSS/JS static assets load via WhiteNoise, sign in with both the `curator` (`adminme` / `newadmin456`) and `listener` (`testme` / `newme456`) test accounts, verify custom `400`/`403`/`404`/`500` error handling, and confirm live documentation links in `README.md` and `docs/EmpathTune-Balili-DirkKenji-G1-SDD.pdf` / `docs/EmpathTune-Balili-DirkKenji-G1-SRS.pdf`.

---

## 6. Gitflow Branch Hierarchy (Preserved for Grading Inspection)

- `main` — Production release branch (frozen until explicit instructor release approval; zero direct commits).
- `develop` — Active integration and testing branch where all feature, fix, hardening, chore, and deploy branches merge via Pull Requests.
- **PD2 Feature Branches:** `feature/mood-catalog-management`, `feature/personal-song-meanings`
- **PD3 Hardening & Chore Branches:** `fix/pd2-outstanding-issues`, `hardening/validation-and-access-control`, `test/core-feature-tests`, `chore/supabase-connection-setup`, `chore/render-deployment-setup`
- **Increment 4, QA, Hardening & Documentation Branches:** `feature/audio-player-and-search`, `feature/playback-queue-and-tracking`, `feature/mood-chat-and-checkins`, `feature/sound-profile-insights`, `chore/final-qa-and-release-readiness`, `feature/db-auto-fallback-and-bootstrap-admin`, `feature/figma-ui-sync`, `feature/async-outbox-supabase-sync`, `feature/figma-frames-motion-sync`, `feature/figma-mcp-finish-ui`, `feature/dynamic-queue-retrieval`, `feature/mood-autoplay-and-search-queue`, `fix/mood-tune-autoplay`, `deploy/production-settings`, `qa/comprehensive-system-audit`, `fix/persistent-audio-on-meaning-save`, `feature/adaptive-cold-start-queue`, `docs/final-srs-and-deployment-link`
