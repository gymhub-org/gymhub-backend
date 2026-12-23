import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session, joinedload

from .. import auth, calendar_utils, catalog, database, models, schemas, set_notation
from ..health import get_health_provider
from ..health.workouts import is_weights_workout
from ..health.storage import store_activity
from ..set_model import set_rows
from ..set_values import normalize_set_value_piece
from ..services.cardio import record_cardio_set
from ..services.google_calendar import get_google_credentials, update_google_calendar_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workouts", tags=["workouts"])

_CALENDAR_SYNC_ERROR_MESSAGES = {
    "GOOGLE_CALENDAR_NOT_CONNECTED": "Google Calendar is not connected.",
    "GOOGLE_CALENDAR_REAUTH_REQUIRED": "Google Calendar authorization must be renewed.",
    "GOOGLE_CALENDAR_API_RATE_LIMITED": "Google Calendar is temporarily rate limited.",
    "GOOGLE_CALENDAR_API_UNAVAILABLE": "Google Calendar is temporarily unavailable.",
    "GOOGLE_CALENDAR_API_TIMEOUT": "Google Calendar request timed out.",
    "GOOGLE_CALENDAR_API_REJECTED": "Google Calendar rejected the request.",
}


def _canonical_correlation_id(value: Optional[str]) -> str:
    if value:
        try:
            parsed = uuid.UUID(value)
            if parsed.version == 4 and str(parsed) == value:
                return value
        except (ValueError, AttributeError):
            pass
    return str(uuid.uuid4())


def _calendar_sync_log(event: str, correlation_id: str, **fields) -> None:
    logger.info(
        event,
        extra={
            "event": event,
            "correlation_id": correlation_id,
            "route": "/workouts/sync-all",
            **fields,
        },
    )


def _raise_calendar_sync_failure(
    *,
    stage: str,
    code: str,
    status_code: int,
    retryable: bool,
    correlation_id: str,
    started_at: float,
    provider_status: Optional[int] = None,
    exception_type: Optional[str] = None,
) -> None:
    fields = {
        "stage": stage,
        "code": code,
        "http_status": status_code,
        "retryable": retryable,
        "duration_ms": round((time.monotonic() - started_at) * 1000),
    }
    if provider_status is not None:
        fields["provider_status"] = provider_status
    if exception_type is not None:
        fields["exception_type"] = exception_type
    _calendar_sync_log("calendar_sync.failed", correlation_id, **fields)
    detail = schemas.SyncErrorDetail(
        stage=stage,
        code=code,
        message=_CALENDAR_SYNC_ERROR_MESSAGES[code],
        correlation_id=correlation_id,
        retryable=retryable,
    )
    raise HTTPException(status_code=status_code, detail=detail.model_dump())


def _calendar_event_is_gone(service, calendar_id: str, event_id: str) -> bool:
    """Return True only when Google confirms the event no longer exists.

    A 404/410 answer or a ``cancelled`` tombstone counts as gone. Any other outcome
    (event still alive, quota/auth/server errors, timeouts) is inconclusive, so the
    caller must keep the local data.
    """
    try:
        event = service.events().get(calendarId=calendar_id, eventId=event_id).execute()
    except HttpError as e:
        return getattr(e.resp, "status", None) in (404, 410)
    except Exception:
        logger.warning("Calendar sync: could not confirm deletion of event %s", event_id)
        return False
    return isinstance(event, dict) and event.get("status") == "cancelled"


def _calendar_provider_diagnostic(status_code: Optional[int]) -> tuple[str, bool]:
    if status_code in {401, 403}:
        return "GOOGLE_CALENDAR_REAUTH_REQUIRED", False
    if status_code == 429:
        return "GOOGLE_CALENDAR_API_RATE_LIMITED", True
    if status_code in {408, 504}:
        return "GOOGLE_CALENDAR_API_TIMEOUT", True
    if status_code is not None and 400 <= status_code < 500:
        return "GOOGLE_CALENDAR_API_REJECTED", False
    return "GOOGLE_CALENDAR_API_UNAVAILABLE", True


