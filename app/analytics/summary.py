"""The KPI summary of ``GET /analytics/summary``: current period against the one before."""
import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import clock
from .. import models, set_metrics
from .content import has_content

def parse_exercise_value(value_str: str) -> float:
    """Return the single numeric weight stored in an ExerciseSet value.

    Each set stores one weight, so the only normalization required is the
    Spanish decimal comma. Non-numeric values (e.g. 'bodyweight') yield 0.0.
    """
    m = re.match(r"\s*(\d+\.?\d*)", value_str.replace(",", "."))
    return float(m.group(1)) if m else 0.0


def _compute_workout_count(
    db: Session, user_id: str, period_start: datetime, period_end: datetime
) -> int:
    return (
        db.query(func.count(models.Workout.id))
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= period_start,
            models.Workout.start_time < period_end,
        )
        .scalar()
        or 0
    )


def _set_rows(db: Session, user_id: str, period_start: datetime, period_end: datetime):
    """Set rows of the user's workouts in [period_start, period_end) as metric inputs."""
    rows = (
        db.query(
            models.ExerciseSet.workout_id,
            models.ExerciseSet.exercise_id,
            models.ExerciseSet.is_completed,
            models.ExerciseSet.reps,
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.duration_s,
            models.Muscle.kind,
        )
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .join(models.Exercise, models.ExerciseSet.exercise_id == models.Exercise.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= period_start,
            models.Workout.start_time < period_end,
        )
        .all()
    )
    return [
        set_metrics.SetRow((wid, eid), bool(done), reps, weight, duration, kind == "cardio")
        for wid, eid, done, reps, weight, duration, kind in rows
    ]


def _compute_avg_duration(
    db: Session, user_id: str, period_start: datetime, period_end: datetime
) -> Optional[float]:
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
            models.Workout.start_time >= period_start,
            models.Workout.start_time < period_end,
        )
        .all()
    )
    durations = []
    for start_time, end_time, health_ms in rows:
        if health_ms and health_ms > 0:
            durations.append(health_ms / 60000)
        elif end_time and end_time > start_time:
            durations.append((end_time - start_time).total_seconds() / 60)
    return round(sum(durations) / len(durations), 1) if durations else None


def _compute_prs(
    db: Session, user_id: str, period_start: datetime, period_end: datetime
) -> int:
    # DISTINCT (exercise, value) pairs: the maximum only needs each value once, and a lifter repeats the
    # same few weights, so the database returns far fewer rows than the whole set history.
    period_sets = (
        db.query(models.ExerciseSet.exercise_id, models.ExerciseSet.value)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= period_start,
            models.Workout.start_time < period_end,
            models.ExerciseSet.value != "",
        )
        .group_by(models.ExerciseSet.exercise_id, models.ExerciseSet.value)
        .all()
    )
    pre_sets = (
        db.query(models.ExerciseSet.exercise_id, models.ExerciseSet.value)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time < period_start,
            models.ExerciseSet.value != "",
        )
        .group_by(models.ExerciseSet.exercise_id, models.ExerciseSet.value)
        .all()
    )
    pre_max: dict = {}
    for ex_id, val in pre_sets:
        v = parse_exercise_value(val)
        if v > 0:
            pre_max[ex_id] = max(pre_max.get(ex_id, 0.0), v)
    period_max: dict = {}
    for ex_id, val in period_sets:
        v = parse_exercise_value(val)
        if v > 0:
            period_max[ex_id] = max(period_max.get(ex_id, 0.0), v)
    return sum(1 for ex_id, mv in period_max.items() if mv > pre_max.get(ex_id, 0.0))


def build_summary(db: Session, user_id: str, days: int, now: Optional[datetime] = None) -> dict:
    """KPI summary with current and previous period values for trend comparison.

    Windows of a year or more have no previous period (its values are zero/empty).
    """
    now = now or clock.utcnow()
    cutoff = now - timedelta(days=days)

    curr_count = _compute_workout_count(db, user_id, cutoff, now)
    curr = set_metrics.totals(_set_rows(db, user_id, cutoff, now))
    curr_duration = _compute_avg_duration(db, user_id, cutoff, now)
    curr_prs = _compute_prs(db, user_id, cutoff, now)

    if days >= 365:
        prev_count, prev_duration, prev_prs = 0, None, 0
        prev = set_metrics.totals([])
    else:
        prev_cutoff = cutoff - timedelta(days=days)
        prev_count = _compute_workout_count(db, user_id, prev_cutoff, cutoff)
        prev = set_metrics.totals(_set_rows(db, user_id, prev_cutoff, cutoff))
        prev_duration = _compute_avg_duration(db, user_id, prev_cutoff, cutoff)
        prev_prs = _compute_prs(db, user_id, prev_cutoff, cutoff)

    return {
        "workout_count": curr_count,
        "prev_workout_count": prev_count,
        "total_volume_kg": round(curr.volume_kg, 1),
        "prev_total_volume_kg": round(prev.volume_kg, 1),
        "avg_duration_min": curr_duration,
        "prev_avg_duration_min": prev_duration,
        "pr_count": curr_prs,
        "prev_pr_count": prev_prs,
        "total_sets": curr.sets,
        "prev_total_sets": prev.sets,
        "total_time_s": curr.time_s,
        "prev_total_time_s": prev.time_s,
        "total_reps": curr.reps,
        "prev_total_reps": prev.reps,
    }
