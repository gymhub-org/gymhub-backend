"""Chart queries of the analytics routes: one function per endpoint, taking the session and the user id."""
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import desc, func, or_
from sqlalchemy.orm import Session

from .. import catalog, clock, models, set_metrics
from .content import has_content
from .periods import iso_weeks_in_range



def weight_progress(db: Session, user_id: str, exercise_id: str, days: int):
    """Time series of the best value per day for an exercise, in its tracking type's unit."""
    cutoff = clock.utcnow() - timedelta(days=days)
    now = clock.utcnow()

    exercise = db.get(models.Exercise, exercise_id)
    column, unit = set_metrics.metric_for(exercise.tracking_type if exercise else None)

    results = (
        db.query(models.Workout.start_time, getattr(models.ExerciseSet, column))
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.Workout.user_id == user_id)
        .filter(models.ExerciseSet.exercise_id == exercise_id)
        .filter(models.Workout.start_time >= cutoff)
        .filter(models.Workout.start_time <= now)
        .order_by(models.Workout.start_time)
        .all()
    )

    daily_data: dict = {}
    for start_time, best in results:
        if not best:
            continue
        date_key = start_time.date()
        if date_key not in daily_data or best > daily_data[date_key]:
            daily_data[date_key] = float(best)

    return [
        {"date": datetime.combine(date, datetime.min.time()), "value": val, "metric": column, "unit": unit}
        for date, val in sorted(daily_data.items())
    ]


def exercise_frequency(db: Session, user_id: str, muscle_id: Optional[str], days: int, locale: str):
    """Frequency of exercises performed within a date range, optionally by muscle."""
    start_date = clock.utcnow() - timedelta(days=days)

    query = (
        db.query(
            models.Exercise.name,
            models.Muscle.name.label("muscle_name"),
            func.count(models.ExerciseSet.id).label("count"),
            models.Exercise.id,
            models.Muscle.id,
        )
        .join(models.ExerciseSet, models.Exercise.id == models.ExerciseSet.exercise_id)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(models.Workout.user_id == user_id)
        .filter(models.Workout.start_time >= start_date, models.Workout.start_time <= clock.utcnow())
    )

    if muscle_id:
        query = query.filter(models.Exercise.muscle_id == muscle_id)

    results = query.group_by(models.Exercise.id, models.Muscle.id).order_by(desc("count")).all()

    names = catalog.display_names_by_id(
        db, locale, exercise_ids=[r[3] for r in results], muscle_ids=[r[4] for r in results]
    )
    return [
        {
            "exercise_name": name,
            "muscle_name": m_name,
            "count": count,
            "exercise_display_name": names[ex_id],
            "muscle_display_name": names[mu_id],
        }
        for name, m_name, count, ex_id, mu_id in results
    ]


