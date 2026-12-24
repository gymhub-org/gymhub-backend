"""Exercise search over names and aliases (catalog spec, phase 4c).

Every word of the text must appear (accent- and case-insensitive, in any order) in one name or alias
of the exercise. Names of the request locale rank before names of other locales; within a locale an
exact match ranks before a prefix, a word-start match and any other substring; a ``name`` row ranks
before an ``alias``. An empty text browses: every exercise matching the filters, by display name.
Pure read: nothing is created or changed.

The matching, the ranking, the ordering and the paging all happen in SQL: the rank of every matching
name row is a number (``locale * 100 + quality * 10 + kind``), each exercise keeps its best row (a
window function) and the result is ordered by that rank and by the display name's ``normalized`` column,
which is the precomputed sort key (``ExerciseName.normalized`` is ``normalize(name)``). Only the page of
exercises that is returned is loaded.
"""
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import and_, case, func, literal
from sqlalchemy.orm import Session, aliased

from .. import models
from .models import KIND_NAME, ExerciseName
from .names import DEFAULT_LOCALE, display_names, normalize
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


def _codepoint_order(db: Session, column):
    """Order by code point, as Python sorts: PostgreSQL's default collation would ignore spaces and case."""
    return column.collate("C") if db.get_bind().dialect.name == "postgresql" else column


def _name_rank(text: str, words: list[str], locale: str):
    """SQL expression of the rank of one name row: request locale first, then match quality, then name before alias."""
    normalized = ExerciseName.normalized
    word_start = [(literal(" ") + normalized).contains(f" {word}", autoescape=True) for word in words]
    quality = case(
        (normalized == text, 0),
        (normalized.startswith(text, autoescape=True), 1),
        (and_(*word_start), 2),
        else_=3,
    )
    return (
        case((ExerciseName.locale == locale, 0), else_=1) * 100
        + quality * 10
        + case((ExerciseName.kind == KIND_NAME, 0), else_=1)
    )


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
    normalized = normalize(text or "")
    if text and text.strip() and not normalized:
        return SearchPage([], 0)  # only punctuation: it can never match a name

    filters = []
    if not include_pending:
        filters.append(not_pending())
    if muscle_id:
        filters.append(models.Exercise.muscle_id == muscle_id)
    if equipment:
        filters.append(models.Exercise.equipment == equipment.strip().lower())

    shown_here = aliased(ExerciseName)
    shown_en = aliased(ExerciseName)
    sort_key = func.coalesce(shown_here.normalized, shown_en.normalized, func.lower(models.Exercise.name))
    query = (
        db.query(models.Exercise.id)
        .outerjoin(shown_here, (shown_here.exercise_id == models.Exercise.id)
                   & (shown_here.locale == locale) & (shown_here.kind == KIND_NAME))
        .outerjoin(shown_en, (shown_en.exercise_id == models.Exercise.id)
                   & (shown_en.locale == DEFAULT_LOCALE) & (shown_en.kind == KIND_NAME))
        .filter(*filters)
    )
    if normalized:
        words = normalized.split()
        rank = _name_rank(normalized, words, locale)
        rows = (
            db.query(
                ExerciseName.exercise_id.label("exercise_id"),
                ExerciseName.name.label("name"),
                rank.label("rank"),
                func.row_number().over(
                    partition_by=ExerciseName.exercise_id, order_by=(rank, ExerciseName.name)
                ).label("rn"),
            )
            .join(models.Exercise, models.Exercise.id == ExerciseName.exercise_id)
            .filter(*filters, *[ExerciseName.normalized.contains(word, autoescape=True) for word in words])
            .subquery()
        )
        best = db.query(rows).filter(rows.c.rn == 1).subquery()
        query = query.join(best, best.c.exercise_id == models.Exercise.id)
        query = query.add_columns(best.c.rank, best.c.name)
        order = (best.c.rank, _codepoint_order(db, sort_key), models.Exercise.id)
    else:
        query = query.add_columns(literal(0), literal(None))
        order = (_codepoint_order(db, sort_key), models.Exercise.id)

    total = query.order_by(None).count()
    page = query.order_by(*order).limit(limit).offset(offset).all()
    if not page:
        return SearchPage([], total)
    exercises = {e.id: e for e in db.query(models.Exercise).filter(models.Exercise.id.in_([row[0] for row in page]))}
    shown = display_names(db, list(exercises.values()), locale)
    hits = []
    for exercise_id, _rank_value, matched in page:
        hits.append(SearchHit(exercises[exercise_id], shown[exercise_id], None if matched in (None, shown[exercise_id]) else matched))
    return SearchPage(hits, total)
