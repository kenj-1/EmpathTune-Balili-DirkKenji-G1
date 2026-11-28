# Project Development 3 (PD3) — Hardening Evidence & Report Notes

> **Usage:** Copy these verified sections directly into `PD3-Hardening-Report-Template.docx`, insert your final PR #5 / Release PR URLs and test account passwords if required, and export the final report PDF. All items below reflect **PD3 Hardening of Core Features (Zero New Features)**.

---

## 1. Project Identification

- **Project Title:** EmpathTune — Mood-Driven Music Discovery & Personal Song Meaning Platform
- **Student Name:** Dirk Kenji Balili
- **Group / Section:** Group 1 (G1)
- **Repository:** `EmpathTune-Balili-DirkKenji-G1`
- **Technology Stack:** Full-Stack Django 5.2 (`Django ORM` + `Django Forms` + `Django Templates`), Supabase PostgreSQL (`psycopg`, SSL-enabled, with `EMPATH_DB_MODE=local` offline test switch), Bootstrap 5.3 (Midnight Indigo Theme)
- **PD3 Scope Guardrail:** Strictly zero new features, roles, or unrequested pages added. All PD1 Standard Features (Registration, Login/Logout, Role Dashboards, self-only Profile) and PD2 Core Features (Curator `MoodTag`/`Track` CRUD + Listener Discovery & `SongFeeling` CRUD) preserved and hardened.

---

## 2. PD2 Outstanding Issues Resolution & Deferral Summary

| Issue ID | PD2 Audit Item | PD3 Status | Action Taken & Rationale |
| :--- | :--- | :--- | :--- |
| **ISS-01** | External Streaming Preview Links Only | **Hardened (Streaming Deferred)** | Hardened `Track.preview_url` validation strictly to `http`/`https` schemes via `URLValidator(schemes=["http", "https"])` in `music/models.py` and `music/forms.py`, added `Track.safe_preview_url` defense-in-depth rendering, and ensured every external preview anchor renders with `target="_blank" rel="noopener noreferrer"` (`templates/music/curator_track_list.html`, `track_discover.html`, `my_feelings_list.html`, `song_feeling_form.html`). Full-length server-hosted audio streaming is **intentionally deferred** because PD3 strictly prohibits adding new features. |
| **ISS-02** | Supabase Session Pooler Environment Requirement | **Resolved** | Preserved `EMPATH_DB_MODE` in `config/settings.py` defaulting strictly to Supabase PostgreSQL (`postgres` with `sslmode="require"`), while supporting `EMPATH_DB_MODE=local` for offline workstation checks/migrations/automated tests (never committing `db.sqlite3`). Updated `.env.example` and `README.md` to clearly document `EMPATH_DB_MODE`, `DJANGO_DEBUG`, and optional `DJANGO_ALLOWED_HOSTS`. |

---

## 3. Hardening Checklist & Code Evidence

### A. Data Integrity, Field Validators, Constraints, & `on_delete` Audit
- **`accounts/models.py` (`accounts/migrations/0002_alter_user_bio_alter_user_email_and_more.py`):**
  - Enforced unique email via `email = models.EmailField("email address", unique=True, ...)` plus database-level case-insensitive `UniqueConstraint(Lower("email"), name="accounts_user_unique_lower_email")`.
  - Enforced valid `role` values (`listener`, `curator`) via `CheckConstraint(condition=Q(role__in=["listener", "curator"]), name="accounts_user_valid_role")` and `User.clean()`.
  - Added `MaxLengthValidator(300)` on `User.bio`.
