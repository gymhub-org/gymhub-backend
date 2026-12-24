"""Catalog admin use cases, called directly (the route tests cover HTTP and permissions)."""
import pytest

from app import exercise_admin, models


def test_unique_list_hides_pending_unless_asked(db, sample_exercise, sample_muscle):
    db.add(models.Exercise(name="raw calendar text", muscle_id=sample_muscle.id, status="pending"))
    db.commit()
    hidden = {e["name"] for e in exercise_admin.list_unique_exercises(db, False, "en")}
    shown = {e["name"] for e in exercise_admin.list_unique_exercises(db, True, "en")}
    assert "raw calendar text" not in hidden and "raw calendar text" in shown
    assert sample_exercise.name in hidden


def test_pending_list_counts_sets_and_users(db, sample_muscle):
    pending = models.Exercise(name="pend", muscle_id=sample_muscle.id, status="pending")
    db.add(pending)
    db.commit()
    rows = exercise_admin.list_pending(db)
    assert [(r.name, r.sets, r.users) for r in rows] == [("pend", 0, 0)]


def test_delete_unused_removes_only_pending_exercises_without_sets(db, sample_exercise, sample_muscle):
    pending = models.Exercise(name="raw calendar text", muscle_id=sample_muscle.id, status="pending")
    db.add(pending)
    db.commit()
    plan = exercise_admin.delete_unused_exercises(db)  # dry run by default
    assert plan == {"dry_run": True, "deleted": 0, "count": 1, "exercises": [{"id": pending.id, "name": "raw calendar text"}]}
    assert db.query(models.Exercise).filter_by(name="raw calendar text").count() == 1
    done = exercise_admin.delete_unused_exercises(db, dry_run=False)
    assert done["deleted"] == 1 and done["exercises"] == plan["exercises"]
    assert db.query(models.Exercise).filter_by(name="raw calendar text").count() == 0
    assert db.query(models.Exercise).filter_by(name=sample_exercise.name).count() == 1  # active, no sets: kept


def test_reset_all_wipes_the_catalog_and_the_sync_token(db, sample_exercise):
    user = models.User(email="root@test.com", name="Root")
    db.add(user)
    db.flush()
    db.add(models.UserTokens(user_id=user.id, google_calendar_sync_token="t", selected_calendar_id="c"))
    db.commit()
    exercise_admin.reset_all(db, user)
    assert db.query(models.Exercise).count() == 0 and db.query(models.Muscle).count() == 0
    tokens = db.query(models.UserTokens).filter_by(user_id=user.id).one()
    assert tokens.google_calendar_sync_token is None and tokens.selected_calendar_id is None


def test_standardize_rolls_back_a_refused_merge(db, sample_exercise, sample_muscle):
    with pytest.raises(ValueError):
        exercise_admin.standardize(db, "Press", ["missing-id"], sample_muscle.id)
