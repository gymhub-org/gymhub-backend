"""Calendar set notation end to end: import, write-back and round trip (catalog spec 2.5, phase 2c)."""
from datetime import datetime

import pytest

from app import calendar_utils, models
from test_calendar_catalog import _event, _stored, _sync, user  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio

# (exercise, muscle, tracking type); production forms: kg, reps (abdominales), s (plancha), min (cardio)
EXERCISES = [
    ("press banca", "pecho", "weight_reps"),
    ("dominadas", "espalda", "reps"),
    ("dominadas lastradas", "espalda", "reps"),
    ("abdominales", "abdomen", "reps"),
    ("plancha", "abdomen", "duration"),
    ("farmer walk", "espalda", "weight_duration"),
    ("cardio", "cardio", "cardio"),
    ("remo", "cardio", "cardio"),
]
MUSCLES = ["pecho", "espalda", "abdomen"]


@pytest.fixture
def catalog_rows(db):
    muscles = {name: models.Muscle(name=name) for name in MUSCLES}
    muscles["cardio"] = models.Muscle(name="cardio", kind="cardio")
    db.add_all(muscles.values())
    db.flush()
    exercises = {}
    for name, muscle, tracking in EXERCISES:
        exercises[name] = models.Exercise(name=name, muscle_id=muscles[muscle].id, tracking_type=tracking)
        db.add(exercises[name])
    db.commit()
    return exercises


def _fields(db, event_id):
    db.expire_all()
    workout = db.query(models.Workout).filter(models.Workout.google_event_id == event_id).one()
    return sorted(
        (s.exercise.name, s.set_number, s.reps, s.weight_kg, s.duration_s, s.value, s.measurement, s.is_completed)
        for s in workout.exercise_sets
    )


