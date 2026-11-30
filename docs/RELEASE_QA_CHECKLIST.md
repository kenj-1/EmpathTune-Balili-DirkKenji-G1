# EmpathTune — Release QA Checklist & Live Demo Walkthrough (WBS 1.6)

- **Repository:** `EmpathTune-Balili-DirkKenji-G1`
- **Developer:** Dirk Kenji Balili (Group 1)
- **Active Integration Branch:** `develop` (`main` remains **frozen** until explicit instructor release approval)
- **QA & Release Readiness Branch:** `chore/final-qa-and-release-readiness`

---

## 1. Architecture & Stack Verification Summary

| Layer | Locked-In Implementation | Verification Status |
| :--- | :--- | :--- |
| **Backend Framework** | Python 3 + Full-Stack **Django 5** (`Django ORM`, `Django Forms`, `Django Views`, `Django Auth`) | Verified (`0` raw SQL queries; `py manage.py check` passes with `0` issues) |
| **Frontend Rendering** | Server-Rendered **Django Templates** + progressive vanilla JS (`player.js`, `mood_chat.js`) in **Midnight Indigo** (`#101522` base, `#182034` cards/bars, `#6366f1` indigo accents) | Verified (no separate SPA framework; custom `403.html`, `404.html`, `500.html`) |
| **Primary Database** | **Supabase PostgreSQL** via `psycopg` on **Session Pooler port `5432`** (`EMPATH_DB_MODE=postgres` strict default, `CONN_HEALTH_CHECKS=True`, `sslmode="require"`, `connect_timeout=15`, port `6543` rejected) | Verified (`config/database.py` + `config/tests.py`) |
| **Offline Test Fallback** | `EMPATH_DB_MODE=local` switches strictly to ephemeral SQLite for offline `manage.py test` runs (cleaned up immediately; `db.sqlite3` never tracked) | Verified (`45/45` automated tests passing) |
| **Mood NLP & Recommender** | 100% deterministic pure Python (`music/services/mood_nlp.py`, `music/services/recommender.py`) with English & Taglish support | Verified (zero PyTorch/Transformers/neural model dependencies) |
| **Production Hosting** | **Render** Web Service via **Gunicorn** (`gunicorn config.wsgi:application`) + **WhiteNoise** (`CompressedStaticFilesStorage`, auto `RENDER_EXTERNAL_HOSTNAME` CSRF/Host config) | Verified (`collectstatic` copies & post-processes `130` static files cleanly) |

---

## 2. Complete Feature Matrix (PD1–PD3 + Phases 1–5)

