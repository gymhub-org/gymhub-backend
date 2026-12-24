"""Read the events of a Google Calendar for the import: incremental by sync token, else a full window."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from googleapiclient.errors import HttpError
from .. import clock

FULL_SYNC_DAYS = 730


class CalendarFetchError(Exception):
    """Google could not be read; ``code`` is one of the ``GOOGLE_CALENDAR_*`` diagnostics."""

    def __init__(self, code: str, retryable: bool, provider_status: Optional[int] = None, exception_type: Optional[str] = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.provider_status = provider_status
        self.exception_type = exception_type


@dataclass
class FetchedEvents:
    events: list[dict[str, Any]] = field(default_factory=list)
    next_sync_token: Optional[str] = None
    is_incremental: bool = False
    window_start: Optional[datetime] = None  # start of the full window; None for an incremental read
    sync_token_expired: bool = False  # Google answered 410: the stored token must be dropped


def provider_diagnostic(status_code: Optional[int]) -> tuple[str, bool]:
    """``(code, retryable)`` for the HTTP status Google answered with."""
    if status_code in {401, 403}:
        return "GOOGLE_CALENDAR_REAUTH_REQUIRED", False
    if status_code == 429:
        return "GOOGLE_CALENDAR_API_RATE_LIMITED", True
    if status_code in {408, 504}:
        return "GOOGLE_CALENDAR_API_TIMEOUT", True
    if status_code is not None and 400 <= status_code < 500:
        return "GOOGLE_CALENDAR_API_REJECTED", False
    return "GOOGLE_CALENDAR_API_UNAVAILABLE", True


def _fail(exc: Exception) -> CalendarFetchError:
    status = getattr(exc.resp, "status", None) if isinstance(exc, HttpError) else None
    code, retryable = provider_diagnostic(status)
    return CalendarFetchError(code, retryable, status, type(exc).__name__)


def fetch_events(service, calendar_id: str, sync_token: Optional[str]) -> FetchedEvents:
    """The changed events since ``sync_token``; with no token (or an expired one) the last two years.

    Raises ``CalendarFetchError``. A 410 on the incremental read falls back to the full read and sets
    ``sync_token_expired``.
    """
    result = FetchedEvents(is_incremental=bool(sync_token))
    if result.is_incremental:
        try:
            page_token = None
            while True:
                kwargs: dict = {
                    "calendarId": calendar_id,
                    "syncToken": sync_token,
                    "singleEvents": True,
                    "showDeleted": True,
                }
                if page_token:
                    kwargs["pageToken"] = page_token
                page = service.events().list(**kwargs).execute()
                result.events.extend(page.get("items", []))
                page_token = page.get("nextPageToken")
                result.next_sync_token = page.get("nextSyncToken", result.next_sync_token)
                if not page_token:
                    break
        except HttpError as e:
            if e.resp.status != 410:
                raise _fail(e) from e
            result.sync_token_expired = True
            result.is_incremental = False
            result.events = []

    if not result.is_incremental:
        result.window_start = clock.utcnow() - timedelta(days=FULL_SYNC_DAYS)
        time_min = result.window_start.isoformat() + "Z"
        try:
            page_token = None
            while True:
                page = service.events().list(
                    calendarId=calendar_id,
                    timeMin=time_min,
                    singleEvents=True,
                    orderBy="startTime",
                    showDeleted=True,
                    pageToken=page_token,
                ).execute()
                result.events.extend(page.get("items", []))
                page_token = page.get("nextPageToken")
                result.next_sync_token = page.get("nextSyncToken", result.next_sync_token)
                if not page_token:
                    break
        except Exception as e:  # deliberate: every Google failure is mapped to a diagnostic code by _fail
            raise _fail(e) from e
    return result