def _lifts_for_column(db: Session, user_id: str, column: str, now: datetime, since: Optional[datetime]) -> list:
    """Best positive value of ``column`` per exercise, with the first day it was reached, aggregated in SQL.

    Only the exercises that are charted in ``column`` (by tracking type) are considered. Returns
    ``(exercise id, exercise name, muscle name, muscle id, best value, first date)`` rows.
    """
    value = getattr(models.ExerciseSet, column)
    in_window = [models.Workout.user_id == user_id, models.Workout.start_time <= now]
    if since is not None:
        in_window.append(models.Workout.start_time >= since)
    other_types = [t for t, (col, _) in set_metrics._METRICS.items() if col != column]
    own_types = [t for t, (col, _) in set_metrics._METRICS.items() if col == column]
    if column == set_metrics.metric_for(None)[0]:  # the default metric also takes unknown / missing types
        charted = or_(models.Exercise.tracking_type.is_(None), models.Exercise.tracking_type.notin_(other_types))
    else:
        charted = models.Exercise.tracking_type.in_(own_types)
    best = (
        db.query(models.ExerciseSet.exercise_id.label("exercise_id"), func.max(value).label("best"))
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(*in_window, value > 0)
        .group_by(models.ExerciseSet.exercise_id)
        .subquery()
    )
    return (
        db.query(
            models.Exercise.id, models.Exercise.name, models.Muscle.name, models.Muscle.id,
            best.c.best, func.min(models.Workout.start_time),
        )
        .select_from(best)
        .join(models.Exercise, models.Exercise.id == best.c.exercise_id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .join(models.ExerciseSet, (models.ExerciseSet.exercise_id == best.c.exercise_id) & (value == best.c.best))
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(*in_window, charted)
        .group_by(models.Exercise.id, models.Exercise.name, models.Muscle.name, models.Muscle.id, best.c.best)
        .all()
    )


def max_lifts(db: Session, user_id: str, locale: str, days: Optional[int] = None):
    """Maximum lift recorded for each exercise by the current user.

    With ``days``, only the exercises trained in the last ``days`` days are listed, each with its max in
    that window (what a picker of the selected period needs). Without it, the max from the last 60 days;
    if no records exist in that window, falls back to the all-time max. The maxima are computed in SQL (one grouped query per metric column
    and window); ``date`` is the first day the maximum was reached.
    """
    now = clock.utcnow()
    sixty_days_ago = now - timedelta(days=60)

    def lifts(since: Optional[datetime]) -> dict:
        found: dict = {}
        for column in sorted({col for col, _ in set_metrics._METRICS.values()}):
            unit = next(u for col, u in set_metrics._METRICS.values() if col == column)
            for ex_id, ex_name, m_name, mu_id, best, first in _lifts_for_column(db, user_id, column, now, since):
                found[ex_id] = {
                    "exercise_id": ex_id,
                    "exercise_name": ex_name,
                    "muscle_name": m_name,
                    "muscle_id": mu_id,
                    "max_value": float(best),
                    "measurement": unit,
                    "metric": column,
                    "date": first,
                }
        return found

    # Prefer recent max; fallback to all-time if no recent records
    if days is not None:
        max_lifts = lifts(now - timedelta(days=days))
    else:
        max_lifts = {**lifts(None), **lifts(sixty_days_ago)}

    names = catalog.display_names_by_id(
        db,
        locale,
        exercise_ids=[m["exercise_id"] for m in max_lifts.values()],
        muscle_ids=[m["muscle_id"] for m in max_lifts.values()],
    )
    for lift in max_lifts.values():
        lift["exercise_display_name"] = names[lift["exercise_id"]]
        lift["muscle_display_name"] = names[lift.pop("muscle_id")]
    return sorted(max_lifts.values(), key=lambda x: x["muscle_name"])


def workout_frequency(db: Session, user_id: str, days: int):
    """Workout count per ISO week, with zero-filled gaps."""
    cutoff = clock.utcnow() - timedelta(days=days)
    rows = (
        db.query(models.Workout.start_time)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= cutoff,
            models.Workout.start_time <= clock.utcnow(),
        )
        .order_by(models.Workout.start_time)
        .all()
    )
    counts: dict = {}
    for (start_time,) in rows:
        week_key = start_time.strftime("%G-W%V")
        counts[week_key] = counts.get(week_key, 0) + 1

    all_weeks = iso_weeks_in_range(cutoff, clock.utcnow())
    return [{"week": w, "count": counts.get(w, 0)} for w in all_weeks]


