"""The analytics domain package, called directly with a fixed clock."""
from datetime import datetime, timedelta

import pytest

from app import models
from app.analytics import build_summary, iso_weeks_in_range, parse_exercise_value

NOW = datetime(2026, 12, 24, 12, 0)


@pytest.fixture
def lifter(db):
    user = models.User(email="a@test.com", name="A")
    muscle = models.Muscle(name="pecho")
    db.add_all([user, muscle])
    db.flush()
    exercise = models.Exercise(name="press banca", muscle_id=muscle.id)
    db.add(exercise)
    db.commit()
    return user, exercise


def add_workout(db, user, exercise, days_ago, kg):
    start = NOW - timedelta(days=days_ago)
    w = models.Workout(user_id=user.id, title="t", start_time=start, end_time=start + timedelta(hours=1))
    db.add(w)
    db.flush()
    db.add(models.ExerciseSet(workout_id=w.id, exercise_id=exercise.id, value=str(kg), measurement="kg", weight_kg=kg, reps=5, is_completed=True, set_number=1))
    db.commit()


def test_parse_exercise_value_accepts_a_decimal_comma_and_ignores_text():
    assert parse_exercise_value("62,5") == 62.5
    assert parse_exercise_value("bodyweight") == 0.0


def test_iso_weeks_cover_the_range_from_the_monday_of_the_first_week():
    assert iso_weeks_in_range(datetime(2026, 12, 23), datetime(2026, 12, 29)) == ["2026-W52", "2026-W53"]


def test_summary_compares_the_period_with_the_previous_one_and_counts_prs(db, lifter):
    user, ex = lifter
    add_workout(db, user, ex, days_ago=40, kg=50)   # previous period (30-60 days ago)
    add_workout(db, user, ex, days_ago=5, kg=60)    # current: a PR over the 50 before
    add_workout(db, user, ex, days_ago=2, kg=55)
    s = build_summary(db, user.id, 30, NOW)
    assert (s["workout_count"], s["prev_workout_count"]) == (2, 1)
    assert (s["pr_count"], s["prev_pr_count"]) == (1, 1)  # the first lift of an exercise is a PR
    assert s["total_sets"] == 2 and s["prev_total_sets"] == 1
    assert s["avg_duration_min"] == 60.0


def test_a_window_of_a_year_or_more_has_no_previous_period(db, lifter):
    user, ex = lifter
    add_workout(db, user, ex, days_ago=100, kg=50)
    s = build_summary(db, user.id, 365, NOW)
    assert s["workout_count"] == 1
    assert (s["prev_workout_count"], s["prev_avg_duration_min"], s["prev_pr_count"], s["prev_total_sets"]) == (0, None, 0, 0)


def test_other_users_workouts_do_not_count(db, lifter):
    user, ex = lifter
    other = models.User(email="b@test.com", name="B")
    db.add(other)
    db.commit()
    add_workout(db, other, ex, days_ago=3, kg=80)
    assert build_summary(db, user.id, 30, NOW)["workout_count"] == 0


def test_every_chart_function_answers_for_a_user_without_workouts(db, lifter):
    from app.analytics import charts

    user, ex = lifter
    assert charts.weight_progress(db, user.id, ex.id, 30) == []
    assert charts.exercise_frequency(db, user.id, None, 30, "en") == []
    assert charts.max_lifts(db, user.id, "en") == []
    assert charts.volume_trend(db, user.id, 30) == []
    assert charts.muscle_balance(db, user.id, 30, "en") == []
    assert charts.session_durations(db, user.id, 30) == []
    assert charts.exercise_history(db, user.id, ex.id) == []
    weeks = charts.workout_frequency(db, user.id, 30)
    assert weeks and all(w["count"] == 0 for w in weeks)


def test_max_lifts_and_history_see_the_users_sets(db, lifter):
    from app.analytics import charts

    user, ex = lifter
    add_workout(db, user, ex, days_ago=2, kg=60)
    add_workout(db, user, ex, days_ago=1, kg=70)
    lift = charts.max_lifts(db, user.id, "en")[0]
    assert (lift["exercise_id"], lift["max_value"]) == (ex.id, 70.0)
    assert [h["weight_kg"] for h in charts.exercise_history(db, user.id, ex.id)] == [70, 60]
