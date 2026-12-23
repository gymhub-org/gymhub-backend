"""B-04: every write on the global exercise/muscle catalog is root-only."""

from unittest.mock import AsyncMock, patch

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
        ("POST", f"/exercises/{exercise.id}/media/refresh", None),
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
    for url in ("/muscles", "/exercises", "/exercises/unique", f"/exercises/{sample_exercise.id}/media"):
        resp = await client.get(url, headers=auth_headers)
        assert resp.status_code == 200, f"GET {url} -> {resp.status_code}"


@pytest.mark.anyio
async def test_get_media_is_read_only(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://youtu.be/stored"
    db.commit()
    yt = AsyncMock(return_value=("https://youtu.be/new1", "https://youtu.be/new2"))
    px = AsyncMock(return_value="https://img/new.jpg")
    with (
        patch("app.routers.exercises._fetch_youtube_videos", new=yt),
        patch("app.routers.exercises._fetch_pexels_image", new=px),
    ):
        resp = await client.get(f"/exercises/{sample_exercise.id}/media", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json() == {
        "video_url_1": "https://youtu.be/stored",
        "video_url_2": None,
        "image_url": None,
    }
    yt.assert_not_called()
    px.assert_not_called()
    db.expire_all()
    stored = db.query(models.Exercise).filter_by(id=sample_exercise.id).one()
    assert stored.video_url_2 is None and stored.image_url is None


@pytest.mark.anyio
async def test_root_media_refresh_fetches_and_stores(client, root_headers, db, sample_exercise):
    with (
        patch(
            "app.routers.exercises._fetch_youtube_videos",
            new=AsyncMock(return_value=("https://youtu.be/a", "https://youtu.be/b")),
        ),
        patch("app.routers.exercises._fetch_pexels_image", new=AsyncMock(return_value="https://img/x.jpg")),
    ):
        resp = await client.post(
            f"/exercises/{sample_exercise.id}/media/refresh", headers=root_headers
        )
    assert resp.status_code == 200
    assert resp.json() == {
        "video_url_1": "https://youtu.be/a",
        "video_url_2": "https://youtu.be/b",
        "image_url": "https://img/x.jpg",
    }
    db.expire_all()
    stored = db.query(models.Exercise).filter_by(id=sample_exercise.id).one()
    assert stored.image_url == "https://img/x.jpg"


@pytest.mark.anyio
async def test_media_refresh_not_found(client, root_headers):
    resp = await client.post("/exercises/nope/media/refresh", headers=root_headers)
    assert resp.status_code == 404
