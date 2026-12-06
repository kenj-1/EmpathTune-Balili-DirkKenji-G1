# EmpathTune — Security, Database Migration, Deployment & Playback Integrity Audit

- **Branch:** `qa/comprehensive-system-audit`
- **Audit Date:** 2026-12-07
- **Stack Verified:** Python + Full-Stack Django 5 (`config`, `accounts`, `dashboard`, `music`) + Supabase PostgreSQL (Session Pooler port `5432`) + Midnight Indigo Server-Rendered Templates + Vanilla JS (`player.js`, `mood_chat.js`, `discover.js`, `sync_status.js`)

---

## Executive Verification Summary

| Verification Gate | Command / Condition | Result |
| :--- | :--- | :--- |
| **Django System Check** | `py manage.py check` (`EMPATH_DB_MODE=local`) | **PASS** — `0` issues |
| **Migration Drift & Plan Check** | `py manage.py makemigrations --check --dry-run`, `showmigrations`, `migrate --plan` | **PASS** — `No changes detected`; clean linear graph (`accounts.0001–0002`, `music.0001–0007`) |
| **Production Deploy Check** | `py manage.py check --deploy` (`DJANGO_DEBUG=0`, strong `EMPATH_SECRET_KEY`, `RENDER_EXTERNAL_HOSTNAME` set) | **PASS** — `0` issues (`0` warnings) |
| **Static Asset Build** | `py manage.py collectstatic --noinput` (`WhiteNoise`, `staticfiles/` cleaned afterward) | **PASS** — `133` static files copied & post-processed |
| **Automated Regression Suite** | `py manage.py test` (`EMPATH_DB_MODE=local`, `db.sqlite3` cleaned afterward) | **PASS** — **`79/79` tests passing in `70.841s` (`100%`)** (`53` `music`, `21` `config`, `3` `dashboard`, `2` `accounts`) |

---

## 1. Secure Database Migration & Handling Diagnostics

- **Migration Graph & Constraints:** Verified zero model drift (`No changes detected`), clean migration plan across `accounts` (`0001_initial`, `0002_alter_user_bio_alter_user_email_and_more`) and `music` (`0001_initial` through `0007_syncoutbox`), reversible 6-mood seed migration (`0002_seed_core_moods`), and zero mutations to hosted Supabase roles, grants, or production rows.
- **PostgreSQL Connection & Session Timeout Hardening ([`config/database.py`](../config/database.py)):**
  - `EMPATH_DB_MODE=postgres` (used on Render production) strictly enforces Supabase PostgreSQL on Session Pooler port `5432`, rejects Transaction Pooler port `6543` with `ImproperlyConfigured`, enforces `sslmode="require"` and `CONN_HEALTH_CHECKS=True`, and rejects missing or placeholder credentials without echoing secret values.
  - Default `EMPATH_DB_MODE=auto` probes Supabase PostgreSQL (`5432`) first and falls back to local SQLite only when unreachable/unconfigured (preserving `feature/db-auto-fallback-and-bootstrap-admin`).
  - **Hardening Added (`DB-01`):** Configured PostgreSQL session timeouts in `OPTIONS["options"]`: `-c statement_timeout=30000 -c lock_timeout=10000 -c idle_in_transaction_session_timeout=60000` alongside `connect_timeout=15`.
- **Isolated Local SQLite Mode (`EMPATH_DB_MODE=local`):** Verified `PRAGMA foreign_keys = ON` (`1`), exclusive `OutboxDatabaseRouter` isolation for `SyncOutbox` on `local_fallback`, and zero untracked `db.sqlite3` files left in the workspace.

---

## 2. Endpoint Diagnostics (400 / 404 / 405 / 500 Sweep)

- Swept all routes in [`config/urls.py`](../config/urls.py), [`accounts/urls.py`](../accounts/urls.py), [`dashboard/urls.py`](../dashboard/urls.py), and [`music/urls.py`](../music/urls.py) under both `DEBUG=True` and `DEBUG=False` (`ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1']`) using `Client(raise_request_exception=False)`:
  - Malformed JSON, invalid UTF-8 bytes, non-object JSON, empty POST bodies, wrong field types, `"Infinity"`/`"NaN"` floats, NUL bytes (`\x00`), non-existent IDs (`999999`), and 64-bit integer overflow IDs (`999999999999999999999999999999`) return clean `400` or `404` responses—zero unhandled `500` tracebacks.
  - Disallowed HTTP methods (`GET` on POST-only APIs, `POST`/`DELETE` on GET-only views, `PUT`/`DELETE` on form views) return clean `405 Method Not Allowed`.
  - Custom Midnight Indigo error templates (`templates/400.html`, `403.html`, `404.html`, `500.html`) render cleanly under `DEBUG=False`, including standalone zero-context rendering for `400.html` (`DisallowedHost`) and `500.html`.

---

## 3. Basic & Advanced Cybersecurity Hardening

