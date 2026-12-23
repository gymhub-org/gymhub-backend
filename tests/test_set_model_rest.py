"""REST create/update/read of sets with tracking types and the legacy shape (spec 2.5, PR 1e).

Every write is followed by a read of the stored state (GET), not the write response.
"""
import pytest

from app import models

MISSING = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def catalog(db, sample_muscle):
    """One exercise per tracking type."""
    out = {}
    for kind in ("weight_reps", "reps", "duration", "weight_duration", "cardio"):
        ex = models.Exercise(name=f"ex {kind}", muscle_id=sample_muscle.id, tracking_type=kind)
        db.add(ex)
        out[kind] = ex
    db.commit()
    return out


def _body(sets, start="2026-06-01T10:00:00"):
    return {"start_time": start, "end_time": "2026-06-01T11:00:00", "title": "Session", "exercise_sets": sets}


async def _stored(client, headers, workout_id):
    body = (await client.get(f"/workouts/{workout_id}", headers=headers)).json()
    return body["exercise_sets"]


def _view(rows, *keys):
    return [tuple(r[k] for k in keys) for r in rows]


NEW_SHAPE = [
    # tracking type, payload fields, expected legacy (value, measurement)
    ("weight_reps", {"reps": 10, "weight_kg": 40.0}, ("40", "kg")),
    ("weight_reps", {"reps": 0, "weight_kg": 0}, ("0", "kg")),
    ("weight_reps", {"reps": 1000, "weight_kg": 1000}, ("1000", "kg")),  # boundary
    ("reps", {"reps": 10}, ("10", "reps")),
    ("reps", {"reps": 8, "weight_kg": 10.5}, ("8", "reps")),
    ("duration", {"duration_s": 20}, ("20", "s")),
    ("duration", {"duration_s": 86400}, ("86400", "s")),  # boundary
    ("weight_duration", {"weight_kg": 10, "duration_s": 30}, ("10", "kg")),
    ("cardio", {"duration_s": 1800}, ("30", "min")),
    ("cardio", {"distance_m": 1000000}, ("1000000", "m")),  # boundary
    ("cardio", {"duration_s": 1800, "distance_m": 5000}, ("30", "min")),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("kind", "fields", "legacy"), NEW_SHAPE)
async def test_new_shape_is_stored_and_read_back_with_both_shapes(client, auth_headers, catalog, kind, fields, legacy):
    sets = [{"exercise_id": catalog[kind].id, "is_completed": True, **fields}]

    created = await client.post("/workouts", json=_body(sets), headers=auth_headers)

    assert created.status_code == 200
    (row,) = await _stored(client, auth_headers, created.json()["id"])
    for key, value in fields.items():
        assert row[key] == value
    assert (row["value"], row["measurement"]) == legacy  # dual-write
    assert row["set_number"] == 1 and row["is_completed"] is True
    absent = {"reps", "weight_kg", "duration_s", "distance_m"} - set(fields)
    assert all(row[k] is None for k in absent)


@pytest.mark.anyio
@pytest.mark.parametrize(("kind", "fields"), [
    ("weight_reps", {"reps": 10}), ("weight_reps", {"weight_kg": 40}), ("reps", {"weight_kg": 10}),
    ("reps", {"reps": 10, "duration_s": 5}), ("duration", {"reps": 10}),
    ("duration", {"duration_s": 20, "weight_kg": 5}), ("weight_duration", {"duration_s": 30}),
    ("cardio", {"reps": 3}), ("cardio", {"duration_s": 60, "weight_kg": 5}),
])
async def test_fields_that_do_not_fit_the_tracking_type_are_422_and_write_nothing(client, auth_headers, db, catalog, kind, fields):
    resp = await client.post("/workouts", json=_body([{"exercise_id": catalog[kind].id, **fields}]), headers=auth_headers)

    assert resp.status_code == 422
    assert db.query(models.Workout).count() == 0 and db.query(models.ExerciseSet).count() == 0


@pytest.mark.anyio
@pytest.mark.parametrize("fields", [
    {"reps": 1001, "weight_kg": 40}, {"reps": 10, "weight_kg": 1001}, {"reps": -1, "weight_kg": 40},
    {"reps": 10, "weight_kg": -0.5}, {"reps": 10.5, "weight_kg": 40}, {"reps": "ten", "weight_kg": 40},
    {"reps": 10, "weight_kg": "heavy"}, {"reps": 10, "weight_kg": None},
])
async def test_numbers_out_of_range_or_not_numbers_are_422(client, auth_headers, catalog, fields):
    resp = await client.post("/workouts", json=_body([{"exercise_id": catalog["weight_reps"].id, **fields}]), headers=auth_headers)

    assert resp.status_code == 422


