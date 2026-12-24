"""The exercise media package, called directly."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.exercise_media import MEDIA_RETRY_WINDOW, ensure_media
from app.exercise_media.providers import fetch_pexels_image, fetch_youtube_videos

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 24, 12, 0)


async def test_providers_return_nothing_without_an_api_key(monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    assert await fetch_youtube_videos("squat", "legs") == (None, None)
    assert await fetch_pexels_image("squat", "legs") is None


async def test_a_found_value_is_stored_and_the_fetch_is_stamped(db, sample_exercise):
    with (
        patch("app.exercise_media.service.utcnow", return_value=NOW),
        patch("app.exercise_media.service.fetch_youtube_videos", new=AsyncMock(return_value=("v1", None))),
        patch("app.exercise_media.service.fetch_pexels_image", new=AsyncMock(return_value="img")),
    ):
        await ensure_media(sample_exercise, db)
    db.refresh(sample_exercise)
    assert (sample_exercise.video_url_1, sample_exercise.video_url_2, sample_exercise.image_url) == ("v1", None, "img")
    assert sample_exercise.media_fetched_at == NOW


async def test_a_recent_fetch_is_not_repeated_but_an_old_one_is(db, sample_exercise):
    youtube = AsyncMock(return_value=(None, None))
    with (
        patch("app.exercise_media.service.utcnow", return_value=NOW),
        patch("app.exercise_media.service.fetch_youtube_videos", new=youtube),
        patch("app.exercise_media.service.fetch_pexels_image", new=AsyncMock(return_value=None)),
    ):
        sample_exercise.media_fetched_at = NOW - MEDIA_RETRY_WINDOW + timedelta(seconds=1)
        await ensure_media(sample_exercise, db)
        assert youtube.await_count == 0
        sample_exercise.media_fetched_at = NOW - MEDIA_RETRY_WINDOW
        await ensure_media(sample_exercise, db)
        assert youtube.await_count == 1


async def test_both_apis_are_asked_at_the_same_time(db, sample_exercise):
    import asyncio  # noqa: PLC0415
    import time  # noqa: PLC0415

    async def slow_youtube(*_a):
        await asyncio.sleep(0.3)
        return ("v1", "v2")

    async def slow_pexels(*_a):
        await asyncio.sleep(0.3)
        return "img"

    started = time.monotonic()
    with (
        patch("app.exercise_media.service.fetch_youtube_videos", new=slow_youtube),
        patch("app.exercise_media.service.fetch_pexels_image", new=slow_pexels),
    ):
        await ensure_media(sample_exercise, db)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5  # one wait, not two (0.6 s when run one after the other)
    db.refresh(sample_exercise)
    assert (sample_exercise.video_url_1, sample_exercise.video_url_2, sample_exercise.image_url) == ("v1", "v2", "img")


async def test_an_unexpected_provider_error_stores_and_stamps_nothing(db, sample_exercise):
    """Providers swallow their own errors; if one still raised, nothing is stored and the exercise stays unstamped."""
    async def boom(*_a):
        raise RuntimeError("unexpected")

    with (
        patch("app.exercise_media.service.fetch_youtube_videos", new=boom),
        patch("app.exercise_media.service.fetch_pexels_image", new=AsyncMock(return_value="img")),
        pytest.raises(RuntimeError),
    ):
        await ensure_media(sample_exercise, db)
    db.refresh(sample_exercise)
    assert sample_exercise.image_url is None and sample_exercise.media_fetched_at is None
