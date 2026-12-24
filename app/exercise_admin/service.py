"""Catalog administration queries and writes behind the exercises router (root tools and the library lists)."""
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import catalog, models, schemas


def list_unique_exercises(db: Session, include_pending: bool, locale: str) -> list[dict]:
    """Every exercise with its set usage count; ``pending`` ones (raw Calendar text) only when ``include_pending``."""
    rows = (
        db.query(
            models.Exercise,
            func.count(models.ExerciseSet.id).label("usage_count"),
        )
        .outerjoin(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .group_by(models.Exercise.id)
    )
    if not include_pending:
        rows = rows.filter(catalog.not_pending())  # other users' raw Calendar text is root's to see
    rows = rows.all()
    names = catalog.display_names_by_id(
        db, locale, exercise_ids=[ex.id for ex, _ in rows], muscle_ids=[ex.muscle_id for ex, _ in rows]
    )
    return [
        {
            "id": ex.id,
            "name": ex.name,
            "display_name": names[ex.id],
            "muscle_id": ex.muscle_id,
            "muscle_name": ex.muscle.name if ex.muscle else "Desconocido",
            "muscle_display_name": names.get(ex.muscle_id, "Desconocido"),
            "usage_count": count,
        }
        for ex, count in rows
    ]


def list_pending(db: Session) -> list[schemas.PendingExercise]:
    """The unknown exercise names Calendar syncs met, with how many sets and users use each."""
    rows = (
        db.query(
            models.Exercise,
            func.count(models.ExerciseSet.id),
            func.count(func.distinct(models.Workout.user_id)),
        )
        .outerjoin(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .outerjoin(models.Workout, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.Exercise.status == "pending")
        .group_by(models.Exercise.id)
        .order_by(models.Exercise.name)
        .all()
    )
    return [
        schemas.PendingExercise(
            id=ex.id, name=ex.name, muscle_id=ex.muscle_id,
            muscle_name=ex.muscle.name if ex.muscle else None, sets=sets, users=users,
        )
        for ex, sets, users in rows
    ]


def delete_unused_exercises(db: Session, dry_run: bool = True) -> dict:
    """Delete the ``pending`` exercises that no set uses; returns what it would delete (or deleted).

    Only exercises that Calendar syncs created from unknown text and nobody approved (``status =
    'pending'``) with no sets are ever deleted. An exercise with no sets that is anything else (a
    library entry, a legacy or custom exercise, an approved one) is part of the catalog: it has names,
    instructions and muscle rows that took an import to build, and "no sets yet" says nothing about it.
    A dry run (the default) writes nothing.
    """
    used_ids = db.query(models.ExerciseSet.exercise_id).distinct()
    unused = (
        db.query(models.Exercise)
        .filter(models.Exercise.status == "pending", ~models.Exercise.id.in_(used_ids))
        .order_by(models.Exercise.name, models.Exercise.id)
        .all()
    )
    found = [{"id": ex.id, "name": ex.name} for ex in unused]
    if not dry_run:
        for ex in unused:
            db.delete(ex)
        db.commit()
    return {"dry_run": dry_run, "deleted": 0 if dry_run else len(found), "count": len(found), "exercises": found}


def reset_all(db: Session, user: models.User) -> None:
    """Wipe the catalog (and every set that uses it) plus ``user``'s own workouts; other users keep
    their workouts but lose their sets. Resets ``user``'s Calendar sync token and calendar. Commits."""
    user_workout_ids = db.query(models.Workout.id).filter(models.Workout.user_id == user.id).subquery()
    # Every exercise is about to be deleted with a bulk statement that bypasses the ORM
    # cascade, so remove ALL sets (any user's) explicitly. Otherwise other users keep
    # orphan sets pointing at deleted exercises on databases that do not enforce FKs.
    db.query(models.ExerciseSet).delete(synchronize_session=False)
    db.query(models.HealthData).filter(models.HealthData.workout_id.in_(user_workout_ids)).delete(
        synchronize_session=False
    )
    db.query(models.Workout).filter(models.Workout.user_id == user.id).delete(synchronize_session=False)
    # Mirror the FK `ON DELETE SET NULL` of exercise requests for the same reason.
    db.query(models.ExerciseRequest).update({"muscle_id": None, "exercise_id": None}, synchronize_session=False)
    db.query(models.Exercise).delete(synchronize_session=False)
    db.query(models.Muscle).delete(synchronize_session=False)
    user_tokens = db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    if user_tokens:
        user_tokens.google_calendar_sync_token = None
        user_tokens.selected_calendar_id = None
    db.commit()


def standardize(db: Session, standard_name: str, exercise_ids: list[str], muscle_id: str) -> catalog.MergeReport:
    """Merge ``exercise_ids`` into the exercise called ``standard_name`` of ``muscle_id`` (created when missing) and commit.

    A thin wrapper over the catalog merge: it moves the sets, keeps every old name as an alias (so a
    Calendar event still written with an old name maps to the standard exercise) and deletes the old
    rows. Raises ``ValueError`` after a rollback when the merge is refused; nothing is changed then.
    """
    try:
        standard_ex: Optional[models.Exercise] = (
            db.query(models.Exercise)
            .filter(models.Exercise.name == standard_name, models.Exercise.muscle_id == muscle_id)
            .first()
        )
        if not standard_ex:
            first = db.get(models.Exercise, exercise_ids[0])
            standard_ex = models.Exercise(name=standard_name, muscle_id=muscle_id)
            if first is not None and first.tracking_type:
                standard_ex.tracking_type = first.tracking_type
            db.add(standard_ex)
            db.flush()
        report = catalog.merge(db, exercise_ids, standard_ex.id)
    except ValueError:
        db.rollback()
        raise
    db.commit()
    return report
