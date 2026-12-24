"""Map the owner's legacy Spanish exercise history onto English catalog names (catalog spec, 2b).

``data/owner-exercises.json`` is the owner-reviewed mapping. For each legacy exercise it sets the
English ``exercises.name`` and slug, adds the ``en`` name (the Spanish name stays as the ``es``
name, so both spellings resolve), sets the tracking type and, when listed, moves the exercise to
another muscle. Duplicate groups (``merge_into``) go through ``catalog.merge``. ``muscle_merges``
fold one muscle into another. Sets are never deleted; the report lists every change, including
the id of every set a merge moves.

Idempotent: an exercise already carrying its English name is found by it and left unchanged. A dry
run does all the work inside the transaction and rolls it back.
"""
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from .. import models
from .merge import merge
from .models import KIND_ALIAS, KIND_NAME, ExerciseName, MuscleName
from .names import normalize, resolve_exercise

DATA_FILE = Path(__file__).parent / "data" / "owner-exercises.json"
_REPS_UNITS = {"reps", "rep"}
_DURATION_UNITS = {"s", "sec", "min"}


def load_owner_mapping(path: Optional[Path] = None) -> dict:
    return json.loads(Path(path or DATA_FILE).read_text(encoding="utf-8"))


def _ensure_name(db: Session, model, owner_col: str, owner_id: str, locale: str, name: str, kind: str) -> bool:
    """Add a name row unless that spelling exists for the owner and locale; a second ``name`` is an alias."""
    normalized = normalize(name)
    column = getattr(model, owner_col)
    if not normalized or db.query(model).filter(column == owner_id, model.locale == locale, model.normalized == normalized).first():
        return False
    if kind == KIND_NAME and db.query(model).filter(column == owner_id, model.locale == locale, model.kind == KIND_NAME).first():
        kind = KIND_ALIAS
    db.add(model(**{owner_col: owner_id}, locale=locale, name=name.strip(), normalized=normalized, kind=kind))
    return True


def _ensure_exercise_name(db, exercise_id, locale, name, kind=KIND_NAME) -> bool:
    return _ensure_name(db, ExerciseName, "exercise_id", exercise_id, locale, name, kind)


def _unit_mismatches(db: Session, exercise: models.Exercise, tracking_type: str) -> int:
    allowed = {"reps": _REPS_UNITS, "duration": _DURATION_UNITS}.get(tracking_type)
    if allowed is None:
        return 0
    return sum(
        1
        for s in db.query(models.ExerciseSet).filter(models.ExerciseSet.exercise_id == exercise.id)
        if (s.measurement or "").lower() not in allowed and s.value not in ("0", "0.0")
    )


def _merge_muscles(db: Session, pairs, report: dict) -> None:
    for pair in pairs:
        source = db.query(models.Muscle).filter(models.Muscle.name == pair["from"]).first()
        if source is None:
            continue  # already merged
        target = db.query(models.Muscle).filter(models.Muscle.name == pair["into"]).first()
        if target is None:
            report["conflicts"].append({"legacy": pair["from"], "reason": f"muscle {pair['into']!r} does not exist"})
            continue
        exercise_ids = sorted(e.id for e in db.query(models.Exercise).filter(models.Exercise.muscle_id == source.id))
        db.query(models.Exercise).filter(models.Exercise.muscle_id == source.id).update(
            {"muscle_id": target.id}, synchronize_session=False
        )
        db.query(models.ExerciseRequest).filter(models.ExerciseRequest.muscle_id == source.id).update(
            {"muscle_id": target.id}, synchronize_session=False
        )
        _ensure_name(db, MuscleName, "muscle_id", target.id, "es", source.name, KIND_ALIAS)
        db.flush()
        db.expire_all()  # the moved exercises must not cascade-delete with the old muscle
        db.delete(db.get(models.Muscle, source.id))
        db.flush()
        report["muscle_merges"].append({"from": pair["from"], "into": pair["into"], "exercise_ids": exercise_ids})


def _find(index: dict, entry: dict) -> Optional[models.Exercise]:
    return index.get(normalize(entry["legacy"])) or index.get(normalize(entry["name_en"]))


