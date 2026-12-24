import dataclasses
import logging
import time
import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session, joinedload

from .. import auth, database, models, schemas
from ..health import (
    HealthActivity,
    HealthProcessingError,
    HealthProvider,
    HealthProviderError,
    get_health_provider,
)
from ..health.storage import store_activity
from ..health_sync import BulkSyncFailure, resolve_has_gps, run_bulk_sync
from ..health.workouts import is_weights_workout
from ..services.cardio import record_cardio_set
from ..services.google_calendar import update_google_calendar_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workouts", tags=["health"])


_SYNC_ERROR_MESSAGES = {
    "HEALTH_MATCHING_FAILED": "Health activity matching failed.",
    "HEALTH_PROCESSING_FAILED": "Health activity processing failed.",
    "HEALTH_PERSISTENCE_FAILED": "Health data could not be saved.",
    "GOOGLE_HEALTH_REAUTH_REQUIRED": "Google Health authorization must be renewed.",
    "GOOGLE_HEALTH_ACCOUNT_NOT_LINKED": "This Google account has no Google Health profile.",
    "GOOGLE_HEALTH_SCOPE_MISSING": "Google Health access is missing a required permission.",
    "GOOGLE_HEALTH_API_DISABLED": "The Google Health API is not enabled for this app's Google Cloud project.",
    "GOOGLE_HEALTH_RATE_LIMITED": "Google Health rate limit reached. Wait a few minutes and try again.",
    "GOOGLE_HEALTH_UNAVAILABLE": "Google Health is temporarily unavailable.",
    "GOOGLE_HEALTH_REJECTED": "Google Health rejected the request.",
    "GOOGLE_HEALTH_RESPONSE_INVALID": "Google Health returned an invalid response.",
    "GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED": "Google Health activity processing failed.",
}
_DEFAULT_SYNC_ERROR_MESSAGE = "The health provider request failed."


def _sync_error_message(code: str) -> str:
    return _SYNC_ERROR_MESSAGES.get(code, _DEFAULT_SYNC_ERROR_MESSAGE)


def _canonical_correlation_id(value: Optional[str]) -> str:
    if value:
        try:
            parsed = uuid.UUID(value)
            if parsed.version == 4 and str(parsed) == value:
                return value
        except (ValueError, AttributeError):
            pass
    return str(uuid.uuid4())


def _sync_log(event: str, correlation_id: str, route: str, **fields) -> None:
    if "created" in fields:
        # LogRecord.created is reserved for the event timestamp.
        fields["created_count"] = fields.pop("created")
    logger.info(
        event,
        extra={
            "event": event,
            "correlation_id": correlation_id,
            "route": route,
            **fields,
        },
    )


def _raise_sync_failure(
    failure: HealthProviderError,
    correlation_id: str,
    route: str,
    started_at: float,
    exception_type: Optional[str] = None,
) -> None:
    fields = {
        "stage": failure.stage,
        "code": failure.code,
        "http_status": failure.status_code,
        "retryable": failure.retryable,
        "duration_ms": round((time.monotonic() - started_at) * 1000),
    }
    if failure.provider_status is not None:
        fields["provider_status"] = failure.provider_status
    if failure.rate_limit_remaining is not None:
        fields["rate_limit_remaining"] = failure.rate_limit_remaining
    if failure.rate_limit_reset_seconds is not None:
        fields["rate_limit_reset_seconds"] = failure.rate_limit_reset_seconds
    if exception_type is not None:
        fields["exception_type"] = exception_type
    _sync_log("health_sync.failed", correlation_id, route, **fields)
    detail = schemas.SyncErrorDetail(
        stage=failure.stage,
        code=failure.code,
        message=_sync_error_message(failure.code),
        correlation_id=correlation_id,
        retryable=failure.retryable,
    )
    raise HTTPException(status_code=failure.status_code, detail=detail.model_dump())


def _processing_failure(code: str = "HEALTH_PROCESSING_FAILED") -> HealthProviderError:
    return HealthProcessingError("processing", code, 500, False)


def _persistence_failure() -> HealthProviderError:
    return HealthProviderError("database_persistence", "HEALTH_PERSISTENCE_FAILED", 500, True)


def _is_gym_activity(activity: HealthActivity) -> bool:
    """Returns True for Weights activities that map to a Calendar gym session."""
    return "weights" in activity.name.lower()


