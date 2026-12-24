"""Phase 5 backend: the manual catalog CRUD is deprecated (still works) and the approval/merge flows are kept."""
import logging

import pytest

from app import models
from app.main import app

pytestmark = pytest.mark.anyio

DEPRECATED = [
    ("post", "/muscles"),
    ("put", "/muscles/{muscle_id}"),
    ("delete", "/muscles/{muscle_id}"),
    ("post", "/exercises"),
    ("put", "/exercises/{exercise_id}"),
    ("delete", "/exercises/{exercise_id}"),
    ("post", "/exercises/reset-all"),
]
KEPT = [
    ("get", "/muscles"),
    ("get", "/exercises"),
    ("get", "/exercises/{exercise_id}"),
    ("post", "/exercises/standardize"),
    ("get", "/exercises/pending"),
    ("post", "/exercises/{exercise_id}/approve"),
    ("post", "/exercises/cleanup-unused"),
    ("put", "/exercise-requests/{request_id}/approve"),
    ("put", "/exercise-requests/{request_id}/reject"),
    ("post", "/workouts/reformat-all"),
]


def operation(method, path):
    return app.openapi()["paths"][path][method]


@pytest.mark.parametrize("method,path", DEPRECATED)
def test_the_manual_catalog_writes_are_flagged_deprecated_in_the_openapi(method, path):
    assert operation(method, path).get("deprecated") is True


@pytest.mark.parametrize("method,path", KEPT)
def test_the_read_approval_and_merge_flows_are_not_deprecated(method, path):
    assert not operation(method, path).get("deprecated")


async def test_a_deprecated_write_still_works_and_says_so(client, root_headers, db, caplog):
    caplog.set_level(logging.WARNING)
    created = await client.post("/muscles", json={"name": "antebrazo"}, headers=root_headers)
    assert created.status_code == 200
    assert created.headers["Deprecation"] == "true"
    assert "POST /muscles" in caplog.text
    muscle_id = created.json()["id"]
    exercise = await client.post("/exercises", json={"name": "curl muñeca", "muscle_id": muscle_id}, headers=root_headers)
    assert exercise.status_code == 200 and exercise.headers["Deprecation"] == "true"
    renamed = await client.put(f"/exercises/{exercise.json()['id']}", json={"name": "curl de muñeca"}, headers=root_headers)
    assert renamed.status_code == 200 and renamed.headers["Deprecation"] == "true"
    deleted = await client.delete(f"/exercises/{exercise.json()['id']}", headers=root_headers)
    assert deleted.status_code == 200 and deleted.headers["Deprecation"] == "true"


async def test_a_deprecated_write_is_still_root_only(client, auth_headers):
    response = await client.post("/muscles", json={"name": "x"}, headers=auth_headers)
    assert response.status_code == 403


async def test_the_reads_carry_no_deprecation_header(client, auth_headers, sample_muscle):
    assert "Deprecation" not in (await client.get("/muscles", headers=auth_headers)).headers
    assert "Deprecation" not in (await client.get("/exercises", headers=auth_headers)).headers


async def test_approving_a_request_still_creates_an_active_custom_exercise(client, root_headers, auth_headers, db, sample_muscle):
    created = await client.post("/exercise-requests", json={"type": "exercise", "exercise_name": "press svend", "muscle_id": sample_muscle.id}, headers=auth_headers)
    assert created.status_code in (200, 201), created.text
    approved = await client.put(f"/exercise-requests/{created.json()['id']}/approve", headers=root_headers)
    assert approved.status_code == 200
    exercise = db.query(models.Exercise).filter_by(name="press svend").one()
    assert (exercise.status or "active") == "active" and exercise.source == "custom"
