# Pending work — gymhub-backend

Status after release v1.1.0 (2026-12-20): Google Health is the active provider in
production (`HEALTH_PROVIDER=google`). Everything below is still open.

## Verify in production

- [ ] Link a Google account from Settings and confirm the OAuth callback
      (`/auth/health/callback`) redirects to `/health-success`.
- [ ] Run a health sync and confirm daily metrics and workouts are stored.
- [ ] Confirm the token refresh path works after the access token expires.

## Legacy Fitbit cleanup (after production is verified)

- [ ] Remove `FITBIT_CLIENT_ID`, `FITBIT_CLIENT_SECRET` and `FITBIT_REDIRECT_URI`
      from Dokploy, local `.env` files and `.env.example`.
- [ ] Delete `app/fitbit_utils.py`, `app/health/legacy_fitbit.py`
      (`LegacyFitbitProvider`) and the `/auth/fitbit` routes.
- [ ] Remove the deprecated `*-fitbit-*` route aliases once gymhub-ai and
      gymhub-frontend no longer call them.
- [ ] Decide what to do with the `fitbit_connected` field and legacy columns
      (keep for compatibility or migrate away).

## Open decisions

- [ ] **B-04**: destructive exercise catalog endpoints still have no extra
      protection. Decide who may call them (root only, confirmation, or remove).
- [ ] `GET /exercises/{id}/media` writes to the database on a GET. Move the
      fetch/store into an explicit refresh endpoint.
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
