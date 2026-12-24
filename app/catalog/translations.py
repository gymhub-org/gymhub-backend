"""Load a reviewable translation file into the catalog (catalog spec, phase 4b).

``data/translations/<locale>.json`` is keyed by the library ``source_id`` and holds, per entry, the
name, optional aliases, the instruction steps and a ``reviewed`` flag (``false`` means machine
generated and not yet checked by a person). The loader writes ``exercise_names`` and
``exercise_instructions`` rows for that locale and is idempotent: a second run changes nothing.

Rules: a name the exercise already has in the locale (the owner's own) is never replaced, the
translation is added as an alias instead; existing steps of the locale are never overwritten; no
row of another locale is touched; entries whose exercise is not in the catalog yet are only counted.
Adding a language means adding a file and the locale to ``SUPPORTED_LOCALES``; no code changes.
"""
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from .. import models
from .models import KIND_ALIAS, KIND_NAME, ExerciseInstruction, ExerciseName
from .names import normalize

SOURCE = "free-exercise-db"
DATA_DIR = Path(__file__).resolve().parent / "data" / "translations"


@dataclass
class TranslationReport:
    locale: str
    dry_run: bool
    entries: int = 0
    reviewed: int = 0
    names_added: int = 0
    aliases_added: int = 0
    instructions_added: int = 0
    instructions_kept: int = 0
    missing: list[str] = field(default_factory=list)  # entries whose exercise is not in the catalog

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def translation_file(locale: str) -> Path:
    return DATA_DIR / f"{locale}.json"


def load_translation_file(locale: str, path: Optional[Path] = None) -> dict:
    """The parsed file, checked: the header locale matches and every entry has a name."""
    data = json.loads((path or translation_file(locale)).read_text(encoding="utf-8"))
    if data["header"]["locale"] != locale:
        raise ValueError(f"translation file is for {data['header']['locale']!r}, not {locale!r}")
    for source_id, entry in data["entries"].items():
        if not entry.get("name", "").strip():
            raise ValueError(f"entry {source_id!r} has no name")
    return data


def _steps(entry: dict) -> str:
    return "\n".join(" ".join(step.split()) for step in entry.get("instructions", []) if step.strip())


def load(db: Session, locale: str, *, dry_run: bool = False, path: Optional[Path] = None) -> TranslationReport:
    """Write the translations of ``locale``. Nothing is written when ``dry_run`` is true."""
    data = load_translation_file(locale, path)
    report = TranslationReport(locale=locale, dry_run=dry_run, entries=len(data["entries"]))
    try:
        exercises = {e.source_id: e for e in db.query(models.Exercise).filter(models.Exercise.source == SOURCE)}
        ids = [e.id for e in exercises.values()]
        names: dict[str, list[ExerciseName]] = {}
        for row in db.query(ExerciseName).filter(ExerciseName.locale == locale, ExerciseName.exercise_id.in_(ids)):
            names.setdefault(row.exercise_id, []).append(row)
        steps = {r.exercise_id: r for r in db.query(ExerciseInstruction).filter(
            ExerciseInstruction.locale == locale, ExerciseInstruction.exercise_id.in_(ids))}
        for source_id, entry in sorted(data["entries"].items()):
            exercise = exercises.get(source_id)
            if exercise is None:
                report.missing.append(source_id)
                continue
            if entry.get("reviewed"):
                report.reviewed += 1
            rows = names.setdefault(exercise.id, [])
            taken = {r.normalized for r in rows}
            has_name = any(r.kind == KIND_NAME for r in rows)
            for text, kind in [(entry["name"], KIND_NAME), *((a, KIND_ALIAS) for a in entry.get("aliases", []))]:
                normalized = normalize(text)
                if not normalized or normalized in taken:
                    continue
                use = KIND_ALIAS if (kind == KIND_ALIAS or has_name) else KIND_NAME
                row = ExerciseName(exercise_id=exercise.id, locale=locale, name=text.strip(), normalized=normalized, kind=use)
                db.add(row)
                rows.append(row)
                taken.add(normalized)
                has_name = has_name or use == KIND_NAME
                if use == KIND_NAME:
                    report.names_added += 1
                else:
                    report.aliases_added += 1
            text = _steps(entry)
            if text:
                existing = steps.get(exercise.id)
                if existing is None:
                    db.add(ExerciseInstruction(exercise_id=exercise.id, locale=locale, steps=text))
                    report.instructions_added += 1
                elif existing.steps != text:
                    report.instructions_kept += 1
        db.flush()
        db.commit() if not dry_run else db.rollback()
    except Exception:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
        db.rollback()
        raise
    return report


def load_all(db_factory, *, dry_run: bool = False) -> dict[str, "TranslationReport"]:
    """Load every shipped translation file (a locale other than the default with a file in ``data/``).

    ``db_factory`` makes one session per locale. A locale that fails is logged and skipped, so a bad
    file never stops the caller (the application start, an import). Idempotent.
    """
    import logging  # noqa: PLC0415

    from .names import DEFAULT_LOCALE, SUPPORTED_LOCALES  # noqa: PLC0415

    reports: dict[str, TranslationReport] = {}
    for locale in SUPPORTED_LOCALES:
        if locale == DEFAULT_LOCALE or not translation_file(locale).exists():
            continue
        try:
            with db_factory() as db:
                reports[locale] = load(db, locale, dry_run=dry_run)
        except Exception:  # deliberate: a translation problem must never keep the caller from finishing
            logging.getLogger(__name__).exception("could not load the %s catalog translations", locale)
    return reports
