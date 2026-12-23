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


# ---------------------------------------------------------------------------
# Stale-while-revalidate
# ---------------------------------------------------------------------------


def _full(exercise, fetched_at):
    exercise.video_url_1 = "https://y/old1"
    exercise.video_url_2 = "https://y/old2"
    exercise.image_url = "https://i/old"
    exercise.media_fetched_at = fetched_at


OLD = {"video_url_1": "https://y/old1", "video_url_2": "https://y/old2", "image_url": "https://i/old"}


@pytest.fixture
def bg_sessions(monkeypatch, db):
    """Route the background refresh to a recorded, separate session on the test engine."""
    from sqlalchemy.orm import sessionmaker

    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=db.get_bind())
    opened = []

    def factory():
        session = TestingSessionLocal()
        opened.append(session)
        return session

    monkeypatch.setattr("app.routers.exercises.database.SessionLocal", factory)
    return opened


@pytest.mark.anyio
async def test_stale_returns_stored_immediately_and_refreshes_in_background(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json() == OLD  # response carries the stored media
    yt.assert_called_once()
    px.assert_called_once()
    db.expire_all()
    ex = db.get(models.Exercise, sample_exercise.id)
    assert (ex.video_url_1, ex.video_url_2, ex.image_url) == ("https://y/n1", "https://y/n2", "https://i/new")
    assert ex.media_fetched_at == NOW


@pytest.mark.anyio
async def test_stale_refresh_with_empty_result_keeps_old_values(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    resp, yt, _ = await _get(client, auth_headers, sample_exercise.id)
    yt.assert_called_once()
    db.expire_all()
    ex = db.get(models.Exercise, sample_exercise.id)
    assert (ex.video_url_1, ex.video_url_2, ex.image_url) == tuple(OLD.values())
    assert ex.media_fetched_at == NOW


@pytest.mark.anyio
async def test_stale_partial_api_result_replaces_only_returned_fields(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", None), None)
    db.expire_all()
    ex = db.get(models.Exercise, sample_exercise.id)
    assert (ex.video_url_1, ex.video_url_2, ex.image_url) == ("https://y/n1", "https://y/old2", "https://i/old")


@pytest.mark.anyio
async def test_stored_media_with_null_timestamp_is_stale(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, None)
    db.commit()
    resp, yt, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert resp.json() == OLD
    yt.assert_called_once()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).video_url_1 == "https://y/n1"


@pytest.mark.anyio
async def test_fresh_media_makes_no_external_call(client, auth_headers, db, sample_exercise, bg_sessions):
    _full(sample_exercise, NOW - timedelta(days=3))
    db.commit()
    resp, yt, px = await _get(client, auth_headers, sample_exercise.id)
    assert resp.json() == OLD
    yt.assert_not_called()
    px.assert_not_called()
    assert bg_sessions == []


@pytest.mark.anyio
async def test_second_request_does_not_schedule_another_refresh(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    p_now, p_yt, p_px = _patches(("https://y/n1", "https://y/n2"), "https://i/new")
    with p_now, p_yt as yt, p_px:
        # Stamp is committed before scheduling; simulate the work being deferred.
        with patch("app.routers.exercises._refresh_media_in_background", new=AsyncMock()) as bg:
            await client.get(f"/exercises/{sample_exercise.id}/media", headers=auth_headers)
            await client.get(f"/exercises/{sample_exercise.id}/media", headers=auth_headers)
    assert bg.await_count == 1
    yt.assert_not_called()
    db.expire_all()
    assert db.get(models.Exercise, sample_exercise.id).media_fetched_at == NOW


@pytest.mark.anyio
async def test_background_refresh_uses_its_own_session__and_is_separate(
    client, auth_headers, db, sample_exercise, bg_sessions
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    assert len(bg_sessions) == 1
    assert bg_sessions[0] is not db


@pytest.mark.anyio
async def test_background_errors_are_logged_not_raised(
    client, auth_headers, db, sample_exercise, bg_sessions, caplog
):
    _full(sample_exercise, NOW - timedelta(days=20))
    db.commit()
    with (
        patch("app.routers.exercises._utcnow", return_value=NOW),
        patch("app.routers.exercises._fetch_youtube_videos", new=AsyncMock(side_effect=RuntimeError("boom"))),
        patch("app.routers.exercises._fetch_pexels_image", new=AsyncMock(return_value=None)),
    ):
        resp = await client.get(f"/exercises/{sample_exercise.id}/media", headers=auth_headers)
    assert resp.status_code == 200
    assert "boom" in caplog.text or "refresh" in caplog.text.lower()


@pytest.mark.anyio
async def test_missing_fields_and_stale_fetches_synchronously(client, auth_headers, db, sample_exercise):
    sample_exercise.video_url_1 = "https://y/old1"
    sample_exercise.media_fetched_at = NOW - timedelta(days=20)
    db.commit()
    resp, _, _ = await _get(client, auth_headers, sample_exercise.id, ("https://y/n1", "https://y/n2"), "https://i/new")
    data = resp.json()
    assert data["video_url_1"] == "https://y/old1"
    assert data["video_url_2"] == "https://y/n2"
    assert data["image_url"] == "https://i/new"
