"""Contract tests for the provider-agnostic HealthProvider interface."""
import dataclasses
from datetime import datetime

import pytest

from app.health import (
    DailyMetrics,
    HealthActivity,
    HealthProvider,
    HealthTokens,
    RoutePoint,
    SleepSession,
    ZoneMinutes,
)

EXPECTED_OPERATIONS = {
    "is_connected",
    "build_authorize_url",
    "exchange_code",
    "refresh_access_token",
    "revoke",
    "list_activities",
    "find_activity",
    "get_route",
    "has_gps",
    "list_sleep",
    "get_sleep_for_date",
    "get_daily_metrics",
}


def test_interface_declares_every_operation_as_abstract():
    assert HealthProvider.__abstractmethods__ == EXPECTED_OPERATIONS


def test_incomplete_provider_cannot_be_instantiated():
    class Partial(HealthProvider):
        name = "partial"

        def has_gps(self, activity_id, *, strict=False, correlation_id=None):
            return False

    with pytest.raises(TypeError):
        Partial()


def test_complete_provider_can_be_instantiated():
    methods = {op: (lambda self, *a, **k: None) for op in EXPECTED_OPERATIONS}
    Complete = type("Complete", (HealthProvider,), {"name": "complete", **methods})

    assert Complete().name == "complete"


@pytest.mark.parametrize(
    "dto",
    [
        ZoneMinutes(),
        RoutePoint(lat=1.0, lon=2.0),
        HealthTokens(access_token="a", refresh_token="r", provider_user_id="u"),
        HealthActivity(external_id="1", name="Run", start_time=datetime(2026, 1, 1)),
        SleepSession(external_id="1", date="2026-01-01"),
        DailyMetrics(date="2026-01-01"),
    ],
)
def test_dtos_are_immutable(dto):
    field = dataclasses.fields(dto)[0].name

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(dto, field, "changed")


def test_daily_metrics_defaults_to_not_reported():
    metrics = DailyMetrics(date="2026-01-01")

    assert metrics.steps is None
    assert metrics.resting_heart_rate is None
    assert metrics.values() == {}


def test_daily_metrics_values_only_contains_reported_fields():
    metrics = DailyMetrics(date="2026-01-01", steps=100, resting_heart_rate=55)

    assert metrics.values() == {"steps": 100, "resting_heart_rate": 55}
