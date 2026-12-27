import dataclasses
import logging
import time
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session, joinedload

from .. import consents, clock
from .. import auth, database, messages, models, schemas
from ..locale import stated_locale
from ..health import (
    HealthActivity,
    HealthProcessingError,
    HealthProvider,
    HealthProviderError,
    get_health_provider,
)
from ..health.storage import get_or_create_health_data, store_activity
from ..health_sync import (
    BulkSyncFailure,
    CreateMissingFailure,
    activity_matches_any_workout,
    collect_pending_health_activities,
    create_missing_workouts,
    is_gym_activity,
    resolve_activity_name,
    resolve_has_gps,
    run_bulk_sync,
    should_skip_activity,
)
from ..health.workouts import is_weights_workout
from ..services.cardio import record_cardio_set
from ..services.google_calendar import update_google_calendar_event

from ..sync_diagnostics import canonical_correlation_id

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


_is_gym_activity = is_gym_activity
_resolve_activity_name = resolve_activity_name
_should_skip_activity = should_skip_activity
_activity_matches_any_workout = activity_matches_any_workout


def _store_activity(
    health_data: models.HealthData,
    activity: HealthActivity,
    provider: HealthProvider,
    log_id: Optional[str],
) -> None:
    store_activity(health_data, activity, provider.name, log_id)


_resolve_has_gps = resolve_has_gps


_collect_pending_health_activities = collect_pending_health_activities


def _health_sync_cutoff(db: Session, user_id: str, days: Optional[int]) -> datetime:
    if days is not None:
        return clock.utcnow() - timedelta(days=days)
    latest = (
        db.query(models.Workout.start_time)
        .join(models.HealthData, models.HealthData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.HealthData.provider_log_id.isnot(None),
            models.HealthData.provider_log_id != "",
        )
        .order_by(models.Workout.start_time.desc())
        .first()
    )
    return (latest[0] - timedelta(days=2)) if latest else clock.utcnow() - timedelta(days=30)


@router.get("/health-pending", dependencies=[consents.require(consents.HEALTH_SYNC)], response_model=list)
def list_health_pending(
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
    dependencies=[consents.require(consents.HEALTH_SYNC)],
    response_model=schemas.HealthBulkSyncResponse,
    responses=_SYNC_ERROR_RESPONSES,
)
def sync_health_bulk(
    days: Optional[int] = None,
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """Sync health provider data for past workouts with safe stage-aware diagnostics."""
    correlation_id = canonical_correlation_id(x_correlation_id)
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
        calendar_updated=summary.calendar_updated,
        repaired=summary.repaired,
        remaining=summary.remaining,
        **messages.health_sync_summary(
            locale,
            summary.synced,
            summary.calendar_updated,
            summary.repaired,
            summary.not_found,
            summary.failed,
            summary.remaining,
        ),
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
    dependencies=[consents.require(consents.HEALTH_SYNC)],
    response_model=schemas.HealthCreateMissingResponse,
    responses=_SYNC_ERROR_RESPONSES,
)
def sync_health_create_missing(
    selection: Optional[schemas.HealthCreateMissingRequest] = None,
    days: Optional[int] = None,
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """Fetch recent health provider activities and create workouts for any without a DB match.

    With ``external_ids`` only those are created, looked for in the window ``health-pending`` lists.
    """
    chosen = selection.external_ids if selection else None
    correlation_id = canonical_correlation_id(x_correlation_id)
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
            skipped_ids=list(dict.fromkeys(chosen or [])),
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
    effective_days = days if days is not None else 30
    cutoff = _health_sync_cutoff(db, current_user.id, days if chosen is None else effective_days)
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
    except Exception as error:  # deliberate: mapped to a typed matching failure
        db.rollback()
        _raise_sync_failure(
            _processing_failure("HEALTH_MATCHING_FAILED"),
            correlation_id,
            route,
            started_at,
            type(error).__name__,
        )

    skipped_ids: list[str] = []
    if chosen is not None:
        pending_ids = {activity.external_id for activity in pending}
        skipped_ids = [external_id for external_id in dict.fromkeys(chosen) if external_id not in pending_ids]
        pending = [activity for activity in pending if activity.external_id in set(chosen)]

    try:
        created_activities = create_missing_workouts(db, current_user.id, provider, pending)
    except CreateMissingFailure as failure:
        _raise_sync_failure(
            _persistence_failure(), correlation_id, route, started_at, failure.exception_type
        )
    prepared = created_activities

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
    result = schemas.HealthCreateMissingResponse(
        created=len(prepared),
        created_activities=created_activities,
        failed=failed,
        outcome=outcome,
        correlation_id=correlation_id,
        issues=issues,
        skipped_ids=skipped_ids,
        **messages.health_create_summary(locale, len(prepared), failed),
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


@router.post("/{workout_id}/sync-health", dependencies=[consents.require(consents.HEALTH_SYNC)], response_model=schemas.HealthData)
def sync_health_to_workout(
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

    health_data = get_or_create_health_data(db, workout_id)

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
            .options(joinedload(models.Workout.health_data))
            .filter(models.Workout.id == workout_id)
            .first()
        )
        update_google_calendar_event(db, user_tokens, db_workout, db_workout.health_data)
        db.commit()

    return health_data


@router.post("/sync-gps-flags", dependencies=[consents.require(consents.HEALTH_SYNC)], response_model=schemas.GpsFlagsResult)
def sync_gps_flags(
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
        db.query(models.HealthData)
        .join(models.Workout, models.HealthData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.HealthData.provider_log_id.isnot(None),
            models.HealthData.provider_log_id != "",
            models.HealthData.has_gps.is_(False),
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
            if provider.has_gps(fd.provider_log_id):
                fd.has_gps = True
                updated += 1
        except Exception as error:  # deliberate: best effort: an external failure is logged and must not fail the request
            logger.warning(
                "health provider GPS probe failed",
                extra={"exception_type": type(error).__name__},
            )

    db.commit()
    return {"updated": updated, "checked": checked}


@router.get("/{workout_id}/route", dependencies=[consents.require(consents.HEALTH_SYNC)], response_model=list)
def get_workout_route(
    workout_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return GPS trackpoints {lat, lon, ele} for a workout. Requires health provider location scope."""
    workout = (
        db.query(models.Workout)
        .options(joinedload(models.Workout.health_data))
        .filter(
            models.Workout.id == workout_id,
            models.Workout.user_id == current_user.id,
        )
        .first()
    )
    if not workout or not workout.health_data or not workout.health_data.provider_log_id:
        raise HTTPException(status_code=404, detail="No GPS route available for this workout")

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if not user_tokens or not get_health_provider(db, user_tokens).is_connected():
        raise HTTPException(status_code=400, detail="Health provider not connected")

    log_id = workout.health_data.provider_log_id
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
