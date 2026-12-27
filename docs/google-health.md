# Google Health integration

The Fitbit Web API was switched off on 2026-11-02. GymHub now reads workouts, sleep and daily
metrics from the **Google Health API** (`health.googleapis.com/v4`) through the provider-neutral
`app/health/` package. Google Health is the only registered provider; the legacy Fitbit provider,
its client (`fitbit_utils.py`) and the `/auth/fitbit*` routes were removed. Data stored while Fitbit
was active is kept.

## Google Cloud setup (one time)

1. Project `gymhub-489314` → APIs & Services → enable the **Google Health API**.
2. OAuth consent screen: publishing status **In production** (unverified: users see the "unverified
   app" warning and the cap is 100 users; Testing mode is not used because its refresh tokens expire
   after 7 days). App name, support email and the privacy-policy and terms URLs must mention Google
   Health.
3. Data access: add the four scopes (prefix `https://www.googleapis.com/auth/googlehealth.`):
   `activity_and_fitness.readonly`, `sleep.readonly`, `health_metrics_and_measurements.readonly`,
   `location.readonly`. Check on that page whether Google classes them *sensitive* or *restricted*
   (decides whether verification is ever feasible).
4. Credentials → create an OAuth client of type *Web application* named **GymHub Health** (separate
   from the login/Calendar client). Authorized redirect URI: `{BACKEND_URL}/auth/health/callback`,
   for example `https://gymhub-api.ivansevill.com/auth/health/callback`.

## Backend configuration

| Variable | Value |
|---|---|
| `HEALTH_PROVIDER` | `google` |
| `GOOGLE_HEALTH_CLIENT_ID` / `GOOGLE_HEALTH_CLIENT_SECRET` | the "GymHub Health" client |
| `HEALTH_TOKEN_ENCRYPTION_KEY` | Fernet key, generated once and kept stable |
| `BACKEND_URL` | public URL used to build the redirect URI |

