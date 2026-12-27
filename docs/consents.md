# Consent per purpose

| Purpose | What it allows | Enforced by the API |
|---|---|---|
| `health_sync` | Reading data from the health provider | `POST /health/sync`, `/workouts/health-pending`, `sync-health-bulk`, `sync-health-create-missing`, `{id}/sync-health`, `sync-gps-flags`, `{id}/route`, and the automatic match when a workout is saved (skipped silently) |
| `ai_chat` | The assistant | `GET`/`POST /assistant/history`, `GET /assistant/usage`, `GET`/`POST /assistant/memory` |
| `ai_health_data` | Sending health data to the AI model | Not by the backend: the AI server reads it from `GET /users/me/consents` |

A refused request answers 403 `{"detail": {"code": "consent_required", "purpose": "..."}}`.

Never gated: connecting or disconnecting a provider, reading health data already stored, and deleting chat
history or memories.

## Endpoints

- `GET /users/me/consents` lists every purpose: `current_version`, `granted` (true only for the current
  version), `granted_version`, `granted_at`, `withdrawn_at`.
- `PUT /users/me/consents/{purpose}` with `{"version": "..."}` grants; any version but the current one is 422.
- `DELETE /users/me/consents/{purpose}` withdraws, effective on the next request. Both answer the purpose's state.

Rows of `user_consents` are never overwritten. When a text changes, raise its version in
`app/consents.py` (`CURRENT_VERSIONS`): everyone is asked again.

## At release

No consent is assumed. Every existing user starts without any, so health sync and chat answer 403 until
they accept in the app: release the backend together with a frontend that asks.