- **`music/models.py` (`music/migrations/0004_alter_songfeeling_note_alter_track_artist_and_more.py`):**
  - Audited all `ForeignKey` fields for intentional `on_delete=models.CASCADE` and clear `related_name` attributes:
    - `Track.created_by` -> `AUTH_USER_MODEL`, `on_delete=models.CASCADE`, `related_name="curated_tracks"`
    - `SongFeeling.listener` -> `AUTH_USER_MODEL`, `on_delete=models.CASCADE`, `related_name="song_feelings"`
    - `SongFeeling.track` -> `Track`, `on_delete=models.CASCADE`, `related_name="feelings"`
  - Added `MinLengthValidator(1)` on `Track.title` and `Track.artist`, database `CheckConstraint` `music_track_non_empty_title_artist`, strict `URLValidator(schemes=["http", "https"])` on `Track.preview_url`, defense-in-depth `Track.safe_preview_url`, and `MaxLengthValidator(240)` on `SongFeeling.note`.
  - Preserved `UniqueConstraint(fields=["listener", "track"], name="unique_listener_track_feeling")` on `SongFeeling`.

### B. Atomic Transactions, Safe Lookups, & Query Optimization
- **`music/views.py`:**
  - Wrapped parent + `ManyToManyField` (`save_m2m()`) writes in `TrackCreateView.form_valid()`, `TrackUpdateView.form_valid()`, and `SongFeelingUpsertView.post()`, plus cascade deletes in `TrackDeleteView.form_valid()` and `SongFeelingDeleteView.form_valid()`, inside `with transaction.atomic():`.
  - Enforced `get_object_or_404` on single-record lookups in `TrackUpdateView.get_object()`, `TrackDeleteView.get_object()`, `SongFeelingUpsertView.get_track()`, and `SongFeelingDeleteView.get_object()` so invalid or unauthorized IDs return `404` instead of `500`.
  - Standardized eager loading: `.select_related("created_by").prefetch_related("moods")` in `TrackListView`, `TrackDiscoverView`, `TrackUpdateView`, `TrackDeleteView`, and `SongFeelingUpsertView.get_track()`; `.select_related("track", "listener").prefetch_related("moods", "track__moods")` in `MySongFeelingsListView`, `SongFeelingDeleteView`, and `TrackDiscoverView.get_context_data()`.
- **`dashboard/views.py`:**
  - Optimized `listener_dashboard` with `.select_related("track", "listener").prefetch_related("moods", "track__moods")` and `curator_dashboard` with `.select_related("created_by").prefetch_related("moods")`.
  - Added atomic `IntegrityError` handling in `ProfileUpdateView.form_valid()` and `messages.error` feedback in `ProfileUpdateView.form_invalid()`.
- **`accounts/views.py`:**
  - Wrapped `register_view` user creation in `try ... except IntegrityError:` around `with transaction.atomic():` so duplicate username/email collisions produce clear form/message errors instead of 500s.

### C. Server-Side Validation & Business Rules
- **`music/forms.py`:**
  - `TrackForm.clean()`: strips whitespace on `title`, `artist`, `album`, `genre`, and `preview_url`; rejects blank/whitespace-only `title` and `artist` server-side (never relying on HTML `required`); enforces `http`/`https` schemes on `preview_url`.
  - `SongFeelingForm.clean()`: accepts optional `listener`/`track` context, enforces stripped `note` <= 240 chars, requires >= 1 `MoodTag` or non-empty stripped `note`, caps selections at 3 `MoodTag` items, and catches duplicate `(listener, track)` attempts cleanly with a `ValidationError` instead of an `IntegrityError`.
- **`accounts/forms.py`:**
  - `UserRegistrationForm`: validates stripped non-blank `username`, case-insensitive unique `email`, `role` strictly within `User.VALID_ROLES`, and styles `password1`/`password2` with Bootstrap `form-control`.
  - `UserProfileForm`: enforces required case-insensitive unique `email` excluding self, strips profile fields, and enforces 300-char `bio` cap.
- **PRG & User Feedback:** Every Create, Update, and Delete view uses Post/Redirect/Get (PRG) on valid `POST` and emits clear `django.contrib.messages` success/error alerts; `templates/dashboard/profile.html` and `templates/registration/signup.html` render `form.non_field_errors`.