Generate the key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The backend logs an error at startup when `HEALTH_PROVIDER=google` and the client id or secret is
missing. Without a valid encryption key it does not start at all, whatever the provider, because the
key also protects the Google Calendar tokens. Changing the key makes stored tokens unreadable: users
must reconnect (details in [environment.md](environment.md#token-encryption-key)).

## Database

`python -m app.migrate` runs the additive migration (`apply_health_migrations`, see
[migrations.md](migrations.md)). It adds the
`health_*` columns to `user_tokens`, and `provider` / `external_id` to `sleep_logs`,
`daily_health` (provider only) and `fitbit_data`. Existing rows become `provider='fitbit_legacy'`
and `external_id` is backfilled from `fitbit_log_id`. The old `fitbit_*` token columns are kept
until the deploy window is over; dropping them is a later change.

## Disconnecting

The Health client and the login/Calendar client share one Google Cloud project, and revoking any token
removes every grant of that project. So `DELETE /auth/health` revokes only without a connected Calendar,
and `DELETE /auth/calendar` only without a connected Health. Both answer `revoked_at_google`; when it is
false the user can remove the access in their Google account permissions.

## Health values in Calendar events

`users.calendar_health_metrics` (`PUT /users/me/calendar-health-metrics`, default **false**) controls the
`[Health]` block. Off, no calories, heart rate, duration, zones or health distance is written; importing an
event without the block keeps what GymHub stores. The distance and duration in a cardio set line stay: like
weight and reps, they are training data, even when a health activity provided them.

`POST /workouts/calendar-health-cleanup` `{"dry_run": true, "limit": 50, "after": null}` removes the block
from events already written, one batch per call (repeat with `next_cursor`). It only edits the block;
values found only in the event are stored first. 409 while the setting is on.

## Creating workouts from activities

`POST /workouts/sync-health-create-missing` creates a workout for every pending activity. An optional body
`{"external_ids": [...]}` (up to 200 `log_id` values of `GET /workouts/health-pending`) creates only those,
looked for in the same window (`days`, default 30). `[]` creates nothing. Ids that are unknown or no longer
pending come back in `skipped_ids`.

## Behaviour worth knowing

- **Reconnect.** Legacy tokens cannot be migrated. `GET /auth/health/status` reports
  `reconnect_required` for users that only have legacy tokens; connecting clears the old
  `fitbit_*` tokens. Legacy data is kept.
- **`DELETE /auth/fitbit` no longer exists.** Disconnecting is `DELETE /auth/health`, which keeps synced data unless `delete_data=true`.
- **Workout dedup** between legacy and Google rows is by time window, never by id. Sleep nights
  merge by time overlap in `health_metrics._upsert_sleep`; daily rows are keyed by date, so the latest
  provider wins.
- **Sleep `efficiency`** does not exist in Google Health; it is derived as
  `minutesAsleep / minutesInSleepPeriod * 100`.
- **Sedentary minutes** have no direct data type and are not reported (`NULL`/unchanged).
- **GPS.** Activity lists do not say whether a workout has GPS. The provider exports the TCX and
  looks for real `<Position>` elements (a 200 answer can hold an empty skeleton). Without the
  `location.readonly` scope the export answers 403, which is treated as "no GPS".
- **Health-only tokens.** The authorize URL must not send `include_granted_scopes=true`: Google
  would merge the login/Calendar grants (`openid`, `email`, `profile`, `calendar`) into the token,
  and the Google Health API rejects any token with non-health scopes (403
  `DISALLOWED_OAUTH_SCOPES`).
- **Rate limits.** 300 requests per minute per user. A daily summary costs about 6 calls, so a
  365-day sync is a handful of range calls (`dailyRollUp` over the whole range), not one per day.

## API contract for clients

| Route | Notes |
|---|---|
| `GET /auth/health` | `{url}` to open for consent. Also used to grant scopes added later |
| `GET /auth/health/callback` | Redirects to `{FRONTEND_URL}/health-success` or `{FRONTEND_URL}/health-error?reason=<CODE>` |
| `GET /auth/health/status` | `{provider, connected, reconnect_required, has_location_scope, missing_scopes}` |
| `DELETE /auth/health?delete_data=false` | Clears tokens (revocation: see Disconnecting). Returns `{message, code, revoked_at_google, deleted: {sleep_logs, daily_health, workout_health_data}}`. With `delete_data=true` also deletes sleep logs, daily summaries and the health data of workouts (workouts, sets and weight logs stay). Metrics already written into Calendar event descriptions stay there and a full Calendar sync reads them back |
| `GET /auth/me` | exposes `health_connected` (Google Health linked) and `health_reconnect_required`; `fitbit_connected` was removed (see `docs/api-contract-rename.md`) |
| `/workouts/health-pending`, `/workouts/sync-health-bulk`, `/workouts/sync-health-create-missing`, `/workouts/{id}/sync-health` | Neutral names; the old `*-fitbit-*` aliases were removed |
| `/health/sync`, `/health/sync-status`, `/health/sleep`, `/health/daily` | Neutral prefix; the old `/fitbit/*` alias was removed |

Reason codes in `health-error` (and `detail.code` of sync errors): `ACCESS_DENIED` (user cancelled),
`SCOPES_MISSING` (a required scope was unchecked), `GOOGLE_HEALTH_ACCOUNT_NOT_LINKED` (the Google
account has no Google Health/Fitbit profile), `GOOGLE_HEALTH_REAUTH_REQUIRED`,
`GOOGLE_HEALTH_SCOPE_MISSING`, `GOOGLE_HEALTH_API_DISABLED` (the Cloud project of
`GOOGLE_HEALTH_CLIENT_ID` has the Google Health API disabled: a server setup problem, not the
user's), `GOOGLE_HEALTH_RATE_LIMITED`, `GOOGLE_HEALTH_UNAVAILABLE`,
`GOOGLE_HEALTH_REJECTED`, `GOOGLE_HEALTH_RESPONSE_INVALID`. Sync error `stage` values are
`health_auth`, `health_api`, `processing`, `database_persistence` and `google_calendar`.

## Fixtures and capture tooling

`scripts/health_capture.py` records raw responses locally (git-ignored, personal data) and
`scripts/health_anonymize.py` turns them into `tests/fixtures/google_health/` after a leak check.
See `scripts/README-health-capture.md`.
