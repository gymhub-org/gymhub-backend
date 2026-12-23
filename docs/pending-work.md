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
- [ ] API contract rename in one PR together with gymhub-frontend and gymhub-ai:
      `fitbit_data`, `fitbit_log_id`, `fitbit_connected`, the `fitbit_auth` /
      `fitbit_api` stages and the `FITBIT_*` error codes.
- [ ] Decide what to do with the legacy columns, tables (`fitbit_data`) and rows
      with `provider='fitbit_legacy'` (keep for compatibility or migrate away).
- [ ] Optionally rename `routers/fitbit_sync.py` and `routers/fitbit_health.py`
      (they serve the neutral `/workouts/*` and `/health/*` routes).

## Open decisions

- [x] **B-04**: every write on the global catalog is root-only
      (`get_current_root_user`): `/muscles*`, `/exercises*` writes,
      `cleanup-unused`, `standardize`, `reset-all` and `media/refresh`.
      `POST /exercises/reset-and-resync` was removed (no client called it).
      Reads stay open to any logged-in user.
- [x] `GET /exercises/{id}/media` is read-only now. The fetch/store moved to the
      root-only `POST /exercises/{id}/media/refresh`.
- [ ] Follow-up: nothing triggers the media refresh yet, so exercises without
      stored media stay empty. Add a root action in the admin panel (or a
      batch job) that calls the refresh endpoint.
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
