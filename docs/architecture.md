# Architecture — gymhub-backend

FastAPI service. It is the only component that touches the database: the AI server (`gymhub-ai`)
and its MCP server reach all data through this REST API, authenticated with the end user's JWT.
Sibling repositories: `gymhub-frontend`, `gymhub-ai`. Project-wide docs:
<https://github.com/gymhub-org/.github>.

```
app/        FastAPI application (see below)
tests/      pytest suite
```

## Modules (`app/`)

- **`main.py`** — FastAPI app, CORS middleware, global exception handler, router registration, startup column migrations (`_COLUMN_MIGRATIONS`, additive `ALTER TABLE ... ADD COLUMN`, applied automatically on every start; no manual step).
- **`database.py`** — SQLAlchemy engine (SQLite dev / PostgreSQL prod), `get_db` session dependency.
- **`models.py`** — ORM models: `User`, `UserTokens` (Google, Google Health and legacy Fitbit token columns), `Workout`, `Muscle`, `Exercise` (includes `video_url_1`, `video_url_2`, `image_url`, `media_fetched_at`), `ExerciseSet`, `FitbitData`, `SleepLog`, `DailyHealth`, `ExerciseRequest`. All PKs are UUID strings.
- **`schemas.py`** — Pydantic request/response schemas (provider-neutral names; see `docs/api-contract-rename.md`), including additive health Calendar sync outcomes, issues, and safe error details.
- **`auth.py`** — JWT creation/verification, `get_current_user` / `get_current_root_user` FastAPI dependencies, signed OAuth `state` (`create_oauth_state` / `decode_oauth_state`). Login is Google-only: clients send the issued JWT as an `HTTPBearer` token; there is no username/password flow.
- **`calendar_utils.py`** — Parse and generate Google Calendar event descriptions for workouts.
- **`crypto.py`** — Fernet helper and `EncryptedString` column type used for health tokens at rest (key: `HEALTH_TOKEN_ENCRYPTION_KEY`).
- **`health/`** — Provider-agnostic health data layer. `HealthProvider` (`provider.py`) is the interface (auth, workouts, GPS route, sleep, daily metrics); `dto.py` holds the neutral dataclasses routers must consume; `errors.py` maps provider failures (stage, code, retryability, rate-limit hints) to neutral `HealthProviderError` subtypes; `workouts.py` holds provider-independent workout helpers (`is_weights_workout`); `google_health.py` is `GoogleHealthProvider` (Google Health API v4: exercise, sleep, daily roll-ups, TCX route, token refresh), with `google_http.py` as its transport and neutral error mapping and `tcx.py` as the shared TCX route parser; `factory.py` builds the provider (Google Health is the only one registered; the optional `HEALTH_PROVIDER` defaults to `google`). The legacy Fitbit provider and client were removed.
- **`services/google_calendar.py`** — Google Calendar API client: create, update, and delete events.
- **`routers/`**:
  - `auth_routes.py` — Google OAuth login, token refresh/logout, `/auth/me`. The Fitbit OAuth routes (`/auth/fitbit*`) were removed
  - `workouts.py` — workout CRUD, correlated Google Calendar sync diagnostics, health provider import Calendar full sync deletes a local workout only after `events.get` confirms its event is gone (404/410 or `cancelled`); re-sync replaces a workout's sets only when the event description fully resolves, otherwise the stored sets are kept. Write payloads are validated at the schema boundary (`end_time >= start_time`, existing `exercise_id`s, set values via `app/set_values.py`: every `-`/`/` separated piece must be a finite number >= 0, with `'` and `,` normalized to `.`; the Calendar import shares that normalizer but stays tolerant and skips invalid values with a warning)
  - `exercises.py` — global exercise/muscle catalog. Reads (`GET /muscles`, `/exercises`, `/exercises/unique`, `/exercises/{id}/media`) are open to any logged-in user; **every write is root-only** (`get_current_root_user`): muscle/exercise POST/PUT/DELETE, `cleanup-unused`, `standardize` and `reset-all`. Internal catalog creation during calendar/health sync does not go through these endpoints. Media (YouTube + Pexels) is fetched synchronously when never fetched or `Exercise.media_fetched_at` is older than `MEDIA_RETRY_WINDOW` (14 days), replacing a field only when the API returns a value and stamping the timestamp even if nothing was found; otherwise the stored values are returned with no external call. `DELETE /exercises/{id}` and `DELETE /muscles/{id}` answer 409 (with the number of sets and users) while any set references the item, and delete nothing; `reset-all` is the explicit wipe: it removes the whole catalog together with every user's sets (other users keep their workouts, now without sets) and detaches exercise requests
  - `exercise_requests.py` — non-root users request new exercises; root approves/rejects
  - `analytics.py` — aggregated stats: KPIs, frequency, volume, PRs, health summary
  - `workout_health_sync.py` — activity sync through the selected `HealthProvider` (DTOs, `HealthProviderError`); routes `GET /workouts/health-pending`, `POST /workouts/sync-health-bulk`, `POST /workouts/sync-health-create-missing`, `POST /workouts/{id}/sync-health` (the old `*-fitbit-*` aliases were removed). Rows keep the legacy `fitbit_data` table and `fitbit_log_id` column (exposed by the API as `health_data` / `health_log_id`), holding the provider activity id plus neutral `external_id` and `provider`. Manual and scheduled sync; Calendar bulk/create routes use canonical correlation IDs, provider-first processing, and explicit persistence rollback
  - `auth_health.py` — Google Health OAuth under `/auth/health`: `GET` (authorization URL, signed `state`), `GET /callback` (stores encrypted tokens in `health_*`, clears legacy `fitbit_*` tokens, redirects to the frontend `/health-success` or `/health-error?reason=<CODE>`), `GET /status`, `DELETE` (revokes and clears tokens, keeps synced data)
  - `health_metrics.py` — health data (daily metrics, sleep logs) through the selected provider; served under `/health/*` (`sync`, `sync-status`, `sleep`, `daily`) (the old `/fitbit/*` alias was removed). A night stored by another provider is merged by time overlap, not by id

---

## Assistant persistence

Chat persistence lives in the backend: see `app/routers/assistant.py` (history, memory, and the `chat_usage`-based rate limit: 5 messages / 2 hours; limits: content 4000 characters, memory value 500, memory key 100) backed by the `ChatMessage`, `ChatMemory` and `ChatUsage` models.

---

## Deployment

- **Image:** `Dockerfile` (python:3.14-slim, non-root uid 10001, read-only app code). Runs `uvicorn app.main:app` on `0.0.0.0:8000` with `--proxy-headers --forwarded-allow-ips=*`, because it sits behind Traefik in Dokploy. The `HEALTHCHECK` calls `GET /health`. `.dockerignore` keeps tests, docs, env files and caches out of the image.
- **CI (`.github/workflows/ci.yml`):** only on pull requests to `main`, via the org reusable workflows: Conventional Commits lint, `ruff` + `pytest`, Trivy filesystem scan (report only, SARIF to code scanning) and, when the Dockerfile or dependencies change, a `docker build` + Trivy image scan without push; `ci-ok` aggregates them. Nothing runs on pushes to `main`: `main` has a branch rule: pull request required, required check `ci-ok`, and branches must be up to date before merging.
- **Release (`.github/workflows/release.yml`):** on a tag `vX.Y.Z` pointing to a commit on `main`: native amd64/arm64 image builds (no tests re-run), blocking Trivy image scan per platform (CRITICAL/HIGH with a fix available), push to `ghcr.io/gymhub-org/gymhub-backend:<X.Y.Z>` and `:latest`, and a GitHub Release with generated notes.
- **Deploy:** the release calls the Dokploy deploy webhook (`DOKPLOY_WEBHOOK_URL` repository secret) after publishing, so Dokploy pulls the new `:latest`. Images are multi-arch (linux/amd64 + linux/arm64; the VPS is ARM). Runtime variables: [`environment.md`](environment.md).