### D. Authentication, Role-Based Access Control (RBAC), & IDOR Defense
- **Authentication:** Every dashboard, profile, and music view enforces `@login_required` or `LoginRequiredMixin`, redirecting anonymous requests to `/accounts/login/`.
- **View-Level Role Checks:** `CuratorRequiredMixin` guards all `/music/curator/...` views; `ListenerRequiredMixin` guards `/music/discover/`, `/music/track/<track_id>/feeling/`, `/music/my-feelings/`, and `/music/feeling/<pk>/delete/`; `listener_dashboard` and `curator_dashboard` enforce matching role guards with `messages.error` redirects.
- **IDOR / Ownership Isolation:** `SongFeelingUpsertView`, `MySongFeelingsListView`, and `SongFeelingDeleteView` strictly scope queries and writes to `listener=request.user` (cross-user ID requests return `404`), and `ProfileUpdateView.get_object()` strictly returns `self.request.user`.

### E. CSRF, POST-Only Mutations, ORM & Template XSS Hygiene
- **CSRF Coverage:** Audited all templates — all 8 `<form method="post">` forms (`base.html` logout, `login.html`, `signup.html`, `profile.html`, `curator_track_form.html`, `curator_track_confirm_delete.html`, `song_feeling_form.html`, `song_feeling_confirm_delete.html`) include `{% csrf_token %}`; all 3 search/filter forms use read-only `method="get"`.
- **POST-Only Deletes:** `TrackDeleteView` and `SongFeelingDeleteView` restrict `http_method_names = ["get", "post", "head", "options"]`, render confirmation templates on `GET` without mutating, and delete strictly on `POST`.
- **ORM & XSS Hygiene:** Repository-wide audit confirmed 100% Django ORM usage (zero `.raw()`, `.extra()`, `cursor()`, or `execute()` calls) and zero `|safe`, `mark_safe`, `format_html`, or `{% autoescape off %}` usages on user-entered fields.

### F. `.env` Security Configuration & Custom Error Pages
- **`config/settings.py` & `.env.example`:**
  - `DEBUG` is strictly driven by `DJANGO_DEBUG` in `.env` (safe default `False` when unset; `1`/`true`/`yes`/`on` enables debug).
  - `SECRET_KEY` is read from `EMPATH_SECRET_KEY` in `.env` (never committed or exposed).
  - `ALLOWED_HOSTS` cleanly combines `127.0.0.1`, `localhost`, and optional comma-separated `DJANGO_ALLOWED_HOSTS`.
- **Custom Midnight Indigo Error Templates:**
  - `templates/404.html`: Extends `base.html`, clear 404 guidance + button back to Dashboard/Login.
  - `templates/403.html`: Extends `base.html`, clear 403 access-denied guidance + button back to Dashboard/Login.
  - `templates/500.html`: Standalone, zero-context-processor safe HTML5 + Midnight Indigo CSS with clear 500 error guidance and `<a href="/">← Back to Dashboard / Home</a>` so it renders even if templates, auth, or context processors fail.

---

## 4. Automated Test Suite Evidence (`music/tests.py`)

### Test Coverage Matrix (13 `TestCase` Methods)

