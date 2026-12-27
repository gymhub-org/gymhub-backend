import logging
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session, joinedload

from .. import clock
from .. import auth, calendar_sync, calendar_utils, catalog, database, models, schemas
from .. import messages
from ..locale import request_locale, stated_locale
from .. import workouts as workout_domain
from ..workouts import WorkoutRequestError
from ..services import calendar_health, calendar_rewrite
from ..services.google_calendar import (
    delete_event,
    get_google_credentials,
    update_google_calendar_event,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workouts", tags=["workouts"])

def _http(error: WorkoutRequestError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.detail)


@router.post("/create-calendar", response_model=schemas.CalendarCreated)
def create_calendar(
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
    except Exception as e:  # deliberate: mapped to an HTTP error that carries the message
        logger.error("Could not create the Google Calendar: %s", e)
        raise HTTPException(status_code=500, detail="Failed to create calendar")


@router.get("/calendars", response_model=List[schemas.CalendarOption])
def list_calendars(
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
        raise HTTPException(status_code=500, detail="Failed to fetch calendars")
    except Exception as e:  # deliberate: mapped to an HTTP error that carries the message
        logger.error("Error fetching calendars from Google API: %s", e)
        raise HTTPException(status_code=500, detail="Failed to fetch calendars")


@router.post("/set-calendar", response_model=schemas.CalendarSelected)
def set_calendar(
    calendar_id: str = Query(...),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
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
    return {
        **messages.message_fields("CALENDAR_UPDATED", locale, "Calendar updated"),
        "selected_calendar_id": user_tokens.selected_calendar_id,
    }


@router.get("", response_model=List[schemas.Workout])
def list_workouts(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """List workouts for the current user, optionally filtered by date range."""
    workouts = workout_domain.list_workouts(db, current_user.id, start_date, end_date)
    catalog.annotate_workouts(db, workouts, locale)
    return workouts


@router.post("", response_model=schemas.Workout)
def create_workout(
    workout: schemas.WorkoutCreate,
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Create a new workout and sync it to Google Calendar if connected."""
    try:
        db_workout = workout_domain.create_workout(db, current_user.id, workout)
    except WorkoutRequestError as error:
        raise _http(error)

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if user_tokens and user_tokens.selected_calendar_id:
        update_google_calendar_event(db, user_tokens, db_workout)
        db.commit()

    db.refresh(db_workout)
    catalog.annotate_workouts(db, [db_workout], locale)
    return db_workout


@router.post("/reformat-all", response_model=schemas.ReformatAllResult)
def reformat_all_events(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: run DB muscle migration then reformat every workout event in Google Calendar."""
    catalog.migrate_abdomen(db)

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not user_tokens.google_access_token:
        raise HTTPException(status_code=400, detail="Google Calendar not connected.")

    updated, failed = calendar_rewrite.reformat_events(db, user_tokens, current_user.id)
    db.commit()
    return {"updated": len(updated), "failed": len(failed), "total": len(updated) + len(failed)}


@router.post("/reformat-last/{n}", response_model=schemas.ReformatLastResult)
def reformat_last_n_events(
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

    updated, failed = calendar_rewrite.reformat_events(db, user_tokens, current_user.id, limit=n)
    db.commit()
    return {
        "updated": len(updated),
        "failed": len(failed),
        "updated_workouts": updated,
        "failed_workouts": failed,
    }


@router.put("/{workout_id}", response_model=schemas.Workout)
def update_workout(
    workout_id: str,
    workout_update: schemas.WorkoutUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Update an existing workout, auto-sync health data, and update the Calendar event."""
    try:
        db_workout = workout_domain.find_workout(db, current_user.id, workout_id)
        user_tokens = (
            db.query(models.UserTokens)
            .filter(models.UserTokens.user_id == current_user.id)
            .first()
        )
        workout_domain.replace_workout(db, db_workout, workout_update, user_tokens)
    except WorkoutRequestError as error:
        raise _http(error)

    db.commit()
    db.refresh(db_workout)

    if user_tokens and user_tokens.selected_calendar_id:
        update_google_calendar_event(db, user_tokens, db_workout, db_workout.health_data)
        db.commit()

    db.refresh(db_workout)
    catalog.annotate_workouts(db, [db_workout], locale)
    return db_workout


@router.patch("/{workout_id}", response_model=schemas.Workout)
def reschedule_workout(
    workout_id: str,
    times: schemas.WorkoutTimeUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Change a workout's start and end, auto-sync health data, and update the Calendar event."""
    try:
        db_workout = workout_domain.find_workout(db, current_user.id, workout_id)
    except WorkoutRequestError as error:
        raise _http(error)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    workout_domain.reschedule_workout(db, db_workout, times, user_tokens)

    db.commit()
    db.refresh(db_workout)

    if user_tokens and user_tokens.selected_calendar_id:
        update_google_calendar_event(db, user_tokens, db_workout, db_workout.health_data)
        db.commit()

    db.refresh(db_workout)
    catalog.annotate_workouts(db, [db_workout], locale)
    return db_workout


@router.delete("/{workout_id}", response_model=schemas.MessageOut)
def delete_workout(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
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
            # Keeping the row lets the user retry; dropping it would let the next
            # full sync import the surviving event again.
            if not delete_event(db, user_tokens, db_workout.google_event_id):
                raise HTTPException(status_code=502, detail="Could not delete the Google Calendar event")

    db.delete(db_workout)
    db.commit()
    return messages.message_fields("WORKOUT_DELETED", locale, "Workout deleted")


@router.get("/test-parse", response_model=List[dict])
def test_parse_calendar_events(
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
    time_min = (clock.utcnow() - timedelta(days=90)).isoformat() + "Z"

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
    except Exception as e:  # deliberate: mapped to an HTTP error that carries the message
        logger.error("Error fetching calendar events: %s", e)
        raise HTTPException(status_code=500, detail="Failed to fetch calendar events")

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


@router.post("/sync-all", response_model=schemas.CalendarSyncResult)
def sync_all_from_calendar(
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    stated: Optional[str] = Depends(stated_locale),
):
    """Synchronize all relevant workouts from Google Calendar for the current user."""
    try:
        return calendar_sync.sync_from_calendar(db, current_user, x_correlation_id, stated)
    except calendar_sync.CalendarSyncFailure as failure:
        detail = schemas.SyncErrorDetail(**failure.detail)
        raise HTTPException(status_code=failure.status_code, detail=detail.model_dump())


@router.get("/cardio-pending", response_model=List[schemas.CardioPendingWorkout])
def list_cardio_pending(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """List health-provider cardio workouts not yet pushed to Google Calendar."""
    workouts_q = (
        db.query(models.Workout)
        .join(models.HealthData, models.HealthData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.Workout.google_event_id.is_(None),
            models.HealthData.activity_name.isnot(None),
            models.HealthData.activity_name != "Weights",
        )
        .options(joinedload(models.Workout.health_data))
        .order_by(models.Workout.start_time.desc())
        .all()
    )
    return [
        {
            "id": w.id,
            "title": w.title,
            "start_time": w.start_time.isoformat(),
            "end_time": w.end_time.isoformat(),
            "activity_name": w.health_data.activity_name,
            "duration_ms": w.health_data.duration_ms,
            "calories": w.health_data.calories,
            "heart_rate_avg": w.health_data.heart_rate_avg,
            "distance_km": w.health_data.distance_km,
        }
        for w in workouts_q
    ]


@router.post("/calendar-health-cleanup", response_model=schemas.CalendarHealthCleanup)
def clean_health_from_calendar(
    body: schemas.CalendarHealthCleanupRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Remove health values already written into events, one batch per call; a dry run unless asked."""
    if current_user.calendar_health_metrics:
        raise messages.CodedHTTPException(409, "CALENDAR_HEALTH_METRICS_ON")
    result = calendar_health.clean_events(
        db, current_user, dry_run=body.dry_run, limit=body.limit, after=body.after)
    if result is None:
        raise messages.CodedHTTPException(400, "CALENDAR_NOT_CONNECTED")
    return result


@router.post("/sync-cardio-to-calendar", response_model=schemas.CardioCalendarSyncResult)
def sync_cardio_to_calendar(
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
            .options(joinedload(models.Workout.health_data))
            .filter(
                models.Workout.id == workout_id,
                models.Workout.user_id == current_user.id,
            )
            .first()
        )
        if not workout or not workout.health_data:
            failed += 1
            continue

        if workout.google_event_id:
            already_synced += 1
            continue

        f = workout.health_data
        duration_min = f.duration_ms // 60_000
        description = "[GymHub]\nActividad sincronizada automáticamente desde Fitbit\n\n"
        if current_user.calendar_health_metrics:
            description += (
                "[Health]\n"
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
            workout.google_event_created = True
            db.commit()
            synced += 1
        except Exception as e:  # deliberate: best effort: an external failure is logged and must not fail the request
            logger.error("Failed to create calendar event for workout %s: %s", workout_id, e)
            failed += 1

    return {"synced": synced, "failed": failed, "already_synced": already_synced}


@router.get("/{workout_id}", response_model=schemas.Workout)
def get_workout(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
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
    catalog.annotate_workouts(db, [workout], locale)
    return workout