@pytest.mark.anyio
@pytest.mark.parametrize(("kind", "fields"), [
    ("duration", {"duration_s": 86401}), ("duration", {"duration_s": -1}), ("cardio", {"distance_m": 1000001}),
])
async def test_duration_and_distance_limits(client, auth_headers, catalog, kind, fields):
    resp = await client.post("/workouts", json=_body([{"exercise_id": catalog[kind].id, **fields}]), headers=auth_headers)

    assert resp.status_code == 422


@pytest.mark.anyio
@pytest.mark.parametrize("extra", [
    {},  # neither shape
    {"value": "40"},  # legacy value without unit
    {"measurement": "kg"},
    {"value": "40", "measurement": "kg", "reps": 10},  # both shapes
])
async def test_the_two_shapes_cannot_be_mixed_or_incomplete(client, auth_headers, catalog, extra):
    resp = await client.post("/workouts", json=_body([{"exercise_id": catalog["weight_reps"].id, **extra}]), headers=auth_headers)

    assert resp.status_code == 422


@pytest.mark.anyio
async def test_set_numbers_follow_the_payload_order_per_exercise(client, auth_headers, catalog):
    a, b = catalog["weight_reps"].id, catalog["reps"].id
    sets = [
        {"exercise_id": a, "reps": 10, "weight_kg": 40}, {"exercise_id": b, "reps": 12},
        {"exercise_id": a, "reps": 10, "weight_kg": 45}, {"exercise_id": a, "reps": 8, "weight_kg": 40},
    ]

    created = await client.post("/workouts", json=_body(sets), headers=auth_headers)

    rows = await _stored(client, auth_headers, created.json()["id"])
    by_exercise = {}
    for row in rows:
        by_exercise.setdefault(row["exercise_id"], []).append((row["set_number"], row["weight_kg"]))
    assert sorted(by_exercise[a]) == [(1, 40.0), (2, 45.0), (3, 40.0)]
    assert by_exercise[b] == [(1, None)]


# ---- legacy shape stays valid --------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(("value", "unit", "expected"), [
    ("80", "kg", [("80", "kg", 80.0, None, None)]),
    ("45-50", "kgs", [("45", "kg", 45.0, None, None), ("50", "kg", 50.0, None, None)]),
    ("42,5", "kg", [("42.5", "kg", 42.5, None, None)]),
    ("12", "rep", [("12", "reps", None, 12, None)]),
    ("45", "sec", [("45", "s", None, None, 45.0)]),
    ("20", "min", [("20", "min", None, None, 1200.0)]),
    ("3", "series", [("3", "series", None, None, None)]),  # unknown unit: kept as before, no new field
])
async def test_the_legacy_pair_still_creates_rows_and_fills_the_new_fields(client, auth_headers, catalog, value, unit, expected):
    sets = [{"exercise_id": catalog["weight_reps"].id, "value": value, "measurement": unit}]

    created = await client.post("/workouts", json=_body(sets), headers=auth_headers)

    assert created.status_code == 200
    rows = await _stored(client, auth_headers, created.json()["id"])
    assert _view(rows, "value", "measurement", "weight_kg", "reps", "duration_s") == expected
    assert [r["set_number"] for r in rows] == list(range(1, len(expected) + 1))


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["", "--", "abc", "45-", "-5", "1e999", "nan"])
async def test_an_invalid_legacy_value_is_still_422(client, auth_headers, catalog, value):
    sets = [{"exercise_id": catalog["weight_reps"].id, "value": value, "measurement": "kg"}]

    assert (await client.post("/workouts", json=_body(sets), headers=auth_headers)).status_code == 422


# ---- update / delete / not allowed ----------------------------------------------------------


async def _create(client, headers, sets):
    return (await client.post("/workouts", json=_body(sets), headers=headers)).json()["id"]


@pytest.mark.anyio
async def test_put_replaces_the_sets_and_reads_back(client, auth_headers, catalog):
    ex = catalog["weight_reps"].id
    wid = await _create(client, auth_headers, [{"exercise_id": ex, "reps": 10, "weight_kg": 40}])

    resp = await client.put(f"/workouts/{wid}", json=_body([
        {"exercise_id": ex, "reps": 8, "weight_kg": 45}, {"exercise_id": ex, "reps": 6, "weight_kg": 50}]), headers=auth_headers)

    assert resp.status_code == 200
    rows = await _stored(client, auth_headers, wid)
    assert sorted(_view(rows, "set_number", "reps", "weight_kg", "value")) == [(1, 8, 45.0, "45"), (2, 6, 50.0, "50")]


