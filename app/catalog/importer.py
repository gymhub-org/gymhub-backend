"""Import an exercise library into the catalog (catalog spec, phase 4a).

Source-agnostic: it reads ``CatalogEntry`` objects from a ``CatalogSource`` and never touches the
network. For every entry:

* **link** an existing exercise when the normalized English name (or an alias in any locale)
  matches **and** its muscle is one of the entry's primary groups: the exercise keeps its name,
  muscle and tracking type and gains ``source`` / ``source_id``, the info codes, the instructions
  and its muscle rows. Never across muscle groups; ``pending`` exercises are left for root to merge.
* **create** the exercise when nothing matches (``tracking_type`` and info come from the entry).
* leave every other existing exercise alone: nothing is lost.

Possible duplicates (similar name, same muscle) are only listed. Every exercise ends with exactly one
``primary`` row in ``exercise_muscles`` for its ``muscle_id``. Idempotent: a second run changes nothing.
A dry run does all the work and rolls it back; the report is the same.
"""
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from typing import Any, Optional

from sqlalchemy.orm import Session

from .. import models
from .library import CatalogEntry, CatalogSource
from .models import KIND_ALIAS, KIND_NAME, ExerciseInstruction, ExerciseMuscle, ExerciseName
from .names import normalize

PRIMARY = "primary"
SECONDARY = "secondary"
EN = "en"
CARDIO_MUSCLE = "cardio"
SIMILARITY_THRESHOLD = 0.90
LOW_LINK_RATE = 0.60
_INFO = ("category", "level", "equipment", "mechanic", "force")


@dataclass
class ImportReport:
    source: str
    dry_run: bool
    entries: int = 0
    created: list[dict] = field(default_factory=list)
    linked: list[dict] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    possible_duplicates: list[dict] = field(default_factory=list)
    unmapped_muscles: dict[str, int] = field(default_factory=dict)
    unknown_values: list[dict] = field(default_factory=list)
    missing_muscles: list[str] = field(default_factory=list)
    muscle_rows_added: int = 0
    primary_rows_added: int = 0
    link_rate: Optional[float] = None
    low_link_rate: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _Index:
    """The catalog as it is when the import starts, kept up to date as the import adds to it."""

    def __init__(self, db: Session, source_name: str):
        self.exercises = {e.id: e for e in db.query(models.Exercise)}
        self.muscles = {m.slug: m for m in db.query(models.Muscle) if m.slug}
        self.by_source_id = {e.source_id: e for e in self.exercises.values() if e.source == source_name and e.source_id}
        self.names: dict[str, set[str]] = {}  # normalized -> exercise ids (any locale, name or alias)
        self.of_exercise: dict[str, set[str]] = {}  # exercise id -> normalized spellings
        for row in db.query(ExerciseName):
            self.add_name(row.exercise_id, row.normalized)
        self.by_name = {e.name: e for e in self.exercises.values()}
        # exercises that existed before this import: what a new entry can link to or duplicate
        self.existing = [e for e in self.exercises.values() if e.source != source_name]

    def add_name(self, exercise_id: str, normalized: str) -> None:
        self.names.setdefault(normalized, set()).add(exercise_id)
        self.of_exercise.setdefault(exercise_id, set()).add(normalized)


def _muscle_ids(entry: CatalogEntry, index: _Index, report: ImportReport) -> tuple[list[str], list[str]]:
    """``(primary ids, secondary ids)`` present in the database; absent muscles are reported."""
    primary_slugs = list(entry.primary_muscles)
    if entry.category == "cardio":  # cardio work is not strength volume: it lives under the cardio muscle
        primary_slugs.insert(0, CARDIO_MUSCLE)
    if entry.category == "cardio" and CARDIO_MUSCLE not in index.muscles:
        if CARDIO_MUSCLE not in report.missing_muscles:
            report.missing_muscles.append(CARDIO_MUSCLE)
        return [], []  # never filed under a strength muscle instead
    ids: list[list[str]] = []
    for slugs in (primary_slugs, entry.secondary_muscles):
        found = []
        for slug in slugs:
            muscle = index.muscles.get(slug)
            if muscle is None:
                if slug not in report.missing_muscles:
                    report.missing_muscles.append(slug)
            else:
                found.append(muscle.id)
        ids.append(found)
    return ids[0], ids[1]


