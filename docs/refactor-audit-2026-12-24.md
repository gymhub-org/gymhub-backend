# Backend refactor audit, 2026-12-24

Re-audit of `docs/new-implementations/refactor-plan.md` (gymhub-org/.github, written 2026-12-20 against
`026905c`) against `origin/main` `103db11`. Figures come from `wc -l`, `ast` function lengths and `rg` counts.
Pass 1 is **behavior-preserving**: no URL, response shape, table, column or Calendar format changes.

## Already done since the plan

| Plan item | State |
|---|---|
| Catalog package with ports of its own (`app/catalog/`) | Done: identity, names, resolver, merge, importer, search, translations, detail. |
| Cardio-set creation triplicated | Done: `app/services/cardio.py` (`record_cardio_set`); 2 call sites left in the two sync routers. |
| Health ports and adapters (`app/health/`), Google Health | Done (units 2-8). Fitbit sync routers renamed to `workout_health_sync.py`, `auth_health.py`. |
| Set model, set notation, set values | Done: `set_model.py`, `set_notation.py`, `set_values.py`, `set_metrics.py`. |
| `end_date` filter, `exercise-history` window, `volume-trend` | Done (B-01, B-05, B-06). |
| Muscle list defined three times | Now one `catalog/legacy.py` vocabulary plus `VALID_MUSCLES` in `routers/exercises.py` (seed only). |
| `GET /muscles` writes on read | Done: seeding runs at startup (`seed_muscles`). |
| Manual catalog CRUD | Deprecated (phase 5); removal waits for the frontend. |

## Measurements now

| Item | Plan (12-20) | Now |
|---|---|---|
| `routers/workouts.py` | 1154 lines | **1210** |
| `routers/workout_health_sync.py` (was `fitbit_sync.py`) | 1183 | **1100** |
| `routers/exercises.py` | 633 | **685** |
| `routers/analytics.py` | 535 | 535 |
| `.query(` calls in `app/` / in `routers/` | 145 / 145 | **179 / 129** |
| `os.getenv`/`os.environ` outside `config.py` | 30 | **18** |
| `datetime.utcnow` | 34 | **39** |
| `except Exception` | n/a | 44 |
| `response_model=dict/List[dict]/list` | n/a | 25 |

God functions (ast, lines): `workouts.sync_all_from_calendar` **476**; `workout_health_sync.sync_health_bulk` **429**;
`sync_health_create_missing` 164; `calendar_utils.generate_calendar_description` 113; `workouts.update_workout` 84;
`auth_routes.google_auth` 79; `calendar_utils.parse_calendar_description` 77; `calendar_rewrite.apply` 76.

## Findings

### 1. Business logic in routers (highest value)

- **Calendar import** lives in the route `GET /workouts/sync-all` (`routers/workouts.py:609-1085`, 476 lines): event
  fetch, incremental sync token, event filter, parsing, catalog matching, persistence, prune, sync-token store. Tested
  only through the route (`test_workouts_calendar`, `test_calendar_sync_regressions`, `test_calendar_catalog`).
- **Health sync** `sync_health_bulk` (429 lines) and `sync_health_create_missing` (164 lines) in
  `routers/workout_health_sync.py` mix activity collection, matching, persistence and Calendar write-back.
- **Calendar plumbing** in `routers/workouts.py:35-158` (correlation ids, diagnostic log, failure mapping) is duplicated
  in `workout_health_sync.py:51-110` (`_canonical_correlation_id`, `_sync_log`, `_raise_sync_failure`): two copies of one idea.
- **Exercise media** (`routers/exercises.py:39-108, 564-626`): YouTube and Pexels HTTP calls, retry window and writes
  inside the router.
- **Catalog admin** in `routers/exercises.py`: `reset-all`, `cleanup-unused`, `standardize`, pending list/approve, muscle
  and exercise CRUD, search, resolve and detail all in one 685-line file (32 `.query(` calls).
- **Analytics** (`routers/analytics.py`): `_compute_*`, `_set_rows`, `_iso_weeks_in_range` are pure or near-pure but live
  next to the routes; `get_max_lifts` is 70 lines of query plus rules.

### 2. Duplicated logic

