"""Bring the user's Google Calendar into their workouts (``POST /workouts/sync-all``)."""
import logging
import time
from typing import NoReturn, Optional

from googleapiclient.discovery import build
from sqlalchemy.orm import Session

from .. import catalog, messages, models
from ..calendar_import import CalendarFetchError, fetch_events, import_event, prune_missing
from ..services.google_calendar import get_google_credentials, update_google_calendar_event
from ..sync_diagnostics import canonical_correlation_id

logger = logging.getLogger(__name__)


class CalendarSyncFailure(Exception):
    """A sync that could not finish: the HTTP status and the typed error detail."""

    def __init__(self, status_code: int, detail: dict):
        super().__init__(detail["code"])
        self.status_code = status_code
        self.detail = detail


_CALENDAR_SYNC_ERROR_MESSAGES = {
    "GOOGLE_CALENDAR_NOT_CONNECTED": "Google Calendar is not connected.",
    "GOOGLE_CALENDAR_REAUTH_REQUIRED": "Google Calendar authorization must be renewed.",
    "GOOGLE_CALENDAR_API_RATE_LIMITED": "Google Calendar is temporarily rate limited.",
    "GOOGLE_CALENDAR_API_UNAVAILABLE": "Google Calendar is temporarily unavailable.",
    "GOOGLE_CALENDAR_API_TIMEOUT": "Google Calendar request timed out.",
    "GOOGLE_CALENDAR_API_REJECTED": "Google Calendar rejected the request.",
}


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


def _fail(
    *,
    stage: str,
    code: str,
    status_code: int,
    retryable: bool,
    correlation_id: str,
    started_at: float,
    provider_status: Optional[int] = None,
    exception_type: Optional[str] = None,
) -> NoReturn:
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
    raise CalendarSyncFailure(
        status_code,
        {
            "stage": stage,
            "code": code,
            "message": _CALENDAR_SYNC_ERROR_MESSAGES[code],
            "correlation_id": correlation_id,
            "retryable": retryable,
        },
    )


def sync_from_calendar(
    db: Session, user: models.User, x_correlation_id: Optional[str], stated: Optional[str]
) -> dict:
    """Import the user's events, prune what Google confirms is gone and commit.

    Raises ``CalendarSyncFailure`` when the calendar cannot be read.
    """
    correlation_id = canonical_correlation_id(x_correlation_id)
    started_at = time.monotonic()
    _calendar_sync_log("calendar_sync.started", correlation_id)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == user.id)
        .first()
    )
    if not user_tokens:
        _fail(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_NOT_CONNECTED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )
    if not user_tokens.google_access_token:
        _fail(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_REAUTH_REQUIRED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )

    try:
        creds = get_google_credentials(user_tokens, db)
    except Exception as e:  # deliberate: mapped to a typed calendar sync failure
        _fail(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_API_UNAVAILABLE",
            status_code=500,
            retryable=True,
            correlation_id=correlation_id,
            started_at=started_at,
            exception_type=type(e).__name__,
        )
    if not creds:
        _fail(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_REAUTH_REQUIRED",
            status_code=400,
            retryable=False,
            correlation_id=correlation_id,
            started_at=started_at,
        )

    try:
        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    except Exception as e:  # deliberate: mapped to a typed calendar sync failure
        _fail(
            stage="google_calendar",
            code="GOOGLE_CALENDAR_API_UNAVAILABLE",
            status_code=500,
            retryable=True,
            correlation_id=correlation_id,
            started_at=started_at,
            exception_type=type(e).__name__,
        )
    calendar_id = user_tokens.selected_calendar_id or "primary"

    try:
        fetched = fetch_events(service, calendar_id, user_tokens.google_calendar_sync_token)
    except CalendarFetchError as e:
        _fail(
            stage="google_calendar",
            code=e.code,
            status_code=500,
            retryable=e.retryable,
            correlation_id=correlation_id,
            started_at=started_at,
            provider_status=e.provider_status,
            exception_type=e.exception_type,
        )
    if fetched.sync_token_expired:
        user_tokens.google_calendar_sync_token = None
    all_events = fetched.events
    next_sync_token = fetched.next_sync_token
    is_incremental = fetched.is_incremental
    time_min_dt = fetched.window_start

    processed_count = 0
    kept_unchanged_count = 0
    unread_lines: list[dict] = []
    calendar_event_ids = set()

    muscle_map = {m.name.lower(): m for m in db.query(models.Muscle).all()}
    locale = catalog.resolve_locale(user_locale=user.locale)

    for event in all_events:
        calendar_event_ids.add(event.get("id"))
        outcome = import_event(
            db,
            user.id,
            event,
            muscle_map=muscle_map,
            locale=locale,
            correct_description=lambda w: update_google_calendar_event(db, user_tokens, w, w.health_data),
        )
        processed_count += outcome.processed
        kept_unchanged_count += outcome.kept_unchanged
        unread_lines.extend(outcome.unread_lines)

    deleted_count = 0
    # Only against a calendar the user chose: with none, "primary" is read, and the events of the calendar
    # used before a disconnect are not in it.
    if not is_incremental and time_min_dt and user_tokens.selected_calendar_id:
        deleted_count = prune_missing(
            db, service, calendar_id, user.id, time_min_dt, calendar_event_ids
        )

    if next_sync_token:
        user_tokens.google_calendar_sync_token = next_sync_token

    db.commit()
    sync_type = "incremental" if is_incremental else "full"
    summary = messages.calendar_sync_summary(
        stated, sync_type, processed_count, deleted_count, kept_unchanged_count
    )
    _calendar_sync_log(
        "calendar_sync.completed",
        correlation_id,
        duration_ms=round((time.monotonic() - started_at) * 1000),
        sync_type=sync_type,
        processed=processed_count,
        deleted=deleted_count,
    )
    return {
        **summary,
        "correlation_id": correlation_id,
        "sync_type": sync_type,
        "processed": processed_count,
        "deleted": deleted_count,
        "kept_unchanged": kept_unchanged_count,
        "unread_lines": unread_lines,
    }
