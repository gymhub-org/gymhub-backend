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

- **`main.py`** — FastAPI app, CORS middleware, global exception handler, router registration, startup column migrations.
- **`database.py`** — SQLAlchemy engine (SQLite dev / PostgreSQL prod), `get_db` session dependency.
- **`models.py`** — ORM models: `User`, `UserTokens` (Google + Fitbit tokens), `Workout`, `Muscle`, `Exercise` (includes `video_url_1`, `video_url_2`, `image_url`), `ExerciseSet`, `FitbitData`, `SleepLog`, `DailyHealth`, `ExerciseRequest`. All PKs are UUID strings.
- **`schemas.py`** — Pydantic request/response schemas, including additive Fitbit Calendar sync outcomes, issues, and safe error details.
- **`auth.py`** — JWT creation/verification, `get_current_user` / `get_root_user` FastAPI dependencies, Google OAuth flow.
- **`calendar_utils.py`** — Parse and generate Google Calendar event descriptions for workouts.
- **`fitbit_utils.py`** — Fitbit OAuth token refresh and activity data fetching. Calendar sync routes opt into strict, typed provider diagnostics while other consumers retain compatibility behavior.
- **`health/`** — Provider-agnostic health data layer. `HealthProvider` (`provider.py`) is the interface (auth, workouts, GPS route, sleep, daily metrics); `dto.py` holds the neutral dataclasses routers must consume; `errors.py` maps provider failures (stage, code, retryability, rate-limit hints) to neutral `HealthProviderError` subtypes; `legacy_fitbit.py` wraps `fitbit_utils` as `LegacyFitbitProvider`; `factory.py` builds the provider selected by `HEALTH_PROVIDER` (default `fitbit_legacy`).
- **`services/google_calendar.py`** — Google Calendar API client: create, update, and delete events.
- **`routers/`**:
  - `auth_routes.py` — Google OAuth login, Fitbit OAuth connect/callback, register
  - `workouts.py` — workout CRUD, correlated Google Calendar sync diagnostics, Fitbit import
  - `exercises.py` — exercise/muscle CRUD, media fetch (YouTube + Pexels), cache
  - `exercise_requests.py` — non-root users request new exercises; root approves/rejects
  - `analytics.py` — aggregated stats: KPIs, frequency, volume, PRs, Fitbit summary
  - `fitbit_sync.py` — manual and scheduled Fitbit activity sync; Calendar bulk/create routes use canonical correlation IDs, provider-first processing, and explicit persistence rollback
  - `fitbit_health.py` — Fitbit health data: daily activity, sleep logs

---

## Assistant persistence

Chat persistence lives in the backend: see `app/routers/assistant.py` (history, memory, and the `chat_usage`-based rate limit: 5 messages / 2 hours) backed by the `ChatMessage`, `ChatMemory` and `ChatUsage` models.
