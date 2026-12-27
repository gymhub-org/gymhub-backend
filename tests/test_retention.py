"""``python -m app.retention``: deletes old chat data only when a period is configured."""
from datetime import timedelta

import pytest

from app import clock, models, retention


def _seed(db):
    user = models.User(email="u@test.com")
    db.add(user)
    db.flush()
    for age in (400, 10):
        when = clock.utcnow() - timedelta(days=age)
        db.add(models.ChatMessage(user_id=user.id, role="user", content=str(age), created_at=when))
        db.add(models.ChatUsage(user_id=user.id, created_at=when))
    db.commit()


def _left(db):
    return sorted(m.content for m in db.query(models.ChatMessage)), db.query(models.ChatUsage).count()


@pytest.mark.parametrize("value", [None, "", "  "])
def test_nothing_is_deleted_until_a_period_is_set(db, monkeypatch, value):
    monkeypatch.delenv("CHAT_RETENTION_DAYS", raising=False)
    if value is not None:
        monkeypatch.setenv("CHAT_RETENTION_DAYS", value)
    _seed(db)

    assert retention.clean(db) == {"chat_messages": 0, "chat_usage": 0}
    assert _left(db) == (["10", "400"], 2)


def test_messages_older_than_the_period_are_removed_once(db, monkeypatch):
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "365")
    _seed(db)

    assert retention.clean(db) == {"chat_messages": 1, "chat_usage": 1}
    assert retention.clean(db) == {"chat_messages": 0, "chat_usage": 0}
    assert _left(db) == (["10"], 1)


@pytest.mark.parametrize("value", ["0", "-5", "12 months"])
def test_an_invalid_period_stops_instead_of_guessing(db, monkeypatch, value):
    monkeypatch.setenv("CHAT_RETENTION_DAYS", value)
    _seed(db)

    with pytest.raises(ValueError):
        retention.clean(db)
    assert _left(db) == (["10", "400"], 2)
