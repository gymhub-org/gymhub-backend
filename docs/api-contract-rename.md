# API contract rename: Fitbit names to provider-neutral names

Applies to gymhub-backend, gymhub-frontend and gymhub-ai, which must ship in the **same release**.
There are no compatibility aliases: the old names no longer appear in any response, and request
bodies only accept the new names. **URL paths did not change.**

## Fields

| Old | New | Where it appears |
|---|---|---|
| `fitbit_data` | `health_data` | `Workout` object: `GET /workouts`, `GET /workouts/{id}`, and every endpoint returning a `Workout` (`POST`/`PUT /workouts...`) |
| `fitbit_data.fitbit_log_id` | `health_data.health_log_id` | same objects; also the top-level body of `POST /workouts/{id}/sync-health` (a `HealthData`) |
| `fitbit_log_id` (sleep) | `health_log_id` | each item of `GET /health/sleep` |
| `fitbit_connected` | removed, use `health_connected` | `GET /auth/me` |
| `parsed_fitbit` | `parsed_health` | each item of `GET /workouts/test-parse` |
| `skipped: "fitbit_not_connected"` | `skipped: "health_not_connected"` | `POST /workouts/sync-health-bulk` |

`health_connected` already existed. Its meaning differs from the removed `fitbit_connected`: it is
true only when Google Health is linked. A user with only legacy Fitbit tokens now gets
`health_connected: false` and `health_reconnect_required: true` (before, `fitbit_connected` was true
for them). Clients must key the "connect" prompt on `health_connected` and
`health_reconnect_required`.

Other fields of the activity object (`calories`, `heart_rate_avg`, `duration_ms`, `distance_km`,
`elevation_gain_m`, `activity_name`, `azm_*`, `has_gps`, `id`, `workout_id`) are unchanged.

## Sync error stages (`detail.stage`, `issues[].stage`)

| Old | New |
|---|---|
| `fitbit_auth` | `health_auth` |
| `fitbit_api` | `health_api` |

`google_calendar`, `processing` and `database_persistence` are unchanged. Returned by
`POST /workouts/sync-health-bulk`, `sync-health-create-missing`, `/{id}/sync-health` and `/health/sync`.

## Error codes (`detail.code`, `issues[].code`)

| Old | New | Notes |
|---|---|---|
| `FITBIT_API_RATE_LIMITED` | `GOOGLE_HEALTH_RATE_LIMITED` | duplicate of the existing Google code |
| `FITBIT_ACTIVITY_PROCESSING_FAILED` | `GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED` | duplicate of the code the provider already raised |
| `FITBIT_MATCHING_FAILED` | `HEALTH_MATCHING_FAILED` | |
| `FITBIT_PROCESSING_FAILED` | `HEALTH_PROCESSING_FAILED` | |
| `FITBIT_PERSISTENCE_FAILED` | `HEALTH_PERSISTENCE_FAILED` | |

Codes that were only in the message table and are never emitted anymore (the legacy provider is
gone) were dropped: `FITBIT_REAUTH_REQUIRED`, `FITBIT_API_UNAVAILABLE`, `FITBIT_API_REJECTED` and
`FITBIT_RESPONSE_INVALID` (covered by the matching `GOOGLE_HEALTH_*` codes) and
`FITBIT_AUTH_UNAVAILABLE`, `FITBIT_AUTH_TIMEOUT`, `FITBIT_API_TIMEOUT` (no equivalent, never emitted).
Existing `GOOGLE_HEALTH_*` codes are unchanged.

## Free-text messages

User-visible `message` / `detail` strings no longer say "Fitbit" (for example
`"Fitbit not connected"` is now `"Health provider not connected"`, and `/health/sync` returns
`{"error": "Health provider not connected"}`). Do not match on them; use `code`/`stage`.

## OpenAPI (generated clients)

- Schemas renamed: `FitbitData` -> `HealthData`, `FitbitBulkSyncResponse` -> `HealthBulkSyncResponse`,
  `FitbitCreateMissingResponse` -> `HealthCreateMissingResponse`, `CreatedFitbitActivity` ->
  `CreatedHealthActivity`. Enum `ServerSyncStage`: `FITBIT_AUTH`/`FITBIT_API` -> `HEALTH_AUTH`/`HEALTH_API`.
- Operation ids changed with the handler names: `list_fitbit_pending` -> `list_health_pending`,
  `sync_fitbit_bulk` -> `sync_health_bulk`, `sync_fitbit_create_missing` -> `sync_health_create_missing`,
  `sync_fitbit_to_workout` -> `sync_health_to_workout`. The OpenAPI tag `fitbit` is now `health`.
- Router modules renamed (no URL change): `routers/fitbit_sync.py` -> `routers/workout_health_sync.py`
  (`/workouts/*` health routes), `routers/fitbit_health.py` -> `routers/health_metrics.py`
  (`/health/*`).

## Intentionally unchanged (stored data, not the API)

- DB tables/columns and ORM attributes: table `fitbit_data` (model `FitbitData`, relationship
  `Workout.fitbit_data`), columns `fitbit_log_id` (`fitbit_data`, `sleep_logs`), `fitbit_id`,
  `fitbit_access_token`, `fitbit_refresh_token` (`user_tokens`). The schemas map them to the new API names. A column rename needs a migration (follow-up).
- Stored value `provider='fitbit_legacy'` (the `sleep_logs`, `daily_health` and `fitbit_data`
  column defaults and the startup backfill in `app/main.py`).
- Google Calendar blocks: parsing of `[Fitbit]` / `[Fitbit Metrics]` and of "Actividad sincronizada
  automáticamente desde Fitbit", which the cardio push (`/workouts/sync-cardio-to-calendar`) still writes
  so existing parsing keeps working.