| # | Test Method (`music.tests.MoodCatalogAndFeelingTests`) | Requirement Verified |
| :---: | :--- | :--- |
| 1 | `test_core_moods_seeded` | 6 canonical `MoodTag` records seeded via migration `0002` |
| 2 | `test_curator_valid_track_creation` | Valid Curator track creation persists `created_by`, M2M `moods`, `messages.success`, and PRG redirect |
| 3 | `test_curator_valid_track_update_and_post_delete` | Valid Curator track update and POST deletion persist changes with PRG redirects |
| 4 | `test_curator_invalid_track_input_rejected` | Rejects whitespace-only `title`/`artist` and non-`http`/`https` `preview_url` (`ftp://`, `javascript:`); verifies `safe_preview_url` |
| 5 | `test_listener_valid_song_feeling_creation_and_update` | Valid Listener `SongFeeling` creation and upsert update (1–3 moods, note, favorite flag, PRG + messages) |
| 6 | `test_listener_invalid_song_feeling_input_rejected` | Rejects 0 moods + blank note, >3 moods, >240-char note, and duplicate `(listener, track)` cleanly without `IntegrityError` |
| 7 | `test_login_required_redirects_anonymous_users` | Anonymous requests to all 12 protected Dashboard/Curator/Listener routes redirect (`302`) to `/accounts/login/` |
| 8 | `test_role_based_access_control_blocks_cross_role_access` | Listener blocked from all Curator routes; Curator blocked from all Listener routes (server-side redirects) |
| 9 | `test_listener_idor_blocked_for_other_users_song_feeling` | IDOR blocked: Listener A cannot view Listener B's reflection and gets `404` on `GET`/`POST` to Listener B's delete URL while Listener B's record stays intact |
| 10 | `test_post_only_delete_and_confirmation_flow` | `GET` on Track and `SongFeeling` delete URLs renders confirmation without deleting; `POST` deletes and redirects |
| 11 | `test_invalid_url_ids_return_404_without_crashing` | Non-existent `Track` and `SongFeeling` IDs (`999999`) return `404` cleanly without 500 errors |
| 12 | `test_custom_error_pages_and_csrf_protection` | Midnight Indigo `404.html`/`403.html`/standalone zero-context `500.html` render cleanly; CSRF rejects unverified `POST` with `403` |
| 13 | `test_account_model_constraints_and_profile_self_isolation` | `accounts.User` enforces unique case-insensitive email & valid `role` DB constraints; `ProfileUpdateView` isolates edits to `request.user` |

### Exact Command & Test Output

```text
> $env:EMPATH_DB_MODE="postgres"; .\.venv\Scripts\python.exe manage.py check
System check identified no issues (0 silenced).

> $env:EMPATH_DB_MODE="local"; .\.venv\Scripts\python.exe manage.py check
System check identified no issues (0 silenced).

> $env:EMPATH_DB_MODE="local"; .\.venv\Scripts\python.exe manage.py test --verbosity=2
Creating test database for alias 'default' ('file:memorydb_default?mode=memory&cache=shared')...
Found 13 test(s).
...
test_account_model_constraints_and_profile_self_isolation (music.tests.MoodCatalogAndFeelingTests.test_account_model_constraints_and_profile_self_isolation)
User model enforces unique case-insensitive email, valid roles, and self-only profile edits. ... ok
test_core_moods_seeded (music.tests.MoodCatalogAndFeelingTests.test_core_moods_seeded)
Seed migration 0002 populates EmpathTune's 6 canonical mood tags. ... ok
test_curator_invalid_track_input_rejected (music.tests.MoodCatalogAndFeelingTests.test_curator_invalid_track_input_rejected)
3. Whitespace-only title/artist and non-http(s) preview_url schemes are rejected server-side. ... ok
test_curator_valid_track_creation (music.tests.MoodCatalogAndFeelingTests.test_curator_valid_track_creation)
1. Valid Curator track creation persists created_by and MoodTag M2M relations atomically. ... ok
test_curator_valid_track_update_and_post_delete (music.tests.MoodCatalogAndFeelingTests.test_curator_valid_track_update_and_post_delete)
2. Valid Curator track update and POST-only deletion persist changes with PRG redirects. ... ok
test_custom_error_pages_and_csrf_protection (music.tests.MoodCatalogAndFeelingTests.test_custom_error_pages_and_csrf_protection)
Custom Midnight Indigo 404/403/500 pages render cleanly and CSRF blocks unverified POSTs. ... ok
test_invalid_url_ids_return_404_without_crashing (music.tests.MoodCatalogAndFeelingTests.test_invalid_url_ids_return_404_without_crashing)
10. Non-existent Track or SongFeeling IDs return 404 cleanly instead of 500. ... ok
test_listener_idor_blocked_for_other_users_song_feeling (music.tests.MoodCatalogAndFeelingTests.test_listener_idor_blocked_for_other_users_song_feeling)
8. Listener A attempting GET/POST on Listener B's SongFeeling delete URL receives 404. ... ok
test_listener_invalid_song_feeling_input_rejected (music.tests.MoodCatalogAndFeelingTests.test_listener_invalid_song_feeling_input_rejected)
5. SongFeelingForm rejects empty input, >3 moods, >240-char note, and duplicate (listener, track). ... ok
test_listener_valid_song_feeling_creation_and_update (music.tests.MoodCatalogAndFeelingTests.test_listener_valid_song_feeling_creation_and_update)
4. Valid Listener SongFeeling creation and update persist 1-3 moods, note, and favorite flag. ... ok
test_login_required_redirects_anonymous_users (music.tests.MoodCatalogAndFeelingTests.test_login_required_redirects_anonymous_users)
6. Anonymous requests to Curator, Listener, and Dashboard routes redirect to /accounts/login/. ... ok
test_post_only_delete_and_confirmation_flow (music.tests.MoodCatalogAndFeelingTests.test_post_only_delete_and_confirmation_flow)
9. GET on delete URLs renders confirmation without deleting; POST deletes and redirects. ... ok
test_role_based_access_control_blocks_cross_role_access (music.tests.MoodCatalogAndFeelingTests.test_role_based_access_control_blocks_cross_role_access)
7. Listeners are blocked from Curator routes and Curators are blocked from Listener routes. ... ok

----------------------------------------------------------------------
Ran 13 tests in 21.249s

OK
Destroying test database for alias 'default' ('file:memorydb_default?mode=memory&cache=shared')...
```

