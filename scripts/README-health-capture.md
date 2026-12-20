# Google Health capture and fixtures

Two local tools that record real Google Health API responses once and turn them
into anonymized test fixtures for the migration (unit 0 of
`docs/new-implementations/migration-google-health-api.md`).

## Prerequisites

- Python 3.14 with `backend/requirements.txt` installed (`requests`, `python-dotenv`).
- In `backend/.env` (never committed, never printed by the scripts):
  `GOOGLE_HEALTH_CLIENT_ID` and `GOOGLE_HEALTH_CLIENT_SECRET` of the "GymHub Health"
  OAuth client.
- The client has `http://localhost:8765/callback` as redirect URI, and port 8765 is free.
- A Google account linked to Google Health / Fitbit with some recent workouts and sleep.

## 1. Capture

```bash
cd backend
python scripts/health_capture.py
```

1. The script prints an authorize URL. Open it in your browser, log in and approve
   the four `googlehealth.*` read scopes (the "unverified app" screen is expected).
2. It calls `identity`, `exercise` (30 days), the TCX export of a workout with GPS,
   `sleep` (14 days), `dailyRollUp` for steps, distance, total-calories, floors,
   daily-resting-heart-rate and active-minutes (7 days), the `activity-level` list,
   and a few history-depth probes.
3. Raw responses land in `backend/.health-capture/raw/` (`NN_label.json`), plus
   `00_token_meta.json` with the granted scopes (no tokens).

Useful flags: `--save-token` stores the tokens in `backend/.health-capture/token.json`
so `--reuse-token` can skip the browser login on later runs; `--no-history-probe`;
`--exercise-days`, `--sleep-days`, `--rollup-days`, `--max-pages`.

## 2. Anonymize

```bash
cd backend
python scripts/health_anonymize.py
```

Writes `backend/tests/fixtures/google_health/*.json`. It replaces user, data-point and
device ids, emails, names and page tokens with stable fakes of the same shape, shifts
every date by one fixed offset (earliest date becomes 2026-01-01), and replaces GPS
coordinates with a synthetic loop of the same point count. Field names, types and
nesting are untouched.

The script builds everything in memory and runs a leak check first: if any original id,
email or coordinate would survive, it exits with an error and writes nothing. Lines
starting with `review:` mean a long digit string was left as is: inspect it.

## Privacy rules (the repository is public)

- Never commit anything under `backend/.health-capture/` (already in `.gitignore`).
  It holds real health data, locations and, optionally, a refresh token.
- Only commit the anonymized fixtures, and read the diff yourself first: search it for
  your name, email, city and usual workout times.
- Never paste raw responses, tokens or the client secret in issues, PRs or chats.
- Delete `backend/.health-capture/` when you are done. To revoke access, remove the app
  at <https://myaccount.google.com/permissions>.
