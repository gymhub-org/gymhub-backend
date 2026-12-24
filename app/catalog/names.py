"""Name normalization, resolution and display names (catalog spec 2.2 and 2.3).

``resolve_exercise`` and ``resolve_muscle`` are the only places that turn free text into a
catalog entry. They never guess: no stemming, no fuzzy matching. Plurals and synonyms are
stored as ``alias`` rows.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence, Union

from sqlalchemy.orm import Session

from .. import i18n, models
from .models import KIND_NAME, ExerciseName, MuscleName

DEFAULT_LOCALE = i18n.DEFAULT_LOCALE

MATCHED = "matched"
AMBIGUOUS = "ambiguous"
UNKNOWN = "unknown"

_NON_WORD = re.compile(r"[^0-9a-z]+")
_ACCEPT_ITEM = re.compile(r"^\s*([A-Za-z]{1,8})(?:-[A-Za-z0-9-]+)?\s*(?:;\s*q\s*=\s*([0-9.]+))?\s*$")


@dataclass(frozen=True)
class Resolution:
    """Outcome of a resolver: ``matched`` has ``match``; ``ambiguous`` has ``candidates``."""

    status: str
    match: Any = None
    candidates: Sequence[Any] = field(default_factory=tuple)


_TURKISH_I = str.maketrans({"İ": "i", "ı": "i"})


def fold(text: str) -> str:
    """Lowercase for matching, Turkish-safe: ``İ`` and ``ı`` both become ``i``.

    Plain ``casefold`` leaves ``ı`` alone (it has no ASCII decomposition) and turns ``İ`` into ``i``
    plus a combining dot, so ``SIRT``, ``sirt``, ``Sırt`` and ``SİRT`` would not match one another.
    """
    return text.translate(_TURKISH_I).casefold()


def normalize(text: str) -> str:
    """Fold case (Turkish-safe), strip accents, turn punctuation and hyphens into spaces, collapse whitespace.

    ``"Press  de bánca."`` -> ``"press de banca"``; ``"Sıkıştırma İçin"`` -> ``"sikistirma icin"``.
    """
    decomposed = unicodedata.normalize("NFKD", fold(text))
    unaccented = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _NON_WORD.sub(" ", unaccented).strip()


def resolve_locale(
    lang: Optional[str] = None,
    user_locale: Optional[str] = None,
    accept_language: Optional[str] = None,
) -> str:
    """Pick the request locale: ``lang`` -> user's locale -> ``Accept-Language`` -> ``en``.

    A step whose value is missing or not a supported locale (a folder of ``app/i18n/locales``) is skipped.
    """
    for candidate in (lang, user_locale):
        code = _supported(candidate)
        if code:
            return code
    for candidate in _accept_language_codes(accept_language):
        code = _supported(candidate)
        if code:
            return code
    return DEFAULT_LOCALE


def locale_from_tag(tag: Optional[str]) -> Optional[str]:
    """Supported locale for a language tag such as ``es-419`` or ``en_GB``, else ``None``.

    Used for the locale Google reports at login.
    """
    if not tag:
        return None
    return _supported(re.split(r"[-_]", tag.strip(), maxsplit=1)[0])


def _supported(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    code = code.strip().lower()
    return code if code in i18n.supported_locales() else None


def _accept_language_codes(header: Optional[str]) -> list[str]:
    """Language subtags of an ``Accept-Language`` header, highest ``q`` first."""
    if not header:
        return []
    ranked = []
    for index, item in enumerate(header.split(",")):
        found = _ACCEPT_ITEM.match(item)
        if not found:
            continue
        try:
            quality = float(found.group(2)) if found.group(2) else 1.0
        except ValueError:
            continue
        if quality > 0:
            ranked.append((-quality, index, found.group(1).lower()))
    return [code for _, _, code in sorted(ranked)]


def _decide(db: Session, model, ids: list[str], narrow_by: Optional[str] = None) -> Resolution:
    """One id -> matched; several -> narrowed by muscle when given, else ambiguous."""
    entries = db.query(model).filter(model.id.in_(ids)).order_by(model.id).all()
    if len(entries) == 1:
        return Resolution(MATCHED, entries[0], tuple(entries))
    if narrow_by:
        narrowed = [e for e in entries if e.muscle_id == narrow_by]
        if len(narrowed) == 1:
            return Resolution(MATCHED, narrowed[0], tuple(narrowed))
    return Resolution(AMBIGUOUS, None, tuple(entries))


def resolve_exercise(
    db: Session, text: str, *, locale: str, muscle_id: Optional[str] = None
) -> Resolution:
    """Resolve ``text`` to one exercise.

    Looks in ``locale`` first; only when that locale has no match does it look in every locale.
    Several exercises are narrowed by ``muscle_id``; still several -> ``ambiguous``.
    """
    normalized = normalize(text)
    if not normalized:
        return Resolution(UNKNOWN)
    base = db.query(ExerciseName.exercise_id).filter(ExerciseName.normalized == normalized)
    ids = sorted({row[0] for row in base.filter(ExerciseName.locale == locale)})
    if not ids:
        ids = sorted({row[0] for row in base})
    if not ids:
        return Resolution(UNKNOWN)
    return _decide(db, models.Exercise, ids, muscle_id)


def resolve_muscle(db: Session, text: str) -> Resolution:
    """Resolve ``text`` to one muscle through its names and aliases in any locale."""
    normalized = normalize(text)
    if not normalized:
        return Resolution(UNKNOWN)
    ids = sorted(
        {r[0] for r in db.query(MuscleName.muscle_id).filter(MuscleName.normalized == normalized)}
    )
    if not ids:
        return Resolution(UNKNOWN)
    return _decide(db, models.Muscle, ids)


def muscle_vocabulary(db: Session) -> set[str]:
    """Every normalized muscle name and alias of every locale."""
    return {row[0] for row in db.query(MuscleName.normalized)}


Item = Union[models.Exercise, models.Muscle]


def display_names(db: Session, items: Iterable[Item], locale: str) -> dict[str, str]:
    """``{item.id: display name}`` for exercises or muscles: locale -> ``en`` -> stored name."""
    items = list(items)
    result = {item.id: item.name for item in items}
    if not items:
        return result
    for model, owner in ((ExerciseName, "exercise_id"), (MuscleName, "muscle_id")):
        entity = models.Exercise if model is ExerciseName else models.Muscle
        ids = [i.id for i in items if isinstance(i, entity)]
        if not ids:
            continue
        column = getattr(model, owner)
        rows = (
            db.query(column, model.locale, model.name)
            .filter(column.in_(ids), model.kind == KIND_NAME, model.locale.in_({locale, DEFAULT_LOCALE}))
            .all()
        )
        by_owner: dict[str, dict[str, str]] = {}
        for owner_id, row_locale, name in rows:
            by_owner.setdefault(owner_id, {})[row_locale] = name
        for owner_id, names in by_owner.items():
            result[owner_id] = names.get(locale) or names.get(DEFAULT_LOCALE) or result[owner_id]
    return result


def display_name(db: Session, item: Item, locale: str) -> str:
    """Name of one exercise or muscle for ``locale``, falling back to ``en`` and then ``name``."""
    return display_names(db, [item], locale)[item.id]


def annotate_display_names(db: Session, items: Iterable[Item], locale: str) -> None:
    """Set ``display_name`` on each exercise or muscle (an attribute of the instance, not a column).

    Response schemas read it, so a route can return ORM objects and still answer names in the request
    locale.
    """
    items = list(items)
    names = display_names(db, items, locale)
    for item in items:
        item.display_name = names[item.id]


def annotate_workouts(db: Session, workouts: Iterable[models.Workout], locale: str) -> None:
    """``annotate_display_names`` for every exercise and muscle used by the sets of ``workouts``."""
    found: dict[str, Item] = {}
    for workout in workouts:
        for exercise_set in workout.exercise_sets:
            exercise = exercise_set.exercise
            if exercise is None:
                continue
            found[exercise.id] = exercise
            if exercise.muscle is not None:
                found[exercise.muscle.id] = exercise.muscle
    annotate_display_names(db, found.values(), locale)


def display_names_by_id(
    db: Session, locale: str, *, exercise_ids: Iterable[str] = (), muscle_ids: Iterable[str] = ()
) -> dict[str, str]:
    """``{id: display name}`` for the given exercise and muscle ids (ids of both kinds never collide)."""
    items: list[Item] = []
    ex_ids, mu_ids = set(exercise_ids), set(muscle_ids)
    if ex_ids:
        items += db.query(models.Exercise).filter(models.Exercise.id.in_(ex_ids)).all()
    if mu_ids:
        items += db.query(models.Muscle).filter(models.Muscle.id.in_(mu_ids)).all()
    return display_names(db, items, locale)
