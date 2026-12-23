> **Backend test audit, 2026-12-23.** Original report kept as is below this header.
>
> **Findings closed by the phase 1 PR (`fix/audit-phase1-regressions`):**
> - [x] **C1** Calendar full sync deleting workouts on an empty or partial listing
> - [x] **C3** Calendar re-sync dropping stored sets
> - [x] **C2** Root catalog deletes: `reset-all` fixed; `DELETE /exercises/{id}` and `DELETE /muscles/{id}` answer 409 while sets reference the item
> - [x] **H3** Input validation: `days` overflow, inverted workout dates, unknown exercise ids, assistant roles, empty payloads and maximum lengths, set value validation; profile height bounds pinned (already enforced)
>
> **Closed by the phase 2 PR (`test/crud-lifecycle-matrix`):**
> - [x] **Appendix B** CRUD lifecycle matrix (`tests/test_crud_lifecycle.py`) for all 9 entities, with a second regular user fixture (`user_b_headers`)
> - [x] **M1** cross-user reads, updates and deletes pinned per entity (404 for workouts, weight and memory; 403 for exercise requests and root-only writes)
> - [x] **Appendix A** 401 (no token, invalid token) on all 70 protected routes and 403 on all 15 root routes (`tests/test_route_auth_matrix.py`); every one of the 76 endpoints is in the covered list guarded by `tests/test_endpoint_coverage.py`
> - [x] The 5 bugs found by the new tests are fixed in the same PR, one commit each (see "Bugs found in phase 2" at the end)
>
> Everything else (H1, H2, H4-H7, M2-M6, Low) is still open.

---

# gymhub-backend test audit (read-only)

Base: `main` @ e1ca4ea, clean clone in `/tmp/audit-backend`. Python 3.14.10 (`.python-version`, CI uses uv with that file), pinned `requirements*.txt` + `pytest-cov`.
Result: **501 passed, 0 failed, 14.8 s, 93 % line coverage (3313 stmts, 247 missed).** No skip/xfail/sleep. 638 warnings (`datetime.utcnow()` deprecation, unclosed sqlite connections in tests).
Probes (throwaway tests outside the repo) confirmed the items marked **[probed]**.

## Structural caveats
- All tests run on in-memory **SQLite** (`StaticPool`); prod is Postgres. SQLite does not enforce FKs, `ON DELETE` cascades or constraint races, so a green suite says little about those.
- 93 % coverage is line coverage; branches are not measured (`--cov-branch` would drop it). Many "covered" lines are only hit by happy-path tests.
- External APIs are mocked wholesale (`FakeHealthProvider` autouse, `requests`/`build` patched). Provider-level tests exist for Google Health, but not for Google OAuth/Calendar wire behavior.
- CLAUDE.md says `test_log_weight_upserts_same_date` is a known failure: **it passes** now; the note is stale.

## Coverage per module
| Module | Cover | Missed lines |
|---|---|---|
| auth.py | 90 % | 18, 60, 63, 65-66, 88, 135, 141 |
| calendar_utils.py | 90 % | 110, 143-144, 189, 193, 250-263, 282, 309, 332-336 |
| config.py / crypto.py / database.py | 91 / 93 / 68 % | config 19-22; crypto 27-28; database 14,22,34-38 |
| main.py | **70 %** | 70, 93-94, 106, **117-140 (orphan backfill)**, 145-179, 223-235 |
| health/google_health.py | 93 % | 69-70, 128, 281-286, 331, 366-373, 414-415, 460-461, 492 |
| health/google_http.py / tcx.py | 90 / 88 % | http 79-88,135-158; tcx 34,44-45 |
| health/{dto,errors,factory,provider,storage} | 100 % | – |
| routers/auth_routes.py | 99 % | 130 |
| routers/auth_health.py, analytics, assistant, exercise_requests, weight, feedback | 100 % | – |
| routers/exercises.py | 94 % | 67, 83-84, 103-106, 149-151, 220-222, 354-355, 459-460 |
| routers/fitbit_health.py | 96 % | 199-205 |
| routers/fitbit_sync.py | **82 %** | 449-498, 535-586, 616-680, 822-843 |
| routers/workouts.py | 92 % | 463-467, 861, 879-906, 967-976, 1143 |
| services/google_calendar.py | 97 % | 77, 96 |
| models.py, schemas.py | 100 % | – |

## CRITICAL

