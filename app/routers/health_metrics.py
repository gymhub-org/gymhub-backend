import logging
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import consents, clock
from ..config import settings
from .. import auth, database, models, schemas
from ..health import HealthProvider, SleepSession, get_health_provider
from ..log_safety import describe_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])

def _apply_upsert(db: Session, existing, model_class, fields: dict) -> None:
    if existing:
        for k, v in fields.items():
            setattr(existing, k, v)
    else:
        db.add(model_class(**fields))


def _last_synced_date(db: Session, user_id: str, model) -> Optional[str]:
    """Return the most recent date string stored in `model` for this user, or None."""
    result = (
        db.query(func.max(model.date))
        .filter(model.user_id == user_id)
        .scalar()
    )
    return result  # "YYYY-MM-DD" or None


def get_sync_status_for(db: Session, user_id: str) -> dict:
    """The stored sync state of a user: last sleep date, last daily date and whether there is any data."""
    last_sleep = _last_synced_date(db, user_id, models.SleepLog)
    last_daily = _last_synced_date(db, user_id, models.DailyHealth)
    return {
        "last_sleep_date": last_sleep,
        "last_daily_date": last_daily,
        "has_data": bool(last_sleep or last_daily),
    }


_FULL_SYNC_DAYS = 365
# Re-fetch the last ~5 weeks on every incremental sync. health provider revises a day's
# totals after the fact (the device syncs late, sleep stages finalize hours
# later), so a 1-day overlap permanently strands any day that was first stored
# incomplete. Time-series endpoints return the whole range in a single call, so
# widening the window costs no extra API requests.
_INCREMENTAL_OVERLAP_DAYS = 35


def _determine_sync_range(db: Session, user_id: str, full: bool = False) -> tuple[str, str]:
    """Return (from_date, to_date) for the next sync.

    First sync or ``full=True``: last 365 days.
    Subsequent: from ``_INCREMENTAL_OVERLAP_DAYS`` before the latest known date
    to today, so late-arriving wearable data corrects previously stored days.
    """
    today = clock.utcnow().date()
    to_date = today.strftime("%Y-%m-%d")

    last_sleep = _last_synced_date(db, user_id, models.SleepLog)
    last_daily = _last_synced_date(db, user_id, models.DailyHealth)

    known_dates = [d for d in [last_sleep, last_daily] if d]
    if full or not known_dates:
        from_date = (today - timedelta(days=_FULL_SYNC_DAYS)).strftime("%Y-%m-%d")
    else:
        latest_known = max(known_dates)
        overlap_date = (
            datetime.strptime(latest_known, "%Y-%m-%d").date()
            - timedelta(days=_INCREMENTAL_OVERLAP_DAYS)
        )
        from_date = overlap_date.strftime("%Y-%m-%d")

    return from_date, to_date


def _upsert_sleep(db: Session, user_id: str, session: SleepSession, provider: str) -> bool:
    """Upsert a SleepLog from a neutral sleep session. Returns True if saved.

    Matching order: same provider + external id, then any stored night of this
    user that overlaps the session's time window (so a legacy Fitbit row and a
    Google Health row of the same night collapse into one, as ids differ).
    """
    if not session.external_id:
        return False

    fields = dict(
        user_id=user_id,
        provider=provider,
        external_id=session.external_id,
        fitbit_log_id=session.external_id,
        date=session.date,
        start_time=session.start_time,
        end_time=session.end_time,
        duration_ms=session.duration_ms,
        efficiency=session.efficiency,
        minutes_asleep=session.minutes_asleep,
        minutes_awake=session.minutes_awake,
        minutes_to_fall_asleep=session.minutes_to_fall_asleep,
        time_in_bed=session.time_in_bed,
        minutes_deep=session.minutes_deep,
        minutes_light=session.minutes_light,
        minutes_rem=session.minutes_rem,
        minutes_wake=session.minutes_wake,
        is_main_sleep=session.is_main_sleep,
        log_type=session.log_type,
    )

    existing = (
        db.query(models.SleepLog)
        .filter(
            models.SleepLog.user_id == user_id,
            models.SleepLog.provider == provider,
            models.SleepLog.external_id == session.external_id,
        )
        .first()
    )
    if existing is None and session.start_time and session.end_time:
        existing = (
            db.query(models.SleepLog)
            .filter(
                models.SleepLog.user_id == user_id,
                models.SleepLog.start_time < session.end_time,
                models.SleepLog.end_time > session.start_time,
            )
            .first()
        )
    _apply_upsert(db, existing, models.SleepLog, fields)
    return True


