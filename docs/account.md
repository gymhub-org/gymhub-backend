# Account deletion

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