**C1. Calendar full-sync deletes local workouts when the provider returns an empty/partial list** — `routers/workouts.py:~985-1000`.
Full sync deletes every local workout with `google_event_id` in the last 730 days that is not in the returned event set. Only a happy "orphaned" test exists. Nothing covers: wrong/empty `selected_calendar_id`, Google returning `items: []` with no error, or a page failing midway after the first page loaded.
- calendar returns 0 items for a user with 50 synced workouts → expected: nothing deleted (or explicit guard/confirmation); currently all 50 deleted.
- page 2 raises 500 after page 1 loaded → expected: 5xx, no deletions, no partial commit.
Effort: 0.5 d (tests) + a design decision on the guard.

**C2. Root catalog deletes destroy other users' data; untested** — `routers/exercises.py:182-240, 326-355`.
`DELETE /exercises/{id}`, `DELETE /muscles/{id}` and `/exercises/reset-all` cascade to every user's `ExerciseSet`. `reset-all` bulk-deletes `Exercise`/`Muscle` with `synchronize_session=False`, bypassing ORM cascade, only own workouts are cleaned first.
- user B has a workout with sets on exercise X; root deletes X → expected: documented behavior (B's sets gone or delete refused with 409); assert B's workout still loads (no 500 from dangling `exercise`).
- `reset-all` with another user's sets present → expected: no FK error / no orphan sets on Postgres.
- `reset-all` also wipes `sync_token` but the next sync recreates catalog only for root: assert non-root sync after reset yields 0 sets, not a crash.
Only the single-user happy path is tested. Needs a Postgres run (see H6). Effort: 1 d.

**C3. Calendar re-sync rewrites sets destructively, with silent data loss** — `workouts.py:~788-880`.
On an existing workout, every `ExerciseSet` is deleted and rebuilt from the event description. For non-root users, sets whose exercise/muscle is unknown are silently `continue`d. So an unrecognised line in an edited event permanently drops sets from the DB.
- event description with one unknown exercise + two known, re-sync as non-root → expected: existing sets for the unknown exercise preserved (or sync reports skipped lines); today they are deleted.
- description edited to empty/garbled → expected: workout kept with prior sets, not wiped.
- same event fetched twice (sync idempotency): sets count unchanged, `FitbitData` single row.
Effort: 1 d.

## HIGH

**H1. Google login error paths** — `auth_routes.py:49-118`. Only `google_auth_mock` and `google_auth_failure` (status≠200). Missing:
- `requests.post` raises `Timeout`/`ConnectionError` (no `timeout=` is passed at all) → expected: 502/504 JSON, not unhandled 500.
- 200 body without `id_token`/`access_token` → expected 400/502 (currently `KeyError` → 500).
- `verify_oauth2_token` raises `ValueError` (bad audience, expired, skew >10 s) → expected 401.
- second login with no `refresh_token` in response → existing refresh token kept; email changing case; `ROOT_EMAILS` promotion on first login only.
- Error body echoes `google_response.text` to the client (info leak): assert it does not.
Effort: 0.5 d.

**H2. Refresh-token & JWT edges** — `auth.py:55-166`, `auth_routes.py:121-142`.
Tested: missing/expired/malformed access, wrong type. Not tested:
- expired refresh cookie → 401; refresh token for a deleted user → 401 `Usuario no encontrado`; refresh token signed with other key (`REFRESH_SECRET_KEY` ≠ `SECRET_KEY`).
- access token with `sub` of deleted user; token with `alg: none`/HS512 → 401.
- `decode_oauth_state` with expired state, access token used as state (type mismatch) → 400.
- cookie attributes (`HttpOnly`, `Path=/auth/refresh`, `SameSite=none; Secure` in prod) and `logout` actually clearing it.
- no refresh-token rotation/revocation exists: logout does not invalidate a stolen token (decide + test current behavior).
`get_current_root_user`: `ROOT_EMAILS` unset/with spaces (`"a@x, b@x"` → second email fails), `is_root` 0 vs email in env. Only 5 tests in `test_catalog_permissions.py`. Effort: 0.5 d.

**H3. No input-validation tests; several gaps are real bugs** — `schemas.py`, `routers/analytics.py:31,77,305,341,367,408,445`, `routers/workouts.py:233`.
- **[probed]** `GET /analytics/summary?days=100000000` → **unhandled `OverflowError` (500)**; same for all `days` params. `days=-5` → 200. Expected: 422 (`ge=1, le=3650`).
- **[probed]** `POST /workouts` with `end_time` < `start_time` → 200. Expected 422.
- **[probed]** `POST /workouts` with unknown `exercise_id` → 200 on SQLite; on Postgres an `IntegrityError` → 500. Expected 404/422 + test on Postgres.
- **[probed]** `POST /assistant/history` with `role="system"` → 200. A stored `system` message replayed by the AI server is a prompt-injection vector; expected 422 (`Literal["user","assistant"]`). Also empty/huge `content` and empty memory `key`.
- Set `value` free text (e.g. `"1e999"`, `"abc-def"`): analytics `parse_value` is tested, but through `/workouts` POST not at all.
- `PUT /auth/me` with `height_cm` 0 / -1 / 1e6. (Weight is validated: `-5` → 422, good.)
Effort: 0.5 d tests + small schema fixes.

**H4. Calendar sync parsing and timezone** — `workouts.py:~765-780`, `calendar_utils.py`.
- All-day event (`start.date`): `datetime.fromisoformat("2026-01-05").astimezone(utc)` treats it as **server-local time**, so the stored date depends on the host TZ. Test with `TZ=Pacific/Auckland` and `TZ=America/Los_Angeles` → expected same UTC date.
- Event without `start`/`end` key (not just empty) → `KeyError` → 500 for the whole sync. Expected: skip that event.
- Event with offset (`+02:00`), DST-change day, `end` < `start`, summary missing, very long description, description with `[GymHub]` but no sets, duplicated `id` across pages.
- Incremental sync with `nextSyncToken` absent in the last page (token must not be set to None silently); `410` during incremental when `all_events` was partly filled; `showDeleted` events whose workout belongs to another user (the filter uses `user_id`; add a cross-user test).
- Concurrency: two `GET /workouts/sync-all` at once → no unique constraint on `workouts.google_event_id` (`models.py`), duplicates possible. Test on Postgres with two threads.
- `update_google_calendar_event`: only 9 tests; missing: 404 on `events.update` (event deleted in Google → should re-insert and update `google_event_id`), 403 quota, 5xx retry, description > Google limit, calendar id removed.
Effort: 1.5 d.

**H5. Fitbit/Google health sync: untested branches and idempotency** — `routers/fitbit_sync.py:449-498, 535-586, 616-680, 822-843`.
Missed code: the generic `except Exception` → `FITBIT_MATCHING_FAILED` 500 path, calendar-push loops (`update_google_calendar_event` failing mid-loop must not fail the sync), the retroactive "Walk→Weights" fix (`calendar_fix_applied` one-time guard) and the stale re-match loop. Missing cases:
- calendar update raises for workout 2 of 3 → expected: sync 200, `cal_updated=2`, other data committed.
- `calendar_fix_applied` flips only on success; second run does not re-push.
- same activity `external_id` for two users → `FitbitData.fitbit_log_id` is **globally unique** (`models.py:121`; also `SleepLog.fitbit_log_id`): second user's import hits `IntegrityError`. Expected: per-(user,provider) uniqueness; test with two users.
- Google sleep upsert has no unique constraint on `(user_id, provider, external_id)`: concurrent syncs can duplicate (test with threads on Postgres).
- activity crossing midnight, DST, `duration_ms=0`, activity starting before workout `start_time` by exactly the match window boundary (±1 min), two activities matching one workout (closest wins is tested at provider level only).
- 1000+ activities / `MAX_PAGES` hit (`google_health.py:331` uncovered), `pageToken` loop that never ends.
Effort: 2 d.

**H6. Startup migrations (`main.py:70-179`) are not tested where it matters.**
`test_media_retry::media_fetched_at_is_a_startup_migration` and `test_health_models::migration_adds_columns_and_backfills_legacy_rows` cover columns + `external_id` backfill on SQLite only. Not covered (lines 117-140):
- orphan backfill of approved `exercise_requests` without `exercise_id`: existing exercise by name, muscle resolved by `muscle_name`, no muscle → skipped, name collision, 1k rows.
- every migration swallows `except Exception` → a real failure (permissions, wrong type, lock timeout) is silently ignored. Test: simulate failure, expect an error log (and ideally a failing startup for non-"already exists" errors).
- idempotence: run `apply_health_migrations` twice on a populated legacy DB; run against a DB where `fitbit_log_id` is NULL but `external_id` set.
- Postgres-specific: `ALTER TABLE ... ADD COLUMN` inside a transaction after a failed statement (rollback needed — code does `conn.rollback()`; verify), and `NOT NULL DEFAULT` on large tables.
Effort: 1 d (+ Postgres service in CI).

**H7. Media retry window and quota** — `exercises.py:21-110, 376-402`.
`media_retry` tests are good for the 14-day window. Gaps:
- YouTube returns 403 `quotaExceeded` or 5xx: the code never checks `r.status_code`, `items` is empty, and `media_fetched_at` is stamped → quota errors block retry for 14 days. Test: mock 403 → expect **no stamp** (or short retry).
- Pexels 429 / non-JSON body (`r.json()` called before status check, only caught by the generic except).
- Timeout (8 s) on both APIs → stamped as "found nothing"? Expected: not stamped.
- Boundary: exactly 14 days (`>=`), future `media_fetched_at` (clock skew), naive vs aware datetime.
- Two concurrent opens of the same exercise → two external calls (no lock). Test with `asyncio.gather` → expect 1 call.
- Exercise with no muscle; special characters in the name.
Effort: 0.5 d.

## MEDIUM

**M1. Ownership/authorization matrix is thin.** Only `update_workout_wrong_user` and `cannot_delete_others_request` use a second user. Add cross-user tests (expected 404, never 200) for: `DELETE /workouts/{id}`, `GET /workouts/{id}`, `/workouts/{id}/route`, `sync-fitbit-to-workout`, `DELETE /weight/{id}`, `DELETE /assistant/memory/{id}`, `GET /assistant/history|memory` (no other user's rows), `GET /analytics/*` (exercise_id filter, other user's sets), `exercise_requests` get/update/delete mine vs others, and a malformed JWT whose `sub` matches another user's email case-variant. Effort: 1 d.

**M2. Chat rate-limit endpoints** — `assistant.py:50-135`. Windows tested well. Missing: `POST /assistant/history` does **not enforce** the limit (only records); the AI server must. Add a contract test documenting that, plus: concurrent POSTs create two windows (no lock), `used > limit`, `reset_at` timezone suffix, `ChatUsage.window_start` NULL legacy rows, non-user roles never counted, `CHAT_HISTORY_LIMIT` boundary (limit, limit+1), memory key upsert case-sensitivity/whitespace, memory growth cap. Effort: 0.5 d.

**M3. Google Calendar service** — `services/google_calendar.py` (9 tests). Add: credentials with expired access + valid refresh persisted back to DB, `RefreshError` → user marked as needing re-auth, `selected_calendar_id` for a calendar the user lost access to.

**M4. Health token encryption** — `crypto.py`. Good unit tests. Missing: key rotation (old ciphertext + new key → `EncryptionKeyError` surfaced as 5xx? expected: controlled "reconnect required"), a corrupted ciphertext row breaks list endpoints for that user, whitespace in key, `google_access_token`/`google_refresh_token` in `UserTokens` are likely **not** encrypted (only health tokens): confirm and test/decide.

**M5. Analytics** — 100 % line cover but few boundaries: `days=1`, DST week boundaries in `_iso_weeks_in_range` (year change, ISO week 53), sets with `value="0"`/negative/`"12-15"`, workouts exactly at cutoff, large datasets (10k sets) for performance, other user's data exclusion, `muscle_id` unknown → expected 404/empty.

**M6. Exercise requests** — 42 tests, good state-machine coverage. Add: concurrent approve of same request (two roots), approve with a name differing only by case/whitespace (409 vs duplicate), `muscle_name` normalization, request spam limit per user.

## LOW

- **Weak assertions**: `workouts_calendar` tests that mock `build()` assert status + call counts but rarely the DB end state (e.g. `sync_all_http_error_410_falls_back_to_full`, `reformat_*`). `test_parse_*` and `list_calendars_creds_fail` assert only status. `test_main` `docs_*` check status only.
- **Mocks that hide behavior**: `FakeHealthProvider` is autouse for every test, so router tests never exercise the real provider error mapping; only `test_google_health_provider.py` does. Add 2-3 end-to-end tests that run router + real `GoogleHealthProvider` with `responses`/`requests-mock` (401→refresh→retry, 429 `Retry-After`, 500, malformed JSON).
- **Deprecations/flakiness risks**: `datetime.utcnow()` is used in the app (`auth.py`, `workouts.py:571,734`, `analytics.py`, `assistant.py`) and in tests; Python 3.14 warns (638 warnings). Time-dependent tests rely on `date.today()`/`utcnow()` (fixed-window tests in `test_assistant.py` are OK, `test_weight` uses relative dates). Add `freezegun`/time injection to avoid midnight-UTC flakes. Unclosed sqlite connections (`ResourceWarning`) indicate fixtures not disposing engines.
- **Dead tests**: none found (no skip/xfail). `test_health_anonymize.py` (430 lines) tests a tooling script, not product code; keep but separate marker.
- **No branch coverage, no CI coverage floor**: add `--cov-branch --cov-fail-under=90`.
- `database.py` 68 %: Postgres URL normalization (`postgres://` → `postgresql://`) untested (3-line test).

## Suggested order
1. C1, C3, H3 (data-loss and 500s, cheapest fixes) ~3 d. 2. C2, H6 on a Postgres CI service ~2 d. 3. H1, H2, H7 (~1.5 d). 4. H4, H5 (~3.5 d). 5. M/L items opportunistically.
Total ≈ 11-13 days; the Postgres-in-CI job unlocks C2, H4 concurrency, H5 uniqueness and H6 at once.

---

## Endpoint inventory matrix (appendix)

Built from the 76 `APIRoute`s of every router (HEAD/OPTIONS excluded; same count as `app.openapi()` paths, 60 paths) and **measured, not guessed**: a recorder plugin wrapped `httpx.AsyncClient.send` during the full suite (501 passed) and logged method, path, whether an `Authorization` header was sent, status code and test file for every request, then matched each request to its route.

Columns: **Auth** = dependency (`user` = `get_current_user`, `root` = `get_current_root_user`, `none` = public). **Happy** = a 2xx/3xx was returned in some test. **401 no/bad token** = a request without a header got 401 / a request with a header got 401. **403** = a non-root got 403 (root routes only). **404** = a 404 was observed on a `{id}` route. **422** = a 400/422 was observed (routes with body/query/path params). `N/A` = column does not apply. "full" = every applicable column is `y`.

Caveats: (1) the 404 column shows that a 404 was returned, **not** that it was for another user's resource (cross-user cases are listed in M1). (2) 401 `n/n` on a `user` route means no test sends a missing or invalid token there; they rely on the shared `get_current_user` dependency, which is tested via `/auth/me` and `/workouts`. (3) The 403 column only checks the status, not that data was unchanged.

**Totals: 76 endpoints, 0 with no test at all, 7 fully covered, 69 partially covered.** Missing happy path: `GET /workouts/{workout_id}` (only the 404 is tested, via `google_health_routers`).
**Update after phase 2:** the 401 (no/invalid token) and 403 (non-root) columns are now `y` for every applicable row, because `test_route_auth_matrix.py` derives them from the dependency tree of each route (70 protected, 15 of them root-only, 6 public listed explicitly). `GET /workouts/{workout_id}` has a happy path. `endpoint_coverage.py` lists all 76 endpoints and `test_endpoint_coverage.py` fails when a routed METHOD + path is not in it. The 404 and 422 columns, and the "other user" cases, are covered for the CRUD entities only (see Appendix B); the rest of the table above is the phase 0 measurement and was not re-measured.

Pattern of the gaps (before phase 2): 401 without/with bad token is tested on few of the 70 authenticated routes (19 have a no-token test, 5 a bad-token test, 22 have either), 422 on read endpoints with `days` is never tested (see H3), and `403` is missing for `reject`, `admin-edit` and `reformat-all`.

| Method | Path | Auth | Happy | 401 no/bad | 403 | 404 | 422 | Test files | Status |
|---|---|---|---|---|---|---|---|---|---|
| GET | `/analytics/exercise-history/{exercise_id}` | user | y | n/n | N/A | n | n | analytics | partial |
| GET | `/analytics/frequency` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/max-lifts` | user | y | n/n | N/A | N/A | N/A | analytics | partial |
| GET | `/analytics/muscle-balance` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/session-durations` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/summary` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/volume-trend` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/weight-progress` | user | y | n/n | N/A | N/A | n | analytics | partial |
| GET | `/analytics/workout-frequency` | user | y | n/n | N/A | N/A | n | analytics | partial |
| DELETE | `/assistant/history` | user | y | n/n | N/A | N/A | N/A | assistant | partial |
| GET | `/assistant/history` | user | y | n/n | N/A | N/A | N/A | assistant | partial |
| POST | `/assistant/history` | user | y | n/n | N/A | N/A | n | assistant | partial |
| GET | `/assistant/memory` | user | y | n/n | N/A | N/A | N/A | assistant | partial |
| POST | `/assistant/memory` | user | y | n/n | N/A | N/A | n | assistant | partial |
| DELETE | `/assistant/memory/{memory_id}` | user | y | n/n | N/A | y | n | assistant | partial |
| GET | `/assistant/usage` | user | y | n/n | N/A | N/A | N/A | assistant | partial |
| POST | `/auth/google` | none | y | N/A | N/A | N/A | y | auth | full |
| DELETE | `/auth/health` | user | y | n/n | N/A | N/A | N/A | auth_health | partial |
| GET | `/auth/health` | user | y | y/n | N/A | N/A | N/A | auth_health | partial |
| GET | `/auth/health/callback` | none | y | N/A | N/A | N/A | y | auth_health | full |
| GET | `/auth/health/status` | user | y | n/n | N/A | N/A | N/A | auth_health | partial |
| POST | `/auth/logout` | none | y | N/A | N/A | N/A | N/A | auth | full |
| GET | `/auth/me` | user | y | y/y | N/A | N/A | N/A | auth, auth_health | full |
| PUT | `/auth/me` | user | y | n/n | N/A | N/A | n | auth | partial |
| POST | `/auth/refresh` | none | y | N/A | N/A | N/A | N/A | auth | full |
| GET | `/exercise-requests` | root | y | n/n | y | N/A | n | exercise_requests | partial |
| POST | `/exercise-requests` | user | y | n/n | N/A | N/A | y | exercise_requests | partial |
| GET | `/exercise-requests/my` | user | y | n/n | N/A | N/A | N/A | exercise_requests | partial |
| DELETE | `/exercise-requests/{request_id}` | user | y | n/n | N/A | y | y | exercise_requests | partial |
| PUT | `/exercise-requests/{request_id}` | user | y | n/n | N/A | y | y | exercise_requests | partial |
| PUT | `/exercise-requests/{request_id}/admin-edit` | root | y | n/n | n | y | y | exercise_requests | partial |
| PUT | `/exercise-requests/{request_id}/approve` | root | y | n/n | y | y | y | exercise_requests | partial |
| PUT | `/exercise-requests/{request_id}/reject` | root | y | n/n | n | y | y | exercise_requests | partial |
| GET | `/exercises` | user | y | y/n | N/A | N/A | n | catalog_permissions, exercises | partial |
| POST | `/exercises` | root | y | y/n | y | N/A | y | catalog_permissions, exercises | partial |
| POST | `/exercises/cleanup-unused` | root | y | y/n | y | N/A | N/A | catalog_permissions, exercises | partial |
| POST | `/exercises/reset-all` | root | y | y/n | y | N/A | N/A | catalog_permissions, exercises | partial |
| POST | `/exercises/standardize` | root | y | y/n | y | N/A | y | catalog_permissions, exercises | partial |
| GET | `/exercises/unique` | user | y | n/n | N/A | N/A | N/A | catalog_permissions, exercises | partial |
| DELETE | `/exercises/{exercise_id}` | root | y | y/n | y | y | n | catalog_permissions, exercises | partial |
| PUT | `/exercises/{exercise_id}` | root | y | y/n | y | y | y | catalog_permissions, exercises | partial |
| GET | `/exercises/{exercise_id}/media` | user | y | n/n | N/A | y | n | exercises, media_retry | partial |
| GET | `/feedback/` | root | y | n/n | y | N/A | N/A | feedback | partial |
| POST | `/feedback/` | user | y | y/n | N/A | N/A | n | feedback | partial |
| GET | `/health` | none | y | N/A | N/A | N/A | N/A | main | full |
| GET | `/health/daily` | user | y | n/n | N/A | N/A | n | fitbit_health | partial |
| GET | `/health/sleep` | user | y | n/n | N/A | N/A | n | fitbit_health | partial |
| POST | `/health/sync` | user | y | n/n | N/A | N/A | n | fitbit_health, google_health_routers | partial |
| GET | `/health/sync-status` | user | y | n/n | N/A | N/A | N/A | fitbit_health | partial |
| GET | `/muscles` | none | y | N/A | N/A | N/A | N/A | catalog_permissions, exercises | full |
| POST | `/muscles` | root | y | y/n | y | N/A | y | catalog_permissions, exercises | partial |
| DELETE | `/muscles/{muscle_id}` | root | y | y/n | y | y | n | catalog_permissions, exercises | partial |
| PUT | `/muscles/{muscle_id}` | root | y | y/n | y | y | y | catalog_permissions, exercises | partial |
| GET | `/weight/` | user | y | y/n | N/A | N/A | n | weight | partial |
| POST | `/weight/` | user | y | y/n | N/A | N/A | n | weight | partial |
| DELETE | `/weight/{entry_id}` | user | y | y/n | N/A | y | n | weight | partial |
| GET | `/workouts` | user | y | y/y | N/A | N/A | n | auth, workouts | partial |
| POST | `/workouts` | user | y | y/n | N/A | N/A | n | workouts | partial |
| GET | `/workouts/calendars` | user | y | n/y | N/A | N/A | N/A | workouts, workouts_calendar | partial |
| GET | `/workouts/cardio-pending` | user | y | n/n | N/A | N/A | N/A | workouts, workouts_calendar | partial |
| POST | `/workouts/create-calendar` | user | y | n/y | N/A | N/A | n | workouts, workouts_calendar | partial |
| GET | `/workouts/health-pending` | user | y | n/n | N/A | N/A | n | fitbit_sync, google_health_routers | partial |
| POST | `/workouts/reformat-all` | root | y | n/n | n | N/A | N/A | workouts, workouts_calendar | partial |
| POST | `/workouts/reformat-last/{n}` | user | y | n/n | N/A | n | y | workouts, workouts_calendar | partial |
| POST | `/workouts/set-calendar` | user | y | n/n | N/A | N/A | n | workouts | partial |
| GET | `/workouts/sync-all` | user | y | y/n | N/A | N/A | N/A | workouts, workouts_calendar | partial |
| POST | `/workouts/sync-cardio-to-calendar` | user | y | n/y | N/A | N/A | n | workouts, workouts_calendar | partial |
| POST | `/workouts/sync-gps-flags` | user | y | n/n | N/A | N/A | N/A | fitbit_sync | partial |
| POST | `/workouts/sync-health-bulk` | user | y | n/n | N/A | N/A | n | fitbit_sync, google_health_routers | partial |
| POST | `/workouts/sync-health-create-missing` | user | y | n/n | N/A | N/A | n | fitbit_sync, google_health_routers | partial |
| GET | `/workouts/test-parse` | user | y | n/n | N/A | N/A | N/A | workouts, workouts_calendar | partial |
| DELETE | `/workouts/{workout_id}` | user | y | n/n | N/A | y | n | workouts, workouts_calendar | partial |
| GET | `/workouts/{workout_id}` | user | n | n/n | N/A | y | n | google_health_routers | partial |
| PUT | `/workouts/{workout_id}` | user | y | n/n | N/A | y | n | workouts, workouts_calendar | partial |
| GET | `/workouts/{workout_id}/route` | user | y | n/n | N/A | y | y | fitbit_sync | partial |
| POST | `/workouts/{workout_id}/sync-health` | user | y | n/n | N/A | y | y | fitbit_sync, google_health_routers | partial |

---

## Appendix B. CRUD coverage per entity (course ch. 4.4.4)

Measured with the same recorder (501 tests), now logging the test id and order. A cell is the **number of tests** that do the sequence *inside one test*: write that succeeded, followed by a GET of the same entity (the read-back oracle). `0` = never done. Heuristic: a test that asserts only on the write response counts as no oracle, which is exactly the weakness 4.4.4 describes.

| Entity | create→read | update→read | delete→read | delete→read is **404** | update/delete nonexistent→404 | delete twice | create incomplete→4xx | read w/o permission | write w/o permission |
|---|---|---|---|---|---|---|---|---|---|
| workouts | 5 | **0** | 1 | **0** | 3 | **0** | 2 | 8 | 6 |
| muscles | **0** | **0** | **0** | **0** | 3 | **0** | 2 | 0 | 4 |
| exercises | **0** | **0** | **0** | **0** | 4 | **0** | 1 | 1 | 3 |
| exercise-requests | 3 | **0** | **0** | **0** | 6 | **0** | 3 | 1 | 4 |
| weight | 4 | **0** | 1 | **0** | 1 | **0** | **0** | 1 | 2 |
| assistant memory | 2 | **0** | 1 | **0** | 1 | **0** | **0** | 0 | 0 |
| assistant history | 2 | n/a | 1 | n/a | n/a | **0** | **0** | 0 | 0 |
| user profile (`/auth/me`) | n/a | **0** | n/a | n/a | n/a | n/a | **0** | 6 | 0 |
| feedback | 1 | n/a | n/a | n/a | n/a | n/a | **0** | 1 | 1 |

**After phase 2** every cell above is covered by `tests/test_crud_lifecycle.py` except those that do not apply: weight and assistant memory are upserts (update = second POST, no "update missing"), assistant history has only "clear all" (idempotent, 204 twice), the profile has no create/delete, feedback has no update/delete, and muscles/exercises are root-only catalogs (a regular user gets 403 and may read). Each omission is explained in the file. The "before" numbers are kept below for the record.

Findings from the table (before phase 2):
- **No entity has "update → read back" nor "delete → read gives 404" nor "delete twice".** Updates and deletes are verified only through the response body, which can be right while the DB is not (this matters most for C3/C2: destructive rewrites go unnoticed).
- **Catalog (muscles, exercises)** has no create→read check at all: tests assert the POST response only.
- `weight`, `memory`, `history`, `profile`, `feedback` accept incomplete/invalid input untested (and probes showed invalid roles, negative heights, reversed workout dates are accepted).
- Not-allowed operations exist mostly for 404 on missing ids and for 401/403 on writes; "read another user's data" is nearly absent (M1).
- Cheapest fix: one parametrized `test_crud_lifecycle[entity]` (create → GET → update → GET → delete → GET 404 → delete again 404 → update 404) plus a second user attempting the same, ~1 day for all 9 entities.

## Appendix C. Findings mapped to the course techniques (ch. 4)

| Technique (section) | What the audit shows | Findings |
|---|---|---|
| Test oracle (4.2.1) | Many tests oracle = status code or the write response, not an independent read-back; `sync_all` tests mock `build()` and check call counts | Low "weak assertions", App. B |
| Levels and pyramid (4.3, 4.3.7) | 501 tests, almost all API-level against SQLite with `FakeHealthProvider` autouse: few true unit tests (only `calendar_utils`, `crypto`, parsers), almost no integration with real DB/provider; no system/e2e on Postgres | Structural caveats, H5, H6 |
| Test doubles (4.3.6) | External APIs are doubled well at provider level (Google Health), but doubles never fail realistically for Google OAuth/Calendar, YouTube and Pexels (timeouts, 403 quota, 5xx, malformed JSON). The autouse fake hides real error mapping | H1, H4, H7, Low |
| Equivalence partitions (4.4.1) | Input classes not partitioned: set `value` formats, roles, measurement units, event types (timed / all-day / cancelled / recurring), tagged vs untagged descriptions | H3, H4 |
| Boundary values (4.4.2) | `days` 0/-1/huge, exactly 14 days for media, chat window edges at limit/limit+1, history limit, `start == end`, match window ±1 min | H3, H7, M2, M5 |
| Pair-wise (4.4.3) | Calendar sync has independent factors never combined: {first/incremental/410} × {root/non-root} × {tagged/untagged} × {existing/new workout} × {with/without fitbit block}. Worth a pairwise table instead of 49 hand-written tests | C3, H4, H5 |
| CRUD (4.4.4) | See Appendix B | App. B, M1 |
| Known errors / domain (4.4.5) | Domain risks not targeted: time zones and all-day events, DST, ISO week 53, wearable late-arriving data, provider id uniqueness, quota exhaustion. Each bug found here should become a regression test first | H4, H5, H7, M5 |
| Coverage false security (4.4.6) | 93 % lines yet the probes found a 500 (`days` overflow), accepted invalid data and a destructive sync with no test; branch coverage not measured; line-covered routes still lack 401/403/404/422 cases (7 of 76 endpoints fully covered) | Coverage table, endpoint matrix, Low |

## Bugs found in phase 2 (all fixed in the same PR)

| Test | Behavior before | Now |
|---|---|---|
| `test_weight_rejects_a_malformed_date` (+ `test_log_weight_rejects_invalid_dates`) | `POST /weight/` stored `"not-a-date"` as the date (201) | 422 unless the date is a real `YYYY-MM-DD` day (the format the frontend and the AI MCP send) |
| `test_exercise_request_update_rejects_unknown_muscle` (+ admin-edit twin) | `PUT /exercise-requests/{id}` (and `/admin-edit`) accepted a `muscle_id` that does not exist | 404 "Muscle not found", nothing written |
| `test_exercise_request_update_rejects_empty_name` | `PUT /exercise-requests/{id}` accepted `exercise_name: ""` | 422 (trimmed, at least 1 character) |
| `test_exercise_request_create_rejects_blank_name` | `POST /exercise-requests` accepted `"   "` and stored `""` | 422; names are trimmed. The catalog has no maximum name length, so none was added |
| `test_feedback_message_has_a_length_limit` (+ boundary tests in `test_feedback.py`) | `POST /feedback/` accepted 100 000 characters | 422 above `FEEDBACK_MAX_LENGTH = 2000` (2000 accepted, 2001 refused) |

Noted, not changed (product decision): `POST /workouts` accepts an empty title and an empty set list.
