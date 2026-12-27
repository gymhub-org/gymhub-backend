import logging
from enum import Enum
from typing import Optional

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
import requests
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session, joinedload

from .. import calendar_utils, catalog, models
from ..config import settings
from ..log_safety import describe_error

logger = logging.getLogger(__name__)


class CalendarWrite(str, Enum):
    """What happened to the Calendar event of a workout that was just saved."""

    WRITTEN = "written"
    SKIPPED = "skipped"  # no Calendar connected
    FAILED = "failed"  # Google rejected it or could not be reached


def revoke_grant(token: Optional[str]) -> bool:
    """Revoke a Calendar token at Google, best effort: the caller forgets it whatever happens.

    True when Google accepted it. It removes every grant of the Cloud project, Google Health included.
    """
    if not token:
        return False
    try:
        response = requests.post("https://oauth2.googleapis.com/revoke", data={"token": token}, timeout=10)
        if not response.ok:
            logger.warning("Google Calendar token revocation refused: HTTP %s", response.status_code)
        return bool(response.ok)
    except Exception as error:  # deliberate: never blocks disconnecting or deleting the account
        logger.warning("Google Calendar token revocation failed: %s", type(error).__name__)
        return False


def get_google_credentials(user_tokens: models.UserTokens, db: Session) -> Optional[Credentials]:
    """Get and refresh Google API credentials from stored tokens."""
    if not user_tokens or not user_tokens.google_access_token:
        return None

    creds = Credentials(
        token=user_tokens.google_access_token,
        refresh_token=user_tokens.google_refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
    )

    # We don't store token expiry, so creds.valid is always True (expired=False when
    # expiry=None). Always try to refresh proactively if a refresh_token is available.
    if creds.refresh_token:
        try:
            creds.refresh(GoogleAuthRequest())
            user_tokens.google_access_token = creds.token
            db.commit()
        except Exception as e:  # deliberate: fall back to the stored access token
            logger.warning("Failed to refresh Google token: %s", describe_error(e))
            # Fall back to the stored access token — it may still be within its 1h window
    elif not creds.token:
        logger.warning("No Google access token and no refresh token available.")
        return None

    return creds


def build_workout_description(
    db: Session, workout: models.Workout, health_data: Optional[models.HealthData] = None
) -> str:
    """The standard Calendar description of ``workout``, in its owner's language.

    Shared by the write-back (``update_google_calendar_event``) and the rewrite tool
    (``app/services/calendar_rewrite.py``), so both always print the same text.
    """
    if health_data and not db.query(models.User.calendar_health_metrics).filter(
        models.User.id == workout.user_id
    ).scalar():
        health_data = None
    active_exercise_ids = [es.exercise_id for es in workout.exercise_sets if es.exercise_id]
    if active_exercise_ids:
        ex_map = {
            e.id: e
            for e in db.query(models.Exercise)
            .options(joinedload(models.Exercise.muscle))
            .filter(models.Exercise.id.in_(active_exercise_ids))
            .all()
        }
        for es in workout.exercise_sets:
            if es.exercise_id in ex_map:
                es.exercise = ex_map[es.exercise_id]

    title_muscles = calendar_utils.muscles_from_title(db, workout.title or "")
    lookup_muscles = title_muscles if title_muscles else set()

    # History lines would mix with the proposed exercises of a plan.
    if calendar_utils.is_upcoming_plan(workout):
        lookup_muscles = set()
    elif not lookup_muscles and active_exercise_ids:
        lookup_muscles = {
            es.exercise.muscle.name
            for es in workout.exercise_sets
            if es.exercise and es.exercise.muscle
        }

    owner = db.get(models.User, workout.user_id)
    locale = catalog.resolve_locale(user_locale=owner.locale if owner else None)
    muscle_ids = (
        [m.id for m in db.query(models.Muscle).filter(models.Muscle.name.in_(list(lookup_muscles))).all()]
        if lookup_muscles
        else []
    )
    own_exercises = [es.exercise for es in workout.exercise_sets if es.exercise]

    # Fewer history exercises per muscle until the text fits Google's limit; the workout's own
    # sets are always printed.
    limit = calendar_utils.MAX_HISTORY_EXERCISES_PER_MUSCLE
    while True:
        exercises_by_muscle = calendar_utils.get_done_exercises_by_muscle(
            db, workout.user_id, muscle_ids, workout.start_time, limit
        )
        pr_ids = {ex.id for exs in exercises_by_muscle.values() for ex in exs}
        pr_ids.update(ex.id for ex in own_exercises)
        prs = calendar_utils.get_exercise_prs_as_of(
            db=db,
            user_id=workout.user_id,
            as_of_date=workout.start_time,
            exercise_ids=list(pr_ids),
        )
        exercises = own_exercises + [ex for exs in exercises_by_muscle.values() for ex in exs]
        names = catalog.display_names(db, exercises + [ex.muscle for ex in exercises if ex.muscle], locale)
        description = calendar_utils.generate_calendar_description(
            workout,
            health_data,
            exercises_by_muscle,
            prs,
            display=lambda item: names.get(item.id, item.name),
            title_muscles=title_muscles,
        )
        if len(description) <= calendar_utils.CALENDAR_DESCRIPTION_MAX_CHARS or limit == 0:
            break
        limit //= 2
    if len(description) > calendar_utils.CALENDAR_DESCRIPTION_MAX_CHARS:
        logger.warning(
            "Calendar description of workout %s has %d chars from its own sets alone (limit %d).",
            workout.id, len(description), calendar_utils.CALENDAR_DESCRIPTION_MAX_CHARS,
        )
    return description


