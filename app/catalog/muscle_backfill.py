"""Add the muscle rows that the library entries now have for the groups added after the first import.

The first import skipped forearms, adductors and abductors, so the exercises it imported lack those
``exercise_muscles`` rows. This pass adds them, for already-imported library exercises only: it never
creates, renames or deletes an exercise and never changes an existing row. Dry run by default
(everything is computed and rolled back); running it again changes nothing.
"""
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from .. import models
from .library import CatalogSource
from .importer import PRIMARY, SECONDARY
from .models import ExerciseMuscle

# The groups this pass is about, by slug.
NEW_GROUPS = ("forearms", "adductors", "abductors")


@dataclass
class BackfillReport:
    source: str
    dry_run: bool
    scanned: int = 0  # library entries that have an imported exercise
    not_imported: int = 0  # library entries with one of the new groups and no imported exercise (left alone)
    rows_added: dict[str, int] = field(default_factory=dict)  # slug -> rows added
    missing_muscles: list[str] = field(default_factory=list)  # new groups absent from the database

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run(db: Session, source: CatalogSource, *, dry_run: bool = True) -> BackfillReport:
    """Add the missing rows of the new groups for the exercises already imported from ``source``."""
    report = BackfillReport(source=source.name, dry_run=dry_run)
    try:
        muscles = {m.slug: m for m in db.query(models.Muscle) if m.slug in NEW_GROUPS}
        report.missing_muscles = [slug for slug in NEW_GROUPS if slug not in muscles]
        exercises = {
            e.source_id: e for e in db.query(models.Exercise).filter_by(source=source.name) if e.source_id
        }
        have = {(r.exercise_id, r.muscle_id) for r in db.query(ExerciseMuscle)}
        for entry in sorted(source.entries(), key=lambda e: e.source_id):
            wanted = [(s, PRIMARY) for s in entry.primary_muscles if s in NEW_GROUPS]
            wanted += [(s, SECONDARY) for s in entry.secondary_muscles if s in NEW_GROUPS]
            if not wanted:
                continue
            exercise = exercises.get(entry.source_id)
            if exercise is None:
                report.not_imported += 1
                continue
            report.scanned += 1
            for slug, role in wanted:
                muscle = muscles.get(slug)
                if muscle is None or (exercise.id, muscle.id) in have:
                    continue
                db.add(ExerciseMuscle(exercise_id=exercise.id, muscle_id=muscle.id, role=role))
                have.add((exercise.id, muscle.id))
                report.rows_added[slug] = report.rows_added.get(slug, 0) + 1
        db.flush()
        db.commit() if not dry_run else db.rollback()
    except Exception:  # deliberate: rollback, then re-raise: any error must leave the session clean
        db.rollback()
        raise
    return report
