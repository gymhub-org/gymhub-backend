from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from .. import auth, database, models, schemas
from ..analytics import build_summary, charts
from ..locale import request_locale

# Upper bound for every `days` window (10 years). Larger values overflow `timedelta`.
MAX_DAYS = 3650

router = APIRouter(prefix="/analytics", tags=["analytics"])

@router.get("/weight-progress", response_model=List[schemas.WeightProgressPoint])
def get_weight_progress(
    exercise_id: str = Query(..., description="ID of the exercise to track progress for"),
    days: int = Query(30, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Time series of the best value per day for an exercise, in its tracking type's unit."""
    return charts.weight_progress(db, current_user.id, exercise_id, days)


@router.get("/frequency", response_model=List[schemas.ExerciseFrequency])
def get_exercise_frequency(
    muscle_id: Optional[str] = Query(
        None, description="Optional ID of the muscle to filter frequency by"
    ),
    days: int = Query(730, ge=1, le=MAX_DAYS, description="Number of past days to consider"),
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Frequency of exercises performed within a date range, optionally by muscle."""
    return charts.exercise_frequency(db, current_user.id, muscle_id, days, locale)


@router.get("/max-lifts", response_model=List[schemas.MaxLift])
def get_max_lifts(
    days: Optional[int] = Query(
        None, ge=1, le=MAX_DAYS, description="Only list exercises trained in the last N days"
    ),
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Maximum lift recorded for each exercise by the current user.

    Returns the max from the last 60 days; if no records exist in that window,
    falls back to the all-time max. With ``days``, only exercises trained in that window are returned,
    each with its max inside it.
    """
    return charts.max_lifts(db, current_user.id, locale, days)


@router.get("/summary", response_model=schemas.AnalyticsSummary)
def get_analytics_summary(
    days: int = Query(30, ge=1, le=MAX_DAYS, description="Number of past days for the current period"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """KPI summary with current and previous period values for trend comparison."""
    return build_summary(db, current_user.id, days)


@router.get("/workout-frequency", response_model=List[schemas.WorkoutFrequencyPoint])
def get_workout_frequency(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Workout count per ISO week, with zero-filled gaps."""
    return charts.workout_frequency(db, current_user.id, days)


@router.get("/volume-trend", response_model=List[schemas.VolumeTrendPoint])
def get_volume_trend(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Total exercise volume (kg) per session date, sorted chronologically.

    Weighted sets with repetitions contribute reps x weight (``volume_kind`` "load");
    a date with only legacy rows keeps the historical estimate ("legacy").
    """
    return charts.volume_trend(db, current_user.id, days)


@router.get("/muscle-balance", response_model=List[schemas.MuscleBalancePoint])
def get_muscle_balance(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db),
):
    """Volume (kg) and completed sets per strength muscle per ISO week.

    Cardio muscles are left out: their work is time and distance, not strength load.
    """
    return charts.muscle_balance(db, current_user.id, days, locale)


@router.get("/session-durations", response_model=List[schemas.SessionDuration])
def get_session_durations(
    days: int = Query(90, ge=1, le=MAX_DAYS, description="Number of past days to include"),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Duration (minutes) per workout session — for histogram."""
    return charts.session_durations(db, current_user.id, days)


@router.get("/exercise-history/{exercise_id}", response_model=List[dict])
def get_exercise_history(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Historical sets for a specific exercise, with the set-model fields and charted metric."""
    return charts.exercise_history(db, current_user.id, exercise_id)
