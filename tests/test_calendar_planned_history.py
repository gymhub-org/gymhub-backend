"""A planned workout lists the exercises its owner has done for the title muscles, not the catalog."""
from datetime import datetime, timedelta

import pytest

from app import calendar_utils, models
from app.services.google_calendar import build_workout_description

NOW = datetime(2026, 6, 1, 10, 0)
CAP = calendar_utils.MAX_HISTORY_EXERCISES_PER_MUSCLE


@pytest.fixture
def pecho(db):
    muscle = models.Muscle(name="pecho")
    db.add(muscle)
    db.commit()
    return muscle


@pytest.fixture
def owner(db):
    user = models.User(email="owner@test.com", name="Owner")
    other = models.User(email="other@test.com", name="Other")
    db.add_all([user, other])
    db.commit()
    return user


def _exercise(db, muscle, name):
    ex = models.Exercise(name=name, muscle_id=muscle.id)
    db.add(ex)
    db.commit()
    return ex


def _workout(db, user, when, title="Pecho", sets=()):
    """``sets``: (exercise, value, completed) triples."""
    workout = models.Workout(user_id=user.id, title=title, start_time=when, end_time=when + timedelta(hours=1))
    db.add(workout)
    db.flush()
    for ex, value, completed in sets:
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=ex.id, value=value, measurement="kg", is_completed=completed))
    db.commit()
    return workout


def _lines(description):
    """The exercise lines (``<Muscle> - <Exercise> ...``) of the description, in print order."""
    return [line.split(" - ", 1)[1] for line in description.splitlines() if " - " in line]


def test_only_exercises_the_user_has_done_are_listed(db, pecho, owner):
    done = _exercise(db, pecho, "press banca")
    _exercise(db, pecho, "aperturas")  # in the catalog, never done
    _workout(db, owner, NOW - timedelta(days=7), sets=[(done, "80", True)])
    planned = _workout(db, owner, NOW)

    assert _lines(build_workout_description(db, planned)) == ["Press banca 80kg"]


def test_most_recently_used_comes_first_in_the_selection(db, pecho, owner):
    old, recent = _exercise(db, pecho, "aperturas"), _exercise(db, pecho, "press banca")
    _workout(db, owner, NOW - timedelta(days=30), sets=[(old, "20", True)])
    _workout(db, owner, NOW - timedelta(days=2), sets=[(recent, "80", True)])

    picked = calendar_utils.get_done_exercises_by_muscle(db, owner.id, [pecho.id], NOW)
    assert [ex.name for ex in picked["pecho"]] == ["press banca", "aperturas"]


def test_the_selection_is_capped_per_muscle_keeping_the_most_recent(db, pecho, owner):
    for i in range(CAP + 3):
        ex = _exercise(db, pecho, f"ejercicio {i:02d}")
        _workout(db, owner, NOW - timedelta(days=100 - i), sets=[(ex, "10", True)])  # higher i = more recent

    picked = calendar_utils.get_done_exercises_by_muscle(db, owner.id, [pecho.id], NOW)
    names = [ex.name for ex in picked["pecho"]]
    assert len(names) == CAP
    assert names[0] == f"ejercicio {CAP + 2:02d}"
    assert "ejercicio 00" not in names


def test_exercises_in_the_workouts_own_sets_always_show(db, pecho, owner):
    never_done = _exercise(db, pecho, "cruces")
    planned = _workout(db, owner, NOW, sets=[(never_done, "15", False)])

    assert _lines(build_workout_description(db, planned)) == ["Cruces 15kg"]


def test_a_user_without_history_gets_no_lines_for_the_muscle(db, pecho, owner):
    _exercise(db, pecho, "press banca")
    planned = _workout(db, owner, NOW)

    assert _lines(build_workout_description(db, planned)) == []


def test_history_of_other_users_future_and_unfinished_sets_does_not_count(db, pecho, owner):
    ex = _exercise(db, pecho, "press banca")
    other = db.query(models.User).filter_by(email="other@test.com").one()
    _workout(db, other, NOW - timedelta(days=3), sets=[(ex, "80", True)])
    _workout(db, owner, NOW - timedelta(days=3), sets=[(ex, "80", False)])  # planned, never done
    _workout(db, owner, NOW + timedelta(days=3), sets=[(ex, "80", True)])  # after this workout
    planned = _workout(db, owner, NOW)

    assert calendar_utils.get_done_exercises_by_muscle(db, owner.id, [pecho.id], planned.start_time) == {}
    assert _lines(build_workout_description(db, planned)) == []


def test_the_description_stays_under_googles_limit(db, pecho, owner, monkeypatch):
    for i in range(CAP):
        ex = _exercise(db, pecho, f"ejercicio con un nombre bastante largo numero {i:02d}")
        _workout(db, owner, NOW - timedelta(days=i + 1), sets=[(ex, "10", True)])
    planned = _workout(db, owner, NOW)
    full = build_workout_description(db, planned)
    assert len(_lines(full)) == CAP

    monkeypatch.setattr(calendar_utils, "CALENDAR_DESCRIPTION_MAX_CHARS", len(full) - 1)
    trimmed = build_workout_description(db, planned)
    assert len(trimmed) <= len(full) - 1
    assert 0 < len(_lines(trimmed)) < CAP
    assert trimmed.startswith("[GymHub]")




def _parsed_back(db, workout):
    """The sets the sync would read from the description written for ``workout``."""
    description = build_workout_description(db, workout)
    return description, calendar_utils.parse_calendar_description(description, db, title=workout.title)["sets"]


def test_planned_own_sets_keep_their_count_when_the_text_is_parsed_back(db, pecho, owner):
    ex = _exercise(db, pecho, "press banca")
    _workout(db, owner, NOW - timedelta(days=7), sets=[(ex, "80", True)] * 4)  # gives a PR to print
    planned = _workout(db, owner, NOW, sets=[(ex, "80", False)] * 4)

    description, parsed = _parsed_back(db, planned)
    assert _lines(description) == ["Press banca 80-80-80-80kg"]
    assert [(p["value"], p["is_completed"]) for p in parsed] == [("80", False)] * 4


def test_completed_zero_value_sets_keep_their_count_when_the_text_is_parsed_back(db, pecho, owner):
    ex = _exercise(db, pecho, "dominadas")
    done = _workout(db, owner, NOW, sets=[(ex, "0", True)] * 4)

    _, parsed = _parsed_back(db, done)
    assert len(parsed) == 4


def test_a_zero_between_values_is_not_dropped(db, pecho, owner):
    ex = _exercise(db, pecho, "press banca")
    done = _workout(db, owner, NOW, sets=[(ex, "80", True), (ex, "0", True), (ex, "80", True)])

    _, parsed = _parsed_back(db, done)
    assert [p["value"] for p in parsed] == ["80", "0", "80"]


def test_a_single_zero_set_still_prints_a_bare_exercise_line(db, pecho, owner):
    ex = _exercise(db, pecho, "dominadas")
    done = _workout(db, owner, NOW, sets=[(ex, "0", True)])

    description, parsed = _parsed_back(db, done)
    assert _lines(description) == ["Dominadas"]
    assert len(parsed) == 1