---

## 5. Gitflow Branches, Commits, & Pull Requests (All Preserved on Origin)

| PR # | Source Branch | Target Branch | Scope / Summary | Status / Commit |
| :--- | :--- | :--- | :--- | :--- |
| **PR #1** | `feature/mood-catalog-management` | `develop` | PD2 Feature 1: Curator `MoodTag` & `Track` CRUD + Live Curator Dashboard | Merged (`06eee5c`) |
| **PR #2** | `feature/personal-song-meanings` | `develop` | PD2 Feature 2: Listener Discovery, `SongFeeling` CRUD, Ownership Isolation | Merged (`1812ae3`) |
| **PR #3** | `fix/pd2-outstanding-issues` | `develop` | PD3 Branch 1: `ISS-01`/`ISS-02`, `AGENTS.md`, Model Constraints/Validators, `transaction.atomic()`, `get_object_or_404`, Query Optimization | Merged (`5cd7f2e` / `1e091bb`) |
| **PR #4** | `hardening/validation-and-access-control` | `develop` | PD3 Branch 2: Server-Side Validation, Role/IDOR Guards, CSRF/XSS/ORM Audit, `.env` `DEBUG`/`ALLOWED_HOSTS`, Custom `403`/`404`/`500` Pages | Merged (`108f011` / `865b420`, `f89660a`, `02fb27a`) |
| **PR #5** | `test/core-feature-tests` | `develop` | PD3 Branch 3: 13 Automated Core Feature `TestCase` Tests (`music/tests.py`), `README.md`, & `docs/PD3_HARDENING_NOTES.md` | Ready to Open / Merge |
| **Release PR** | `develop` | `main` | Release Increment 3 (PD3): Hardened Core Features, Automated Test Suite, & Final PD3 Report | Pending after PR #5 |

---

## 6. Test Accounts for Grading Verification

> Fill in your verified test passwords in the final Word/PDF submission (keep real production credentials out of Git).

| Role | Username | Password | Primary Routes & Hardening Checks to Verify |
| :--- | :--- | :--- | :--- |
| **Curator / Admin** | `adminme` | *(Enter verified test password in report)* | `/dashboard/curator/`, `/music/curator/tracks/`, `/music/curator/tracks/new/`, `/music/curator/tracks/<id>/edit/`, `/music/curator/tracks/<id>/delete/`, blocked from `/music/discover/` & `/music/my-feelings/` |
| **Listener** | `testme` | *(Enter verified test password in report)* | `/dashboard/listener/`, `/music/discover/`, `/music/track/<id>/feeling/`, `/music/my-feelings/`, `/music/feeling/<id>/delete/`, `/profile/`, blocked from `/music/curator/tracks/` & cross-user `SongFeeling` IDs (`404`) |
