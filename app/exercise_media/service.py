"""Fetch and cache the media of an exercise, protecting the API quota."""
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from .. import models
from .providers import fetch_pexels_image, fetch_youtube_videos

# Do not look up missing media again before this much time has passed.
MEDIA_RETRY_WINDOW = timedelta(days=14)


def _utcnow() -> datetime:
    """Naive UTC now; a seam so tests can inject the clock."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _fetch_and_store_media(exercise: models.Exercise, db: Session, now: datetime) -> None:
    """Look the media up and store it. A field changes only when the API returns a value."""
    muscle_name = exercise.muscle.name if exercise.muscle else None
    v1, v2 = await fetch_youtube_videos(exercise.name, muscle_name)
    img = await fetch_pexels_image(exercise.name, muscle_name)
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
    now = _utcnow()
    if exercise.media_fetched_at is None or now - exercise.media_fetched_at >= MEDIA_RETRY_WINDOW:
        await _fetch_and_store_media(exercise, db, now)