def _set_info(exercise: models.Exercise, entry: CatalogEntry) -> bool:
    changed = False
    for name in _INFO:
        value = getattr(entry, name)
        if getattr(exercise, name) != value:
            setattr(exercise, name, value)
            changed = True
    return changed


def _ensure_en_name(db: Session, exercise: models.Exercise, entry: CatalogEntry, index: _Index) -> bool:
    normalized = normalize(entry.name)
    if normalized in index.of_exercise.get(exercise.id, set()):
        return False
    has_name = db.query(ExerciseName).filter_by(exercise_id=exercise.id, locale=EN, kind=KIND_NAME).first()
    db.add(ExerciseName(exercise_id=exercise.id, locale=EN, name=entry.name, normalized=normalized,
                        kind=KIND_ALIAS if has_name else KIND_NAME))
    index.add_name(exercise.id, normalized)
    return True


def _set_instructions(db: Session, exercise: models.Exercise, entry: CatalogEntry) -> bool:
    steps = "\n".join(" ".join(step.split()) for step in entry.instructions)
    row = db.get(ExerciseInstruction, (exercise.id, EN))
    if not steps:
        return False
    if row is None:
        db.add(ExerciseInstruction(exercise_id=exercise.id, locale=EN, steps=steps))
        return True
    if row.steps != steps:
        row.steps = steps
        return True
    return False


def _set_muscles(db: Session, exercise: models.Exercise, primary: list[str], secondary: list[str], report: ImportReport) -> bool:
    have = {r.muscle_id: r for r in db.query(ExerciseMuscle).filter_by(exercise_id=exercise.id)}
    added = False
    for role, ids in ((PRIMARY, primary), (SECONDARY, secondary)):
        for muscle_id in ids:
            if muscle_id not in have:
                have[muscle_id] = ExerciseMuscle(exercise_id=exercise.id, muscle_id=muscle_id, role=role)
                db.add(have[muscle_id])
                report.muscle_rows_added += 1
                added = True
    return added


def _apply(db: Session, exercise: models.Exercise, entry: CatalogEntry, primary: list[str], secondary: list[str],
           index: _Index, report: ImportReport, *, linked: bool) -> bool:
    """Fill what the library knows about ``exercise``; ``True`` when anything changed."""
    changed = _set_info(exercise, entry)
    if exercise.source_id != entry.source_id or exercise.status is None:
        exercise.source_id, exercise.status = entry.source_id, exercise.status or "active"
        changed = True
    if linked:
        changed |= _ensure_en_name(db, exercise, entry, index)
    changed |= _set_instructions(db, exercise, entry)
    changed |= _set_muscles(db, exercise, primary, secondary, report)
    return changed


def _link_candidates(entry: CatalogEntry, primary: list[str], index: _Index, source_name: str) -> list[models.Exercise]:
    found = (index.exercises[i] for i in index.names.get(normalize(entry.name), ()))
    return [
        e for e in found
        if e.source != source_name and not e.source_id and e.status != "pending" and e.muscle_id in primary
    ]


def _similar(entry: CatalogEntry, exercise: models.Exercise, index: _Index) -> Optional[float]:
    target = normalize(entry.name)
    best = max(
        (SequenceMatcher(None, target, other).ratio() for other in index.of_exercise.get(exercise.id, ())),
        default=0.0,
    )
    return round(best, 2) if best >= SIMILARITY_THRESHOLD else None


def _report_duplicates(entry: CatalogEntry, created: models.Exercise, index: _Index, report: ImportReport) -> None:
    for other in index.existing:
        if other.muscle_id != created.muscle_id:
            if normalize(entry.name) in index.of_exercise.get(other.id, ()):
                report.possible_duplicates.append({
                    "source_id": entry.source_id, "name": entry.name, "exercise": other.name,
                    "reason": "same name, different muscle"})
            continue
        similarity = _similar(entry, other, index)
        if similarity is not None:
            report.possible_duplicates.append({
                "source_id": entry.source_id, "name": entry.name, "exercise": other.name,
                "reason": "similar name", "similarity": similarity})


