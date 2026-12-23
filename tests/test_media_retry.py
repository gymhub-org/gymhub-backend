"""Media retry window: do not re-call YouTube/Pexels for every open when nothing was found."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app import main, models
from app.routers import exercises

NOW = datetime(2026, 12, 23, 12, 0, 0)


def _patches(yt=(None, None), px=None):
    return (
        patch("app.routers.exercises._utcnow", return_value=NOW),
        patch("app.routers.exercises._fetch_youtube_videos", new=AsyncMock(return_value=yt)),
        patch("app.routers.exercises._fetch_pexels_image", new=AsyncMock(return_value=px)),
    )


async def _get(client, headers, exercise_id, yt=(None, None), px=None):
    p_now, p_yt, p_px = _patches(yt, px)
    with p_now, p_yt as yt_mock, p_px as px_mock:
        resp = await client.get(f"/exercises/{exercise_id}/media", headers=headers)
    return resp, yt_mock, px_mock


def test_retry_window_is_14_days():
    assert exercises.MEDIA_RETRY_WINDOW == timedelta(days=14)


def test_media_fetched_at_is_a_startup_migration():
    assert ("exercises", "media_fetched_at", "TIMESTAMP") in main._COLUMN_MIGRATIONS


@pytest.mark.anyio
async def test_never_fetched_fetches_and_stamps(client, auth_headers, db, sample_exercise):
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/1", None), None)
    assert resp.status_code == 200
    assert resp.json()["video_url_1"] == "https://y/1"
    yt.assert_called_once()
    px.assert_called_once()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).media_fetched_at == NOW


@pytest.mark.anyio
async def test_nothing_found_still_stamps(client, auth_headers, db, sample_exercise):
    await _get(client, auth_headers, sample_exercise.id)
    db.expire_all()
    ex = db.get(models.Exercise, sample_exercise.id)
    assert ex.media_fetched_at == NOW
    assert ex.image_url is None


@pytest.mark.anyio
async def test_missing_and_fetched_3_days_ago_does_not_call_external(
    client, auth_headers, db, sample_exercise
):
    sample_exercise.media_fetched_at = NOW - timedelta(days=3)
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/1", "https://y/2"), "https://i")
    assert resp.status_code == 200
    assert resp.json() == {"video_url_1": None, "video_url_2": None, "image_url": None}
    yt.assert_not_called()
    px.assert_not_called()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).media_fetched_at == NOW - timedelta(days=3)


@pytest.mark.anyio
async def test_missing_and_fetched_15_days_ago_fetches_again(client, auth_headers, db, sample_exercise):
    sample_exercise.media_fetched_at = NOW - timedelta(days=15)
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/1", "https://y/2"), "https://i")
    assert resp.json() == {"video_url_1": "https://y/1", "video_url_2": "https://y/2", "image_url": "https://i"}
    yt.assert_called_once()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).media_fetched_at == NOW


@pytest.mark.anyio
async def test_all_present_never_calls_external(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://y/1"
    sample_exercise.video_url_2 = "https://y/2"
    sample_exercise.image_url = "https://i"
    sample_exercise.media_fetched_at = NOW - timedelta(days=400)
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id)
    assert resp.json()["image_url"] == "https://i"
    yt.assert_not_called()
    px.assert_not_called()


@pytest.mark.anyio
async def test_partial_found_keeps_existing_and_fills_missing(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://y/old"
    db.commit()
    resp, _, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/new1", "https://y/new2"), "https://i")
    data = resp.json()
    assert data["video_url_2"] == "https://y/new2"
    assert data["image_url"] == "https://i"
