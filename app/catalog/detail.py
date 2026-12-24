"""Read model of one exercise for its detail screen (catalog spec 2.4, Phase 6a)."""
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from app import models
from .models import ExerciseInstruction, ExerciseMuscle
from .names import DEFAULT_LOCALE, display_name, display_names

INFO_FIELDS = ("level", "equipment", "mechanic", "force", "category")


@dataclass(frozen=True)
class MuscleRole:
    slug: Optional[str]
    display_name: str
    role: str  # 'primary' | 'secondary'


@dataclass(frozen=True)
class ExerciseDetail:
    id: str
    slug: Optional[str]
    name: str
    display_name: str
    status: str
    tracking_type: str
    muscles: list[MuscleRole] = field(default_factory=list)
    info: dict[str, Optional[str]] = field(default_factory=dict)
    instructions: list[str] = field(default_factory=list)
    instructions_locale: Optional[str] = None


def _muscles(db: Session, exercise: models.Exercise, locale: str) -> list[MuscleRole]:
    """All muscles with their role, primary first; falls back to ``muscle_id`` as the only primary."""
    roles = {
        row.muscle_id: row.role
        for row in db.query(ExerciseMuscle).filter(ExerciseMuscle.exercise_id == exercise.id)
    }
    if not roles:
        roles = {exercise.muscle_id: "primary"}
    found = db.query(models.Muscle).filter(models.Muscle.id.in_(list(roles))).all()
    names = display_names(db, found, locale)
    rows = [MuscleRole(m.slug, names[m.id], roles[m.id]) for m in found]
    # the exercise's own muscle first, then the other primaries, then the secondaries
    rank = {"primary": 0, "secondary": 1}
    main = next((m.slug for m in found if m.id == exercise.muscle_id), None)
    return sorted(rows, key=lambda r: (rank.get(r.role, 2), r.slug != main, r.slug or ""))


def _instructions(db: Session, exercise_id: str, locale: str) -> tuple[list[str], Optional[str]]:
    """Steps (one per line) in ``locale``, else in ``en``; ``([], None)`` when there are none."""
    for code in dict.fromkeys((locale, DEFAULT_LOCALE)):
        row = db.get(ExerciseInstruction, (exercise_id, code))
        if row is not None:
            steps = [line.strip() for line in row.steps.splitlines() if line.strip()]
            if steps:
                return steps, code
    return [], None


def get_exercise_detail(db: Session, exercise_id: str, locale: str) -> Optional[ExerciseDetail]:
    """The detail of one exercise, or ``None`` when it does not exist.

    Visibility (``pending`` exercises are for root only) is the caller's rule: read ``status``.
    """
    exercise = db.get(models.Exercise, exercise_id)
    if exercise is None:
        return None
    steps, steps_locale = _instructions(db, exercise.id, locale)
    return ExerciseDetail(
        id=exercise.id,
        slug=exercise.slug,
        name=exercise.name,
        display_name=display_name(db, exercise, locale),
        status=exercise.status or "active",
        tracking_type=exercise.tracking_type or "weight_reps",
        muscles=_muscles(db, exercise, locale),
        info={name: getattr(exercise, name) for name in INFO_FIELDS},
        instructions=steps,
        instructions_locale=steps_locale,
    )
