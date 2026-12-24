"""Pending exercises: the unknown names a Calendar sync met (catalog spec 2.3, decision 9).

A sync never creates an active exercise. A line whose exercise is unknown is attached to a
``pending`` custom exercise instead, so its sets are kept and the next write-back still prints
the line. The same text from any user resolves to the same row (it has name rows like any
exercise). Root approves a pending exercise (it becomes an active custom one) or merges it into a
library exercise with ``merge``, which keeps the raw text as an alias.
"""
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from .models import KIND_NAME, ExerciseName
from .names import normalize

PENDING = "pending"
ACTIVE = "active"


def not_pending():
    """SQL condition: the exercise is listed in pickers (rows from before the column have no status)."""
    return or_(models.Exercise.status.is_(None), models.Exercise.status != PENDING)


def get_or_create_pending(db: Session, raw_name: str, muscle_id: str) -> models.Exercise:
    """The pending exercise for ``raw_name`` under ``muscle_id``, created on first sight.

    Only call it for a name the resolver says is unknown. The caller commits.
    """
    name = " ".join(raw_name.split())
    existing = db.query(models.Exercise).filter(models.Exercise.name == name).first()
    if existing is not None:
        return existing
    try:
        with db.begin_nested():
            exercise = models.Exercise(name=name, muscle_id=muscle_id, status=PENDING, source="custom")
            db.add(exercise)
            db.flush()
            db.add(ExerciseName(exercise_id=exercise.id, locale="en", name=name, normalized=normalize(name), kind=KIND_NAME))
            db.flush()
    except IntegrityError:  # another request created it first
        return db.query(models.Exercise).filter(models.Exercise.name == name).one()
    return exercise


def approve(db: Session, exercise: models.Exercise) -> bool:
    """Make a pending exercise an active custom one. ``False`` when it was not pending. No commit."""
    if exercise.status != PENDING:
        return False
    exercise.status = ACTIVE
    exercise.source = "custom"
    return True
