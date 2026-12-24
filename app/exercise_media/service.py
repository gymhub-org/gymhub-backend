"""Fetch and cache the media of an exercise, protecting the API quota."""
import asyncio
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from .. import models
from ..clock import utcnow
from .providers import fetch_pexels_image, fetch_youtube_videos

# Do not look up missing media again before this much time has passed.
MEDIA_RETRY_WINDOW = timedelta(days=14)


async def _fetch_and_store_media(exercise: models.Exercise, db: Session, now: datetime) -> None:
    """Look the media up and store it. A field changes only when the API returns a value."""
    muscle_name = exercise.muscle.name if exercise.muscle else None
    # Independent APIs, each with its own timeout: ask both at once so the request waits for the slower
    # one instead of for the sum of them.
    (v1, v2), img = await asyncio.gather(
        fetch_youtube_videos(exercise.name, muscle_name),
        fetch_pexels_image(exercise.name, muscle_name),
    )
    if v1:
        exercise.video_url_1 = v1
    if v2:
        exercise.video_url_2 = v2
    if img:
        exercise.image_url = img
    # Stamp even when nothing was found, so the next opens do not hit the APIs again.
    exercise.media_fetched_at = now
    db.commit()


async def ensure_media(exercise: models.Exercise, db: Session) -> None:
    """Call the APIs (and store the result) only when the exercise was never fetched or the last
    fetch is at least ``MEDIA_RETRY_WINDOW`` old; otherwise the stored values stay as they are,
    even if some are empty (quota protection).
    """
    now = utcnow()
    if exercise.media_fetched_at is None or now - exercise.media_fetched_at >= MEDIA_RETRY_WINDOW:
        await _fetch_and_store_media(exercise, db, now)
