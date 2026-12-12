# YahBah — Autonomous Job Application System

Give it a job URL; it fills out the application form, waits for you to review the filled answers, submits it once you approve, and records artifacts, job metadata, and logs. It also watches Gmail for verification codes and post-submission status emails (confirmations, rejections, interview requests) and links them back to the application.

Everything runs locally: local Ollama models, a local Chrome driven by [browser-use](https://github.com/browser-use/browser-use) (pinned in `pyproject.toml`), Postgres, and Temporal. The agentic revamp is in place on branch `browser-use`; the first batch of safety hardening from the 2026-10-18 audit (review gate, duplicate protection, guarded submit) is implemented and tested offline. A live run has reached the discover stage (it exposed a bot-wall misclassification, since fixed), but no application has yet been submitted against a live site. The wiki's [changelog](docs/wiki/changelog.md) records what changed and why.

## Architecture

```
 Next.js frontend ──► FastAPI API ──► Temporal ──► Worker
   (frontend/)      (yahbah.api)     (workflow)    (yahbah.worker)
                                                     │
              ┌──────────────────────┬───────────────┼─────────────────┐
              ▼                      ▼               ▼                 ▼
      Browser activities       LLM activities   DB activities    Gmail pollers
      (yahbah.agent,           (yahbah.llm,     (Postgres via    (status + job
       browser-use/Chrome)      Ollama)          SQLAlchemy)      alerts)
```

`POST /jobs` starts an `ApplicationWorkflow` (`src/yahbah/workflows/application.py`) that moves through these stages:

```
QUEUED → DISCOVER → MAP_FORM → EXTRACT_METADATA → CHECK_DUPLICATE
  → MAP_ANSWERS → GENERATE_COVER_LETTER → FILL → (REVIEW → FILL → SUBMIT) → DONE
```

Each stage is a Temporal activity with its own retries and timeouts. DISCOVER ends a run early, from page evidence in code, when the page is a dead end (`blocked` by bot protection, `job_closed`, `captcha`, `login_wall`); a model's opinion of the page never decides that. A page that blocks the headless browser is first tried through the job board's own form (Greenhouse), then once in a visible Chrome window if `browser_headed_fallback` is on, else the run ends `blocked`. What happens after FILL depends on the runtime setting `submission_mode`, which each run records when it is created:
- `review` (the default, and what a missing or invalid value means): the run saves the filled form's evidence and waits as `AWAITING_REVIEW` for up to `review_window_hours` (default 48). You approve or reject it in the dashboard (`/review`) or through the API. An approval re-fills exactly the approved answers and submits; a rejection or an expired window submits nothing.
- `testing`: the run stops after FILL and never submits.

A run that may have been submitted but could not be verified ends `SUBMIT_UNCERTAIN`: it is never retried automatically and blocks applying to that job again until you resolve it in the dashboard.

Design rule: **code first, models as fallbacks**. Each browser stage tries deterministic code, then one structured model call, then an agent loop, and verifies the result in code at each tier. Agents are never given a submit tool; submission is gated code (`src/yahbah/agent/submit.py`). Board-specific logic lives in `src/yahbah/agent/boards.py`.

Answers rest on **facts**. Every application question is answered by a two-pass engine (`src/yahbah/llm/answers.py`): one model call interprets the form and picks the facts that might answer each question, a second writes the answer from those facts and cites them, then code checks (option membership, formats, dates, numbers, citations) and an independent verifier call reads each answer against its cited facts. A required question the facts can't support ends the run `FAILED` / `needs_answer`: the run's page lists what's missing and a form for each question. Answer it there and **Save fact** writes it to the active user's `config/users/<slug>/personal.yaml` as a fact verified by you (your comments and the rest of the file are kept); then **Retry with these answers** starts a new run, with no restart. Optional questions are left blank. A user's facts live in the typed `facts:` list of that file (see Setup, step 2); the dashboard's **Profile** page lists, edits, adds and deletes them (and edits the profile and cover-letter settings), and you can still edit the file by hand.

**Users.** YahBah can hold several applicants. Each **user** has their own profile, facts, cover-letter prompt, run settings (`submission_mode`, review window, headed fallback, job-alert score and delay) and **connected job emails**, and their applications and scheduled jobs are siloed: another user's runs are invisible to you (a run id of another user is a 404). There are no logins. One user is the **active user**, chosen with the picker in the dashboard header (or `PUT /users/active`); the dashboard, the worker and the pollers all act for that user, so switching it switches everything at once. A job-alert email is queued for the user whose connected job emails include the address it was sent to (see Email status tracking). Duplicate protection is per user: two users may each apply to the same posting. Applying needs a profile: `POST /jobs`, retry and promotion answer 409 `profile_missing` until the user has filled in the Profile page.

The worker process also runs two background Gmail pollers (application status emails, job-alert emails). Each application uses a unique per-run email alias (`you+job-xxxx@gmail.com`, `src/yahbah/credentials.py`) so replies can be matched to it.

For module-level detail, start at [docs/wiki/index.md](docs/wiki/index.md).

## Prerequisites

| Tool | Notes |
|---|---|
| Python 3.12+ and [uv](https://docs.astral.sh/uv/) | `brew install python@3.12 uv` |
| PostgreSQL | `brew install postgresql@15` (version not pinned by the code) |
| Temporal CLI | `brew install temporal` (dev server) |
| Ollama | `brew install ollama` |
| Chrome/Chromium | launched locally by browser-use (headless unless `BROWSER_HEADLESS=false`; a visible window also opens for a run in the headed fallback, see Runtime settings); see setup step 1 |
| Node.js + npm | frontend only |
| [just](https://just.systems) + [process-compose](https://f1bonacc1.github.io/process-compose/) | optional one-command dev runner: `brew install just f1bonacc1/tap/process-compose` (process-compose is not in homebrew/core; the tap formula builds from source and needs current Xcode Command Line Tools) |

The default Ollama models are large: `config.py` notes that the two default models stay loaded together (~71 GB). Pick smaller models via env vars if your machine needs it.

## Setup

### 1. Install dependencies

```bash
uv sync
(cd frontend && npm install)
uvx playwright install chromium   # optional, see below
```

With `just` installed, `just setup` does `uv sync`, `npm install` in `frontend/`, creates `~/.temporal`, runs `uv run alembic upgrade head` (the database from step 4 must already exist and `DATABASE_URL` be set) and then moves a legacy `config/personal.yaml` to `config/users/default/personal.yaml` (only when that destination doesn't exist). Your old global `submission_mode`, review window and headed-fallback values are **not** migrated: the default user starts from the fail-closed defaults (`review`), so set them again on the dashboard if you need `testing`. It does not install Chromium.

browser-use drives Chrome over CDP and does not use the `playwright` Python package. It uses an installed Google Chrome or Chromium, or the Playwright Chromium cache (`~/Library/Caches/ms-playwright/chromium-*`, or `PLAYWRIGHT_BROWSERS_PATH`). If it finds none, it runs `uvx playwright install chromium` on first launch, so pre-installing just avoids that delay.

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env`. Every setting, its default, and the env var it maps to (the upper-cased field name) is defined in [`src/yahbah/config.py`](src/yahbah/config.py), which is the authority. Notable ones: `DATABASE_URL`, `TEMPORAL_HOST`, `OLLAMA_BASE_URL`, `ARTIFACTS_DIR`, `USERS_DIR` (where the per-user directories live, default `config/users`; the old `PERSONAL_PATH` is ignored), `MAX_CONCURRENT_RUNS`, `BROWSER_HEADLESS`, `DUPLICATE_WINDOW_DAYS`, Gmail settings.

Ollama models are chosen by two roles, not by one model name: `MODEL_DRIVER` / `CTX_DRIVER` (agent loops, DOM/HTML work, interpreting and verifying answers) and `MODEL_PROSE_VISION` / `CTX_PROSE_VISION` (composing answers, cover letters, screenshots). Defaults are in `config.py`.

Personal data is per user, in `config/users/<slug>/personal.yaml` (gitignored along with the rest of `config/users/`). The migration (step 4) creates the first user, slug `default`, but no file: for a first setup run `mkdir -p config/users/default && cp config/personal.example.yaml config/users/default/personal.yaml` and edit it; if you still have the old `config/personal.yaml`, `just setup` moves it there instead (only when the destination doesn't exist), or move it by hand. Another user is created from the dashboard header (**New user**) or with `POST /users`, which also writes a starter `personal.yaml` (`facts: []`) in `config/users/<slug>/`. The file holds the user's applicant `profile`, their typed `facts:` (everything YahBah may state about them on a form besides the profile: work authorization per country, relocation, availability, salary expectation, EEO choices, consent, and so on; each fact has an `id`, a `value`, a required `description` and optional `guidance` and `jurisdiction`, documented in the example file), and the cover-letter prompt, and is merged with `config/prompts.yaml` at load time. Edits to `facts:` apply to the next run without a restart, whether you make them by hand, on the dashboard's **Profile** page, or by saving an answer from a `needs_answer` run's page. The dashboard never creates a missing file for an existing user and refuses one it can't rewrite exactly. Runs read the profile from the database, not the file: saving the **Profile** page writes both `profile:` and the user's database row, while a hand edit of `profile:` needs `uv run python scripts/seed_profile.py [--user SLUG]` (the page shows a banner when the two differ). Never commit it or put secrets in docs.

**Upgrading from the old flat `known_answers:` map?** It is no longer read: until you migrate it, every run ends at MAP_ANSWERS as `internal_error` with these instructions. Once, from the repo root:

1. `uv run python scripts/migrate_known_answers.py` writes a draft `config/users/<slug>/personal.facts-draft.yaml` next to the active user's file (gitignored; `personal.yaml` is never modified, and no values are printed). `--user SLUG` picks another user.
2. Review the draft (kinds, jurisdictions and descriptions are guessed from the old key names), move its `facts:` list into that user's `personal.yaml` and delete `known_answers:` there.
3. `uv run alembic upgrade head` (see step 4 below; it applies migration 0020, which drops the unused `answer_cache` table).

Runtime settings live in two files, both gitignored and machine-local. `config/settings.yaml` holds the global ones (Gmail polling and its limits, `active_user`); each user's own run settings (`submission_mode`, `review_window_hours`, `browser_headed_fallback`, `job_alert_min_match_score`, `job_alert_promotion_delay_hours`) live in `config/users/<slug>/settings.yaml`, written by the dashboard's controls for the active user. A per-user key left in the global `settings.yaml` (for example a `submission_mode: testing` from before users existed) is **ignored**: a new user starts from the fail-closed defaults. Copy the template once for the global file:

```bash
cp config/settings.example.yaml config/settings.yaml
```

The code does not create the file. Without it every global setting takes its code default (pollers off), and a user without a `settings.yaml` gets the defaults (review mode, 48 h window, headed fallback on); the first `PUT /settings/{key}` (the dashboard's controls) creates the right file; that write drops any comments in it. See Runtime settings.

### 3. Pull the Ollama models

```bash
ollama pull <model>   # for each of the two models configured in src/yahbah/config.py / your .env
```

### 4. Create the database and run migrations

As a Postgres superuser, create the app role and a database it owns:

```sql
CREATE ROLE yahbah_app WITH LOGIN PASSWORD 'change-me';
CREATE DATABASE yahbah OWNER yahbah_app;
```

Point `DATABASE_URL` in `.env` at it (`postgresql+psycopg://yahbah_app:change-me@localhost/yahbah`), then migrate:

```bash
uv run alembic upgrade head
```

The app and alembic use the same role: `alembic/env.py` reads `settings.database_url`. The role owns the database, and therefore the `public` schema (Postgres 15+), plus every table that migrations create, so no GRANTs are needed. Re-run `uv run alembic upgrade head` after pulling new migrations; migration `0021` adds users (below) and `0020` drops the unused `answer_cache` table. `0021` creates the first user (slug `default`, named after your existing profile, else "Default") and gives every existing run, scheduled job, profile and submission claim to it.

### 5. Seed your applicant profile

```bash
uv run python scripts/seed_profile.py              # the active user
uv run python scripts/seed_profile.py --user SLUG  # another user
```

Reads the `profile` key of that user's `config/users/<slug>/personal.yaml` and inserts or updates their applicant profile row. You can instead open the dashboard's **Profile** page and press **Save profile**, which writes the file and the row for the active user.

### 6. Gmail integration

Needed for automatic entry of email verification codes and for status/alert tracking.

```bash
# Save the OAuth2 client secret from Google Cloud Console as:
#   ~/.config/yahbah/gmail/credentials.json      (GMAIL_CREDENTIALS_DIR)
uv run python -m yahbah.gmail.client             # one-time OAuth flow in the browser
```

Requires a Google Cloud project with the Gmail API enabled and an OAuth consent screen configured.

## Running

Postgres and Ollama are not started by any command below; they must already be running (for example the `postgresql` brew service and the Ollama app).

### One command (`just` + `process-compose`)

```bash
just dev                  # Temporal, API, worker and dashboard in one TUI
just down                 # from another terminal: stop everything
just restart worker       # from another terminal: restart one of temporal | api | worker | dashboard
just                      # list every recipe
```

`just dev` (see `justfile` and `process-compose.yaml`) runs the same four commands as the manual block below: Temporal (UI: http://localhost:8233), the API on :8000, the worker with the Gmail pollers, and the dashboard on :3000 (`npm run dev` in `frontend/`). The API and the worker start only after Temporal passes its health check (`temporal operator cluster health`), since both connect to it at startup. Temporal and the worker are stopped with SIGINT (15 s limit) so the worker can close its Chrome sessions. Nothing is restarted automatically: a crashed process stays visible in the TUI until you restart it.

process-compose's control server listens on TCP port 8085 (`PC_PORT_NUM` in the `justfile`; its default 8080 was taken on the author's machine). `just down` and `just restart` reach the running instance through that port, so they must run with the same `justfile`, from another terminal. If 8085 is busy on your machine, change that one line.

### Manual alternative

The same four processes, one per terminal (the frontend is optional):

```bash
mkdir -p ~/.temporal                                         # once; the CLI does not create the directory
temporal server start-dev --db-filename ~/.temporal/yahbah.db   # Temporal (UI: http://localhost:8233)
uv run uvicorn yahbah.api.main:app --reload --port 8000      # API
uv run python -m yahbah.worker                               # worker + Gmail pollers
(cd frontend && npm run dev)                                 # dashboard: http://localhost:3000 (bound to 127.0.0.1)
```

`--db-filename` keeps workflow state across Temporal restarts; without it the dev server is in-memory and queued or running workflows are lost when it stops.

**Local only, no authentication.** The API (uvicorn's default `127.0.0.1`) and the dashboard both bind loopback, and the API rejects any `Host` or `X-Forwarded-Host` other than `localhost` / `127.0.0.1`. Add authentication before exposing either beyond this machine. Read `frontend/AGENTS.md` before changing frontend code; this Next.js version has breaking changes.

There is no separate poller process: the status and job-alert pollers run inside the worker, and each does nothing (no Gmail calls) unless its flag is enabled (see Email status tracking). Stopping the worker does not change any run's status: Temporal retries an interrupted activity on the next worker, which re-opens the browser and re-checks the form. A run that had already clicked submit only verifies, or ends `SUBMIT_UNCERTAIN` ([run-lifecycle contract](docs/wiki/contracts/run-lifecycle.md)). To stop a run, cancel it.

### Debug one URL without Temporal

```bash
uv run python scripts/run_pipeline.py <url>    # or: just pipeline <url> [--submit]
```

Runs discover → map → answers → fill without Temporal or a run record. It does not submit unless `--submit` is passed. It runs as the active user (their profile row and `personal.yaml`); `--user SLUG` picks another. `--headed-fallback` enables the headed fallback for a page that blocks headless. Output goes to `artifacts/debug-<timestamp>/`, including `answer_plan.json` (how each answer was derived and which fact ids back it; no fact values) and `answer_plan_fill_<n>.json` for answers made while filling. Blocking questions are printed with their reason. See `--help` for the other flags.

## Tests

```bash
uv run pytest                    # offline, parallel (about 80 s); leaves out the e2e tests
uv run pytest --complete         # everything, including e2e (whole runs through Temporal and Chrome)
uv run pytest -n 0               # serially, for debugging
uv run pytest -m "not browser"   # skip tests that launch headless Chrome
uv run pytest -m "not db"        # skip tests that need the test Postgres (also "not temporal")

cd frontend
npm test                         # Vitest + Testing Library
npm run lint                     # ESLint
npx tsc --noEmit                 # type check
```

Shortcuts: `just test [pytest args]` (quoted args survive: `just test -m "not browser"`), `just test-all [args]` (`--complete`), `just c7` (the C7 gate), `just web-check` (frontend checks), `just check` (pytest plus frontend checks). Other recipes: `just migrate`, `just seed-profile [--user SLUG]`, `just gmail-auth`, and the live evals `just eval-answers <main|heldout> <out>`, `just eval-verify <out>`, `just eval-offers <out>` (each wraps the run in `caffeinate -i`; plug the laptop in and run one at a time).

Tests live in `test/`; the shared harness is `test/harness/` and the safety-invariant suite `test/invariants/` (including the `c7_acceptance` end-to-end gate). Markers:
- `browser`: headless Chrome against local fixture pages (`test/yahbah/fixtures/`), no network.
- `db`: a disposable Postgres database created and dropped per session through `TEST_DATABASE_URL` (default `postgresql+psycopg://yahbah_test@localhost/postgres`). Create that role once, with passwordless local access: `CREATE ROLE yahbah_test WITH LOGIN CREATEDB;`. The tests skip if Postgres is unreachable.
- `temporal`: workflows on a local Temporal dev server (the `temporal` binary on PATH).
- `live_llm`: the real local models; skipped unless selected with `-m live_llm` or `YAHBAH_LIVE_LLM=1`.
- `slow` (waits for a real timeout) and `e2e` (whole runs) are set by hand. A bare `pytest` leaves out `e2e`; `--complete`, a path or any `-m` expression runs it.

Tests cannot reach the real database, the network beyond localhost, or Ollama (outside `live_llm`). `scripts/save_fixture.py <url> <name>` saves a live page as a new fixture. `scripts/manual/` holds hand-run live checks (Gmail, metadata extraction), not part of pytest. The answer engine's live evals (`uv run pytest -m live_llm test/yahbah/llm/test_answer_eval.py -s` and `.../test_verify_eval.py -s`, which need Ollama and both models) have gates described in [docs/wiki/development.md](docs/wiki/development.md#live-evals-answer-engine-opt-in-live_llm). Details: [docs/wiki/development.md](docs/wiki/development.md).

## Usage

```bash
# Submit an application run
curl -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -d '{"job_url": "https://boards.greenhouse.io/company/jobs/12345"}'

curl http://localhost:8000/runs/<run_id>             # status, outcome, allowed actions
curl http://localhost:8000/runs/<run_id>/review      # what a run awaiting review would submit
curl -X POST http://localhost:8000/runs/<run_id>/approve \
  -H "Content-Type: application/json" -d '{"review_round": 1}'   # or /reject
curl http://localhost:8000/runs/<run_id>/artifacts   # artifacts
```

Everything above acts for the **active user** (the header's user picker on the dashboard). To manage users from the API:

```bash
curl http://localhost:8000/users                       # {"users": [...], "active_user_id": "..."}
curl -X POST http://localhost:8000/users -H "Content-Type: application/json" \
  -d '{"name": "Bob Example", "alert_emails": ["bob@example.test"]}'   # slug "bob-example"; writes config/users/bob-example/personal.yaml
curl -X PUT http://localhost:8000/users/active -H "Content-Type: application/json" \
  -d '{"user_id": "<id from /users>"}'                 # switch the dashboard, worker and pollers
```

A new user has no profile, so `POST /jobs` answers 409 `profile_missing` until you fill in the Profile page (or run `scripts/seed_profile.py --user SLUG`). Other errors: `user_exists` (slug taken), `invalid_user` (422), `user_not_found` (404), `user_active` and `user_has_data` (a delete was refused), `no_active_user` (the active slug has no user row; create or switch to one).

Job URLs must be public `http(s)` URLs. `POST /jobs` and `POST /scheduled` answer 422 for other schemes, `localhost`, private or link-local addresses, and hosts that do not resolve, so submitting a job needs working DNS. To exercise a local page, use `scripts/run_pipeline.py`, which skips this check.

Greenhouse has a dedicated board profile; other sites go through the generic profile (`src/yahbah/agent/boards.py`). Success on arbitrary sites varies.

Files for each run are stored under `ARTIFACTS_DIR/<run_id>/`: screenshots, form schema, answer plans (`answer_plan_*.json`: how each answer was derived, with fact ids and never fact values), submitted values, cover letter, confirmation text and HTML, `trace.jsonl` and the `llm/` call logs. The artifacts endpoint lists only files recorded in the database; `trace.jsonl` and the `llm/` logs are not recorded, so they exist only on disk. The exact set depends on the run. LLM call logs are described in [docs/wiki/modules/llm.md](docs/wiki/modules/llm.md).

Job metadata is queryable in Postgres:

```sql
SELECT title, company, salary_min, salary_max FROM job_posting
WHERE salary_min IS NOT NULL ORDER BY salary_max DESC;

SELECT title, company FROM job_posting
WHERE technologies @> '["PyTorch"]'::jsonb;
```

## Email status tracking

- Each application uses a unique email alias (`user+job-<hash>@gmail.com`); the hash comes from the ATS, company, and job ID and extends in length if a collision occurs.
- The status poller (in the worker) reads Gmail history incrementally, keeps messages sent to a `+alias`, classifies them with the LLM (UNDER_REVIEW, ONLINE_ASSESSMENT, INTERVIEW_REQUEST, INTERVIEW_SCHEDULED, OFFER, REJECTED, WITHDRAWN, OTHER), links them to the run, and optionally archives them into a Gmail folder per status. A history checkpoint is kept in the database.
- The job-alert poller reads alert emails (LinkedIn, Indeed, etc., by sender pattern), scores jobs, queues them in `scheduled_job`, and promotes them to runs after a delay. **Routing:** an alert belongs to the user whose connected job emails (`app_user.alert_emails`, edited on the Profile page's Account card or with `PUT /users/{id}`) include one of its recipient addresses (`To`, then `Delivered-To`; compared in lowercase with any `+tag` ignored, so `jane+alerts@x.test` matches `jane@x.test`); if several users match, the earliest-created wins. An alert nobody has connected is skipped without any fetch, row or label change. Scoring uses that user's profile text and `salary_expectation`, the threshold (`job_alert_min_match_score`) and the promotion delay are that user's settings, and queued jobs and duplicate checks are per user. Only a job that was actually scored, at or above the threshold, is queued; one that could not be scored is skipped. At most `job_alert_max_promotions_per_cycle` (default 5, counted across all users) jobs are promoted per cycle, alerts older than `job_alert_max_age_days` (default 14) are ignored, and queued jobs older than that expire. A scheduled job of a user with no profile stays `SCHEDULED` (logged) until they fill in the Profile page or it expires. Alert links and job pages are fetched only from public hosts (the same URL policy as above).
- Polling loops are off by default and toggled at runtime in the global `config/settings.yaml` (`gmail_status_polling_enabled`, `job_alert_polling_enabled`, auto-archive toggles), via `PUT /settings/{key}`. A poller does nothing when its flag is not exactly `true`, including the first cycle at worker startup (it makes no Gmail calls, label changes or promotions). The alert limits above default from `config.py` and can be overridden in `config/settings.yaml`. There is one mailbox for all users.
- Status emails are matched to a run by its per-run `+alias` (so to its user). The fallback that matches by company name is global across users (a limitation: with two users who applied to the same company it may link the email to the wrong one). The status poller's first-run backfill searches the profile addresses of all users.
- Trigger a cycle manually: `POST /gmail/poll` (status) or `POST /gmail/alert-poll` (alerts).

## Runtime settings

`config/settings.yaml` (global keys) and `config/users/<slug>/settings.yaml` (the user's keys) are read fresh on every use and written by `PUT /settings/{key}` and the dashboard; `config/settings.example.yaml` lists every writable key with its code default. `GET /settings` returns the active user's effective values (global keys, the user's keys and `active_user`); `PUT /settings/{key}` writes a per-user key to the active user's file and any other key to the global file (`active_user` is set only with `PUT /users/active`). Values are validated; a missing or invalid `submission_mode` means `review` (fail closed). Three keys are snapshotted into each run when it is created, so a change affects new runs only:
- `submission_mode`: `review` or `testing` (see above). **Per user**, and reset to `review` for every user after upgrading: set it again on the dashboard if you ran in `testing`.
- `review_window_hours`: how long a run waits for review (default 48). Per user.
- `browser_headed_fallback` (`true` or `false`, default `true`): a job page that refuses the headless browser, and cannot be reached through the board's own form, is reopened once in a visible Chrome window with a throwaway profile, and that run stays visible until it ends. It also governs submit: when a headless submit stops at a captcha checkbox that one click didn't pass (nothing clicked on the submit control yet), the submit is rerun once in a visible window. **A Chrome window may open on this Mac during such runs**; it needs a GUI session, and if none is available the run ends `blocked`. YahBah adds no stealth, puzzle solving or proxy of its own; the only captcha interaction is that one checkbox click at submit. Switch it off in the dashboard header ("Visible browser") or with `PUT /settings/browser_headed_fallback`. Per user.

`job_alert_min_match_score` and `job_alert_promotion_delay_hours` are also per user; `max_concurrent_runs` is global (one set of run slots for all users).

## API overview

| Prefix | Endpoints |
|---|---|
| `/jobs` | `POST` enqueue a run |
| `/runs` | `GET /{id}`, `/{id}/review`, `/{id}/steps`, `/{id}/artifacts`, `/{id}/status-updates`, artifact download; `POST /{id}/approve`, `/reject`, `/cancel`, `/retry`, `/confirm-submitted`, `/confirm-not-submitted`, `/bulk-delete`; `DELETE /{id}` |
| `/facts` | `GET` list (with values), `POST` save one verified fact (the run page's answer form), `PUT /{id}` replace or rename, `DELETE /{id}`; the active user's `personal.yaml` |
| `/profile` | `GET` / `PUT` the `profile:` section and cover-letter prompt of the active user's `personal.yaml` and their database row runs read |
| `/applications` | `GET` list (filter by `outcome`), `GET /stats` |
| `/scheduled` | create, list, stats, get, `approve` / `reject` / `hold` / `promote`, delete |
| `/settings` | `GET` (the active user's effective values); `PUT /{key}` (body `{"value": ...}`, validated; a per-user key goes to the active user's file) |
| `/users` | `GET` users and the active one; `POST` create (also writes the starter `personal.yaml`); `PUT /{id}` rename or set connected job emails; `PUT /active` (body `{"user_id": ...}`) switch the active user; `DELETE /{id}` (refused for the active user and for a user with runs or scheduled jobs) |
| `/gmail` | `POST /poll`, `POST /alert-poll` |
| `/health` | `GET` |

FastAPI serves interactive docs at `http://localhost:8000/docs`.

## Project structure

```
src/yahbah/
├── agent/        # browser-use automation: discover, fill, submit, boards, session, tools
├── api/          # FastAPI app (main.py) + routes/ (jobs, runs, applications, scheduled, facts, profile, users) + deps.py (active user)
├── db/           # SQLAlchemy models + async session, users.py (app_user), profile.py (per-user profile row, load_applicant)
├── gmail/        # client (OAuth), parser, status poller, job-alert poller/parser
├── llm/          # Ollama client, model roles, fact store, answer engine, cover letter, LLM logs
├── workflows/    # ApplicationWorkflow + activities/ (browser, db_ops, llm)
├── config.py     # Settings (env/.env), runtime settings, prompts loading
├── schemas.py    # Temporal-serializable dataclasses
├── credentials.py, url_utils.py, jobs.py
└── worker.py     # worker entrypoint + pollers
alembic/          # migrations      config/   # prompts, settings; users/<slug>/ personal.yaml + settings.yaml (gitignored)
frontend/         # Next.js UI      scripts/  # run_pipeline, seed_profile, migrate_known_answers (all take --user), save_fixture, manual/
test/             # pytest suite (harness/, invariants/)   docs/wiki/ # architecture, module docs, changelog
```