def update_google_calendar_event(
    db: Session,
    user_tokens: models.UserTokens,
    workout: models.Workout,
    health_data: Optional[models.HealthData] = None,
) -> CalendarWrite:
    """Create or update the Calendar event of a workout; a new event's id is set on the workout."""
    creds = get_google_credentials(user_tokens, db)
    if not creds:
        logger.warning("No valid Google credentials for calendar sync.")
        return CalendarWrite.SKIPPED

    service = build("calendar", "v3", credentials=creds, cache_discovery=False)

    description = build_workout_description(db, workout, health_data)

    event_body = {
        "summary": workout.title,
        "description": description,
        "start": {"dateTime": workout.start_time.isoformat() + "Z"},
        "end": {"dateTime": workout.end_time.isoformat() + "Z"},
    }

    calendar_id = user_tokens.selected_calendar_id or "primary"

    try:
        if workout.google_event_id:
            event = service.events().update(
                calendarId=calendar_id,
                eventId=workout.google_event_id,
                body=event_body,
            ).execute()
        else:
            event = service.events().insert(
                calendarId=calendar_id, body=event_body
            ).execute()
            workout.google_event_id = event["id"]
            workout.google_event_created = True
        return CalendarWrite.WRITTEN
    except Exception as e:  # deliberate: the saved workout stays; the caller reports the state
        logger.error("Calendar sync error: %s", describe_error(e))
        return CalendarWrite.FAILED


def delete_event(db: Session, user_tokens: models.UserTokens, event_id: str) -> bool:
    """Delete a Calendar event. False only when Google was asked and the event may still exist.

    Without usable credentials nothing is requested and the answer is True.
    """
    creds = get_google_credentials(user_tokens, db)
    if not creds:
        return True
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    try:
        service.events().delete(
            calendarId=user_tokens.selected_calendar_id or "primary", eventId=event_id
        ).execute()
    except HttpError as e:
        if getattr(e.resp, "status", None) in (404, 410):
            return True
        logger.error("Failed to delete Google Calendar event %s: %s", event_id, describe_error(e))
        return False
    except Exception as e:  # deliberate: any other failure also leaves the event in doubt
        logger.error("Failed to delete Google Calendar event %s: %s", event_id, describe_error(e))
        return False
    return True
