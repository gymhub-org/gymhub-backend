"""B-04: every write on the global exercise/muscle catalog is root-only."""

import pytest

from app import models

STANDARDIZE_BODY = {
    "standard_name": "Press de Banca",
    "exercise_ids_to_merge": ["x"],
    "muscle_id": "y",
}


def _write_calls(exercise, muscle):
    """(method, url, json) for every catalog write endpoint."""
    return [
        ("POST", "/muscles", {"name": "nuevo"}),
        ("PUT", f"/muscles/{muscle.id}", {"name": "renombrado"}),
        ("DELETE", f"/muscles/{muscle.id}", None),
        ("POST", "/exercises", {"name": "nuevo", "muscle_id": muscle.id}),
        ("PUT", f"/exercises/{exercise.id}", {"name": "renombrado", "muscle_id": muscle.id}),
        ("DELETE", f"/exercises/{exercise.id}", None),
        ("POST", "/exercises/cleanup-unused", None),
        ("POST", "/exercises/standardize", STANDARDIZE_BODY),
        ("POST", "/exercises/reset-all", None),
    ]


@pytest.mark.anyio
async def test_non_root_gets_403_on_every_catalog_write(
    client, auth_headers, sample_exercise, sample_muscle
):
    for method, url, body in _write_calls(sample_exercise, sample_muscle):
        resp = await client.request(method, url, headers=auth_headers, json=body)
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}"


@pytest.mark.anyio
async def test_unauthenticated_gets_401_on_catalog_writes(client, sample_exercise, sample_muscle):
    for method, url, body in _write_calls(sample_exercise, sample_muscle):
        resp = await client.request(method, url, json=body)
        assert resp.status_code in (401, 403), f"{method} {url} -> {resp.status_code}"


@pytest.mark.anyio
async def test_root_can_cleanup_and_standardize(client, root_headers, db, sample_muscle):
    ex1 = models.Exercise(name="a", muscle_id=sample_muscle.id)
    ex2 = models.Exercise(name="b", muscle_id=sample_muscle.id)
    db.add_all([ex1, ex2])
    db.commit()

    resp = await client.post(
        "/exercises/standardize",
        headers=root_headers,
        json={
            "standard_name": "Press de Banca",
            "exercise_ids_to_merge": [ex1.id, ex2.id],
            "muscle_id": sample_muscle.id,
        },
    )
    assert resp.status_code == 200

    resp = await client.post("/exercises/cleanup-unused", headers=root_headers)
    assert resp.status_code == 200


@pytest.mark.anyio
async def test_reset_and_resync_is_removed(client, root_headers):
    resp = await client.post("/exercises/reset-and-resync", headers=root_headers)
    assert resp.status_code in (404, 405)


@pytest.mark.anyio
async def test_normal_user_can_still_read_catalog(client, auth_headers, sample_exercise):
    for url in ("/muscles", "/exercises", "/exercises/unique"):
        resp = await client.get(url, headers=auth_headers)
        assert resp.status_code == 200, f"GET {url} -> {resp.status_code}"
