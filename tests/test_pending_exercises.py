"""Phase 3a: Calendar sync never creates active catalog rows; unknown lines become pending exercises."""
from datetime import datetime

import pytest
from test_calendar_catalog import _event, _stored, _sync, seeded, user  # noqa: F401  (fixtures)

from app import auth, models
from app.catalog.models import ExerciseName

pytestmark = pytest.mark.anyio

UNKNOWN_LINE = "[GymHub]\n✅ Pecho - Press banca 80kg\n✅ Pecho - Cable fly raro 20kg"


def pending(db):
    db.expire_all()
    return db.query(models.Exercise).filter(models.Exercise.status == "pending").all()


def sets_of(db, event_id):
    db.expire_all()
    workout = db.query(models.Workout).filter(models.Workout.google_event_id == event_id).one()
    return sorted((s.exercise.name, s.value, s.measurement) for s in workout.exercise_sets)


@pytest.fixture
def second_user(db):
    other = models.User(email="second@test.com", name="Second")
    db.add(other)
    db.flush()
    db.add(models.UserTokens(user_id=other.id, google_access_token="g2", google_refresh_token="r2", selected_calendar_id="cal2"))
    db.commit()
    return {"Authorization": f"Bearer {auth.create_access_token(data={'sub': other.email})}"}


# ---- sync ---------------------------------------------------------------------------------------------