@pytest.mark.anyio
@pytest.mark.parametrize("bad", [
    {"reps": 10},  # missing weight for weight_reps
    {"reps": 10, "weight_kg": 40, "duration_s": 5},
    {"reps": 2000, "weight_kg": 40},
    {"value": "x", "measurement": "kg"},
])
async def test_an_invalid_update_leaves_the_stored_sets_untouched(client, auth_headers, catalog, bad):
    ex = catalog["weight_reps"].id
    wid = await _create(client, auth_headers, [{"exercise_id": ex, "reps": 10, "weight_kg": 40}])
    before = await _stored(client, auth_headers, wid)

    resp = await client.put(f"/workouts/{wid}", json=_body([{"exercise_id": ex, **bad}]), headers=auth_headers)

    assert resp.status_code == 422
    assert await _stored(client, auth_headers, wid) == before


@pytest.mark.anyio
async def test_update_of_a_missing_workout_is_404(client, auth_headers, catalog):
    ex = catalog["reps"].id

    assert (await client.put(f"/workouts/{MISSING}", json=_body([{"exercise_id": ex, "reps": 5}]), headers=auth_headers)).status_code == 404


@pytest.mark.anyio
async def test_another_user_can_neither_overwrite_nor_delete(client, auth_headers, user_b_headers, catalog):
    ex = catalog["reps"].id
    wid = await _create(client, auth_headers, [{"exercise_id": ex, "reps": 5}])
    before = await _stored(client, auth_headers, wid)

    put = await client.put(f"/workouts/{wid}", json=_body([{"exercise_id": ex, "reps": 99}]), headers=user_b_headers)
    delete = await client.delete(f"/workouts/{wid}", headers=user_b_headers)

    assert (put.status_code, delete.status_code) == (404, 404)
    assert await _stored(client, auth_headers, wid) == before


@pytest.mark.anyio
async def test_delete_removes_the_sets_and_a_second_delete_is_404(client, auth_headers, db, catalog):
    wid = await _create(client, auth_headers, [{"exercise_id": catalog["reps"].id, "reps": 5}])

    first = await client.delete(f"/workouts/{wid}", headers=auth_headers)
    second = await client.delete(f"/workouts/{wid}", headers=auth_headers)

    assert first.status_code in (200, 204) and second.status_code == 404
    assert db.query(models.ExerciseSet).count() == 0


@pytest.mark.anyio
async def test_set_writes_need_a_valid_token(client, catalog):
    sets = [{"exercise_id": catalog["reps"].id, "reps": 5}]

    assert (await client.post("/workouts", json=_body(sets))).status_code == 401
    assert (await client.put(f"/workouts/{MISSING}", json=_body(sets), headers={"Authorization": "Bearer nope"})).status_code == 401


@pytest.mark.anyio
async def test_unknown_exercise_is_still_404(client, auth_headers):
    resp = await client.post("/workouts", json=_body([{"exercise_id": MISSING, "reps": 5}]), headers=auth_headers)

    assert resp.status_code == 404


@pytest.mark.anyio
async def test_legacy_rows_read_back_with_the_new_fields_empty(client, auth_headers, db, catalog):
    from datetime import datetime

    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    w = models.Workout(user_id=user.id, title="Old", start_time=datetime(2026, 5, 1, 10), end_time=datetime(2026, 5, 1, 11))
    db.add(w)
    db.flush()
    db.execute(models.ExerciseSet.__table__.insert().values(
        id="legacy-1", workout_id=w.id, exercise_id=catalog["weight_reps"].id, value="3", measurement="series", is_completed=True))
    db.commit()

    (row,) = await _stored(client, auth_headers, w.id)

    assert (row["value"], row["measurement"]) == ("3", "series")
    assert [row[k] for k in ("set_number", "reps", "weight_kg", "duration_s", "distance_m")] == [None] * 5


@pytest.mark.anyio
async def test_tracking_type_is_exposed_in_exercise_and_workout_reads(client, auth_headers, catalog):
    listed = (await client.get("/exercises", headers=auth_headers)).json()
    by_id = {e["id"]: e.get("tracking_type") for e in listed}
    assert {kind: by_id[ex.id] for kind, ex in catalog.items()} == {kind: kind for kind in catalog}

    sets = [{"exercise_id": catalog["duration"].id, "duration_s": 20}]
    created = await client.post("/workouts", json=_body(sets), headers=auth_headers)
    stored = await _stored(client, auth_headers, created.json()["id"])

    assert stored[0]["exercise"]["tracking_type"] == "duration"