| Security Domain | Audit Findings & Hardening Applied | Verification |
| :--- | :--- | :--- |
| **SQL Injection (SQLi) & ORM Safety** | Zero `.raw()`, `.extra()`, `RawSQL`, dynamic `order_by()`, or `**kwargs` unpacking from request input into `.filter()`. Only `cursor.execute()` is constant `SELECT 1` health probe in `outbox_sync.py`. | Automated SQLi payload tests + static `.py` scan in `music/tests.py` (`PASS`). |
| **IDOR & Broken Access Control** | All personal queries (`SongFeeling`, `ListeningEvent`, `SoundProfileInsightsView`, `ListeningHistoryListView`, `retrieve_dynamic_queue`, `recommend_tracks_for_user`) strictly scope to `request.user`. Cross-user delete/read attempts return `404` and never leak personal queue boosts. Bidirectional RBAC blocks `listener` ↔ `curator` (`403` JSON / `302` HTML with error alert). | Verified with `Client(enforce_csrf_checks=True)` across `listener_a`, `listener_b`, and `curator` (`PASS`). |
| **Mass Assignment & Tampering** | Profile, Quick-Feeling, ListeningEvent, and External Track Import endpoints ignore injected `user_id`, `listener_id`, `created_by`, `role`, `is_staff`, `is_superuser`, and `id` keys, and clamp `listened_seconds` (`0..3600`) and iTunes `duration_seconds` (`1..30`). | Automated tampering tests in `music/tests.py` (`PASS`). |
| **CSRF Protection** | `CsrfViewMiddleware` enabled; zero `@csrf_exempt` decorators; 100% of mutating `fetch()` calls in `static/js/*.js` and `templates/base.html` send `X-CSRFToken`. | `Client(enforce_csrf_checks=True)` + Node VM header check (`PASS`). |
| **Stored & Reflected XSS** | Zero `|safe`, `mark_safe`, `{% autoescape off %}`, or unsafe JS `innerHTML` on JSON data (only same-origin server-escaped PJAX `#empath-main` swap in `player.js`). User-authored notes, titles, queries, and prompts are auto-escaped. | `<script>` / `onerror=` payload tests across HTML views & JSON APIs (`PASS`). |
| **SSRF & URL Scheme Defense (`SEC-01`)** | **New [`music/validators.py`](../music/validators.py)** (`validate_public_http_url`) wired into `Track.clean()`, `Track._validated_http_url()`, `TrackForm`, `import_external_track`, and `itunes.py` `_clean_http_url()`. Rejects `javascript:`, `data:`, `file:`, `ftp:`, `localhost`, `*.localhost`, `*.local`, `*.internal`, `127.0.0.1`, `169.254.169.254`, `10.*`, `172.16–31.*`, `192.168.*`, `::1`, and decimal/hex IPv4 obfuscation (`2130706433`, `0x7f000001`). All external `target="_blank"` anchors enforce `rel="noopener noreferrer"`. | Automated SSRF matrix tests across forms, models, import API, and iTunes normalizer (`PASS`). |
| **Secret Hygiene** | `.gitignore` excludes `.env`, `db.sqlite3`, `*.sqlite3`, and `staticfiles/`; `.env.example` holds only safe placeholders; zero hardcoded credentials or secret leaks in error pages or logs. | Automated repository hygiene scan in `config/tests.py` (`PASS`). |

---

## 4. Deployment Foundation Readiness

- Verified [`config/settings.py`](../config/settings.py), [`config/wsgi.py`](../config/wsgi.py), [`config/asgi.py`](../config/asgi.py), [`requirements.txt`](../requirements.txt), and [`.env.example`](../.env.example):
  - `DEBUG` defaults safely to `False` when `DJANGO_DEBUG` is `"0"` or unset; `resolve_secret_key` raises `ImproperlyConfigured` if `DEBUG=False` and `EMPATH_SECRET_KEY` is missing or a dev placeholder.
  - `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` automatically register `RENDER_EXTERNAL_HOSTNAME` (`https://<RENDER_EXTERNAL_HOSTNAME>`).
  - `SecurityMiddleware` -> `WhiteNoiseMiddleware` (`CompressedStaticFilesStorage`, `STATIC_ROOT = BASE_DIR / "staticfiles"`), `WSGI_APPLICATION`, `ASGI_APPLICATION`, `X_FRAME_OPTIONS = "DENY"`, `SECURE_CONTENT_TYPE_NOSNIFF = True`, `SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`, `CSRF_COOKIE_SAMESITE = "Lax"`, `SECURE_HSTS_SECONDS = 31536000` (with subdomains & preload when `DEBUG=False`), and `SECURE_SSL_REDIRECT` (auto-enabled on Render HTTPS when `DEBUG=False`; disabled on local HTTP unless `DJANGO_SECURE_SSL_REDIRECT=1` to avoid local `301` loops).

---

## 5. Playback, Queueing & Sync/Async Integrity

- **Single Coordinated `<audio id="empath-audio">` Controller (`static/js/player.js`):** Monotonic `selectionId`, `refillRequestSeq`, `moodPillRequestSeq`, `checkInSaveSeq`, and `requestSeq` (`mood_chat.js`) prevent overlapping playback or stale async responses from overwriting newer user selections.
- **Duration & Honest Fallback Safety:** Duration/seek controls unlock strictly on `loadedmetadata`; missing/broken `preview_url` or unattributed iTunes clips render `"Preview unavailable"` and never substitute fake/demo audio.
- **Queue & English/Taglish Mood Engine:** Personal `SongFeeling` matches (`+100`) outrank catalog `MoodTag` matches (`+35`), behavioral completions/replays boost rank (`+12`), early skips penalize rank (`-40`), English & Taglish negated moods are excluded, manual `+ Queue` / `Play Next` items remain pinned ahead of auto-queued tracks, and duplicates/same-artist streaks (`<= 2` consecutive) are prevented.
- **Actual-Listening Clock & 10s Gentle Check-In:** `tickActualListeningClock()` accumulates time only when `!audio.paused && !audio.ended && !audio.seeking && !isScrubbing`, preventing seek-bar scrubbing from falsely triggering `meaningful_listen` or `#gentle-check-in`, and never pauses active audio.
