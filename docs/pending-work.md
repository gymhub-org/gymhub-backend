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
      and model `HealthData` (table `fitbit_data`), relationship `Workout.fitbit_data`, columns
      `fitbit_data.fitbit_log_id` and `sleep_logs.fitbit_log_id`, `user_tokens.fitbit_id` /
      `fitbit_access_token` / `fitbit_refresh_token` (cleared and unread since revision 0007: drop them in a later release), and the `fitbit_legacy` provider value.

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
      remove the calendar dependency. Spec: `docs/new-implementations/exercise-catalog.md`
      in gymhub-org/.github. Phase 1: [x] 1a `app/catalog/` package and backfill (rollback:
      revert the code, the new tables and nullable columns are inert); [x] 1b catalog API (`slug`, `display_name`, `GET /exercises/resolve`, `PUT /users/me/locale`, Google locale at first login);
      [x] 1d set model schema + backfill; [x] 1e tracking-type validation + REST dual-write; [x] 1f set-model analytics; [x] 1g cardio service and migration; Phase 2: [x] 2a Calendar sync through `catalog.resolve_*`; [x] 2c Calendar set notation (backend); [x] 2c `/exercises/standardize` as `catalog.merge`; [x] 3a sync creates pending exercises only (list/approve; frontend list is 3b); [x] Calendar rewrite tool (backup / dry-run + verify / apply / restore; production run pending, owner approval); [x] 6a `GET /exercises/{id}` detail (muscles with roles, info codes, instructions with `en` fallback); [x] 4a library import (`catalog.import_catalog`, vendored free-exercise-db snapshot; run `scripts/import_catalog.py` dry run first, owner applies after a dump); [x] 3c `ON DELETE RESTRICT` (rehearsed on PostgreSQL 18); [x] 2b owner history mapping tool (production apply pending, owner approval + `pg_dump`); 1c and 1h (AI resolver, clients) are merged too.
- [ ] Catalog phase 5 removal (`feat/admin-catalog-review` only deprecates). Remove in this order, one release apart:
      (1) frontend stops calling `createMuscle/updateMuscle/deleteMuscle/createExercise/updateExercise/deleteExercise`
      (`src/services/exercise.ts`, used by `components/settings/ExerciseLibrary.tsx`, which becomes a read-only list) and
      `workoutService.resetAll` (`DataResetPanel.tsx`); (2) check the `deprecated catalog endpoint called` log is silent;
      (3) delete the 7 endpoints and their tests (`test_catalog_deletes`, `test_catalog_permissions`, parts of `test_exercises`,
      `test_restrict_foreign_keys` and `test_calendar_sync_regressions` use `reset-all`). `gymhub-mcp` calls none of them (it only reads
      `/muscles` and posts `/exercise-requests`); its OpenAPI contract snapshot (`tests/contract/openapi.json`) must be refreshed
      because the `deprecated` flags change the schema. Decision taken without the owner: `reset-all` is deprecated like the
      rest, not removed now, because the frontend panel still calls it.
- [ ] Catalog 4c (`feat/catalog-search`): backend `GET /exercises/search` is done; the frontend search/browse screen over it is pending
      (spec 4c is a frontend row). Decision taken without the owner: `muscle` filters the exercise's primary muscle only (not secondary roles).
- [ ] Catalog 4b (translations, `feat/catalog-translations-es`): `app/i18n/locales/es/catalog.json` has the Spanish name,
      aliases and steps of the 713 library entries; only the 46 linked to the owner's exercises are `reviewed: true`.
      The other 667 are machine generated: review them in the PR or over time (set `reviewed` to true when checked). Pending:
      owner review of the machine-generated names (units in some steps still say "pulgadas").
- [ ] Catalog: exercises inserted after startup get their slug and `es` name row from the insert hooks,
      but a row inserted by raw SQL only gets them at the next start (backfill is idempotent).
      Spec 2.1 says legacy exercises get one `primary` `exercise_muscles` row; PR 1a does not
      create them (spec 4a does, together with the rest of the table's data).
- [ ] **Pre-flight for the catalog and set-model PRs (production, read-only, owner)**: distribution of
      `measurement`, rows whose `value` is not a number, exercise and set counts, the `cardio`
      exercise and its sets, `\d exercises` and `\d exercise_sets` (constraint names for Phase 3c).
      Numbers are pending.
- [ ] Map an open exercise library (e.g. wger or free-exercise-db) onto the
      current exercises.
