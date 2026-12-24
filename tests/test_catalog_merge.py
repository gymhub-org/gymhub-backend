"""catalog.merge and POST /exercises/standardize as a thin wrapper over it (catalog spec, phase 2c)."""
from datetime import datetime

import pytest

from app import catalog, models
from app.catalog.models import KIND_ALIAS, ExerciseName
from test_calendar_catalog import _event, _sync, user  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio


@pytest.fixture
def pecho(db):
    muscle = models.Muscle(name="pecho")
    espalda = models.Muscle(name="espalda")
    db.add_all([muscle, espalda])
    db.commit()
    return muscle, espalda


def _exercise(db, name, muscle, **kw):
    exercise = models.Exercise(name=name, muscle_id=muscle.id, **kw)
    db.add(exercise)
    db.commit()
    return exercise


def _workout(db, owner, *sets, title="Pecho", day=2):
    workout = models.Workout(user_id=owner.id, title=title, start_time=datetime(2026, 6, day, 10), end_time=datetime(2026, 6, day, 11))
    db.add(workout)
    db.flush()
    for exercise, number, value in sets:
        db.add(models.ExerciseSet(
            workout_id=workout.id, exercise_id=exercise.id, set_number=number, value=value, measurement="kg",
            weight_kg=float(value), is_completed=True,
        ))
    db.commit()
    return workout


def _resolve(db, text, locale="es"):
    return catalog.resolve_exercise(db, text, locale=locale)


# ---- catalog.merge -------------------------------------------------------------------------------

async def test_merge_repoints_sets_and_deletes_the_old_rows(db, pecho, user):  # noqa: F811
    muscle, _ = pecho
    keep, old1, old2 = (_exercise(db, n, muscle) for n in ("press banca", "banca plano", "press plano"))
    w1 = _workout(db, user, (old1, 1, "40"), (old1, 2, "45"), day=2)
    w2 = _workout(db, user, (old2, 1, "50"), day=3)
    report = catalog.merge(db, [old1.id, old2.id], keep.id)
    db.commit()
    assert report.sets_moved == 3 and set(report.workout_ids) == {w1.id, w2.id}
    assert db.query(models.Exercise).filter(models.Exercise.id.in_([old1.id, old2.id])).count() == 0
    assert {s.exercise_id for s in db.query(models.ExerciseSet)} == {keep.id}


async def test_merge_keeps_every_old_name_as_an_alias(db, pecho):
    muscle, _ = pecho
    keep, old = _exercise(db, "press banca", muscle), _exercise(db, "banca plano", muscle)
    catalog.merge(db, [old.id], keep.id)
    db.commit()
    res = _resolve(db, "Banca  Plano")
    assert (res.status, res.match.id) == (catalog.MATCHED, keep.id)
    kinds = {n.kind for n in db.query(ExerciseName).filter(ExerciseName.exercise_id == keep.id, ExerciseName.normalized == "banca plano")}
    assert kinds == {KIND_ALIAS}
    # the target keeps its own display name
    assert catalog.display_name(db, keep, "es") == "press banca"


async def test_merge_keeps_the_aliases_and_other_locale_names_of_the_old_exercise(db, pecho):
    muscle, _ = pecho
    keep, old = _exercise(db, "press banca", muscle), _exercise(db, "banca plano", muscle)
    db.add(ExerciseName(exercise_id=old.id, locale="en", name="Flat bench", normalized="flat bench", kind="name"))
    db.add(ExerciseName(exercise_id=old.id, locale="es", name="banca llana", normalized="banca llana", kind="alias"))
    db.commit()
    catalog.merge(db, [old.id], keep.id)
    db.commit()
    assert _resolve(db, "flat bench", "en").match.id == keep.id
    assert _resolve(db, "banca llana").match.id == keep.id
    assert catalog.display_name(db, keep, "en") != "Flat bench"  # an alias, not the display name


async def test_merge_renumbers_sets_that_end_up_in_the_same_workout(db, pecho, user):  # noqa: F811
    muscle, _ = pecho
    keep, old = _exercise(db, "press banca", muscle), _exercise(db, "banca plano", muscle)
    w = _workout(db, user, (keep, 1, "40"), (keep, 2, "45"), (old, 1, "50"), (old, 2, "55"))
    catalog.merge(db, [old.id], keep.id)
    db.commit()
    db.expire_all()
    rows = sorted((s.set_number, s.value) for s in db.query(models.ExerciseSet).filter_by(workout_id=w.id))
    assert rows == [(1, "40"), (2, "45"), (3, "50"), (4, "55")]


async def test_merge_into_itself_or_unknown_or_empty_is_refused(db, pecho):
    muscle, _ = pecho
    keep, old = _exercise(db, "press banca", muscle), _exercise(db, "banca plano", muscle)
    with pytest.raises(ValueError):
        catalog.merge(db, [], keep.id)
    with pytest.raises(ValueError):
        catalog.merge(db, [old.id], "nope")
    with pytest.raises(ValueError):
        catalog.merge(db, ["nope"], keep.id)
    # the target in the list is ignored, not deleted
    catalog.merge(db, [keep.id, old.id], keep.id)
    db.commit()
    assert db.get(models.Exercise, keep.id) is not None and db.get(models.Exercise, old.id) is None