def _import_entry(db: Session, entry: CatalogEntry, source: CatalogSource, index: _Index, report: ImportReport) -> None:
    for raw in entry.unmapped_muscles:
        report.unmapped_muscles[raw] = report.unmapped_muscles.get(raw, 0) + 1
    if entry.unknown_values:
        report.unknown_values.append({"source_id": entry.source_id, "values": list(entry.unknown_values)})
    primary, secondary = _muscle_ids(entry, index, report)
    ref = {"source_id": entry.source_id, "name": entry.name}
    if not primary:
        reason = "no primary muscle in our groups" if not entry.primary_muscles else "primary muscle missing in the database"
        report.skipped.append({**ref, "reason": reason, "muscles": list(entry.unmapped_muscles)})
        return

    exercise = index.by_source_id.get(entry.source_id)
    if exercise is not None:
        if _apply(db, exercise, entry, primary, secondary, index, report, linked=False):
            report.updated.append(entry.source_id)
        else:
            report.unchanged += 1
        return

    candidates = _link_candidates(entry, primary, index, source.name)
    if len(candidates) > 1:
        report.conflicts.append({**ref, "reason": "several exercises match the name in the same muscle group",
                                 "exercises": sorted(e.name for e in candidates)})
        return
    if candidates:
        exercise = candidates[0]
        exercise.source = source.name
        _apply(db, exercise, entry, primary, secondary, index, report, linked=True)
        index.by_source_id[entry.source_id] = exercise
        report.linked.append({**ref, "exercise": exercise.name, "exercise_id": exercise.id})
        return

    taken = index.by_name.get(entry.name)
    if taken is not None:
        report.conflicts.append({**ref, "reason": "the name is used by an exercise that cannot be linked",
                                 "exercise": taken.name, "exercise_status": taken.status, "exercise_source": taken.source})
        return
    exercise = models.Exercise(name=entry.name, muscle_id=primary[0], source=source.name, source_id=entry.source_id,
                               status="active", tracking_type=entry.tracking_type)
    db.add(exercise)
    db.flush()  # the insert hooks give it its slug and its English name row
    index.exercises[exercise.id] = exercise
    index.by_name[exercise.name] = exercise
    index.by_source_id[entry.source_id] = exercise
    index.add_name(exercise.id, normalize(entry.name))
    _apply(db, exercise, entry, primary, secondary, index, report, linked=False)
    report.created.append({**ref, "muscle": next(s for s, m in index.muscles.items() if m.id == primary[0]),
                           "tracking_type": entry.tracking_type})
    _report_duplicates(entry, exercise, index, report)
    db.flush()


def _ensure_primary_rows(db: Session, index: _Index, report: ImportReport) -> None:
    """Every exercise gets one ``primary`` row for its own ``muscle_id`` (legacy and custom ones too)."""
    rows = {(r.exercise_id, r.muscle_id): r for r in db.query(ExerciseMuscle)}
    for exercise in index.exercises.values():
        row = rows.get((exercise.id, exercise.muscle_id))
        if row is None:
            db.add(ExerciseMuscle(exercise_id=exercise.id, muscle_id=exercise.muscle_id, role=PRIMARY))
            report.primary_rows_added += 1
        elif row.role != PRIMARY:
            row.role = PRIMARY
            report.primary_rows_added += 1


def run(db: Session, source: CatalogSource, *, dry_run: bool = True) -> ImportReport:
    """Import ``source`` into the catalog. Nothing is written unless ``dry_run`` is ``False``."""
    report = ImportReport(source=source.name, dry_run=dry_run)
    try:
        index = _Index(db, source.name)
        candidates_before = [e for e in index.existing if e.status != "pending"]
        entries = sorted(source.entries(), key=lambda e: e.source_id)
        report.entries = len(entries)
        for entry in entries:
            _import_entry(db, entry, source, index, report)
        db.flush()
        _ensure_primary_rows(db, index, report)
        if candidates_before and (report.linked or report.created):
            report.link_rate = round(len(report.linked) / len(candidates_before), 2)
            report.low_link_rate = report.link_rate < LOW_LINK_RATE
        db.flush()
        db.commit() if not dry_run else db.rollback()
    except Exception:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
        db.rollback()
        raise
    return report
