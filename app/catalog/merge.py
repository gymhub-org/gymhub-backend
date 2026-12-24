"""Merge duplicate exercises into one without losing history or the old spellings.

The sets of every merged exercise move to the target, every name the old exercises answered to
(display names, aliases, their stored legacy name) stays on the target as an alias, and the old
rows are deleted. A Calendar event still written with an old name therefore resolves to the
target instead of recreating the deleted exercise.
"""
from dataclasses import dataclass, field
from typing import List, Sequence

from sqlalchemy.orm import Session

from .. import models
from .models import KIND_ALIAS, ExerciseName
from .names import DEFAULT_LOCALE, normalize


@dataclass
class MergeReport:
    merged: int = 0
    sets_moved: int = 0
    workout_ids: List[str] = field(default_factory=list)
    aliases_added: int = 0
    set_ids: List[str] = field(default_factory=list)  # every set that moved, sorted


def merge(db: Session, from_ids: Sequence[str], into_id: str) -> MergeReport:
    """Merge the exercises ``from_ids`` into ``into_id``. Does not commit.

    Raises ``ValueError`` (nothing is changed) when the list is empty, an id does not exist, or an
    exercise belongs to another muscle than the target: a cross-muscle merge would hide distinct
    exercises. The target itself in ``from_ids`` is ignored.
    """
    target = db.get(models.Exercise, into_id)
    if target is None:
        raise ValueError(f"unknown exercise: {into_id}")
    ids = list(dict.fromkeys(i for i in from_ids if i != into_id))
    if not from_ids:
        raise ValueError("nothing to merge")
    sources = {e.id: e for e in db.query(models.Exercise).filter(models.Exercise.id.in_(ids))} if ids else {}
    missing = [i for i in ids if i not in sources]
    if missing:
        raise ValueError(f"unknown exercise: {missing[0]}")
    foreign = [e.name for e in sources.values() if e.muscle_id != target.muscle_id]
    if foreign:
        raise ValueError(f"exercises of another muscle cannot be merged: {', '.join(foreign)}")

    report = MergeReport()
    taken = {(n.locale, n.normalized) for n in db.query(ExerciseName).filter(ExerciseName.exercise_id == target.id)}
    workouts, moved = set(), set()
    for old_id in ids:
        old = sources[old_id]
        spellings = [(n.locale, n.name) for n in db.query(ExerciseName).filter(ExerciseName.exercise_id == old.id)]
        spellings.append((DEFAULT_LOCALE, old.name))
        for locale, name in spellings:
            key = (locale, normalize(name))
            if not key[1] or key in taken:
                continue
            taken.add(key)
            db.add(ExerciseName(exercise_id=target.id, locale=locale, name=name, normalized=key[1], kind=KIND_ALIAS))
            report.aliases_added += 1
        for row in db.query(models.ExerciseSet).filter(models.ExerciseSet.exercise_id == old.id):
            row.exercise_id = target.id
            workouts.add(row.workout_id)
            moved.add(row.id)
            report.sets_moved += 1
        report.merged += 1
    db.flush()
    for old_id in ids:
        db.expire(sources[old_id])  # its sets were repointed: do not cascade-delete them
        db.delete(sources[old_id])
    _renumber(db, target.id, workouts, moved)
    db.flush()
    report.workout_ids = sorted(workouts)
    report.set_ids = sorted(moved)
    return report


def _renumber(db: Session, exercise_id: str, workout_ids, moved) -> None:
    """Number the target's sets 1..n again in the workouts that now hold moved sets. The target's own
    sets come first, then the moved ones, each group in its old order."""
    for workout_id in workout_ids:
        rows = (
            db.query(models.ExerciseSet)
            .filter(models.ExerciseSet.workout_id == workout_id, models.ExerciseSet.exercise_id == exercise_id)
            .all()
        )
        if any(r.set_number is None for r in rows):
            continue
        rows.sort(key=lambda r: (r.id in moved, r.set_number))
        for number, row in enumerate(rows, start=1):
            row.set_number = number
