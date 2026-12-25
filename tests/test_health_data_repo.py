"""get_or_create_health_data / attach_health_data: the one place a workout gets its health row."""
from datetime import datetime

import pytest

from app import models
from app.health.storage import attach_health_data, get_or_create_health_data


@pytest.fixture
def workout(db):
    user = models.User(email="r@test.com", name="R")
    db.add(user)
    db.flush()
    w = models.Workout(user_id=user.id, title="t", start_time=datetime(2026, 1, 1), end_time=datetime(2026, 1, 1, 1))
    db.add(w)
    db.commit()
    return w


def test_get_or_create_adds_a_row_once(db, workout):
    first = get_or_create_health_data(db, workout.id)
    db.flush()
    assert first.workout_id == workout.id
    assert get_or_create_health_data(db, workout.id) is first
    assert db.query(models.HealthData).count() == 1


def test_get_or_create_returns_the_stored_row(db, workout):
    stored = models.HealthData(workout_id=workout.id, activity_name="Run")
    db.add(stored)
    db.commit()
    assert get_or_create_health_data(db, workout.id).activity_name == "Run"
    assert db.query(models.HealthData).count() == 1


def test_attach_links_the_relationship_and_reuses_it(db, workout):
    health = attach_health_data(db, workout)
    assert workout.health_data is health
    assert attach_health_data(db, workout) is health
    db.commit()
    assert db.query(models.HealthData).filter_by(workout_id=workout.id).count() == 1