| Milestone | Feature / Vertical Slice | Primary Routes | Models | Access & Security Guards |
| :--- | :--- | :--- | :--- | :--- |
| **PD1** | Registration, Login/Logout, Role Router & Self-Only Profile | `/accounts/signup/`, `/accounts/login/`, `/accounts/logout/`, `/`, `/profile/` | `accounts.User` (`role`: `listener` \| `curator`, case-insensitive unique `email`) | `@login_required`, `LoginRequiredMixin`, `ProfileUpdateView.get_object() -> request.user`, CSRF |
| **PD2 (Feature 1)** | Curator Mood Taxonomy & Track Catalog CRUD | `/dashboard/curator/`, `/music/curator/tracks/`, `.../new/`, `.../<pk>/edit/`, `.../<pk>/delete/` | `MoodTag` (6 core moods), `Track` | `CuratorRequiredMixin`, `transaction.atomic()`, POST-only deletes, `http`/`https` `URLValidator` |
| **PD2 (Feature 2)** | Listener Discovery & Personal Song Meanings CRUD | `/dashboard/listener/`, `/music/discover/`, `/music/track/<id>/feeling/`, `/music/my-feelings/`, `/music/feeling/<pk>/delete/` | `SongFeeling` (`unique_listener_track_feeling`, `note <= 240`, `1–3` moods) | `ListenerRequiredMixin`, `listener=request.user` IDOR `404` isolation, `transaction.atomic()` |
| **PD3** | Core Hardening, Custom Error Pages, Supabase Pooler & Render Setup | Custom `403` / `404` / `500` handlers | DB `CheckConstraint`s & `UniqueConstraint`s across `accounts` & `music` | `get_object_or_404`, `select_related` / `prefetch_related`, fail-fast `EMPATH_DB_*` checks |
| **Phase 1** | Live Apple Music / iTunes 30s Preview Search & Persistent 3-Zone Player | `GET /music/api/search/`, `POST /music/api/tracks/import/` | `Track` (`artwork_url`, `duration_seconds`, `source_provider`, `external_id`, `store_url`) | `@login_required`, `@require_GET` / `@require_POST`, mandatory `store_url` attribution, zero demo-audio substitution |
| **Phase 2** | User-Managed `Up Next` Queue & Listening Behavior Tracker | `POST /music/api/listening-events/` | `ListeningEvent` (`play_start`, `meaningful_listen`, `completion`, `early_skip`, `replay`) | `@login_required`, `@require_POST`, `get_object_or_404(Track)`, clamped `0..3600s`, explicit user-only queueing |
| **Phase 3** | 10s Gentle Check-Ins & English/Taglish Personal-Meaning Mood Chat | `GET /music/api/tracks/<id>/check-in-status/`, `POST /music/api/tracks/<id>/quick-feeling/`, `POST /music/api/mood-chat/` | `SongFeeling` + `Track` + `ListeningEvent` | `@login_required`, `_has_listener_privileges` (`403` for Curators), `actualListenedSeconds >= 10`, 2m global & 10m snooze cooldowns |
| **Phase 4** | Personal Sound Profile Insights, Paginated History & Favorite Toggle | `/music/insights/`, `/music/history/`, `POST /music/api/tracks/<id>/toggle-favorite/` | `SongFeeling`, `ListeningEvent`, `MoodTag` | `ListenerRequiredMixin`, `_has_listener_privileges`, `paginate_by = 20`, zero-division cold-start guards |
| **Phase 5** | End-to-End QA, Cross-Role Security Audit & Release Readiness | Full lifecycle & security verification across all routes | All models (`0` pending migrations) | `45` automated tests (`music`, `dashboard`, `config`) + external link `rel="noopener noreferrer"` audit |

---

## 3. Step-by-Step Live Demo Walkthrough

### Part A — Curator Role Walkthrough (`role="curator"`)
1. **Sign In & Curator Console:**
   - Log in with a Curator account -> automatically routed via `/` to `/dashboard/curator/`.
   - Point out live PostgreSQL metrics (**Total Curated Tracks**, **Core Mood Tags: 6**, **Registered Listeners**) and recent catalog entries.
2. **Curator Catalog CRUD (`/music/curator/tracks/`):**
   - Click **+ Add New Track** (`/music/curator/tracks/new/`), enter title, artist, optional valid `https://` preview URL, and 1–2 mood tags (`Calm`, `Focused`), and submit -> verify `messages.success` alert and table row.
   - Click **▶ Play Preview** to demonstrate in-app bottom bar playback without leaving the catalog page.
   - Edit the track's metadata and show the POST-only delete confirmation page (`/music/curator/tracks/<pk>/delete/`).
3. **Role-Boundary Enforcement Check:**
   - While logged in as a Curator, visit `/music/insights/` or `/music/discover/` in the address bar -> verify EmpathTune blocks access, flashes an error alert, and redirects back to `/dashboard/curator/`.

### Part B — Listener Role Walkthrough (`role="listener"`)
1. **Listener Workspace (`/dashboard/listener/`):**
   - Log in with a Listener account -> routed to `/dashboard/listener/` showing **How are you feeling?** Mood Chat, live metrics (**Saved Song Meanings**, **Favorite Tracks**, **Meaningful Listens**, **Available Catalog Tracks**), mood context pills, recent meanings, and recent listening activity.
2. **Live Apple Music / iTunes Search & 3-Zone Audio Player (`/music/discover/`):**
   - Open **Discover** -> type `"Laufey"` or click a quick-search chip (`Taylor Swift`, `The Weeknd`, `Laufey`, `Cup of Joe`).
   - Point out equal-height cards, clean ellipsis truncation, `"Preview provided by Apple Music / iTunes"` attribution, and `Apple Music ↗` external store link (`target="_blank" rel="noopener noreferrer"`).
   - Click **▶ Play** on a search result -> show the 3-zone Midnight Indigo player bar (`0:00` — Seek — `0:30`, Play/Pause, Replay, Mute/Volume).