def _apply_entry(db: Session, entry: dict, exercise: models.Exercise, taken_slugs: dict, report: dict) -> None:
    legacy, name_en = entry["legacy"], entry["name_en"]
    clash = db.query(models.Exercise).filter(models.Exercise.name == name_en, models.Exercise.id != exercise.id).first()
    if clash is not None:
        report["conflicts"].append({"legacy": legacy, "reason": f"the name {name_en!r} belongs to another exercise"})
        return
    original = exercise.name
    if exercise.name != name_en:
        exercise.name = name_en
        report["renamed"].append({"exercise_id": exercise.id, "from": original, "to": name_en, "slug": entry["slug"]})
    if exercise.slug != entry["slug"]:
        owner = taken_slugs.get(entry["slug"])
        if owner in (None, exercise.id):
            taken_slugs.pop(exercise.slug, None)
            exercise.slug = entry["slug"]
            taken_slugs[entry["slug"]] = exercise.id
        else:
            report["warnings"].append({"legacy": legacy, "reason": f"slug {entry['slug']!r} is taken by another exercise"})
    _ensure_exercise_name(db, exercise.id, "es", legacy)
    _ensure_exercise_name(db, exercise.id, "en", name_en)
    for alias in entry.get("aliases_es", []):
        _ensure_exercise_name(db, exercise.id, "es", alias, KIND_ALIAS)
    for alias in entry.get("aliases_en", []):
        _ensure_exercise_name(db, exercise.id, "en", alias, KIND_ALIAS)
    wanted = entry.get("tracking_type") or "weight_reps"
    if exercise.tracking_type != wanted:
        report["tracking_type"].append({"exercise_id": exercise.id, "legacy": legacy, "from": exercise.tracking_type, "to": wanted})
        exercise.tracking_type = wanted
        mismatches = _unit_mismatches(db, exercise, wanted)
        if mismatches:
            report["warnings"].append({"legacy": legacy, "reason": f"{mismatches} sets are not in the units of {wanted}"})
    destination = entry.get("move_to_muscle")
    if destination:
        muscle = db.query(models.Muscle).filter(models.Muscle.name == destination).first()
        if muscle is None:
            report["conflicts"].append({"legacy": legacy, "reason": f"muscle {destination!r} does not exist"})
        elif exercise.muscle_id != muscle.id:
            report["muscle_moved"].append({"exercise_id": exercise.id, "legacy": legacy, "from_id": exercise.muscle_id, "to": destination})
            exercise.muscle_id = muscle.id


def _values_key(rows) -> list:
    """Sorted ``(unit, number)`` of a workout's sets; non-numeric values sort after the numbers as text."""
    def one(row):
        try:
            return (row.measurement or "", 0, float(row.value), "")
        except (TypeError, ValueError):
            return (row.measurement or "", 1, 0.0, str(row.value))

    return sorted(one(r) for r in rows)


def _dedupe_identical(db: Session, entry: dict, exercise: models.Exercise, target: models.Exercise, report: dict) -> None:
    """Drop the sets of ``exercise`` in every workout where it and ``target`` hold identical sorted
    values (a log written twice). Different values keep every row. Done before the merge so volume
    and counts are not doubled; every dropped set id goes in the report."""
    mine = defaultdict(list)
    for row in db.query(models.ExerciseSet).filter(models.ExerciseSet.exercise_id == exercise.id):
        mine[row.workout_id].append(row)
    for workout_id, rows in sorted(mine.items()):
        theirs = db.query(models.ExerciseSet).filter(
            models.ExerciseSet.exercise_id == target.id, models.ExerciseSet.workout_id == workout_id
        ).all()
        if theirs and _values_key(theirs) == _values_key(rows):
            dropped = sorted(r.id for r in rows)
            for row in rows:
                db.delete(row)
            report["deduped"].append(
                {"from": entry["legacy"], "into": entry["merge_into"], "workout_id": workout_id, "dropped_set_ids": dropped}
            )
    db.flush()


