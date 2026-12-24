from datetime import datetime, timezone

from app import clock


def test_utcnow_is_naive_and_in_utc():
    before = datetime.now(timezone.utc).replace(tzinfo=None)
    now = clock.utcnow()
    after = datetime.now(timezone.utc).replace(tzinfo=None)
    assert now.tzinfo is None and before <= now <= after