def _sync_sleep_range(
    db: Session,
    provider: HealthProvider,
    user_id: str,
    from_date: str,
    to_date: str,
) -> int:
    """Fetch sleep sessions for the range and upsert them. Returns count."""
    before_date = (
        datetime.strptime(to_date, "%Y-%m-%d") + timedelta(days=1)
    ).strftime("%Y-%m-%d")

    sessions = provider.list_sleep(before_date, limit=100)
    saved = 0
    for session in sessions:
        if session.date < from_date:
            break  # list is sorted newest first — stop once outside window
        if _upsert_sleep(db, user_id, session, provider.name):
            saved += 1
    return saved


def _sync_daily_range(
    db: Session,
    provider: HealthProvider,
    user_id: str,
    from_date: str,
    to_date: str,
) -> int:
    """Fetch daily metrics for the range and upsert them. Returns day count."""
    metrics = provider.get_daily_metrics(from_date, to_date)
    for day in metrics:
        existing = (
            db.query(models.DailyHealth)
            .filter(
                models.DailyHealth.user_id == user_id,
                models.DailyHealth.date == day.date,
            )
            .first()
        )
        fields = {"user_id": user_id, "date": day.date, "provider": provider.name, **day.values()}
        _apply_upsert(db, existing, models.DailyHealth, fields)
    return len(metrics)


@router.post("/sync", dependencies=[consents.require(consents.HEALTH_SYNC)], response_model=schemas.HealthMetricsSyncResult, response_model_exclude_none=True)
def sync_health_data(
    full: bool = Query(False, description="Force a full 365-day re-sync instead of incremental"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Smart incremental sync of health provider sleep and daily activity.

    First call (or ``full=True``): fetches up to 365 days of history using batch
    APIs (split at the provider's range limits). Subsequent calls: re-fetch a rolling overlap window so
    late-arriving wearable data corrects previously stored days.
    """
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is None or not provider.is_connected():
        return {"sleep_synced": 0, "days_synced": 0, "error": "Health provider not connected"}

    interval = timedelta(minutes=settings.HEALTH_SYNC_MIN_INTERVAL_MINUTES)
    last = user_tokens.health_last_synced_at
    if not full and last is not None and interval and clock.utcnow() - last < interval:
        status = get_sync_status_for(db, current_user.id)
        return {"sleep_synced": 0, "days_synced": 0, "skipped": True, "last_synced_at": last.isoformat(), **status}

    from_date, to_date = _determine_sync_range(db, current_user.id, full=full)
    logger.info("Health sync for user %s: %s → %s", current_user.id, from_date, to_date)

    sleep_synced = 0
    days_synced = 0
    failed = False

    try:
        sleep_synced = _sync_sleep_range(db, provider, current_user.id, from_date, to_date)
    except Exception as e:  # deliberate: best effort: an external failure is logged and must not fail the request
        failed = True
        logger.error("Sleep sync failed: %s", describe_error(e))

    try:
        days_synced = _sync_daily_range(db, provider, current_user.id, from_date, to_date)
    except Exception as e:  # deliberate: best effort: an external failure is logged and must not fail the request
        failed = True
        logger.error("Daily sync failed: %s", describe_error(e))

    if not failed:  # a failed sync must not hold the next visit back
        user_tokens.health_last_synced_at = clock.utcnow()
    db.commit()
    return {
        "sleep_synced": sleep_synced,
        "days_synced": days_synced,
        "from_date": from_date,
        "to_date": to_date,
    }


@router.get("/sync-status", response_model=schemas.HealthSyncStatus)
def get_sync_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return the last synced date for sleep and daily data."""
    return get_sync_status_for(db, current_user.id)


@router.get("/sleep", response_model=List[schemas.SleepLog])
def get_sleep_logs(
    days: int = Query(30, ge=1),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return sleep logs for the last N days, most-recent first (main sleep only)."""
    cutoff = (clock.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    return (
        db.query(models.SleepLog)
        .filter(
            models.SleepLog.user_id == current_user.id,
            models.SleepLog.date >= cutoff,
            models.SleepLog.is_main_sleep.is_(True),
        )
        .order_by(models.SleepLog.date.desc())
        .all()
    )


@router.get("/daily", response_model=List[schemas.DailyHealth])
def get_daily_health(
    days: int = Query(30, ge=1),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return daily health summaries for the last N days, most-recent first."""
    cutoff = (clock.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    return (
        db.query(models.DailyHealth)
        .filter(
            models.DailyHealth.user_id == current_user.id,
            models.DailyHealth.date >= cutoff,
        )
        .order_by(models.DailyHealth.date.desc())
        .all()
    )