_RUN_ACTIVITY_TYPE_IDS = {90009, 90013}  # Run, Treadmill Run
_RUN_NAMES = {"run", "running", "outdoor run", "treadmill", "jogging"}


def _resolve_activity_name(activity: HealthActivity) -> str:
    """Return a display name, resolving generic health provider types via heuristics.

    Pixel Watch records outdoor runs as 'Workout' (activityTypeId 90013) with
    hasGps=false when using Connected GPS (phone GPS). We detect it by activityTypeId
    or by hasGps being True, so the name stored in DB is 'Run' not 'Workout'.
    """
    name = activity.name or "Actividad de salud"
    type_id = activity.activity_type_id

    if name.lower() in _RUN_NAMES:
        return "Run"
    if name.lower() == "workout" and (activity.has_gps or type_id in _RUN_ACTIVITY_TYPE_IDS):
        return "Run"
    return name


def _should_skip_activity(activity: HealthActivity) -> bool:
    """Returns True for activities that should not generate standalone workouts.

    Walk: auto-tracked steps. Weights: synced from Calendar via bulk sync.
    """
    return activity.name.lower() in ("walk", "weights")


def _activity_matches_any_workout(activity: HealthActivity, workouts: list) -> bool:
    """Returns True if a health provider activity overlaps an existing DB workout by time.

    Gym (weights): ±3 h window. Cardio: ±2 h window matched by activity name.
    """
    act_name = activity.name
    act_start = activity.start_time
    act_end = act_start + timedelta(milliseconds=activity.duration_ms)

    if _is_gym_activity(activity):
        for w in workouts:
            if abs((act_start - w.start_time).total_seconds()) < 10800:
                return True
            mid = w.start_time + (w.end_time - w.start_time) / 2
            if act_start <= mid <= act_end:
                return True
    else:
        resolved_name = _resolve_activity_name(activity)
        for w in workouts:
            if abs((act_start - w.start_time).total_seconds()) < 7200:
                fd = w.fitbit_data
                if fd and fd.activity_name:
                    stored = fd.activity_name.lower()
                    if stored in (act_name.lower(), resolved_name.lower()):
                        return True
                elif w.title.lower() in (act_name.lower(), resolved_name.lower()):
                    return True
    return False


def _store_activity(
    health_data: models.FitbitData,
    activity: HealthActivity,
    provider: HealthProvider,
    log_id: Optional[str],
) -> None:
    store_activity(health_data, activity, provider.name, log_id)


_resolve_has_gps = resolve_has_gps


def _collect_pending_health_activities(
    db: Session,
    provider: HealthProvider,
    user_id: str,
    days: int,
    *,
    strict: bool = False,
    correlation_id: Optional[str] = None,
    processing_failures: Optional[list] = None,
    cutoff: Optional[datetime] = None,
) -> list:
    """Return health provider activities from the last `days` with no matching GymHub workout.

    Mirrors the detection used by sync-health-create-missing but performs no
    writes, so it backs both the create endpoint and a read-only preview.
    """
    activities = provider.list_activities(
        days,
        strict=strict,
        correlation_id=correlation_id,
        processing_failures=processing_failures,
        after=cutoff,
    )
    if not activities:
        return []

    now = datetime.utcnow()
    cutoff = cutoff or now - timedelta(days=days)

    existing_log_ids = {
        fd[0]
        for fd in db.query(models.FitbitData.fitbit_log_id)
        .join(models.Workout, models.FitbitData.workout_id == models.Workout.id)
        .filter(models.Workout.user_id == user_id)
        .all()
        if fd[0]
    }
    existing = (
        db.query(models.Workout)
        .options(joinedload(models.Workout.fitbit_data))
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= cutoff,
            models.Workout.start_time <= now,
        )
        .all()
    )

    pending = []
    for activity in activities:
        if _should_skip_activity(activity):
            continue
        if activity.external_id in existing_log_ids:
            continue
        if _activity_matches_any_workout(activity, existing):
            continue
        pending.append(activity)
    return pending


def _health_sync_cutoff(db: Session, user_id: str, days: Optional[int]) -> datetime:
    if days is not None:
        return datetime.utcnow() - timedelta(days=days)
    latest = (
        db.query(models.Workout.start_time)
        .join(models.FitbitData, models.FitbitData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.FitbitData.fitbit_log_id.isnot(None),
            models.FitbitData.fitbit_log_id != "",
        )
        .order_by(models.Workout.start_time.desc())
        .first()
    )
    return (latest[0] - timedelta(days=2)) if latest else datetime.utcnow() - timedelta(days=30)