- Sync diagnostics helpers (above), 2 copies, ~60 lines each.
- Calendar description parse/generate: `calendar_utils.py` (427) and `services/google_calendar.py` `build_workout_description`
  (68 lines) both build description text; `workouts.py:1167-1170` hand-writes a third `[GymHub]...[Fitbit]` block.
  Legacy formats stay (owner's Calendar rewrite is pending), so only the duplication, not the formats, can move.
- Hand-written `health_data` get-or-create (`db.query(FitbitData)...first()` then `FitbitData(workout_id=...)`):
  `workouts.py:463-468`, `workout_health_sync.py:498, 863, 973-978`.

### 3. Fitbit-named leftovers in code (tables stay)

- ORM class `models.FitbitData` (table `fitbit_data`): ~45 references across `workouts`, `workout_health_sync`,
  `analytics`, `exercises`, `calendar_utils`, `google_calendar`, `cardio`, `health/storage`. Provider-neutral name `HealthData`
  with the same `__tablename__` is a code-only rename.
- `calendar_utils._parse_fitbit_section` and the `[Fitbit]` markers are the **legacy Calendar format**: untouchable now.
- Docstrings and comments that say "Fitbit" for what is any provider (`health/provider.py`, `health/errors.py`, `schemas.py`).

### 4. Dead code

Small: `schemas.TokenData` (unused), `set_model._complete_new_set` (unused), `GET /workouts/test-parse` (a debug route
open to any user, 64 lines; removing it is an endpoint change, so it is flagged for the owner, not removed in pass 1).
`ruff` is clean (no unused imports).

### 5. Missing module boundaries

- No feature packages for `workouts`, `analytics`, `exercises`/admin, `assistant`, `weight`, `feedback`; `app/services/`
  is 3 unrelated modules. `app/health/` and `app/catalog/` are the pattern (public interface through `__init__`).
- Routers import `calendar_utils`, `services.google_calendar` and `models` directly; `health` is reached through
  `get_health_provider` (good).
- `main.py` (277) still carries startup `ALTER TABLE` blocks (Alembic migration is a later phase; no schema work now).

### 6. Hygiene

- 18 `os.getenv` outside `config.py` (`auth_routes` 4, `exercises` 3, `main` 3, `auth` 3, `google_calendar` 2...).
- 39 `datetime.utcnow` (analytics 10, models 7, workout_health_sync 4...): deprecated since 3.12, naive values must stay.
- 44 broad `except Exception`; 25 untyped `response_model` (`dict`/`list`).

## Ranking (value / risk)

| # | Item | Value | Risk | Pass 1 |
|---|---|---|---|---|
| 1 | Extract the Calendar import use case out of `sync_all_from_calendar` into `app/calendar_import/` | Very high | Med (well tested through the route) | **PR 1-2** |
| 2 | Extract `sync_health_bulk`/`create_missing` into `app/health_sync/` and share sync diagnostics with workouts | Very high | Med-High | **PR 3-4** |
| 3 | Split `routers/exercises.py`: media service + admin router | High | Low | **PR 5** |
| 4 | Pure analytics domain (`app/analytics/`) | Med | Low | **PR 6** |
| 5 | `FitbitData` -> `HealthData` class rename (table kept), dead code, get-or-create helper | Med | Low | with PR 4/6 or pass 2 |
| 6 | `os.getenv` -> `settings`, `utcnow` -> one clock helper, broad excepts | Med | Low | pass 2 |
| 7 | Workout CRUD slice (`app/workouts/`) + repository | Med | Med | pass 2 |
| 8 | Typed responses instead of `dict`; assistant/weight/feedback slices | Low-Med | Low | pass 2 |
| 9 | `test-parse` removal, Alembic, `models.py` split | needs owner / schema | - | not in this pass |

## Pass 1 result and what is left for pass 2

Pass 1 (six behavior-preserving PRs, no schema change, legacy Calendar formats and deprecated endpoints untouched):

| PR | Branch | Moved out of | Into |
|---|---|---|---|
| 1 | `refactor/calendar-import-use-case` | `routers/workouts.py` (per-event import) | `app/calendar_import/{event,sets,health}.py` |
| 2 | `refactor/calendar-sync-use-case` | `routers/workouts.py` (Google read, prune, diagnostics) | `app/calendar_import/{fetch,prune}.py` |
| 3 | `refactor/health-sync-bulk` | `routers/workout_health_sync.py` (`sync_health_bulk`) | `app/health_sync/bulk.py` |
| 4 | `refactor/health-create-missing` | `routers/workout_health_sync.py` (create-missing, pending detection) | `app/health_sync/{create_missing,pending}.py`, `app/sync_diagnostics.py` |
| 5 | `refactor/exercises-media` | `routers/exercises.py` (media, muscle seeding) | `app/exercise_media/`, `app/catalog/muscles.py` |
| 6 | `refactor/analytics-domain` | `routers/analytics.py` (summary KPIs) | `app/analytics/` |

Left for pass 2, by value over risk:

1. `routers/workouts.py` (still the largest router): the CRUD slice (`update_workout`, set rows, `generate_calendar_description` and its twin in `calendar_utils`) into `app/workouts/`, plus a small repository for the `health_data` get-or-create written by hand in four places.
2. `sync_health_to_workout` and `sync_gps_flags` (same file as PR 3/4), and `sync_diagnostics`: make the Calendar route use `canonical_correlation_id` and fold its failure helpers into one shared module.
3. `models.FitbitData` -> `HealthData` class rename (table `fitbit_data` kept; ~45 references), then the `fitbit_data` relationship alias.
4. Single clock helper for the 39 `utcnow` calls, `os.getenv` -> `settings` for the 18 reads outside `config.py` (the media providers read their keys at call time on purpose: the tests set the environment per test), and the 44 broad `except Exception`.
5. The rest of `routers/analytics.py` (volume trend, muscle balance, max lifts query inline), `routers/exercises.py` admin/pending routes into `app/catalog`, typed responses instead of the 25 `dict` response models.
6. Removal of `GET /workouts/test-parse` (needs the owner's OK), legacy parser/write-back cleanup after the owner's Calendar rewrite, Alembic, splitting `models.py`.

## Pass 2 result

Pass 2 (started 2026-12-24): each item of the list above is its own `refactor/*` PR; `GET /workouts/test-parse` is listed, not removed (owner decision).
