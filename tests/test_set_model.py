"""Dual-write of the legacy ``value`` / ``measurement`` pair (spec 2.5, PR 1d)."""
import pytest

from app.set_model import TRACKING_TYPES, format_number, legacy_pair


def test_the_tracking_types_are_the_five_of_the_spec():
    assert TRACKING_TYPES == ("weight_reps", "reps", "duration", "weight_duration", "cardio")


@pytest.mark.parametrize(
    ("number", "text"),
    [(45.0, "45"), (42.5, "42.5"), (0, "0"), (0.0, "0"), (1200, "1200"), (0.1 + 0.2, "0.3"), (12, "12")],
)
def test_format_number_has_no_trailing_zero_or_float_noise(number, text):
    assert format_number(number) == text


@pytest.mark.parametrize(
    ("tracking_type", "fields", "expected"),
    [
        ("weight_reps", {"reps": 10, "weight_kg": 40.0}, ("40", "kg")),
        ("weight_reps", {"reps": 8, "weight_kg": 42.5}, ("42.5", "kg")),
        ("weight_reps", {"reps": 8, "weight_kg": 0.0}, ("0", "kg")),
        ("reps", {"reps": 10}, ("10", "reps")),
        ("reps", {"reps": 8, "weight_kg": 10.0}, ("8", "reps")),  # the count stays the legacy value
        ("duration", {"duration_s": 20.0}, ("20", "s")),
        ("weight_duration", {"weight_kg": 10.0, "duration_s": 30.0}, ("10", "kg")),
        ("cardio", {"duration_s": 1800.0}, ("30", "min")),
        ("cardio", {"duration_s": 90.0, "distance_m": 5000.0}, ("1.5", "min")),
        ("cardio", {"distance_m": 5000.0}, ("5000", "m")),
    ],
)
def test_legacy_pair_per_tracking_type(tracking_type, fields, expected):
    assert legacy_pair(tracking_type, **fields) == expected


@pytest.mark.parametrize(
    ("tracking_type", "fields"),
    [("weight_reps", {"reps": 10}), ("reps", {}), ("duration", {"reps": 3}), ("cardio", {}), ("nope", {"reps": 1})],
)
def test_legacy_pair_rejects_fields_that_do_not_fit_the_type(tracking_type, fields):
    with pytest.raises(ValueError):
        legacy_pair(tracking_type, **fields)


# ---- legacy pair -> new fields (shared by the migration and the REST legacy shape) --------

from app.set_model import canonical_unit, legacy_fields, validate_fields  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("kg", "kg"), ("KGS", "kg"), (" rep ", "reps"), ("reps", "reps"), ("seg", "s"), ("sec", "s"),
     ("mins", "min"), ("min", "min"), ("series", None), ("", None), (None, None)],
)
def test_canonical_unit(raw, expected):
    assert canonical_unit(raw) == expected


@pytest.mark.parametrize(
    ("value", "measurement", "expected"),
    [
        ("80", "kg", {"weight_kg": 80.0}),
        ("42,5", "kgs", {"weight_kg": 42.5}),
        ("0", "kg", {"weight_kg": 0.0}),
        ("12", "rep", {"reps": 12}),
        ("12.0", "reps", {"reps": 12}),
        ("12.5", "reps", {}),
        ("45", "s", {"duration_s": 45.0}),
        ("20", "min", {"duration_s": 1200.0}),
        ("1,5", "mins", {"duration_s": 90.0}),
        ("x", "kg", {}),
        ("-5", "kg", {}),
        ("inf", "s", {}),
        ("3", "series", {}),
        ("3", "", {}),
    ],
)
def test_legacy_fields(value, measurement, expected):
    assert legacy_fields(value, measurement) == expected


VALID_FIELDS = [
    ("weight_reps", {"reps": 10, "weight_kg": 40.0}),
    ("weight_reps", {"reps": 0, "weight_kg": 0.0}),  # zero stays valid
    ("reps", {"reps": 10}),
    ("reps", {"reps": 8, "weight_kg": 10.0}),  # extra load allowed
    ("duration", {"duration_s": 20.0}),
    ("weight_duration", {"weight_kg": 10.0, "duration_s": 30.0}),
    ("cardio", {"duration_s": 1800.0}),
    ("cardio", {"distance_m": 5000.0}),
    ("cardio", {"duration_s": 1800.0, "distance_m": 5000.0}),
]
INVALID_FIELDS = [
    ("weight_reps", {"reps": 10}),  # missing weight
    ("weight_reps", {"weight_kg": 40.0}),  # missing reps
    ("weight_reps", {"reps": 10, "weight_kg": 40.0, "duration_s": 5.0}),  # not allowed
    ("reps", {}),
    ("reps", {"weight_kg": 10.0}),  # reps is required
    ("reps", {"reps": 10, "duration_s": 5.0}),
    ("duration", {"reps": 10}),
    ("duration", {"duration_s": 20.0, "weight_kg": 5.0}),
    ("weight_duration", {"duration_s": 30.0}),
    ("weight_duration", {"weight_kg": 10.0, "duration_s": 30.0, "reps": 3}),
    ("cardio", {}),
    ("cardio", {"duration_s": 60.0, "reps": 3}),
    ("cardio", {"duration_s": 60.0, "weight_kg": 3.0}),
    ("nope", {"reps": 1}),
]


@pytest.mark.parametrize(("tracking_type", "fields"), VALID_FIELDS)
def test_validate_fields_accepts(tracking_type, fields):
    validate_fields(tracking_type, fields)


@pytest.mark.parametrize(("tracking_type", "fields"), INVALID_FIELDS)
def test_validate_fields_rejects(tracking_type, fields):
    with pytest.raises(ValueError):
        validate_fields(tracking_type, fields)


# ---- ORM safety net: rows written by any path get the new columns ----------------------------


def _workout(db):
    from datetime import datetime

    from app import models

    user = models.User(email="hook@test.com", name="Hook")
    db.add(user)
    db.flush()
    workout = models.Workout(user_id=user.id, title="W", start_time=datetime(2026, 5, 1, 10), end_time=datetime(2026, 5, 1, 11))
    db.add(workout)
    db.flush()
    return workout


def test_a_set_inserted_without_the_new_columns_gets_them_from_the_legacy_pair(db, sample_exercise):
    from app import models

    workout = _workout(db)
    rows = [
        models.ExerciseSet(workout_id=workout.id, exercise_id=sample_exercise.id, value=v, measurement=m)
        for v, m in (("80", "kg"), ("82.5", "kg"), ("20", "min"))
    ]
    db.add_all(rows)
    db.commit()

    assert [r.set_number for r in rows] == [1, 2, 3]
    assert [(r.weight_kg, r.duration_s, r.reps) for r in rows] == [(80.0, None, None), (82.5, None, None), (None, 1200.0, None)]


def test_numbering_continues_after_rows_already_stored_and_an_explicit_number_wins(db, sample_exercise):
    from app import models

    workout = _workout(db)
    db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=sample_exercise.id, value="1", measurement="kg"))
    db.commit()
    explicit = models.ExerciseSet(workout_id=workout.id, exercise_id=sample_exercise.id, value="2", measurement="kg", set_number=7, reps=5)
    later = models.ExerciseSet(workout_id=workout.id, exercise_id=sample_exercise.id, value="3", measurement="kg")
    db.add_all([explicit, later])
    db.commit()

    assert (explicit.set_number, explicit.reps) == (7, 5)  # not overwritten
    assert later.set_number == 8  # after the highest number, stored or pending
