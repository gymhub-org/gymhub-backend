"""The provider-agnostic health data interface."""
from abc import ABC, abstractmethod
from datetime import datetime
from typing import ClassVar, Optional

from .dto import (
    DailyMetrics,
    HealthActivity,
    HealthTokens,
    RoutePoint,
    SleepSession,
)


class HealthProvider(ABC):
    """Operations every health data backend (Fitbit legacy, Google Health) offers.

    An instance is bound to one user's credentials. Data operations accept the
    opt-in ``strict`` flag: when true, failures raise a
    :class:`~app.health.errors.HealthProviderError` subtype; otherwise they
    degrade to an empty result (the historical behaviour of the Fitbit helpers).
    """

    name: ClassVar[str]
    # False when the activity listing cannot tell whether a workout has GPS, so
    # callers must probe with :meth:`has_gps` (a separate request per activity).
    reports_gps_in_listing: ClassVar[bool] = True

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True when the bound user has usable credentials for this provider."""

    # -- Authentication -----------------------------------------------------

    @abstractmethod
    def build_authorize_url(self, state: str, redirect_uri: Optional[str] = None) -> str:
        """Return the URL the user must visit to grant access."""

    @abstractmethod
    def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> HealthTokens:
        """Exchange an OAuth authorization code for tokens."""

    @abstractmethod
    def refresh_access_token(
        self, *, strict: bool = False, correlation_id: Optional[str] = None
    ) -> Optional[str]:
        """Refresh the bound user's access token and persist it. None on failure."""

    @abstractmethod
    def revoke(self, token: str) -> bool:
        """Revoke a token at the provider. Returns True when it was revoked."""

    # -- Workouts -----------------------------------------------------------

    @abstractmethod
    def list_activities(
        self,
        days: int = 30,
        *,
        after: Optional[datetime] = None,
        strict: bool = False,
        correlation_id: Optional[str] = None,
        processing_failures: Optional[list] = None,
    ) -> list[HealthActivity]:
        """Return workouts newer than ``after`` (or the last ``days``), oldest first."""

    @abstractmethod
    def find_activity(
        self,
        start_time: datetime,
        end_time: datetime,
        required_activity_name: Optional[str] = None,
        *,
        strict: bool = False,
        correlation_id: Optional[str] = None,
        activities: Optional[list[HealthActivity]] = None,
    ) -> Optional[HealthActivity]:
        """Return the activity closest to the given workout window, if any."""

    @abstractmethod
    def get_route(self, activity_id: str) -> list[RoutePoint]:
        """Return the GPS route of an activity (empty when none is available)."""

    @abstractmethod
    def has_gps(
        self,
        activity_id: str,
        *,
        strict: bool = False,
        correlation_id: Optional[str] = None,
    ) -> bool:
        """Return True when the activity has at least one GPS position."""

    # -- Sleep --------------------------------------------------------------

    @abstractmethod
    def list_sleep(self, before_date: str, limit: int = 100) -> list[SleepSession]:
        """Return up to ``limit`` sleep sessions before ``before_date``, newest first."""

    @abstractmethod
    def get_sleep_for_date(self, date_str: str) -> list[SleepSession]:
        """Return the sleep sessions of one calendar date (YYYY-MM-DD)."""

    # -- Daily metrics ------------------------------------------------------

    @abstractmethod
    def get_daily_metrics(self, from_date: str, to_date: str) -> list[DailyMetrics]:
        """Return daily aggregates for the inclusive date range, one entry per day."""