def _build_set_rows(db: Session, sets) -> List[dict]:
    """Rows to store for the sets of a request, validated against each exercise's tracking type.

    Raises 404 for an unknown exercise and 422 for a set that does not fit its exercise. Nothing is
    written here, so a failing request leaves the stored sets untouched. ``set_number`` counts
    from 1 per exercise in payload order.
    """
    exercises = _require_existing_exercises(db, sets)
    rows: List[dict] = []
    counters: dict = {}
    for index, es in enumerate(sets):
        try:
            made = set_rows(es, exercises[es.exercise_id].tracking_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Set {index + 1}: {exc}")
        for row in made:
            counters[es.exercise_id] = counters.get(es.exercise_id, 0) + 1
            rows.append({**row, "set_number": counters[es.exercise_id]})
    return rows


def _require_existing_exercises(db: Session, sets) -> dict:
    """404 when any set references an exercise that is not in the catalog.

    Without this check SQLite stores dangling references and PostgreSQL answers with an
    IntegrityError (500) after the workout row was already flushed.
    """
    wanted = {es.exercise_id for es in sets}
    if not wanted:
        return {}
    found = {
        e.id: e for e in db.query(models.Exercise).filter(models.Exercise.id.in_(wanted)).all()
    }
    missing = sorted(wanted - set(found))
    if missing:
        raise HTTPException(
            status_code=404, detail=f"Exercise not found: {', '.join(missing)}"
        )
    return found


@router.post("/create-calendar", response_model=dict)
async def create_calendar(
    name: str = Query(..., description="Name for the new Google Calendar"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Create a new Google Calendar with the given name and return its id."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=401, detail="Google credentials missing — please re-authenticate")
    creds = get_google_credentials(user_tokens, db)
    if not creds:
        raise HTTPException(status_code=401, detail="Google credentials expired — please re-authenticate")
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    try:
        new_cal = service.calendars().insert(body={"summary": name.strip()}).execute()
        return {"id": new_cal["id"], "summary": new_cal["summary"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create calendar: {str(e)}")


@router.get("/calendars", response_model=List[dict])
async def list_calendars(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """List the Google Calendars available to the current user."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(
            status_code=401, detail="Google credentials missing — please re-authenticate"
        )

    creds = get_google_credentials(user_tokens, db)
    if not creds:
        raise HTTPException(
            status_code=401, detail="Google credentials expired — please re-authenticate"
        )

    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    try:
        calendars = service.calendarList().list().execute().get("items", [])
        logger.debug("Found %d calendars for user %s", len(calendars), current_user.email)
        return [
            {
                "id": c["id"],
                "summary": c["summary"],
                "primary": c.get("primary", False),
                "selected": c["id"] == (user_tokens.selected_calendar_id or None),
            }
            for c in calendars
        ]
    except HttpError as e:
        if e.status_code in (401, 403):
            logger.warning("Google API auth error for %s: %s", current_user.email, e)
            raise HTTPException(
                status_code=401, detail="Google Calendar access denied — please re-authenticate"
            )
        logger.error("Google Calendar API error for %s: %s", current_user.email, e)
        raise HTTPException(status_code=500, detail=f"Failed to fetch calendars: {str(e)}")
    except Exception as e:
        logger.error("Error fetching calendars from Google API: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to fetch calendars: {str(e)}")


@router.post("/set-calendar", response_model=dict)
async def set_calendar(
    calendar_id: str = Query(...),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Set the primary Google Calendar for syncing workouts."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens:
        user_tokens = models.UserTokens(user_id=current_user.id)
        db.add(user_tokens)

    user_tokens.selected_calendar_id = calendar_id
    db.commit()
    db.refresh(user_tokens)
    return {"message": "Calendar updated", "selected_calendar_id": user_tokens.selected_calendar_id}


@router.get("", response_model=List[schemas.Workout])
async def list_workouts(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """List workouts for the current user, optionally filtered by date range."""
    query = (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.fitbit_data),
        )
        .filter(models.Workout.user_id == current_user.id)
    )
    if start_date:
        query = query.filter(models.Workout.start_time >= start_date)
    if end_date:
        query = query.filter(models.Workout.start_time <= end_date)
    return query.order_by(models.Workout.start_time.desc()).all()


@router.post("", response_model=schemas.Workout)
async def create_workout(
    workout: schemas.WorkoutCreate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Create a new workout and sync it to Google Calendar if connected."""
    rows = _build_set_rows(db, workout.exercise_sets)
    db_workout = models.Workout(
        user_id=current_user.id,
        start_time=workout.start_time,
        end_time=workout.end_time,
        title=workout.title,
    )
    db.add(db_workout)
    db.flush()

    for row in rows:
        db.add(models.ExerciseSet(workout_id=db_workout.id, **row))

    db.commit()
    db.refresh(db_workout)

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if user_tokens and user_tokens.selected_calendar_id:
        update_google_calendar_event(db, user_tokens, db_workout)
        db.commit()

    db.refresh(db_workout)
    return db_workout


@router.post("/reformat-all", response_model=dict)
async def reformat_all_events(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: run DB muscle migration then reformat every workout event in Google Calendar."""
    from ..routers.exercises import _migrate_abdomen

    _migrate_abdomen(db)

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=400, detail="Google Calendar not connected.")

    workouts = (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.fitbit_data),
        )
        .filter(models.Workout.user_id == current_user.id)
        .filter(models.Workout.google_event_id.isnot(None))
        .order_by(models.Workout.start_time.desc())
        .all()
    )

    updated, failed = 0, 0
    for workout in workouts:
        event_id = update_google_calendar_event(db, user_tokens, workout, workout.fitbit_data)
        if event_id:
            updated += 1
        else:
            failed += 1

    db.commit()
    return {"updated": updated, "failed": failed, "total": len(workouts)}


@router.post("/reformat-last/{n}", response_model=dict)
async def reformat_last_n_events(
    n: int,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Reformat the last N workout Google Calendar events using the current description format."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=400, detail="Google Calendar not connected.")

    workouts = (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.fitbit_data),
        )
        .filter(models.Workout.user_id == current_user.id)
        .filter(models.Workout.google_event_id.isnot(None))
        .order_by(models.Workout.start_time.desc())
        .limit(n)
        .all()
    )

    updated, failed = [], []
    for workout in workouts:
        event_id = update_google_calendar_event(db, user_tokens, workout, workout.fitbit_data)
        label = workout.title or str(workout.start_time.date())
        if event_id:
            updated.append(label)
        else:
            failed.append(label)

    db.commit()
    return {
        "updated": len(updated),
        "failed": len(failed),
        "updated_workouts": updated,
        "failed_workouts": failed,
    }


@router.put("/{workout_id}", response_model=schemas.Workout)
async def update_workout(
    workout_id: str,
    workout_update: schemas.WorkoutUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Update an existing workout, auto-sync health data, and update the Calendar event."""
    db_workout = (
        db.query(models.Workout)
        .filter(
            models.Workout.id == workout_id,
            models.Workout.user_id == current_user.id,
        )
        .first()
    )
    if not db_workout:
        raise HTTPException(status_code=404, detail="Workout not found")
    rows = _build_set_rows(db, workout_update.exercise_sets)

    db_workout.start_time = workout_update.start_time
    db_workout.end_time = workout_update.end_time
    db_workout.title = workout_update.title

    db.query(models.ExerciseSet).filter(
        models.ExerciseSet.workout_id == workout_id
    ).delete(synchronize_session=False)
    db.flush()

    for row in rows:
        db.add(models.ExerciseSet(workout_id=db_workout.id, **row))

    db.flush()
    db.refresh(db_workout)
    
    requires_weights_activity = is_weights_workout(db_workout)

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is not None and provider.is_connected():
        try:
            activity = provider.find_activity(
                db_workout.start_time,
                db_workout.end_time,
                required_activity_name="weights"
                if requires_weights_activity
                else None,
            )
            if activity:
                health_data = (
                    db.query(models.FitbitData)
                    .filter(models.FitbitData.workout_id == workout_id)
                    .first()
                )
                if not health_data:
                    health_data = models.FitbitData(workout_id=db_workout.id)
                    db.add(health_data)

                log_id = activity.external_id or None
                store_activity(health_data, activity, provider.name, log_id)
                health_data.activity_name = activity.name or "Unknown"
                # Probe the route for GPS positions — the list `hasGps` flag is
                # unreliable for Connected GPS (phone-paired) run activities.
                health_data.has_gps = provider.has_gps(log_id) if log_id else False

                db.flush()
                db_workout.fitbit_data = health_data

                record_cardio_set(db, db_workout, health_data)
        except Exception as e:
            logger.warning("Auto-sync health error: %s", e)

    db.commit()
    db.refresh(db_workout)

    if user_tokens and user_tokens.selected_calendar_id:
        update_google_calendar_event(db, user_tokens, db_workout, db_workout.fitbit_data)
        db.commit()

    db.refresh(db_workout)
    return db_workout


@router.delete("/{workout_id}", response_model=dict)
async def delete_workout(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Delete a workout and its corresponding Google Calendar event."""
    db_workout = (
        db.query(models.Workout)
        .filter(
            models.Workout.id == workout_id,
            models.Workout.user_id == current_user.id,
        )
        .first()
    )
    if not db_workout:
        raise HTTPException(status_code=404, detail="Workout not found")

    if db_workout.google_event_id:
        user_tokens = (
            db.query(models.UserTokens)
            .filter(models.UserTokens.user_id == current_user.id)
            .first()
        )
        if user_tokens and user_tokens.selected_calendar_id:
            creds = get_google_credentials(user_tokens, db)
            if creds:
                service = build("calendar", "v3", credentials=creds, cache_discovery=False)
                try:
                    calendar_id = user_tokens.selected_calendar_id or "primary"
                    service.events().delete(
                        calendarId=calendar_id, eventId=db_workout.google_event_id
                    ).execute()
                except Exception as e:
                    logger.error(
                        "Failed to delete Google Calendar event %s: %s",
                        db_workout.google_event_id,
                        e,
                    )

    db.delete(db_workout)
    db.commit()
    return {"message": "Workout deleted"}


@router.get("/test-parse", response_model=List[dict])
async def test_parse_calendar_events(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Fetch raw calendar events and return their parsed results for debugging."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=400, detail="Google Calendar not connected.")

    creds = get_google_credentials(user_tokens, db)
    if not creds:
        raise HTTPException(status_code=400, detail="Could not refresh Google credentials.")

    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    calendar_id = user_tokens.selected_calendar_id or "primary"
    time_min = (datetime.utcnow() - timedelta(days=90)).isoformat() + "Z"

    try:
        events = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                singleEvents=True,
                orderBy="startTime",
                maxResults=100,
            )
            .execute()
            .get("items", [])
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch calendar events: {str(e)}")

    results = []
    for event in events:
        desc = event.get("description", "")
        summary = event.get("summary", "Workout")

        is_gymhub_tagged = "[GymHub]" in desc or "[gymhub]" in desc.lower()
        has_workout_format = calendar_utils.has_workout_format(db, desc)
        is_leg_day = calendar_utils.is_leg_day(summary)

        if not (is_gymhub_tagged or has_workout_format or is_leg_day):
            continue

        sync_result = calendar_utils.parse_calendar_description(desc, db, title=summary)
        results.append(
            {
                "id": event.get("id"),
                "start": event.get("start", {}).get(
                    "dateTime", event.get("start", {}).get("date")
                ),
                "summary": summary,
                "raw_description": desc,
                "parsed_sets": sync_result["sets"],
                "parsed_health": sync_result["health"],
            }
        )

    return results


@router.get("/sync-all", response_model=dict)
async def sync_all_from_calendar(
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Synchronize all relevant workouts from Google Calendar for the current user."""
    correlation_id = _canonical_correlation_id(x_correlation_id)
    started_at = time.monotonic()
    _calendar_sync_log("calendar_sync.started", correlation_id)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens:
        _raise_calendar_sync_failure(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_NOT_CONNECTED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )
    if not user_tokens.google_access_token:
        _raise_calendar_sync_failure(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_REAUTH_REQUIRED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )

    try:
        creds = get_google_credentials(user_tokens, db)
    except Exception as e:
        _raise_calendar_sync_failure(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_API_UNAVAILABLE",
            status_code=500,
            retryable=True,
            correlation_id=correlation_id,
            started_at=started_at,
            exception_type=type(e).__name__,
        )
    if not creds:
        _raise_calendar_sync_failure(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_REAUTH_REQUIRED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )

    try:
        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    except Exception as e:
        _raise_calendar_sync_failure(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_API_UNAVAILABLE",
            status_code=500,
            retryable=True,
            correlation_id=correlation_id,
            started_at=started_at,
            exception_type=type(e).__name__,
        )
    calendar_id = user_tokens.selected_calendar_id or "primary"

    all_events = []
    next_sync_token = None
    is_incremental = bool(user_tokens.google_calendar_sync_token)
    time_min_dt = None

    if is_incremental:
        try:
            page_token = None
            while True:
                kwargs: dict = {
                    "calendarId": calendar_id,
                    "syncToken": user_tokens.google_calendar_sync_token,
                    "singleEvents": True,
                    "showDeleted": True,
                }
                if page_token:
                    kwargs["pageToken"] = page_token
                result = service.events().list(**kwargs).execute()
                all_events.extend(result.get("items", []))
                page_token = result.get("nextPageToken")
                next_sync_token = result.get("nextSyncToken", next_sync_token)
                if not page_token:
                    break
        except HttpError as e:
            if e.resp.status == 410:
                user_tokens.google_calendar_sync_token = None
                is_incremental = False
                all_events = []
            else:
                provider_status = getattr(e.resp, "status", None)
                code, retryable = _calendar_provider_diagnostic(provider_status)
                _raise_calendar_sync_failure(
                    stage="google_calendar",
                    code=code,
                    status_code=500,
                    retryable=retryable,
                    correlation_id=correlation_id,
                    started_at=started_at,
                    provider_status=provider_status,
                    exception_type=type(e).__name__,
                )

    if not is_incremental:
        sync_days = 730
        time_min_dt = datetime.utcnow() - timedelta(days=sync_days)
        time_min = time_min_dt.isoformat() + "Z"
        try:
            page_token = None
            while True:
                result = service.events().list(
                    calendarId=calendar_id,
                    timeMin=time_min,
                    singleEvents=True,
                    orderBy="startTime",
                    showDeleted=True,
                    pageToken=page_token,
                ).execute()
                all_events.extend(result.get("items", []))
                page_token = result.get("nextPageToken")
                next_sync_token = result.get("nextSyncToken", next_sync_token)
                if not page_token:
                    break
        except Exception as e:
            provider_status = (
                getattr(e.resp, "status", None) if isinstance(e, HttpError) else None
            )
            code, retryable = _calendar_provider_diagnostic(provider_status)
            _raise_calendar_sync_failure(
                stage="google_calendar",
                code=code,
                status_code=500,
                retryable=retryable,
                correlation_id=correlation_id,
                started_at=started_at,
                provider_status=provider_status,
                exception_type=type(e).__name__,
            )

    processed_count = 0
    kept_unchanged_count = 0
    calendar_event_ids = set()

    muscle_map = {m.name.lower(): m for m in db.query(models.Muscle).all()}
    locale = catalog.resolve_locale(user_locale=current_user.locale)

    for event in all_events:
        desc = event.get("description", "")
        event_id = event.get("id")
        calendar_event_ids.add(event_id)

        if event.get("status") == "cancelled":
            dead = (
                db.query(models.Workout)
                .filter(
                    models.Workout.google_event_id == event_id,
                    models.Workout.user_id == current_user.id,
                )
                .first()
            )
            if dead:
                db.delete(dead)
            continue

        is_gymhub_tagged = "[GymHub]" in desc or "[gymhub]" in desc.lower()
        has_workout_format = calendar_utils.has_workout_format(db, desc)

        if not is_gymhub_tagged and not has_workout_format:
            continue

        start = event["start"].get("dateTime", event["start"].get("date"))
        end = event["end"].get("dateTime", event["end"].get("date"))
        if not start or not end:
            continue

        start_dt = (
            datetime.fromisoformat(start.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
        end_dt = (
            datetime.fromisoformat(end.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )

        workout = (
            db.query(models.Workout)
            .filter(
                models.Workout.google_event_id == event_id,
                models.Workout.user_id == current_user.id,
            )
            .first()
        )
        is_existing_workout = False
        if not workout:
            workout = models.Workout(
                user_id=current_user.id,
                google_event_id=event_id,
                start_time=start_dt,
                end_time=end_dt,
                title=event.get("summary", "Workout"),
            )
            db.add(workout)
            db.flush()
        else:
            workout.start_time = start_dt
            workout.end_time = end_dt
            workout.title = event.get("summary", "Workout")
            is_existing_workout = True

        summary_title = event.get("summary", "Workout")
        sync_result = calendar_utils.parse_calendar_description(desc, db, title=summary_title)
        parsed_sets = sync_result["sets"]
        parsed_health_data = sync_result["health"]

        new_set_rows: list[dict] = []
        skipped_set_lines = 0
        for ps in parsed_sets:
            muscle_obj = muscle_map.get(ps["muscle_name"].lower() if ps.get("muscle_name") else "")
            candidate_ids = {
                muscle_map[n.lower()].id
                for n in ps.get("muscle_candidates") or []
                if n.lower() in muscle_map
            }
            if not muscle_obj and not candidate_ids:
                if current_user.is_root == 1 and ps.get("muscle_name"):
                    new_muscle = models.Muscle(name=ps["muscle_name"].strip())
                    db.add(new_muscle)
                    db.flush()
                    muscle_map[new_muscle.name.lower()] = new_muscle
                    muscle_obj = new_muscle
                else:
                    skipped_set_lines += 1
                    continue

            resolution = catalog.resolve_exercise(
                db, ps["exercise_name"], locale=locale, muscle_id=muscle_obj.id if muscle_obj else None
            )
            if resolution.status == catalog.AMBIGUOUS and candidate_ids:
                # The line's muscle is ambiguous in the catalog: its exercise may still be one.
                within = [e for e in resolution.candidates if e.muscle_id in candidate_ids]
                if len(within) == 1:
                    resolution = catalog.Resolution(catalog.MATCHED, within[0], tuple(within))
            if resolution.status == catalog.UNKNOWN and muscle_obj is None:
                logger.warning(
                    "Sync: exercise '%s' is unknown and its muscle '%s' is ambiguous, skipping the line",
                    ps["exercise_name"],
                    ", ".join(ps["muscle_candidates"]),
                )
                skipped_set_lines += 1
                continue
            if resolution.status == catalog.AMBIGUOUS:
                logger.warning(
                    "Sync: exercise '%s' matches %s exercises, skipping the line",
                    ps["exercise_name"],
                    len(resolution.candidates),
                )
                skipped_set_lines += 1
                continue
            exercise_obj = resolution.match
            if not exercise_obj:
                if current_user.is_root == 1:
                    new_ex = models.Exercise(
                        name=ps["exercise_name"].strip(), muscle_id=muscle_obj.id
                    )
                    db.add(new_ex)
                    db.flush()
                    exercise_obj = new_ex
                    logger.info(
                        "Sync (Root): created exercise '%s' for muscle '%s'",
                        new_ex.name,
                        muscle_obj.name,
                    )
                else:
                    logger.debug(
                        "Sync: exercise '%s' not found, skipping (not root)",
                        ps["exercise_name"],
                    )
                    skipped_set_lines += 1
                    continue

            if ps.get("tokens"):
                # New notation: the exercise is known now, so its tracking type gives the tokens
                # their meaning. A token that does not fit counts as an unrecognised line.
                try:
                    interpreted = set_notation.interpret(ps["tokens"], exercise_obj.tracking_type)
                except ValueError as err:
                    logger.warning(
                        "Calendar sync: %s for exercise '%s' (%s)",
                        err,
                        ps["exercise_name"],
                        exercise_obj.tracking_type,
                    )
                    skipped_set_lines += 1
                    continue
                new_set_rows.extend(
                    {
                        "exercise_id": exercise_obj.id,
                        "is_completed": ps.get("is_completed", False),
                        **row,
                    }
                    for row in interpreted
                )
                continue

            # Calendar import stays tolerant: a value that is not a valid number does not
            # fail the sync, it counts as an unrecognised line (stored sets are kept).
            single_value = normalize_set_value_piece(ps["value"])
            if single_value is None:
                logger.warning(
                    "Calendar sync: ignoring non-numeric value %r for exercise '%s'",
                    ps["value"],
                    ps["exercise_name"],
                )
                skipped_set_lines += 1
                continue
            new_set_rows.append(
                {
                    "exercise_id": exercise_obj.id,
                    "value": single_value,
                    "measurement": ps["measurement"],
                    "is_completed": ps.get("is_completed", False),
                }
            )

        # The event description is the source of truth only when it is fully understood.
        # An empty/garbled description or lines we could not resolve would otherwise
        # make the rewrite below silently drop sets that are stored in the database.
        keep_existing_sets = is_existing_workout and (
            skipped_set_lines > 0 or not new_set_rows
        )
        if is_existing_workout and not keep_existing_sets:
            db.query(models.ExerciseSet).filter(
                models.ExerciseSet.workout_id == workout.id
            ).delete(synchronize_session=False)
            db.flush()
        if keep_existing_sets:
            kept_set_count = (
                db.query(models.ExerciseSet)
                .filter(models.ExerciseSet.workout_id == workout.id)
                .count()
            )
            if skipped_set_lines > 0 and kept_set_count > 0:
                kept_unchanged_count += 1
                logger.warning(
                    "Calendar sync: workout %s kept unchanged, %s unrecognised set line(s)",
                    workout.id,
                    skipped_set_lines,
                )
            new_set_rows = []
        else:
            kept_set_count = 0
        sets_added_to_workout = 0
        for row in new_set_rows:
            db.add(models.ExerciseSet(workout_id=workout.id, **row))
            sets_added_to_workout += 1
        has_weight_sets = sets_added_to_workout > 0 or kept_set_count > 0

        stale_walk_detected = False
        if parsed_health_data:
            # If the calendar description was populated by a previous sync with a
            # stale activity_name (e.g. "Walk" from the original bug), don't blindly
            # restore it for weights workouts — the bulk sync will determine it.
            if has_weight_sets:
                parsed_activity = (parsed_health_data.get("activity_name") or "").lower()
                if parsed_activity == "walk":
                    stale_walk_detected = True
                    parsed_health_data.pop("activity_name", None)

            existing_fd = workout.fitbit_data
            if existing_fd:
                existing_fd.calories = parsed_health_data.get("calories", existing_fd.calories)
                existing_fd.heart_rate_avg = parsed_health_data.get(
                    "heart_rate_avg", existing_fd.heart_rate_avg
                )
                existing_fd.duration_ms = parsed_health_data.get(
                    "duration_ms", existing_fd.duration_ms
                )
                existing_fd.distance_km = parsed_health_data.get(
                    "distance_km", existing_fd.distance_km
                )
                existing_fd.elevation_gain_m = parsed_health_data.get(
                    "elevation_gain_m", existing_fd.elevation_gain_m
                )
                # For weights workouts, reset a stale "Walk" so it's not preserved
                if has_weight_sets and existing_fd.activity_name and existing_fd.activity_name.lower() == "walk":
                    existing_fd.activity_name = "Unknown"
                else:
                    existing_fd.activity_name = parsed_health_data.get(
                        "activity_name", existing_fd.activity_name
                    )
                existing_fd.azm_fat_burn = parsed_health_data.get(
                    "azm_fat_burn", existing_fd.azm_fat_burn
                )
                existing_fd.azm_cardio = parsed_health_data.get(
                    "azm_cardio", existing_fd.azm_cardio
                )
                existing_fd.azm_peak = parsed_health_data.get(
                    "azm_peak", existing_fd.azm_peak
                )
            else:
                new_activity_name = parsed_health_data.get("activity_name", "Unknown")
                if has_weight_sets and new_activity_name.lower() == "walk":
                    new_activity_name = "Unknown"
                db.add(
                    models.FitbitData(
                        workout_id=workout.id,
                        calories=parsed_health_data.get("calories", 0),
                        heart_rate_avg=parsed_health_data.get("heart_rate_avg", 0),
                        duration_ms=parsed_health_data.get("duration_ms", 0),
                        distance_km=parsed_health_data.get("distance_km", 0.0),
                        elevation_gain_m=parsed_health_data.get("elevation_gain_m", 0.0),
                        activity_name=new_activity_name,
                        azm_fat_burn=parsed_health_data.get("azm_fat_burn", 0),
                        azm_cardio=parsed_health_data.get("azm_cardio", 0),
                        azm_peak=parsed_health_data.get("azm_peak", 0),
                    )
                )

        # Retroactive Calendar fix: if the Calendar event has a stale "Walk"
        # description but the workout already has fitbit_log_id in the DB
        # (meaning the bulk sync already matched it to "Weights"), push the
        # corrected description back to Google Calendar.
        if (
            stale_walk_detected
            and workout.fitbit_data
            and workout.fitbit_data.fitbit_log_id
        ):
            try:
                update_google_calendar_event(db, user_tokens, workout, workout.fitbit_data)
                logger.info(
                    "Calendar sync: corrected stale Calendar description for workout %s (%s) → %s",
                    workout.id,
                    workout.title,
                    workout.fitbit_data.activity_name or "Unknown",
                )
            except Exception as cal_err:
                logger.warning(
                    "Calendar sync: failed to correct description for workout %s: %s",
                    workout.id,
                    cal_err,
                )

        if sets_added_to_workout > 0 or parsed_health_data:
            processed_count += 1

    deleted_count = 0
    if not is_incremental and time_min_dt:
        local_workouts = (
            db.query(models.Workout)
            .filter(
                models.Workout.user_id == current_user.id,
                models.Workout.google_event_id.isnot(None),
                models.Workout.start_time >= time_min_dt,
            )
            .all()
        )
        for lw in local_workouts:
            if lw.google_event_id in calendar_event_ids:
                continue
            # Absence from the listing is not proof of deletion (empty answer, wrong
            # calendar, partial result): only delete what Google confirms is gone.
            if _calendar_event_is_gone(service, calendar_id, lw.google_event_id):
                db.delete(lw)
                deleted_count += 1

    if next_sync_token:
        user_tokens.google_calendar_sync_token = next_sync_token

    db.commit()
    sync_type = "incremental" if is_incremental else "full"
    msg = f"Successfully synced {processed_count} workouts from Google Calendar ({sync_type})"
    if deleted_count > 0:
        msg += f" (deleted {deleted_count} orphaned workouts)"
    if kept_unchanged_count > 0:
        msg += (
            f" ({kept_unchanged_count} kept unchanged: "
            "unrecognised exercise lines in the event)"
        )
    _calendar_sync_log(
        "calendar_sync.completed",
        correlation_id,
        duration_ms=round((time.monotonic() - started_at) * 1000),
        sync_type=sync_type,
        processed=processed_count,
        deleted=deleted_count,
    )
    return {"message": msg, "correlation_id": correlation_id}


@router.get("/cardio-pending", response_model=List[dict])
async def list_cardio_pending(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """List health-provider cardio workouts not yet pushed to Google Calendar."""
    workouts_q = (
        db.query(models.Workout)
        .join(models.FitbitData, models.FitbitData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.Workout.google_event_id.is_(None),
            models.FitbitData.activity_name.isnot(None),
            models.FitbitData.activity_name != "Weights",
        )
        .options(joinedload(models.Workout.fitbit_data))
        .order_by(models.Workout.start_time.desc())
        .all()
    )
    return [
        {
            "id": w.id,
            "title": w.title,
            "start_time": w.start_time.isoformat(),
            "end_time": w.end_time.isoformat(),
            "activity_name": w.fitbit_data.activity_name,
            "duration_ms": w.fitbit_data.duration_ms,
            "calories": w.fitbit_data.calories,
            "heart_rate_avg": w.fitbit_data.heart_rate_avg,
            "distance_km": w.fitbit_data.distance_km,
        }
        for w in workouts_q
    ]


@router.post("/sync-cardio-to-calendar", response_model=dict)
async def sync_cardio_to_calendar(
    body: schemas.SyncCardioRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Push selected health-provider cardio workouts to Google Calendar."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=401, detail="Google credentials missing — please re-authenticate")

    creds = get_google_credentials(user_tokens, db)
    if not creds:
        raise HTTPException(status_code=401, detail="Google credentials expired — please re-authenticate")

    calendar_id = user_tokens.selected_calendar_id or "primary"
    service = build("calendar", "v3", credentials=creds)

    synced = failed = already_synced = 0

    for workout_id in body.workout_ids:
        workout = (
            db.query(models.Workout)
            .options(joinedload(models.Workout.fitbit_data))
            .filter(
                models.Workout.id == workout_id,
                models.Workout.user_id == current_user.id,
            )
            .first()
        )
        if not workout or not workout.fitbit_data:
            failed += 1
            continue

        if workout.google_event_id:
            already_synced += 1
            continue

        f = workout.fitbit_data
        duration_min = f.duration_ms // 60_000
        description = (
            "[GymHub]\nActividad sincronizada automáticamente desde Fitbit\n\n"
            "[Fitbit]\n"
            f"Calorias: {f.calories} kcal\n"
            f"FC Media: {f.heart_rate_avg} bpm\n"
            f"Duracion: {duration_min} min\n"
            f"Actividad: {f.activity_name}\n"
        )
        if f.distance_km:
            description += f"Distancia: {f.distance_km:.2f} km\n"

        event_body = {
            "summary": f.activity_name,
            "description": description.strip(),
            "start": {"dateTime": workout.start_time.isoformat() + "Z"},
            "end": {"dateTime": workout.end_time.isoformat() + "Z"},
        }

        try:
            event = service.events().insert(calendarId=calendar_id, body=event_body).execute()
            workout.google_event_id = event["id"]
            db.commit()
            synced += 1
        except Exception as e:
            logger.error("Failed to create calendar event for workout %s: %s", workout_id, e)
            failed += 1

    return {"synced": synced, "failed": failed, "already_synced": already_synced}


@router.get("/{workout_id}", response_model=schemas.Workout)
async def get_workout(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Get a single workout by ID (must belong to current user)."""
    workout = (
        db.query(models.Workout)
        .filter(models.Workout.id == workout_id, models.Workout.user_id == current_user.id)
        .first()
    )
    if not workout:
        raise HTTPException(status_code=404, detail="Workout not found")
    return workout