async def test_weight_reps_notation_creates_one_row_per_set(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    await _sync(client, auth_headers, [_event("n1", "[GymHub]\n✅ Pecho - Press banca 40x10, 45x10, 40x8", "Pecho")])
    assert _fields(db, "n1") == [
        ("press banca", 1, 10, 40.0, None, "40", "kg", True),
        ("press banca", 2, 10, 45.0, None, "45", "kg", True),
        ("press banca", 3, 8, 40.0, None, "40", "kg", True),
    ]


async def test_duration_notation_means_sets_of_seconds(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    await _sync(client, auth_headers, [_event("n2", "[GymHub]\nAbdomen - Plancha 3x20s", "Abdomen")])
    assert _fields(db, "n2") == [("plancha", n, None, None, 20.0, "20", "s", False) for n in (1, 2, 3)]


async def test_reps_notation_is_interpreted_by_the_exercise(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    await _sync(client, auth_headers, [_event("n3", "[GymHub]\nEspalda - Dominadas 3x10\nEspalda - Dominadas lastradas 10kgx8", "Espalda")])
    assert _fields(db, "n3") == [
        ("dominadas", 1, 10, None, None, "10", "reps", False),
        ("dominadas", 2, 10, None, None, "10", "reps", False),
        ("dominadas", 3, 10, None, None, "10", "reps", False),
        ("dominadas lastradas", 1, 8, 10.0, None, "8", "reps", False),
    ]


async def test_the_same_text_means_different_things_for_different_tracking_types(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    """``3x10`` is 3 kg x 10 reps for a weighted exercise and 3 sets of 10 reps for a bodyweight one."""
    await _sync(client, auth_headers, [_event("n4", "[GymHub]\nPecho - Press banca 3x10\nEspalda - Dominadas 3x10", "Mixto")])
    rows = _fields(db, "n4")
    assert [r for r in rows if r[0] == "press banca"] == [("press banca", 1, 10, 3.0, None, "3", "kg", False)]
    assert len([r for r in rows if r[0] == "dominadas"]) == 3


PRODUCTION_FORMS = [
    ("Pecho - Press banca 45kg", [("press banca", 1, None, 45.0, None, "45", "kg", False)]),
    ("Pecho - Press banca 42.5kg", [("press banca", 1, None, 42.5, None, "42.5", "kg", False)]),
    ("Pecho - Press banca 50-55kg", [("press banca", 1, None, 50.0, None, "50", "kg", False), ("press banca", 2, None, 55.0, None, "55", "kg", False)]),
    ("Abdomen - Abdominales 12-25reps", [("abdominales", 1, 12, None, None, "12", "reps", False), ("abdominales", 2, 25, None, None, "25", "reps", False)]),
    ("Abdomen - Plancha 40s", [("plancha", 1, None, None, 40.0, "40", "s", False)]),
    ("Cardio - Cardio 13min", [("cardio", 1, None, None, 780.0, "13", "min", False)]),
]


@pytest.mark.parametrize("line,expected", PRODUCTION_FORMS)
async def test_legacy_lines_import_exactly_as_before(client, auth_headers, db, user, catalog_rows, line, expected):  # noqa: F811
    await _sync(client, auth_headers, [_event("old", f"[GymHub]\n{line}", "Dia")])
    assert _fields(db, "old") == expected


async def test_the_x4_suffix_is_still_dropped_and_adds_no_rows(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    await _sync(client, auth_headers, [_event("x4", "[GymHub]\nPecho - Press banca 50kg x4\nPecho - Press banca 40x10", "Pecho")])
    assert _fields(db, "x4") == [("press banca", 1, 10, 40.0, None, "40", "kg", False)]


@pytest.mark.parametrize(
    "bad_line",
    [
        "Pecho - Press banca 3x20s",  # seconds for a weighted exercise
        "Abdomen - Plancha 3x20kg",  # kilos for a timed one
        "Pecho - Press banca 40x10.5",  # fractional reps
        "Pecho - Ejercicio inventado 40x10",  # unknown exercise (non-root)
        "Cardio - Cardio 3x10",  # cardio has no set notation
    ],
)
async def test_an_unrecognised_notation_line_keeps_the_existing_sets(client, auth_headers, db, user, catalog_rows, bad_line):  # noqa: F811
    await _sync(client, auth_headers, [_event("keep", "[GymHub]\nPecho - Press banca 40x10, 45x10", "Pecho")])
    before = _fields(db, "keep")
    body = await _sync(client, auth_headers, [_event("keep", f"[GymHub]\nPecho - Press banca 90x5\n{bad_line}", "Pecho")])
    assert _fields(db, "keep") == before
    assert "kept unchanged" in body["message"]


# ---- write-back and round trip -------------------------------------------------------------------

ROUND_TRIP_SETS = [
    ("press banca", dict(reps=10, weight_kg=40.0)),
    ("press banca", dict(reps=10, weight_kg=45.0)),
    ("press banca", dict(reps=8, weight_kg=42.5)),
    ("dominadas", dict(reps=10)),
    ("dominadas", dict(reps=8)),
    ("dominadas lastradas", dict(reps=8, weight_kg=10.0)),
    ("abdominales", dict(reps=12)),
    ("abdominales", dict(reps=25)),
    ("plancha", dict(duration_s=40.0)),
    ("farmer walk", dict(weight_kg=20.0, duration_s=30.0)),
    ("cardio", dict(duration_s=780.0)),
    ("remo", dict(duration_s=1800.0, distance_m=5200.0)),
]


def _legacy_pair(exercise, fields):
    from app.set_model import legacy_pair

    return legacy_pair(exercise.tracking_type, **{k: fields.get(k) for k in ("reps", "weight_kg", "duration_s", "distance_m")})


def _written_workout(db, user, catalog_rows):  # noqa: F811
    workout = models.Workout(user_id=user.id, title="Todo", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    db.add(workout)
    db.flush()
    counters = {}
    for name, fields in ROUND_TRIP_SETS:
        exercise = catalog_rows[name]
        counters[name] = counters.get(name, 0) + 1
        value, measurement = _legacy_pair(exercise, fields)
        db.add(models.ExerciseSet(
            workout_id=workout.id, exercise_id=exercise.id, set_number=counters[name],
            value=value, measurement=measurement, is_completed=True, **fields,
        ))
    db.commit()
    db.refresh(workout)
    return workout


def _description(db, workout):
    by_muscle = {}
    for exercise in db.query(models.Exercise):
        by_muscle.setdefault(exercise.muscle.name, []).append(exercise)
    return calendar_utils.generate_calendar_description(workout, None, by_muscle, {})


async def test_write_back_prints_the_new_notation_for_new_shape_sets_only(db, user, catalog_rows):  # noqa: F811
    text = _description(db, _written_workout(db, user, catalog_rows))
    assert "✅ Pecho - Press banca 40x10, 45x10, 42.5x8" in text
    assert "✅ Espalda - Dominadas lastradas 10kgx8" in text
    assert "✅ Espalda - Farmer walk 20kgx30s" in text
    # reps only, seconds only and minutes cannot lose anything in legacy text: unchanged
    assert "✅ Espalda - Dominadas 10-8reps" in text
    assert "✅ Abdomen - Abdominales 12-25reps" in text
    assert "✅ Abdomen - Plancha 40s" in text
    assert "✅ Cardio - Cardio 13min" in text  # no distance: unchanged
    assert "✅ Cardio - Remo 30min 5.2km" in text


async def test_generate_then_parse_gives_the_same_sets_for_every_tracking_type(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    workout = _written_workout(db, user, catalog_rows)
    text = _description(db, workout)
    before = _fields_of(db, workout)
    await _sync(client, auth_headers, [_event("rt", text, "Todo")])
    assert _fields(db, "rt") == before
    assert {t for _n, _s, _r, _w, _d, _v, _m, t in before} == {True}


def _fields_of(db, workout):
    db.expire_all()
    return sorted(
        (s.exercise.name, s.set_number, s.reps, s.weight_kg, s.duration_s, s.value, s.measurement, s.is_completed)
        for s in db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == workout.id)
    )


async def test_a_legacy_row_without_reps_keeps_its_legacy_text(db, user, catalog_rows):  # noqa: F811
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    db.add(workout)
    db.flush()
    for value in ("50", "55"):
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=catalog_rows["press banca"].id, value=value, measurement="kg", is_completed=True))
    db.commit()
    db.refresh(workout)
    assert "✅ Pecho - Press banca 50-55kg" in _description(db, workout)


@pytest.mark.parametrize(
    "line,duration_s,distance_m,legacy",
    [
        ("Cardio - Remo 30min 5.2km", 1800.0, 5200.0, ("30", "min")),
        ("Cardio - Remo 30min 5,2km", 1800.0, 5200.0, ("30", "min")),
        ("Cardio - Remo 31min 10.25km", 1860.0, 10250.0, ("31", "min")),
        ("Cardio - Remo 13min", 780.0, None, ("13", "min")),  # legacy, unchanged
        ("Cardio - Remo 5.2km", None, 5200.0, ("5200", "m")),
    ],
)
async def test_cardio_lines_with_and_without_distance_import(client, auth_headers, db, user, catalog_rows, line, duration_s, distance_m, legacy):  # noqa: F811
    await _sync(client, auth_headers, [_event("cd", f"[GymHub]\n{line}", "Cardio")])
    db.expire_all()
    (row,) = db.query(models.ExerciseSet).join(models.Workout).filter(models.Workout.google_event_id == "cd").all()
    assert (row.duration_s, row.distance_m, row.reps, row.weight_kg) == (duration_s, distance_m, None, None)
    assert (row.value, row.measurement) == legacy


async def test_a_cardio_distance_survives_write_back_and_re_import(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    workout = models.Workout(user_id=user.id, title="Cardio", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    db.add(workout)
    db.flush()
    db.add(models.ExerciseSet(
        workout_id=workout.id, exercise_id=catalog_rows["remo"].id, set_number=1, value="30", measurement="min",
        duration_s=1800.0, distance_m=5200.0, is_completed=True,
    ))
    db.commit()
    db.refresh(workout)
    text = _description(db, workout)
    assert "Cardio - Remo 30min 5.2km" in text
    before = _fields_of(db, workout)
    await _sync(client, auth_headers, [_event("cd2", text, "Cardio")])
    db.expire_all()
    # The description also lists the unlogged "cardio" exercise (a legacy placeholder row); only the logged one matters.
    (row,) = (
        db.query(models.ExerciseSet).join(models.Workout)
        .filter(models.Workout.google_event_id == "cd2", models.ExerciseSet.exercise_id == catalog_rows["remo"].id)
        .all()
    )
    assert (row.duration_s, row.distance_m) == (1800.0, 5200.0)
    assert [r for r in _fields(db, "cd2") if r[0] == "remo"] == [r for r in before if r[0] == "remo"]


async def test_cardio_notation_for_a_non_cardio_exercise_is_an_unrecognised_line(client, auth_headers, db, user, catalog_rows):  # noqa: F811
    await _sync(client, auth_headers, [_event("kk", "[GymHub]\nPecho - Press banca 40x10, 45x10", "Pecho")])
    before = _fields(db, "kk")
    body = await _sync(client, auth_headers, [_event("kk", "[GymHub]\nPecho - Press banca 30min 5km", "Pecho")])
    assert _fields(db, "kk") == before
    assert "kept unchanged" in body["message"]
