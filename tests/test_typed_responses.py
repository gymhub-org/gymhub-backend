"""Routes that used to return bare dicts now publish a schema: it must be in OpenAPI and keep the wire shape."""
import pytest

from app import schemas

pytestmark = pytest.mark.anyio

TYPED = {
    ("/workouts/create-calendar", "post"): "CalendarCreated",
    ("/workouts/set-calendar", "post"): "CalendarSelected",
    ("/workouts/reformat-all", "post"): "ReformatAllResult",
    ("/workouts/sync-all", "post"): "CalendarSyncResult",
    ("/workouts/sync-cardio-to-calendar", "post"): "CardioCalendarSyncResult",
    ("/workouts/{workout_id}", "delete"): "MessageOut",
    ("/health/sync-status", "get"): "HealthSyncStatus",
}


async def test_routes_document_their_response_schema(client):
    spec = (await client.get("/openapi.json")).json()
    for (path, method), schema in TYPED.items():
        ok = spec["paths"][path][method]["responses"]["200"]["content"]["application/json"]["schema"]
        assert ok["$ref"].endswith("/" + schema), (path, method)


async def test_sync_status_keeps_its_three_keys(client, auth_headers):
    body = (await client.get("/health/sync-status", headers=auth_headers)).json()
    assert body == {"last_sleep_date": None, "last_daily_date": None, "has_data": False}


def test_health_sync_error_body_keeps_no_dates():
    body = schemas.HealthMetricsSyncResult(sleep_synced=0, days_synced=0, error="x").model_dump(exclude_none=True)
    assert body == {"sleep_synced": 0, "days_synced": 0, "error": "x"}
