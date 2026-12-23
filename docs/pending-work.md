# Pending work — gymhub-backend

Status after release v1.1.0 (2026-12-20): Google Health is the active provider in
production (`HEALTH_PROVIDER=google`). Everything below is still open.

## Verify in production

- [ ] Link a Google account from Settings and confirm the OAuth callback
      (`/auth/health/callback`) redirects to `/health-success`.
- [ ] Run a health sync and confirm daily metrics and workouts are stored.
- [ ] Confirm the token refresh path works after the access token expires.

## Legacy Fitbit cleanup

Done in this change:

- [x] Delete `app/fitbit_utils.py`, `app/health/legacy_fitbit.py`
      (`LegacyFitbitProvider`) and the `/auth/fitbit*` routes.
- [x] Remove the deprecated `*-fitbit-*` route aliases and the `/fitbit/*` prefix
      (gymhub-ai and gymhub-frontend only call the neutral routes).
- [x] Drop the `fitbit_legacy` option of `HEALTH_PROVIDER` and the
      `FITBIT_CLIENT_ID` / `FITBIT_CLIENT_SECRET` / `FITBIT_REDIRECT_URI` reads;
      docs updated.

Still open:

- [ ] Remove `FITBIT_CLIENT_ID`, `FITBIT_CLIENT_SECRET` and `FITBIT_REDIRECT_URI`
      from Dokploy, local `.env` files and `.env.example` (nothing reads them now).
- [x] API contract rename (this change, mapping in `docs/api-contract-rename.md`):
      `health_data`, `health_log_id`, `health_connected` only, `health_auth` /
      `health_api` stages, `HEALTH_*` / `GOOGLE_HEALTH_*` error codes. gymhub-frontend
      and gymhub-ai must adapt and ship in the same release.
- [ ] Decide what to do with the legacy columns, tables (`fitbit_data`) and rows
      with `provider='fitbit_legacy'` (keep for compatibility or migrate away).
- [x] Rename `routers/fitbit_sync.py` and `routers/fitbit_health.py` to
      `workout_health_sync.py` and `health_metrics.py` (URLs unchanged).
- [ ] DB-level rename in a migration (the API already maps them): table `fitbit_data`
      and model `FitbitData`, relationship `Workout.fitbit_data`, columns
      `fitbit_data.fitbit_log_id` and `sleep_logs.fitbit_log_id`, `user_tokens.fitbit_id` /
      `fitbit_access_token` / `fitbit_refresh_token`, and the `fitbit_legacy` provider value.

## Open decisions

- [x] **B-04**: every write on the global catalog is root-only
      (`get_current_root_user`): `/muscles*`, `/exercises*` writes,
      `cleanup-unused`, `standardize`, and `reset-all`.
      `POST /exercises/reset-and-resync` was removed (no client called it).
      Reads stay open to any logged-in user.
- [x] `GET /exercises/{id}/media` stays lazy (cache-aside, intentional): it calls
      YouTube/Pexels only when never fetched or `Exercise.media_fetched_at` is
      older than the 14-day `MEDIA_RETRY_WINDOW`, and returns the fresh result in
      the same request.
- [ ] Remaining decisions from the refactor audit (Q1–Q6).

## Configuration

- [ ] Move `SECRET_KEY` to the Dokploy project environment and reference it from
      the backend and gymhub-ai services so both always match.

## Product backlog

- [ ] i18n (Spanish / English) for API messages and errors.
- [ ] Decouple the exercise catalog from the owner's Google Calendar without
      losing past workout history: catalog + aliases, then import/mapping, then
      remove the calendar dependency.
- [ ] Map an open exercise library (e.g. wger or free-exercise-db) onto the
      current exercises.
