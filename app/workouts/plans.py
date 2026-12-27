"""Turn a plan proposed in the chat into planned workouts, once per card.

A plan is only a set of future workouts: there is no plan entity. ``plan_applications`` remembers which
workouts a card made, so repeating the request returns them instead of creating more.
"""
from typing import List, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models, schemas
from .service import WorkoutRequestError, build_set_rows, list_workouts


def _rows_of(db: Session, plan: schemas.PlanCreate) -> List[List[dict]]:
    """Validated set rows of every workout; 422 naming the workout and set, before anything is written."""
    rows = []
    for number, workout in enumerate(plan.workouts, 1):
        for index, item in enumerate(workout.exercise_sets, 1):
            try:
                if item.is_completed:
                    raise WorkoutRequestError(422, f"Set {index}: a planned set cannot be completed")
                if db.get(models.Exercise, item.exercise_id) is None:
                    raise WorkoutRequestError(422, f"Set {index}: exercise not found")
            except WorkoutRequestError as error:
                raise WorkoutRequestError(422, f"Workout {number}: {error.detail}")
        try:
            rows.append(build_set_rows(db, workout.exercise_sets))
        except WorkoutRequestError as error:
            raise WorkoutRequestError(422, f"Workout {number}: {error.detail}")
    return rows


def _stored(db: Session, user_id: str, card_id: str):
    return db.get(models.PlanApplication, (user_id, card_id))


def _workouts(db: Session, user_id: str, ids: List[str]) -> List[models.Workout]:
    """The workouts of ``ids`` that still exist, in that order."""
    found = {w.id: w for w in list_workouts(db, user_id) if w.id in set(ids)}
    return [found[i] for i in ids if i in found]


def apply_plan(db: Session, user_id: str, plan: schemas.PlanCreate) -> Tuple[List[models.Workout], bool]:
    """``(workouts, replayed)`` of the card: everything is created in one transaction, or nothing."""
    card_id = str(plan.card_id)
    stored = _stored(db, user_id, card_id)
    if stored:
        return _workouts(db, user_id, stored.workout_ids), True
    rows = _rows_of(db, plan)
    created = []
    try:
        for data, set_rows in zip(plan.workouts, rows):
            workout = models.Workout(
                user_id=user_id, start_time=data.start_time, end_time=data.end_time, title=data.title,
                notes=data.notes,
            )
            db.add(workout)
            db.flush()
            for row in set_rows:
                db.add(models.ExerciseSet(workout_id=workout.id, **row))
            created.append(workout)
        db.add(models.PlanApplication(user_id=user_id, card_id=card_id, workout_ids=[w.id for w in created]))
        db.commit()
    except IntegrityError:
        db.rollback()
        stored = _stored(db, user_id, card_id)  # the same card was applied at the same time
        if not stored:
            raise
        return _workouts(db, user_id, stored.workout_ids), True
    return created, False


def applied_states(db: Session, user_id: str, card_ids: List[str]) -> dict:
    """``{card_id: state}`` of the cards the user has applied, in one query."""
    if not card_ids:
        return {}
    rows = (
        db.query(models.PlanApplication)
        .filter(models.PlanApplication.user_id == user_id, models.PlanApplication.card_id.in_(card_ids))
        .all()
    )
    return {
        row.card_id: {"applied": True, "workout_ids": row.workout_ids, "applied_at": row.created_at.isoformat() + "Z"}
        for row in rows
    }
