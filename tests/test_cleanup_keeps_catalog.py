"""Regression (2026-12-24): POST /exercises/cleanup-unused deleted 635 library exercises and 2 legacy ones.

An exercise without sets is not junk: library, legacy, custom and approved exercises are the catalog.
"""
import pytest

from app import catalog, exercise_admin, models
from app.catalog.models import ExerciseInstruction, ExerciseMuscle, ExerciseName
from test_catalog_import import owner, run  # noqa: F401  (fixture and helper)
from test_owner_mapping import owner_db  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio


def catalog_state(db):
    return (
        db.query(models.Exercise).count(),
        db.query(ExerciseName).count(),
        db.query(ExerciseInstruction).count(),
        db.query(ExerciseMuscle).count(),
    )


@pytest.fixture
def production_like(owner):  # noqa: F811
    """The owner's exercises plus the imported library (most of it has no sets), and two unused legacy exercises."""
    catalog.seed_muscles(owner)
    run(owner)
    muscle = owner.query(models.Muscle).filter_by(name="gluteos").one()
    for name in ("step-up con cable", "step-up con mancuerna"):
        owner.add(models.Exercise(name=name, muscle_id=muscle.id, source="legacy", status="active"))
    owner.commit()
    return owner


async def test_cleanup_deletes_none_of_the_library_or_legacy_exercises(client, root_headers, production_like):
    db = production_like
    unused = [e for e in db.query(models.Exercise)
              if not db.query(models.ExerciseSet).filter_by(exercise_id=e.id).first()]
    assert len(unused) > 600 and {e.source for e in unused} >= {"free-exercise-db", "legacy"}
    before = catalog_state(db)

    for query in ("", "?dry_run=true", "?dry_run=false"):
        resp = await client.post(f"/exercises/cleanup-unused{query}", headers=root_headers)
        assert resp.status_code == 200 and resp.json()["count"] == 0 and resp.json()["deleted"] == 0, query

    db.expire_all()
    assert catalog_state(db) == before
    assert db.query(models.Exercise).filter_by(name="step-up con cable").count() == 1


async def test_cleanup_with_apply_deletes_a_pending_exercise_and_nothing_of_the_catalog(client, root_headers, production_like):
    db = production_like
    muscle = db.query(models.Muscle).first()
    stray = models.Exercise(name="texto raro del calendario", muscle_id=muscle.id, status="pending", source="custom")
    db.add(stray)
    db.commit()
    before = catalog_state(db)

    plan = (await client.post("/exercises/cleanup-unused", headers=root_headers)).json()
    assert plan["exercises"] == [{"id": stray.id, "name": "texto raro del calendario"}]
    assert catalog_state(db) == before  # the dry run changed nothing

    done = (await client.post("/exercises/cleanup-unused?dry_run=false", headers=root_headers)).json()
    assert done["deleted"] == 1
    db.expire_all()
    assert catalog_state(db)[0] == before[0] - 1


async def test_cleanup_stays_root_only(client, auth_headers):
    assert (await client.post("/exercises/cleanup-unused?dry_run=false", headers=auth_headers)).status_code == 403


def test_the_domain_function_defaults_to_a_dry_run(db, sample_exercise):
    db.add(models.Exercise(name="pend", muscle_id=sample_exercise.muscle_id, status="pending"))
    db.commit()
    assert exercise_admin.delete_unused_exercises(db)["deleted"] == 0
    assert db.query(models.Exercise).filter_by(name="pend").count() == 1