3. **User-Managed `Up Next` Queue Drawer:**
   - Click **+ Queue** on 2 tracks (auto-imports searched metadata atomically into `Track` without duplicates) -> click **☰ Up Next** in the bottom right of the player bar to show reordering (`↑`/`↓`), removal (`×`), **Autoplay queued tracks**, and **Gentle check-ins** toggles.
4. **10-Second Non-Intrusive Gentle Check-In (`#gentle-check-in`):**
   - Let an unanswered catalog/imported track play actively for **10 seconds** (note that scrubbing the seek bar does not rush the clock).
   - Point out `#gentle-check-in` appearing smoothly above the player bar **without pausing playback**: *"How does this song make you feel?"*
   - Select `◌ Calm` + type a short personal note (e.g., `"Comforting rainy night commute"`) -> click **Save** -> card closes with `"Personal meaning saved ✓"` and will never auto-prompt that track again.
5. **Conversational English / Taglish Mood Chat:**
   - In the **"How are you feeling?"** card, first submit `"play something"` -> show the gentle low-confidence clarification prompt and quick vibe choices.
   - Next, submit `"I'm sad, but I don't want anything too depressing. I want something comforting"` (or Taglish `"Pagod na ako pero ayoko ng malungkot"`).
   - Point out the **Interpretation Summary Pills** (`Detected mood: Sad / hurt`, `Desired experience: Calm`, `Avoided: Sad / hurt`, `Confidence`), verify sad tracks are excluded, and point out the listener's own personal-meaning track ranked **#1** with `"Matches your personal 'Calm' meaning"`.
   - Click **☰ Load All into Queue** to load playable recommendations into `window.EmpathPlayer`, then click **Yes** on *"Did this queue match what you wanted?"*.
6. **Personal Journal, Favorites Filter & Sound Profile Insights:**
   - Open **My Meanings** (`/music/my-feelings/`) -> click **☆ Favorite** (`POST /music/api/tracks/<id>/toggle-favorite/`) to flip to **★ Favorited** live, then click the **★ Favorites** filter pill (`?favorites=1`).
   - Open **Sound Profile** (`/music/insights/`) -> show the 5 KPI cards, pure-CSS **Mood Meaning Distribution** bars across all 6 core moods, and **Top Resonated Tracks**.
   - Open **History** (`/music/history/`) -> show tracked `Play Started`, `Meaningful Listen`, and `Completed Preview` events and filter by `?event=completion`.

---

## 4. Pre-Release Gitflow, Security & Hygiene Checklist

- [x] **`main` Branch Freeze Honored:** Zero direct commits to `main`; no Pull Request opened or merged into `main` pending explicit instructor approval.
- [x] **`develop` Integration & Preserved Branches:** All feature, fix, hardening, test, and chore branches (`feature/mood-catalog-management`, `feature/personal-song-meanings`, `fix/pd2-outstanding-issues`, `hardening/validation-and-access-control`, `test/core-feature-tests`, `chore/supabase-connection-setup`, `chore/render-deployment-setup`, `feature/audio-player-and-search`, `feature/playback-queue-and-tracking`, `feature/mood-chat-and-checkins`, `feature/sound-profile-insights`, `chore/final-qa-and-release-readiness`) remain preserved for grading inspection.
- [x] **Secret & Artifact Hygiene (`.gitignore`):** `.env`, `db.sqlite3`, `*.sqlite3`, `staticfiles/`, `venv/`, `.venv/`, and `__pycache__/` are gitignored and verified absent from tracked/untracked workspace files.
- [x] **Authentication, RBAC & IDOR Isolation:** Every view and JSON API enforces `@login_required` / `LoginRequiredMixin`, POST-only mutations (`@require_POST`), Curator vs Listener role checks (`CuratorRequiredMixin`, `ListenerRequiredMixin`, `_has_listener_privileges`), `get_object_or_404`, and strict `listener=request.user` scoping.
- [x] **External Link & Provider Capability Compliance:** Every external `store_url` renders `target="_blank" rel="noopener noreferrer"` alongside `"Preview provided by Apple Music / iTunes"`; queues are never autonomously seeded from unimported iTunes API calls; blank `preview_url` tracks display `"Preview unavailable"` and never substitute demo audio.
- [x] **System Check, Migrations & Automated Test Suite:** `py manage.py check` (`0` issues), `py manage.py makemigrations --check --dry-run` (`No changes detected`), `py manage.py collectstatic --noinput` (`130` files), and `py manage.py test` (**`45/45` tests passing**).