def _apply_merge(db: Session, entry: dict, exercise: models.Exercise, target: models.Exercise, report: dict) -> None:
    deduped_before = len(report["deduped"])
    try:
        with db.begin_nested():
            if entry.get("dedupe_identical_per_workout"):
                _dedupe_identical(db, entry, exercise, target, report)
            db.expire(exercise)
            result = merge(db, [exercise.id], target.id)
    except ValueError as err:
        del report["deduped"][deduped_before:]  # the savepoint rolled the drops back too
        report["conflicts"].append({"legacy": entry["legacy"], "reason": str(err)})
        return
    _ensure_exercise_name(db, target.id, "en", entry["name_en"], KIND_ALIAS)
    report["merged"].append(
        {"from": entry["legacy"], "from_id": exercise.id, "into": entry["merge_into"], "into_id": target.id, "set_ids": result.set_ids}
    )


def _create_missing(db: Session, mapping: dict, entry: dict, report: dict) -> Optional[models.Exercise]:
    """Re-create a legacy exercise of the mapping that is gone (it keeps its legacy name until mapped)."""
    muscle_name = entry.get("muscle")
    for pair in mapping.get("muscle_merges", []):
        if pair["from"] == muscle_name:
            muscle_name = pair["into"]
    muscle = db.query(models.Muscle).filter(models.Muscle.name == muscle_name).first()
    if muscle is None:
        report["conflicts"].append({"legacy": entry["legacy"], "reason": f"muscle {muscle_name!r} does not exist"})
        return None
    exercise = models.Exercise(name=entry["legacy"], muscle_id=muscle.id, source="legacy", status="active")
    db.add(exercise)
    db.flush()  # the insert hooks give it its slug and its English name row
    report["created"].append({"exercise_id": exercise.id, "legacy": entry["legacy"], "muscle": muscle.name})
    return exercise


def _run(db: Session, mapping: dict, report: dict, create_missing: frozenset = frozenset()) -> None:
    _merge_muscles(db, mapping.get("muscle_merges", []), report)
    index = {normalize(e.name): e for e in db.query(models.Exercise)}
    taken_slugs = {e.slug: e.id for e in index.values() if e.slug}
    entries = mapping["exercises"]
    by_legacy = {normalize(e["legacy"]): e for e in entries}
    for entry in (e for e in entries if "merge_into" not in e):
        exercise = _find(index, entry)
        if exercise is None and normalize(entry["legacy"]) in create_missing:
            exercise = _create_missing(db, mapping, entry, report)
            if exercise is None:
                continue
            index[normalize(exercise.name)] = exercise
        if exercise is None:
            report["not_found"].append(entry["legacy"])
            continue
        _apply_entry(db, entry, exercise, taken_slugs, report)
    db.flush()
    index = {normalize(e.name): e for e in db.query(models.Exercise)}
    for entry in (e for e in entries if "merge_into" in e):
        parent = by_legacy.get(normalize(entry["merge_into"]))
        target = _find(index, parent) if parent else None
        exercise = _find(index, entry)
        if target is None:
            report["conflicts"].append({"legacy": entry["legacy"], "reason": f"merge target {entry['merge_into']!r} not found"})
        elif exercise is None:
            found = resolve_exercise(db, entry["legacy"], locale="es")
            if found.match is None or found.match.id != target.id:
                report["not_found"].append(entry["legacy"])  # not merged yet and not present
        elif exercise.id != target.id:
            _apply_merge(db, entry, exercise, target, report)
    db.flush()


def map_owner_history(
    db: Session, mapping: Optional[dict] = None, *, apply: bool = False, create_missing: Iterable[str] = ()
) -> dict[str, Any]:
    """Apply the mapping and return the report. Commits when ``apply``, otherwise rolls everything back.

    ``create_missing`` lists legacy names of the mapping (``Step Up polea``) to re-create when the
    exercise is gone, e.g. after it was deleted by mistake; every other missing one is only reported
    in ``not_found``. Idempotent: an exercise that exists is never created again.
    """
    mapping = mapping if mapping is not None else load_owner_mapping()
    report: dict[str, Any] = {
        "applied": apply, "renamed": [], "tracking_type": [], "muscle_moved": [], "muscle_merges": [],
        "merged": [], "deduped": [], "not_found": [], "conflicts": [], "warnings": [], "created": [],
    }
    try:
        _run(db, mapping, report, frozenset(normalize(n) for n in create_missing))
        db.commit() if apply else db.rollback()
    except Exception:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
        db.rollback()
        raise
    return report
