"""Media retry window: do not re-call YouTube/Pexels for every open when nothing was found."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app import migrate, models
import app.exercise_media as exercise_media

NOW = datetime(2026, 12, 23, 12, 0, 0)


def _patches(yt=(None, None), px=None):
    return (
        patch("app.exercise_media.service.utcnow", return_value=NOW),
        patch("app.exercise_media.service.fetch_youtube_videos", new=AsyncMock(return_value=yt)),
        patch("app.exercise_media.service.fetch_pexels_image", new=AsyncMock(return_value=px)),
    )


async def _get(client, headers, exercise_id, yt=(None, None), px=None):
    p_now, p_yt, p_px = _patches(yt, px)
    with p_now, p_yt as yt_mock, p_px as px_mock:
        resp = await client.get(f"/exercises/{exercise_id}/media", headers=headers)
    return resp, yt_mock, px_mock


def test_retry_window_is_14_days():
    assert exercise_media.MEDIA_RETRY_WINDOW == timedelta(days=14)


def test_media_fetched_at_is_a_startup_migration():
    assert ("exercises", "media_fetched_at", "TIMESTAMP") in migrate._COLUMN_MIGRATIONS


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
async def test_partial_found_keeps_existing_and_fills_missing(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://y/old"
    db.commit()
    resp, _, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/new1", "https://y/new2"), "https://i")
    data = resp.json()
    assert data["video_url_2"] == "https://y/new2"
    assert data["image_url"] == "https://i"


# ---------------------------------------------------------------------------
# Stale media is refreshed in the same request
# ---------------------------------------------------------------------------

OLD = {"video_url_1": "https://y/old1", "video_url_2": "https://y/old2", "image_url": "https://i/old"}


def _full(exercise, fetched_at):
    exercise.video_url_1 = OLD["video_url_1"]
    exercise.video_url_2 = OLD["video_url_2"]
    exercise.image_url = OLD["image_url"]
    exercise.media_fetched_at = fetched_at


@pytest.mark.anyio
async def test_fresh_media_makes_no_external_call(client, auth_headers, db, sample_exercise):
    _full(sample_exercise, NOW - timedelta(days=3))
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json() == OLD
    yt.assert_not_called()
    px.assert_not_called()


@pytest.mark.anyio
async def test_stale_media_is_fetched_and_new_values_returned(client, auth_headers, db, sample_exercise):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json() == {"video_url_1": "https://y/n1", "video_url_2": "https://y/n2", "image_url": "https://i/new"}
    yt.assert_called_once()
    px.assert_called_once()
    db.expire_all()
    ex = db.get(models.Exercise, sample_exercise.id)
    assert ex.image_url == "https://i/new"
    assert ex.media_fetched_at == NOW


@pytest.mark.anyio
async def test_stale_with_empty_api_result_keeps_old_values_and_stamps(client, auth_headers, db, sample_exercise):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    resp, yt, _ = await _get(client, auth_headers, sample_exercise.id)
    assert resp.json() == OLD
    yt.assert_called_once()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).media_fetched_at == NOW


@pytest.mark.anyio
async def test_stale_partial_api_result_replaces_only_returned_fields(client, auth_headers, db, sample_exercise):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    resp, _, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", None), None)
    assert resp.json() == {"video_url_1": "https://y/n1", "video_url_2": "https://y/old2", "image_url": "https://i/old"}


@pytest.mark.anyio
async def test_stored_media_with_null_timestamp_is_fetched(client, auth_headers, db, sample_exercise):
    _full(sample_exercise, None)
    db.commit()
    resp, yt, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json()["video_url_1"] == "https://y/n1"
    yt.assert_called_once()


@pytest.mark.anyio
async def test_missing_field_and_stale_fetches(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://y/old1"
    sample_exercise.media_fetched_at = NOW - timedelta(days=20)
    db.commit()
    resp, _, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json() == {"video_url_1": "https://y/n1", "video_url_2": "https://y/n2", "image_url": "https://i/new"}
