# AGENTS.md — EmpathTune Engineering & Gitflow Operating Rules

This repository (`EmpathTune-Balili-DirkKenji-G1`) follows strict full-stack Django engineering, security, and Gitflow standards across **Project Development 1 (PD1)**, **Project Development 2 (PD2)**, and **Project Development 3 (PD3 — Hardening of Core Features)**. Every coding agent or developer working in this workspace **must** follow the rules below.

---

## 1. Mandatory Pre-Task & Post-Task Workflow (Persistent Project Memory)

1. **Read Context First:** Before modifying any code, configuration, or documentation, read:
   - [`docs/project-context.md`](docs/project-context.md) — System architecture, data models, role-based access rules, and vertical slice specifications.
   - [`docs/ai-work-log.md`](docs/ai-work-log.md) — Append-only chronological ledger of all completed, active, and planned milestones.
2. **Inspect Repository State:** Check `git status`, `git branch -a`, and `git log --oneline -n 10` before starting work to verify the active branch and commit state.
3. **Append-Only Ledger Updates:**
   - Never delete or overwrite historical entries in `docs/ai-work-log.md`.
   - Record every task transition (`Planned` -> `In progress` -> `Complete`) with exact commit hashes, modified file lists, database migrations, and Pull Request references.

---

## 2. Technology Stack & Architecture Constraints

- **Required Stack:** **Python**, **Django** (`Django ORM` + `Django Forms` + `Django Templates`), **PostgreSQL** via **Supabase Session Pooler on port `5432`**, and **Tailwind CSS** in server-rendered Django templates.
  - Do **not** replace server-rendered Django Templates with a separate SPA framework.
  - Keep styling within server-rendered Django templates (Tailwind CSS / Midnight Indigo dark theme in `templates/base.html`).
- **Database (`EMPATH_DB_MODE` Switch):**
  - Default mode (`EMPATH_DB_MODE=postgres`, or unset) connects to **Supabase PostgreSQL** via `psycopg` on **Session Pooler port `5432`** with `sslmode="require"` and `CONN_HEALTH_CHECKS=True` configured through environment variables in `config/database.py` and `config/settings.py`.
  - Optional offline fallback (`EMPATH_DB_MODE=local`) switches to local SQLite solely for offline workstation checks, migrations, and automated tests when Supabase is unreachable.
  - **Never stage, commit, or leave `db.sqlite3` untracked** in the repository, and verify all schema and data migrations apply cleanly via `python manage.py migrate`.

---

## 3. Security, Integrity & Secret Hygiene

1. **Zero `.env` Exposure:** Never read, inspect, print, log, or stage `.env`, database passwords, or `SECRET_KEY` values in terminal output, code comments, or documentation.
2. **Clean Tracking:** Ensure `.gitignore` excludes `.env`, `venv/`, `.venv/`, `__pycache__/`, `*.sqlite3`, `db.sqlite3`, and `staticfiles/`. Keep `requirements.txt` accurate and minimal.
3. **Access Control & Ownership Enforcement:**
   - Unauthenticated users must be redirected to `login` (`@login_required` / `LoginRequiredMixin`).
   - Role boundaries (`listener` vs `curator`) must be enforced on the server side (`CuratorRequiredMixin`, `ListenerRequiredMixin`, and role checks in views) with clear `messages.error` feedback on unauthorized URL access attempts.
   - Personal user records (`ProfileUpdateView`, `SongFeeling` CRUD) must strictly scope queries and mutations to `request.user` so URL/ID tampering cannot view, edit, or delete another user's data.
4. **PD3 Hardening Standards:**
   - Enforce field-level validators, explicit `on_delete` policies, `related_name` attributes, and database constraints in `accounts/models.py` and `music/models.py`.
   - Validate external `preview_url` values strictly to `http`/`https` schemes and render all external links with `target="_blank" rel="noopener noreferrer"`.
   - Wrap multi-step writes (parent + `ManyToManyField` `save_m2m()`) in `transaction.atomic()`, use `get_object_or_404` for single-record lookups, and prevent N+1 queries with `select_related` / `prefetch_related`.

---

## 4. Strict Gitflow, Active Branch Policy & Manual Commit Discipline

1. **Active Branch Hierarchy & Freeze Policy:**
   - **`main` is frozen:** Production/release branch containing only stable, verified increments. **Never commit directly to `main`, and DO NOT open or merge any Pull Request into `main` until the instructor explicitly approves release.**
   - **`develop` is our active integration and testing branch:** All upcoming fixes, test cases, hardening, and adjustments must branch from `develop` and merge back into `develop` via Pull Requests.
   - PD2 Feature Branches (merged into `develop` and preserved):
     - `feature/mood-catalog-management` (Curator `MoodTag` + `Track` catalog management)
     - `feature/personal-song-meanings` (Listener discovery + personal `SongFeeling` CRUD)
   - PD3 Hardening & Chore Branches (branched from `develop` and merged back via PR):
     - `fix/<issue-name>` (e.g., `fix/pd2-outstanding-issues`)
     - `hardening/<area>` (validation, security, error handling, and UX resilience)
     - `test/<scope>` (automated regression, access control, and edge-case test suites)
     - `chore/<setup>` (e.g., `chore/supabase-connection-setup`, `chore/render-deployment-setup`)
   - **Never delete merged branches** (local or remote on GitHub); they are required for grading inspection.
2. **PD3 Zero New Features Rule:**
   - During **PD3 (Hardening of Core Features)**, **DO NOT add new features**, new user roles, or unrequested pages (e.g., full-length audio streaming remains intentionally deferred).
   - Limit all changes strictly to resolving PD2 outstanding issues and hardening existing **PD1 Standard Features** (Registration, Login/Logout, Role Dashboards, self-only Profile) and **PD2 Core Features** (Curator `MoodTag`/`Track` CRUD + Listener Discovery & `SongFeeling` CRUD).
3. **Manual Git Operations & Explicit Staging Discipline:**
   - **Coding agents must NOT run `git add`, `git commit`, or `git push`.** Leave all Git staging, committing, and pushing to the developer manually so commit authorship stays clean.
   - Always summarize all modified/created files at the end of a task so the developer can stage explicit file paths (`git add <path1> <path2>`) rather than running blind `git add .` or `git add -A`, using clear conventional commit messages (`feat: ...`, `fix: ...`, `hardening: ...`, `chore: ...`, `docs: ...`, `test: ...`).
4. **Preserve PD1 & PD2 Features:**
   - All Increment 1 (PD1) Account Features and Increment 2 (PD2) Core Features must remain intact and functional across all PD3 branches.
