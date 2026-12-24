import re
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from .. import auth, catalog, database, models, schemas, set_metrics
from ..locale import request_locale

# Upper bound for every `days` window (10 years). Larger values overflow `timedelta`.
MAX_DAYS = 3650

router = APIRouter(prefix="/analytics", tags=["analytics"])

def _parse_exercise_value(value_str: str) -> float:
    """Return the single numeric weight stored in an ExerciseSet value.

    Each set stores one weight, so the only normalization required is the
    Spanish decimal comma. Non-numeric values (e.g. 'bodyweight') yield 0.0.
    """
    m = re.match(r"\s*(\d+\.?\d*)", value_str.replace(",", "."))
    return float(m.group(1)) if m else 0.0


@router.get("/weight-progress", response_model=List[schemas.WeightProgressPoint])
async def get_weight_progress(
    exercise_id: str = Query(..., description="ID of the exercise to track progress for"),
    days: int = Query(30, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Time series of the best value per day for an exercise, in its tracking type's unit."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    now = datetime.utcnow()

    exercise = db.get(models.Exercise, exercise_id)
    column, unit = set_metrics.metric_for(exercise.tracking_type if exercise else None)

    results = (
        db.query(models.Workout.start_time, getattr(models.ExerciseSet, column))
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.Workout.user_id == current_user.id)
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


@router.get("/frequency", response_model=List[schemas.ExerciseFrequency])
async def get_exercise_frequency(
    muscle_id: Optional[str] = Query(
        None, description="Optional ID of the muscle to filter frequency by"
    ),
    days: int = Query(730, ge=1, le=MAX_DAYS, description="Number of past days to consider"),
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Frequency of exercises performed within a date range, optionally by muscle."""
    start_date = datetime.utcnow() - timedelta(days=days)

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
        .filter(models.Workout.user_id == current_user.id)
        .filter(models.Workout.start_time >= start_date)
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


@router.get("/max-lifts", response_model=List[schemas.MaxLift])
async def get_max_lifts(
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Maximum lift recorded for each exercise by the current user.

    Returns the max from the last 60 days; if no records exist in that window,
    falls back to the all-time max.
    """
    now = datetime.utcnow()
    sixty_days_ago = now - timedelta(days=60)

    results = (
        db.query(
            models.Exercise.id,
            models.Exercise.name,
            models.Exercise.tracking_type,
            models.Muscle.name.label("muscle_name"),
            models.Muscle.id.label("muscle_id"),
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.reps,
            models.ExerciseSet.duration_s,
            models.Workout.start_time,
        )
        .join(models.ExerciseSet, models.Exercise.id == models.ExerciseSet.exercise_id)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(models.Workout.user_id == current_user.id)
        .filter(models.Workout.start_time <= now)
        .all()
    )

    recent_max: dict = {}
    all_time_max: dict = {}

    for ex_id, ex_name, tracking_type, m_name, mu_id, weight_kg, reps, duration_s, start_time in results:
        column, unit = set_metrics.metric_for(tracking_type)
        current_max = {"weight_kg": weight_kg, "reps": reps, "duration_s": duration_s}[column]
        if not current_max:
            continue
        current_max = float(current_max)

        # Track all-time max
        if ex_id not in all_time_max or current_max > all_time_max[ex_id]["max_value"]:
            all_time_max[ex_id] = {
                "exercise_id": ex_id,
                "exercise_name": ex_name,
                "muscle_name": m_name,
                "muscle_id": mu_id,
                "max_value": current_max,
                "measurement": unit,
                "metric": column,
                "date": start_time,
            }

        # Track recent (last 60 days) max
        if start_time >= sixty_days_ago:
            if ex_id not in recent_max or current_max > recent_max[ex_id]["max_value"]:
                recent_max[ex_id] = {
                    "exercise_id": ex_id,
                    "exercise_name": ex_name,
                    "muscle_name": m_name,
                    "muscle_id": mu_id,
                    "max_value": current_max,
                    "measurement": unit,
                    "metric": column,
                    "date": start_time,
                }

    # Prefer recent max; fallback to all-time if no recent records
    max_lifts = {**all_time_max, **recent_max}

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
            models.FitbitData.duration_ms,
        )
        .outerjoin(models.FitbitData, models.FitbitData.workout_id == models.Workout.id)
        .filter(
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
    period_sets = (
        db.query(models.ExerciseSet.exercise_id, models.ExerciseSet.value)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= period_start,
            models.Workout.start_time < period_end,
            models.ExerciseSet.value != "",
        )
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
        .all()
    )
    pre_max: dict = {}
    for ex_id, val in pre_sets:
        v = _parse_exercise_value(val)
        if v > 0:
            pre_max[ex_id] = max(pre_max.get(ex_id, 0.0), v)
    period_max: dict = {}
    for ex_id, val in period_sets:
        v = _parse_exercise_value(val)
        if v > 0:
            period_max[ex_id] = max(period_max.get(ex_id, 0.0), v)
    return sum(1 for ex_id, mv in period_max.items() if mv > pre_max.get(ex_id, 0.0))


def _iso_weeks_in_range(start: datetime, end: datetime) -> List[str]:
    weeks = []
    current = start.date()
    current -= timedelta(days=current.weekday())
    end_date = end.date()
    while current <= end_date:
        weeks.append(current.strftime("%G-W%V"))
        current += timedelta(weeks=1)
    return weeks


@router.get("/summary", response_model=schemas.AnalyticsSummary)
async def get_analytics_summary(
    days: int = Query(30, ge=1, le=MAX_DAYS, description="Number of past days for the current period"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """KPI summary with current and previous period values for trend comparison."""
    now = datetime.utcnow()
    cutoff = now - timedelta(days=days)

    curr_count = _compute_workout_count(db, current_user.id, cutoff, now)
    curr = set_metrics.totals(_set_rows(db, current_user.id, cutoff, now))
    curr_duration = _compute_avg_duration(db, current_user.id, cutoff, now)
    curr_prs = _compute_prs(db, current_user.id, cutoff, now)

    if days >= 365:
        prev_count, prev_duration, prev_prs = 0, None, 0
        prev = set_metrics.totals([])
    else:
        prev_cutoff = cutoff - timedelta(days=days)
        prev_count = _compute_workout_count(db, current_user.id, prev_cutoff, cutoff)
        prev = set_metrics.totals(_set_rows(db, current_user.id, prev_cutoff, cutoff))
        prev_duration = _compute_avg_duration(db, current_user.id, prev_cutoff, cutoff)
        prev_prs = _compute_prs(db, current_user.id, prev_cutoff, cutoff)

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


@router.get("/workout-frequency", response_model=List[schemas.WorkoutFrequencyPoint])
async def get_workout_frequency(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Workout count per ISO week, with zero-filled gaps."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    rows = (
        db.query(models.Workout.start_time)
        .filter(
            models.Workout.user_id == current_user.id,
            models.Workout.start_time >= cutoff,
        )
        .order_by(models.Workout.start_time)
        .all()
    )
    counts: dict = {}
    for (start_time,) in rows:
        week_key = start_time.strftime("%G-W%V")
        counts[week_key] = counts.get(week_key, 0) + 1

    all_weeks = _iso_weeks_in_range(cutoff, datetime.utcnow())
    return [{"week": w, "count": counts.get(w, 0)} for w in all_weeks]


@router.get("/volume-trend", response_model=List[schemas.VolumeTrendPoint])
async def get_volume_trend(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Total exercise volume (kg) per session date, sorted chronologically.

    Weighted sets with repetitions contribute reps x weight (``volume_kind`` "load");
    a date with only legacy rows keeps the historical estimate ("legacy").
    """
    cutoff = datetime.utcnow() - timedelta(days=days)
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
        .filter(models.Workout.user_id == current_user.id, models.Workout.start_time >= cutoff)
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


@router.get("/muscle-balance", response_model=List[schemas.MuscleBalancePoint])
async def get_muscle_balance(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Volume (kg) and completed sets per strength muscle per ISO week.

    Cardio muscles are left out: their work is time and distance, not strength load.
    """
    cutoff = datetime.utcnow() - timedelta(days=days)
    rows = (
        db.query(
            models.Workout.start_time,
            models.Muscle.name,
            models.Muscle.id,
            models.ExerciseSet.is_completed,
            models.ExerciseSet.reps,
            models.ExerciseSet.weight_kg,
            models.ExerciseSet.duration_s,
        )
        .join(models.ExerciseSet, models.Workout.id == models.ExerciseSet.workout_id)
        .join(models.Exercise, models.ExerciseSet.exercise_id == models.Exercise.id)
        .join(models.Muscle, models.Exercise.muscle_id == models.Muscle.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.Workout.start_time >= cutoff,
            models.Muscle.kind != "cardio",
        )
        .all()
    )
    volume_map: dict = {}
    sets_map: dict = {}
    muscle_ids: dict = {}
    for start_time, muscle_name, muscle_id, done, reps, weight, duration in rows:
        muscle_ids[muscle_name] = muscle_id
        key = (start_time.strftime("%G-W%V"), muscle_name)
        row = set_metrics.SetRow(key, bool(done), reps, weight, duration)
        kind = set_metrics.classify(row)
        if kind == "legacy" and weight > 0:
            volume_map[key] = volume_map.get(key, 0.0) + weight
        elif kind == "load" and done:
            volume_map[key] = volume_map.get(key, 0.0) + reps * weight
        if done:
            sets_map[key] = sets_map.get(key, 0) + 1
    keys = sorted(set(volume_map) | set(sets_map))
    names = catalog.display_names_by_id(db, locale, muscle_ids=muscle_ids.values())
    return [
        {"week": week, "muscle": muscle, "volume": round(volume_map.get((week, muscle), 0.0), 1),
         "sets": sets_map.get((week, muscle), 0), "muscle_display_name": names[muscle_ids[muscle]]}
        for week, muscle in keys
    ]


@router.get("/session-durations", response_model=List[schemas.SessionDuration])
async def get_session_durations(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Duration (minutes) per workout session — for histogram."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    rows = (
        db.query(
            models.Workout.start_time,
            models.Workout.end_time,
            models.FitbitData.duration_ms,
        )
        .outerjoin(models.FitbitData, models.FitbitData.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == current_user.id,
            models.Workout.start_time >= cutoff,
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


@router.get("/exercise-history/{exercise_id}", response_model=List[dict])
async def get_exercise_history(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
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
        .filter(models.Workout.user_id == current_user.id)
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