async def test_an_unknown_line_becomes_a_pending_exercise_and_its_sets_are_kept(client, auth_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    (row,) = pending(db)
    assert (row.name, row.source, row.status, row.muscle.name) == ("cable fly raro", "custom", "pending", "pecho")
    assert sets_of(db, "e1") == [("cable fly raro", "20", "kg"), ("press banca", "80", "kg")]


async def test_a_second_sync_is_idempotent_and_two_users_share_one_pending_row(client, auth_headers, second_user, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    await _sync(client, second_user, [_event("e2", "[GymHub]\n✅ Pecho - Cable Fly  Raro 25kg")])
    (row,) = pending(db)
    assert sets_of(db, "e1") == [("cable fly raro", "20", "kg"), ("press banca", "80", "kg")]
    assert sets_of(db, "e2") == [("cable fly raro", "25", "kg")]
    assert db.query(models.ExerciseSet).filter_by(exercise_id=row.id).count() == 2


async def test_the_pending_row_has_its_catalog_names_so_the_same_text_resolves_to_it(db, client, auth_headers, user, seeded):  # noqa: F811
    from app import catalog

    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    (row,) = pending(db)
    assert row.slug
    assert {(n.locale, n.normalized) for n in db.query(ExerciseName).filter_by(exercise_id=row.id)} >= {("en", "cable fly raro")}
    found = catalog.resolve_exercise(db, "Cable fly raro", locale="en")
    assert (found.status, found.match.id) == (catalog.MATCHED, row.id)


async def test_root_gets_the_same_treatment_and_creates_no_active_exercise_or_muscle(client, root_headers, db, seeded):  # noqa: F811
    root = db.query(models.User).filter_by(email="root@test.com").one()
    db.add(models.UserTokens(user_id=root.id, google_access_token="g", google_refresh_token="r", selected_calendar_id="cal"))
    db.commit()
    muscles_before = {m.name for m in db.query(models.Muscle)}
    await _sync(client, root_headers, [_event("r1", "[GymHub]\n✅ Pecho - Cable fly raro 20kg\n✅ Antebrazo - Curl muñeca 10kg")])
    assert {m.name for m in db.query(models.Muscle)} == muscles_before  # an unknown muscle is never created
    assert [e.name for e in pending(db)] == ["cable fly raro"]
    assert not db.query(models.Exercise).filter(models.Exercise.name == "curl muñeca").count()
    assert db.query(models.Exercise).filter(models.Exercise.status == "active").count() == 4  # only the seeded ones


async def test_a_line_with_an_unknown_muscle_creates_nothing(client, auth_headers, db, user, seeded):  # noqa: F811
    muscles = db.query(models.Muscle).count()
    await _sync(client, auth_headers, [_event("e1", "[GymHub]\n✅ Pecho - Press banca 90kg\n✅ Antebrazo - Curl muñeca 10kg")])
    assert sets_of(db, "e1") == [("press banca", "90", "kg")]
    assert db.query(models.Muscle).count() == muscles and pending(db) == []


async def test_an_ambiguous_line_keeps_the_existing_sets(client, auth_headers, db, user, seeded):  # noqa: F811
    pecho = db.query(models.Muscle).filter_by(name="pecho").one()
    espalda = db.query(models.Muscle).filter_by(name="espalda").one()
    db.add_all([models.Exercise(name="remo a", muscle_id=pecho.id), models.Exercise(name="remo b", muscle_id=espalda.id)])
    db.commit()
    for ex in db.query(models.Exercise).filter(models.Exercise.name.in_(["remo a", "remo b"])):
        db.add(ExerciseName(exercise_id=ex.id, locale="es", name="Remo doble", normalized="remo doble", kind="alias"))
    db.commit()
    await _sync(client, auth_headers, [_event("e1", "[GymHub]\n✅ Pecho - Press banca 80kg")])
    body = await _sync(client, auth_headers, [_event("e1", "[GymHub]\n✅ Hombro - Remo doble 30kg")])
    assert "kept unchanged" in body["message"]
    assert sets_of(db, "e1") == [("press banca", "80", "kg")]
    assert pending(db) == []


async def test_a_new_notation_line_for_an_unknown_exercise_becomes_pending_weight_reps(client, auth_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", "[GymHub]\n✅ Pecho - Cable fly raro 20x12, 25x10")])
    (row,) = pending(db)
    assert row.tracking_type == "weight_reps"
    db.expire_all()
    got = sorted((s.set_number, s.reps, s.weight_kg) for s in db.query(models.ExerciseSet).filter_by(exercise_id=row.id))
    assert got == [(1, 12, 20.0), (2, 10, 25.0)]


async def test_the_write_back_prints_a_pending_exercise_only_where_it_has_sets(client, auth_headers, second_user, db, user, seeded):  # noqa: F811
    from app.services.google_calendar import build_workout_description

    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    await _sync(client, second_user, [_event("e2", "[GymHub]\n✅ Pecho - Press banca 60kg")])
    db.expire_all()
    mine = db.query(models.Workout).filter_by(google_event_id="e1").one()
    other = db.query(models.Workout).filter_by(google_event_id="e2").one()
    assert "cable fly raro" in build_workout_description(db, mine).lower()
    assert "cable fly raro" not in build_workout_description(db, other).lower()  # not leaked to other users' events


async def test_a_full_sync_never_deletes_a_workout_with_sets_and_no_event_id(client, auth_headers, db, user, seeded):  # noqa: F811
    manual = models.Workout(user_id=user.id, title="Manual", start_time=datetime.utcnow(), end_time=datetime.utcnow())
    db.add(manual)
    db.flush()
    press = db.query(models.Exercise).filter_by(name="press banca").one()
    db.add(models.ExerciseSet(workout_id=manual.id, exercise_id=press.id, value="70", measurement="kg"))
    db.commit()
    await _sync(client, auth_headers, [_event("e1", "[GymHub]\n✅ Pecho - Press banca 80kg")])
    db.expire_all()
    assert db.query(models.Workout).filter_by(title="Manual").count() == 1
    assert db.query(models.ExerciseSet).filter_by(workout_id=manual.id).count() == 1


async def test_a_non_root_user_gets_cardio_sets_from_a_health_activity(db, user):  # noqa: F811
    from types import SimpleNamespace

    from app.services.cardio import record_cardio_set

    muscle = models.Muscle(name="cardio", kind="cardio")
    db.add(muscle)
    db.flush()
    db.add(models.Exercise(name="Cardio", slug="cardio", muscle_id=muscle.id, tracking_type="cardio"))
    workout = models.Workout(user_id=user.id, title="Run", start_time=datetime(2026, 6, 1, 8), end_time=datetime(2026, 6, 1, 9))
    db.add(workout)
    db.commit()
    row = record_cardio_set(db, workout, SimpleNamespace(activity_name="Run", duration_ms=1_800_000, distance_km=5))
    assert row is not None and user.is_root == 0


# ---- pickers and the root list ------------------------------------------------------------------------

async def test_pending_exercises_are_hidden_from_get_exercises(client, auth_headers, root_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    for headers in (auth_headers, root_headers):
        names = [e["name"] for e in (await client.get("/exercises", headers=headers)).json()]
        assert "cable fly raro" not in names and "press banca" in names
    muscle = db.query(models.Muscle).filter_by(name="pecho").one()
    by_muscle = (await client.get(f"/exercises?muscle_id={muscle.id}", headers=auth_headers)).json()
    assert "cable fly raro" not in [e["name"] for e in by_muscle]


async def test_the_unique_list_shows_pending_to_root_only(client, auth_headers, root_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    assert "cable fly raro" in [e["name"] for e in (await client.get("/exercises/unique", headers=root_headers)).json()]
    assert "cable fly raro" not in [e["name"] for e in (await client.get("/exercises/unique", headers=auth_headers)).json()]


async def test_root_lists_the_pending_exercises_with_their_usage(client, auth_headers, second_user, root_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    await _sync(client, second_user, [_event("e2", "[GymHub]\n✅ Pecho - Cable fly raro 25kg")])
    resp = await client.get("/exercises/pending", headers=root_headers)
    assert resp.status_code == 200
    (item,) = resp.json()
    assert (item["name"], item["muscle_name"], item["sets"], item["users"]) == ("cable fly raro", "pecho", 2, 2)


async def test_a_non_root_user_cannot_list_or_approve(client, auth_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    (row,) = pending(db)
    assert (await client.get("/exercises/pending", headers=auth_headers)).status_code == 403
    assert (await client.post(f"/exercises/{row.id}/approve", headers=auth_headers)).status_code == 403
    assert pending(db)


# ---- approve and merge --------------------------------------------------------------------------------

async def test_approve_turns_a_pending_exercise_into_an_active_custom_one(client, auth_headers, root_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    (row,) = pending(db)
    resp = await client.post(f"/exercises/{row.id}/approve", headers=root_headers)
    assert resp.status_code == 200 and resp.json()["id"] == row.id
    # read-back: out of the pending list, in the pickers, sets untouched
    assert (await client.get("/exercises/pending", headers=root_headers)).json() == []
    assert "cable fly raro" in [e["name"] for e in (await client.get("/exercises", headers=auth_headers)).json()]
    db.expire_all()
    assert (db.get(models.Exercise, row.id).status, db.get(models.Exercise, row.id).source) == ("active", "custom")
    assert sets_of(db, "e1") == [("cable fly raro", "20", "kg"), ("press banca", "80", "kg")]


async def test_approve_errors(client, root_headers, db, seeded):  # noqa: F811
    active = db.query(models.Exercise).filter_by(name="press banca").one()
    assert (await client.post("/exercises/missing/approve", headers=root_headers)).status_code == 404
    assert (await client.post(f"/exercises/{active.id}/approve", headers=root_headers)).status_code == 409


async def test_merging_a_pending_exercise_keeps_its_text_working_in_the_calendar(client, auth_headers, root_headers, db, user, seeded):  # noqa: F811
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    (row,) = pending(db)
    press = db.query(models.Exercise).filter_by(name="press banca").one()
    resp = await client.post(
        "/exercises/standardize", headers=root_headers,
        json={"standard_name": "press banca", "exercise_ids_to_merge": [row.id], "muscle_id": press.muscle_id},
    )
    assert resp.status_code == 200
    assert (await client.get("/exercises/pending", headers=root_headers)).json() == []
    await _sync(client, auth_headers, [_event("e1", UNKNOWN_LINE)])
    assert pending(db) == []
    assert sets_of(db, "e1") == [("press banca", "20", "kg"), ("press banca", "80", "kg")]