@router.get("/health-pending", response_model=list)
async def list_health_pending(
    days: int = 30,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Preview health provider activities (last N days) not yet imported as GymHub workouts.

    Read-only counterpart to sync-health-create-missing: lets the UI/assistant
    show which cardio activities are pending upload before creating anything.
    """
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens:
        return []
    provider = get_health_provider(db, user_tokens)
    if not provider.is_connected():
        return []

    pending = _collect_pending_health_activities(db, provider, current_user.id, days)
    result = []
    for activity in pending:
        act_start = activity.start_time
        result.append(
            {
                "log_id": activity.external_id,
                "activity_name": _resolve_activity_name(activity),
                "start_time": act_start.isoformat(),
                "date": act_start.strftime("%Y-%m-%d %H:%M"),
                "duration_min": round(activity.duration_ms / 60000, 1),
                "distance_km": activity.distance_km,
                "calories": activity.calories,
                "has_gps": _resolve_has_gps(provider, activity),
            }
        )
    return result


_SYNC_ERROR_RESPONSES = {
    424: {"model": schemas.SyncErrorResponse},
    500: {"model": schemas.SyncErrorResponse},
    502: {"model": schemas.SyncErrorResponse},
    503: {"model": schemas.SyncErrorResponse},
    504: {"model": schemas.SyncErrorResponse},
}


@router.post(
    "/sync-health-bulk",
    response_model=schemas.HealthBulkSyncResponse,
    responses=_SYNC_ERROR_RESPONSES,
)
async def sync_health_bulk(
    days: Optional[int] = None,
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Sync health provider data for past workouts with safe stage-aware diagnostics."""
    correlation_id = _canonical_correlation_id(x_correlation_id)
    route = "sync_health_bulk"
    started_at = time.monotonic()
    _sync_log("health_sync.started", correlation_id, route)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    # health provider is optional: this endpoint is one of several best-effort steps in
    # the calendar sync flow, so a missing connection is a normal state, not a
    # client error. Return gracefully (mirroring sync-health-create-missing)
    # instead of raising 400, which would surface a spurious "partial sync".
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is None or not provider.is_connected():
        result = schemas.HealthBulkSyncResponse(
            skipped="health_not_connected",
            outcome=schemas.SyncOutcome.SKIPPED,
            correlation_id=correlation_id,
        )
        _sync_log(
            "health_sync.completed",
            correlation_id,
            route,
            outcome=result.outcome.value,
            synced=0,
            not_found=0,
            failed=0,
            total=0,
            duration_ms=round((time.monotonic() - started_at) * 1000),
        )
        return result

    cutoff = _health_sync_cutoff(db, current_user.id, days)
    try:
        summary = run_bulk_sync(
            db,
            current_user.id,
            user_tokens,
            provider,
            cutoff,
            correlation_id,
            # Looked up at call time so tests can patch the router's name.
            lambda db_, tokens, workout, health_data: update_google_calendar_event(
                db_, tokens, workout, health_data
            ),
        )
    except BulkSyncFailure as failure:
        failed_stage = (
            _processing_failure(failure.code)
            if failure.code == "HEALTH_MATCHING_FAILED"
            else _persistence_failure()
        )
        _raise_sync_failure(failed_stage, correlation_id, route, started_at, failure.exception_type)

    result = schemas.HealthBulkSyncResponse(
        synced=summary.synced,
        not_found=summary.not_found,
        total=summary.total,
        failed=summary.failed,
        outcome=summary.outcome,
        correlation_id=correlation_id,
        issues=summary.issues,
        message=summary.message,
    )
    _sync_log(
        "health_sync.completed",
        correlation_id,
        route,
        outcome=summary.outcome.value,
        synced=summary.synced,
        not_found=summary.not_found,
        failed=summary.failed,
        total=summary.total,
        duration_ms=round((time.monotonic() - started_at) * 1000),
    )
    return result


@router.post(
    "/sync-health-create-missing",
    response_model=schemas.HealthCreateMissingResponse,
    responses=_SYNC_ERROR_RESPONSES,
)
async def sync_health_create_missing(
    days: Optional[int] = None,
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Fetch recent health provider activities and create workouts for any without a DB match."""
    correlation_id = _canonical_correlation_id(x_correlation_id)
    route = "sync_health_create_missing"
    started_at = time.monotonic()
    _sync_log("health_sync.started", correlation_id, route)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is None or not provider.is_connected():
        result = schemas.HealthCreateMissingResponse(
            outcome=schemas.SyncOutcome.SKIPPED,
            correlation_id=correlation_id,
        )
        _sync_log(
            "health_sync.completed",
            correlation_id,
            route,
            outcome=result.outcome.value,
            created=0,
            failed=0,
            duration_ms=round((time.monotonic() - started_at) * 1000),
        )
        return result

    processing_failures = []
    cutoff = _health_sync_cutoff(db, current_user.id, days)
    effective_days = days if days is not None else 30
    try:
        pending = _collect_pending_health_activities(
            db,
            provider,
            current_user.id,
            effective_days,
            strict=True,
            correlation_id=correlation_id,
            processing_failures=processing_failures,
            cutoff=cutoff,
        )
    except HealthProviderError as failure:
        db.rollback()
        _raise_sync_failure(failure, correlation_id, route, started_at)
    except Exception as error:
        db.rollback()
        failure = _processing_failure("HEALTH_MATCHING_FAILED")
        _sync_log(
            "health_sync.failed",
            correlation_id,
            route,
            stage=failure.stage,
            code=failure.code,
            http_status=500,
            retryable=False,
            exception_type=type(error).__name__,
            duration_ms=round((time.monotonic() - started_at) * 1000),
        )
        detail = schemas.SyncErrorDetail(
            stage=failure.stage,
            code=failure.code,
            message=_sync_error_message(failure.code),
            correlation_id=correlation_id,
            retryable=False,
        )
        raise HTTPException(status_code=500, detail=detail.model_dump()) from None

    prepared = []
    for activity in pending:
        act_start = activity.start_time
        act_end = act_start + timedelta(milliseconds=activity.duration_ms)
        activity_name = _resolve_activity_name(activity)
        new_log_id = activity.external_id
        azm = activity.zone_minutes
        try:
            has_gps = _resolve_has_gps(provider, activity)
        except HealthProviderError:
            has_gps = False
        prepared.append((activity, activity_name, act_start, act_end, new_log_id, azm, has_gps))

    created_activities = []
    try:
        for activity, activity_name, act_start, act_end, new_log_id, azm, has_gps in prepared:
            workout = models.Workout(
                user_id=current_user.id,
                start_time=act_start,
                end_time=act_end,
                title=activity_name,
            )
            db.add(workout)
            db.flush()
            health_data = models.FitbitData(workout_id=workout.id)
            _store_activity(health_data, activity, provider, new_log_id)
            health_data.activity_name = activity_name
            health_data.has_gps = has_gps
            db.add(health_data)
            workout.fitbit_data = health_data
            record_cardio_set(db, workout, health_data)
            created_activities.append(
                {"activity_name": activity_name, "date": act_start.strftime("%Y-%m-%d %H:%M")}
            )
        db.flush()
        db.commit()
    except Exception as error:
        db.rollback()
        _raise_sync_failure(
            _persistence_failure(),
            correlation_id,
            route,
            started_at,
            type(error).__name__,
        )

    failed = len(processing_failures)
    outcome = (
        schemas.SyncOutcome.PARTIAL
        if failed
        else schemas.SyncOutcome.SUCCESS
        if prepared
        else schemas.SyncOutcome.NO_DATA
    )
    issues = (
        [
            schemas.SyncIssue(
                stage=schemas.ServerSyncStage.PROCESSING,
                code="GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED",
                retryable=False,
                count=failed,
            )
        ]
        if failed
        else []
    )
    msg_parts: list[str] = []
    if len(prepared) > 0:
        msg_parts.append(f"{len(prepared)} actividad(es) añadida(s) al calendario")
    if failed > 0:
        msg_parts.append(f"{failed} con error")
    message = f"Sincronización de actividades de salud: {', '.join(msg_parts)}." if msg_parts else "No se encontraron actividades de salud nuevas."
    result = schemas.HealthCreateMissingResponse(
        created=len(prepared),
        created_activities=created_activities,
        failed=failed,
        outcome=outcome,
        correlation_id=correlation_id,
        issues=issues,
        message=message,
    )
    _sync_log(
        "health_sync.completed",
        correlation_id,
        route,
        outcome=outcome.value,
        created=len(prepared),
        failed=failed,
        duration_ms=round((time.monotonic() - started_at) * 1000),
    )
    return result


@router.post("/{workout_id}/sync-health", response_model=schemas.HealthData)
async def sync_health_to_workout(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Manually sync health provider activity data to a specific workout."""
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

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is None or not provider.is_connected():
        raise HTTPException(status_code=400, detail="Health provider not connected or token invalid")

    activity = provider.find_activity(
        db_workout.start_time,
        db_workout.end_time,
        required_activity_name="weights"
        if is_weights_workout(db_workout)
        else None,
    )
    if not activity:
        raise HTTPException(
            status_code=404,
            detail="No matching health activity found for this workout time",
        )

    health_data = (
        db.query(models.FitbitData)
        .filter(models.FitbitData.workout_id == workout_id)
        .first()
    )
    if not health_data:
        health_data = models.FitbitData(workout_id=workout_id)
        db.add(health_data)

    log_id_for_gps = activity.external_id or None
    _store_activity(health_data, activity, provider, log_id_for_gps)
    health_data.activity_name = _resolve_activity_name(activity)
    # The activities-list `hasGps` flag is False for Connected GPS (phone GPS
    # paired to the watch), yet the TCX still contains trackpoints. Probe the
    # TCX directly so manually-synced runs match the bulk/create-missing paths.
    health_data.has_gps = provider.has_gps(log_id_for_gps) if log_id_for_gps else False

    db.commit()
    db.refresh(health_data)

    if record_cardio_set(db, db.get(models.Workout, workout_id), health_data):
        db.commit()

    if user_tokens and user_tokens.selected_calendar_id:
        db_workout = (
            db.query(models.Workout)
            .options(joinedload(models.Workout.fitbit_data))
            .filter(models.Workout.id == workout_id)
            .first()
        )
        update_google_calendar_event(db, user_tokens, db_workout, db_workout.fitbit_data)
        db.commit()

    return health_data


@router.post("/sync-gps-flags", response_model=dict)
async def sync_gps_flags(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Retroactively probe GPS for health data records that have a log_id but has_gps=False."""
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not get_health_provider(db, user_tokens).is_connected():
        raise HTTPException(status_code=400, detail="Health provider not connected.")

    skip_names = ("weights", "walk")
    candidates = (
        db.query(models.FitbitData)
        .join(models.Workout, models.FitbitData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.FitbitData.fitbit_log_id.isnot(None),
            models.FitbitData.fitbit_log_id != "",
            models.FitbitData.has_gps.is_(False),
        )
        .all()
    )

    provider = get_health_provider(db, user_tokens)
    checked, updated = 0, 0
    for fd in candidates:
        if fd.activity_name and fd.activity_name.lower() in skip_names:
            continue
        checked += 1
        try:
            if provider.has_gps(fd.fitbit_log_id):
                fd.has_gps = True
                updated += 1
        except Exception as error:
            logger.warning(
                "health provider GPS probe failed",
                extra={"exception_type": type(error).__name__},
            )

    db.commit()
    return {"updated": updated, "checked": checked}


@router.get("/{workout_id}/route", response_model=list)
async def get_workout_route(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return GPS trackpoints {lat, lon, ele} for a workout. Requires health provider location scope."""
    workout = (
        db.query(models.Workout)
        .options(joinedload(models.Workout.fitbit_data))
        .filter(
            models.Workout.id == workout_id,
            models.Workout.user_id == current_user.id,
        )
        .first()
    )
    if not workout or not workout.fitbit_data or not workout.fitbit_data.fitbit_log_id:
        raise HTTPException(status_code=404, detail="No GPS route available for this workout")

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not get_health_provider(db, user_tokens).is_connected():
        raise HTTPException(status_code=400, detail="Health provider not connected")

    log_id = workout.fitbit_data.fitbit_log_id
    logger.debug("Fetching GPS route for workout %s, log_id=%s", workout_id, log_id)
    points = [
        dataclasses.asdict(point)
        for point in get_health_provider(db, user_tokens).get_route(log_id)
    ]
    if not points:
        logger.warning(
            "No GPS trackpoints for workout %s (log_id=%s) — "
            "check the health provider location scope or device GPS",
            workout_id,
            log_id,
        )
        raise HTTPException(
            status_code=404,
            detail="No GPS trackpoints found — reconnect the health provider with location scope",
        )
    logger.debug("Returning %d GPS points for workout %s", len(points), workout_id)
    return points
