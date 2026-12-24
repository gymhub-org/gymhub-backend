"""Exercise search over names and aliases (catalog spec, phase 4c).

Every word of the text must appear (accent- and case-insensitive, in any order) in one name or alias
of the exercise. Names of the request locale rank before names of other locales; within a locale an
exact match ranks before a prefix, a word-start match and any other substring; a ``name`` row ranks
before an ``alias``. An empty text browses: every exercise matching the filters, by display name.
Pure read: nothing is created or changed.
"""
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from .. import models
from .models import KIND_NAME, ExerciseName
from .names import display_names, normalize
from .pending import not_pending


@dataclass(frozen=True)
class SearchHit:
    exercise: models.Exercise
    display_name: str
    matched_name: Optional[str] = None  # the name or alias that matched, when it is not the display name


@dataclass(frozen=True)
class SearchPage:
    items: list[SearchHit]
    total: int


def _rank(row: ExerciseName, text: str, words: list[str], locale: str) -> tuple[int, int, int]:
    haystack = f" {row.normalized}"
    if row.normalized == text:
        quality = 0
    elif row.normalized.startswith(text):
        quality = 1
    elif all(f" {word}" in haystack for word in words):
        quality = 2
    else:
        quality = 3
    return (0 if row.locale == locale else 1, quality, 0 if row.kind == KIND_NAME else 1)


def search_exercises(
    db: Session,
    text: str,
    locale: str,
    *,
    muscle_id: Optional[str] = None,
    equipment: Optional[str] = None,
    include_pending: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> SearchPage:
    """One page of the exercises matching ``text`` (see the module docstring) and the filters."""
    query = db.query(models.Exercise)
    if not include_pending:
        query = query.filter(not_pending())
    if muscle_id:
        query = query.filter(models.Exercise.muscle_id == muscle_id)
    if equipment:
        query = query.filter(models.Exercise.equipment == equipment.strip().lower())
    normalized = normalize(text or "")
    if text and text.strip() and not normalized:
        return SearchPage([], 0)  # only punctuation: it can never match a name
    exercises = {e.id: e for e in query.all()}
    best: dict[str, tuple[tuple[int, int, int], ExerciseName]] = {}
    if normalized:
        words = normalized.split()
        rows = db.query(ExerciseName).filter(ExerciseName.exercise_id.in_(list(exercises)))
        for word in words:
            rows = rows.filter(ExerciseName.normalized.contains(word, autoescape=True))
        for row in rows:
            rank = _rank(row, normalized, words, locale)
            if row.exercise_id not in best or rank < best[row.exercise_id][0]:
                best[row.exercise_id] = (rank, row)
        exercises = {i: e for i, e in exercises.items() if i in best}
    shown = display_names(db, list(exercises.values()), locale)
    order = sorted(
        exercises,
        key=lambda i: (best[i][0] if i in best else (0, 0, 0), normalize(shown[i]), i),
    )
    hits = []
    for exercise_id in order[offset:offset + limit]:
        matched = best[exercise_id][1].name if exercise_id in best else None
        hits.append(SearchHit(exercises[exercise_id], shown[exercise_id], None if matched == shown[exercise_id] else matched))
    return SearchPage(hits, len(order))
