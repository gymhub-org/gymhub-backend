# Account deletion and data export

## Deletion

`DELETE /users/me` with `{"confirm": "DELETE", "delete_calendar_events": false}`. It cannot be undone.

In this order:

1. With `delete_calendar_events: true`, the Calendar events GymHub created are deleted
   (`workouts.google_event_created`). Events that were imported, and events created before that column
   existed, are never touched. It stops after three failures in a row.
2. The Google Calendar and Google Health tokens are revoked. A failure is logged and ignored.
3. Every row of the user is deleted, following the `ON DELETE` rules of the models, including the consent
   records. References from other users' rows (who reviewed a request) are cleared.
4. The refresh cookie is cleared.

The response is `{message, code, calendar_events: {deleted, not_deleted}}`.

The shared catalog stays, including exercises and muscles the user proposed or that were created as
pending from their Calendar. Copies in database backups are not affected.

## Export

`GET /users/me/export` downloads `gymhub-export.json`, streamed:
`{format_version, exported_at, profile, workouts[{…, sets, health_data}], sleep_logs, daily_health,
weight_logs, chat_messages, chat_memories, feedback, consents, exercise_requests}`.

`app/export.py` lists, per table, the columns exported and the ones left out (internal ids and
bookkeeping). Not exported: `user_tokens` (credentials and connection state) and `chat_usage`
(rate-limit bookkeeping). A failure in the middle of the download leaves invalid JSON, not a partial
document that looks complete. Bump `format_version` when the shape changes.