async def test_merge_across_muscles_is_blocked_and_changes_nothing(db, pecho, user):  # noqa: F811
    muscle, other = pecho
    keep, old = _exercise(db, "press banca", muscle), _exercise(db, "remo", other)
    _workout(db, user, (old, 1, "40"))
    with pytest.raises(ValueError, match="muscle"):
        catalog.merge(db, [old.id], keep.id)
    db.rollback()
    assert db.get(models.Exercise, old.id) is not None
    assert db.query(models.ExerciseSet).filter_by(exercise_id=old.id).count() == 1


# ---- POST /exercises/standardize -----------------------------------------------------------------

async def _standardize(client, headers, name, ids, muscle):
    return await client.post(
        "/exercises/standardize", headers=headers,
        json={"standard_name": name, "exercise_ids_to_merge": ids, "muscle_id": muscle.id},
    )


async def test_standardize_creates_the_standard_and_keeps_the_old_names_as_aliases(client, root_headers, db, pecho):
    muscle, _ = pecho
    old1 = _exercise(db, "press banca plano", muscle, tracking_type="weight_reps")
    old2 = _exercise(db, "banca plano", muscle)
    resp = await _standardize(client, root_headers, "Press de Banca", [old1.id, old2.id], muscle)
    assert resp.status_code == 200 and "Press de Banca" in resp.json()["message"]
    db.expire_all()
    standard = db.query(models.Exercise).filter_by(name="Press de Banca").one()
    assert {e.name for e in db.query(models.Exercise)} == {"Press de Banca"}
    for text in ("press banca plano", "banca plano", "Press de Banca"):
        assert _resolve(db, text).match.id == standard.id


async def test_standardize_into_an_existing_standard_and_read_back_through_the_crud(client, root_headers, db, pecho, user):  # noqa: F811
    muscle, _ = pecho
    standard = _exercise(db, "Press Banca Std", muscle)
    old = _exercise(db, "press banca std1", muscle)
    _workout(db, user, (old, 1, "40"))
    resp = await _standardize(client, root_headers, "Press Banca Std", [old.id], muscle)
    assert resp.status_code == 200
    listed = (await client.get("/exercises", headers=root_headers)).json()
    names = [e["name"] for e in listed]
    assert names.count("Press Banca Std") == 1 and "press banca std1" not in names
    one = next(e for e in listed if e["name"] == "Press Banca Std")
    assert one["id"] == standard.id
    db.expire_all()
    assert db.query(models.ExerciseSet).filter_by(exercise_id=standard.id).count() == 1


async def test_standardize_refuses_an_exercise_of_another_muscle(client, root_headers, db, pecho):
    muscle, other = pecho
    foreign = _exercise(db, "remo", other)
    resp = await _standardize(client, root_headers, "Press de Banca", [foreign.id], muscle)
    assert resp.status_code == 400
    db.expire_all()
    assert db.get(models.Exercise, foreign.id) is not None
    assert db.query(models.Exercise).filter_by(name="Press de Banca").count() == 0


async def test_standardize_with_an_unknown_exercise_id_is_a_400_and_changes_nothing(client, root_headers, db, pecho):
    muscle, _ = pecho
    old = _exercise(db, "banca plano", muscle)
    resp = await _standardize(client, root_headers, "Press de Banca", [old.id, "missing"], muscle)
    assert resp.status_code == 400
    db.expire_all()
    assert db.get(models.Exercise, old.id) is not None
    assert db.query(models.Exercise).filter_by(name="Press de Banca").count() == 0


# ---- the point of the change: an event written with the old name -----------------------------------

@pytest.mark.parametrize("root", [False, True])
async def test_sync_of_an_event_with_the_old_name_maps_to_the_merged_exercise(client, auth_headers, root_headers, db, pecho, user, root):  # noqa: F811
    muscle, _ = pecho
    old = _exercise(db, "banca plano", muscle)
    resp = await _standardize(client, root_headers, "Press de Banca", [old.id], muscle)
    assert resp.status_code == 200
    standard = db.query(models.Exercise).filter_by(name="Press de Banca").one()
    if root:
        user.is_root = 1
        db.commit()
    await _sync(client, auth_headers, [_event("old-name", "[GymHub]\n✅ Pecho - Banca plano 60kg")])
    db.expire_all()
    names = {e.name for e in db.query(models.Exercise)}
    assert names == {"Press de Banca"}  # the deleted exercise was not recreated
    workout = db.query(models.Workout).filter_by(google_event_id="old-name").one()
    assert [(s.exercise_id, s.value) for s in workout.exercise_sets] == [(standard.id, "60")]