def volume_trend(db: Session, user_id: str, days: int):
    """Total exercise volume (kg) per session date, sorted chronologically.

    Weighted sets with repetitions contribute reps x weight (``volume_kind`` "load");
    a date with only legacy rows keeps the historical estimate ("legacy").
    """
    cutoff = clock.utcnow() - timedelta(days=days)
    rows = (
        db.query(
            models.Workout.start_time,
            models.ExerciseSet.workout_id,
            models.ExerciseSet.exercise_id,
            models.ExerciseSet.is_completed,
            models.ExerciseSet.reps,
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.duration_s,
            models.Muscle.kind,
        )
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .join(models.Exercise, models.ExerciseSet.exercise_id == models.Exercise.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(models.Workout.user_id == user_id, models.Workout.start_time >= cutoff,
                models.Workout.start_time <= clock.utcnow())
        .order_by(models.Workout.start_time)
        .all()
    )
    by_date: dict = {}
    for start_time, wid, eid, done, reps, weight, duration, kind in rows:
        by_date.setdefault(start_time.date(), []).append(
            set_metrics.SetRow((wid, eid), bool(done), reps, weight, duration, kind == "cardio")
        )
    points = []
    for date_key, date_rows in sorted(by_date.items()):
        t = set_metrics.totals(date_rows)
        if t.volume_kg <= 0:
            continue
        points.append(
            {
                "date": datetime.combine(date_key, datetime.min.time()),
                "volume": round(t.volume_kg, 1),
                "volume_kind": "load" if t.load_kg > 0 else "legacy",
            }
        )
    return points


def muscle_balance(db: Session, user_id: str, days: int, locale: str):
    """Volume (kg) and completed sets per strength muscle per ISO week.

    Cardio muscles are left out: their work is time and distance, not strength load.
    """
    cutoff = clock.utcnow() - timedelta(days=days)
    rows = (
        db.query(
            models.Workout.start_time,
            models.Muscle.name,
            models.Muscle.id,
            models.ExerciseSet.workout_id,
            models.ExerciseSet.exercise_id,
            models.ExerciseSet.is_completed,
            models.ExerciseSet.reps,
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.duration_s,
        )
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .join(models.Exercise, models.ExerciseSet.exercise_id == models.Exercise.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= cutoff,
            models.Workout.start_time <= clock.utcnow(),
            models.Muscle.kind != "cardio",
        )
        .all()
    )
    by_key: dict = {}
    muscle_ids: dict = {}
    for start_time, muscle_name, muscle_id, wid, eid, done, reps, weight, duration in rows:
        muscle_ids[muscle_name] = muscle_id
        key = (start_time.strftime("%G-W%V"), muscle_name)
        by_key.setdefault(key, []).append(set_metrics.SetRow((wid, eid), bool(done), reps, weight, duration))
    totals = {key: set_metrics.totals(key_rows) for key, key_rows in by_key.items()}
    keys = sorted(key for key, t in totals.items() if t.volume_kg > 0 or t.sets)
    names = catalog.display_names_by_id(db, locale, muscle_ids=muscle_ids.values())
    return [
        {"week": week, "muscle": muscle, "volume": round(totals[week, muscle].volume_kg, 1),
         "sets": totals[week, muscle].sets, "muscle_display_name": names[muscle_ids[muscle]]}
        for week, muscle in keys
    ]


def session_durations(db: Session, user_id: str, days: int):
    """Duration (minutes) per workout session — for histogram."""
    cutoff = clock.utcnow() - timedelta(days=days)
    rows = (
        db.query(
            models.Workout.start_time,
            models.Workout.end_time,
            models.HealthData.duration_ms,
        )
        .outerjoin(models.HealthData, models.HealthData.workout_id == models.Workout.id)
        .filter(
            has_content(),
            models.Workout.user_id == user_id,
            models.Workout.start_time >= cutoff,
            models.Workout.start_time <= clock.utcnow(),  # planned workouts are not history
        )
        .order_by(models.Workout.start_time)
        .all()
    )
    result = []
    for start_time, end_time, health_ms in rows:
        if health_ms and health_ms > 0:
            dur = health_ms / 60000
        elif end_time and end_time > start_time:
            dur = (end_time - start_time).total_seconds() / 60
        else:
            continue
        if dur > 0:
            result.append({"date": start_time, "duration_min": round(dur, 1)})
    return result


def exercise_history(db: Session, user_id: str, exercise_id: str):
    """Historical sets for a specific exercise, with the set-model fields and charted metric."""
    exercise = db.get(models.Exercise, exercise_id)
    column, unit = set_metrics.metric_for(exercise.tracking_type if exercise else None)
    results = (
        db.query(
            models.Workout.start_time,
            models.ExerciseSet.value,
            models.ExerciseSet.measurement,
            models.ExerciseSet.set_number,
            models.ExerciseSet.reps,
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.duration_s,
            models.ExerciseSet.distance_m,
        )
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.Workout.user_id == user_id, models.Workout.start_time <= clock.utcnow())
        .filter(models.ExerciseSet.exercise_id == exercise_id)
        .order_by(desc(models.Workout.start_time))
        .all()
    )
    return [
        {
            "date": r.start_time,
            "value": r.value,
            "measurement": r.measurement,
            "set_number": r.set_number,
            "reps": r.reps,
            "weight_kg": r.weight_kg,
            "duration_s": r.duration_s,
            "distance_m": r.distance_m,
            "metric": column,
            "unit": unit,
        }
        for r in results
    ]
