"""Slugs and name rows for catalog entries, shared by the migration and the insert hooks.

Every new ``Exercise`` and ``Muscle`` gets a unique ``slug`` and its Spanish name row when it
is inserted, so the invariants the backfill establishes hold for rows created afterwards. The
Spanish locale is the legacy vocabulary: every name stored before the library import is Spanish.
"""
import uuid

from sqlalchemy import event, inspect, text
from sqlalchemy.orm import object_session

from .. import models
from .legacy import MUSCLES
from .models import KIND_ALIAS, KIND_NAME
from .names import normalize

LEGACY_LOCALE = "es"


def slugify(value: str) -> str:
    """Kebab-case slug from free text (``"Press de bánca"`` -> ``"press-de-banca"``)."""
    return normalize(value).replace(" ", "-") or "item"


def unique_slug(base: str, taken: set[str]) -> str:
    """``base`` if free, else ``base-2``, ``base-3``... The chosen slug is added to ``taken``."""
    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    taken.add(slug)
    return slug


def muscle_base_slug(name: str) -> str:
    entry = MUSCLES.get(name.strip().lower())
    return entry[0] if entry else slugify(name)


def ensure_name(conn, table: str, owner_col: str, owner_id: str, locale: str, name: str, kind: str) -> bool:
    """Insert a name row unless that normalized text already exists for the owner and locale.

    A second ``name`` row for the same owner and locale is stored as an alias (at most one
    display name per locale). Returns ``True`` when a row was inserted.
    """
    normalized = normalize(name)
    if not normalized:
        return False
    # ``table`` and ``owner_col`` are constants of this package, never user input.
    found = conn.execute(
        text(f"SELECT kind FROM {table} WHERE {owner_col} = :o AND locale = :l AND normalized = :n"),
        {"o": owner_id, "l": locale, "n": normalized},
    ).first()
    if found:
        return False
    if kind == KIND_NAME:
        has_name = conn.execute(
            text(f"SELECT 1 FROM {table} WHERE {owner_col} = :o AND locale = :l AND kind = :k"),
            {"o": owner_id, "l": locale, "k": KIND_NAME},
        ).first()
        if has_name:
            kind = KIND_ALIAS
    conn.execute(
        text(
            f"INSERT INTO {table} (id, {owner_col}, locale, name, normalized, kind) "
            "VALUES (:id, :o, :l, :name, :n, :k)"
        ),
        {"id": str(uuid.uuid4()), "o": owner_id, "l": locale, "name": name.strip(), "n": normalized, "k": kind},
    )
    return True


def ensure_exercise_names(conn, exercise_id: str, name: str) -> bool:
    return ensure_name(conn, "exercise_names", "exercise_id", exercise_id, LEGACY_LOCALE, name, KIND_NAME)


def ensure_muscle_names(conn, muscle_id: str, name: str) -> int:
    """Spanish name, plus English name and aliases for the 10 legacy groups. Returns rows added."""
    added = int(ensure_name(conn, "muscle_names", "muscle_id", muscle_id, LEGACY_LOCALE, name, KIND_NAME))
    entry = MUSCLES.get(name.strip().lower())
    if entry:
        _, english, es_aliases, en_aliases = entry
        added += ensure_name(conn, "muscle_names", "muscle_id", muscle_id, "en", english, KIND_NAME)
        for alias in es_aliases:
            added += ensure_name(conn, "muscle_names", "muscle_id", muscle_id, LEGACY_LOCALE, alias, KIND_ALIAS)
        for alias in en_aliases:
            added += ensure_name(conn, "muscle_names", "muscle_id", muscle_id, "en", alias, KIND_ALIAS)
    return added


def _pending_slugs(target) -> set[str]:
    """Slugs already given to rows of the same flush that are not yet in the database."""
    session = object_session(target)
    if session is None:
        return set()
    return {o.slug for o in session.new if type(o) is type(target) and o is not target and o.slug}


def _taken_slugs(connection, table: str, target) -> set[str]:
    rows = connection.execute(text(f"SELECT slug FROM {table} WHERE slug IS NOT NULL"))  # constant table
    return {r[0] for r in rows} | _pending_slugs(target)


@event.listens_for(models.Exercise, "before_insert")
def _exercise_slug(mapper, connection, target):
    if not target.slug:
        target.slug = unique_slug(slugify(target.name), _taken_slugs(connection, "exercises", target))


@event.listens_for(models.Exercise, "after_insert")
def _exercise_names(mapper, connection, target):
    if target.source == "free-exercise-db":
        # A library name is English: the Spanish name arrives with the translations (spec 2.4).
        ensure_name(connection, "exercise_names", "exercise_id", target.id, "en", target.name, KIND_NAME)
        return
    ensure_exercise_names(connection, target.id, target.name)


@event.listens_for(models.Exercise, "after_insert")
def _exercise_primary_row(mapper, connection, target):
    """One ``primary`` ``exercise_muscles`` row for the exercise's own muscle (spec 2.1)."""
    exists = connection.execute(
        text("SELECT 1 FROM exercise_muscles WHERE exercise_id = :e AND muscle_id = :m"),
        {"e": target.id, "m": target.muscle_id},
    ).first()
    if not exists:
        connection.execute(
            text("INSERT INTO exercise_muscles (exercise_id, muscle_id, role) VALUES (:e, :m, 'primary')"),
            {"e": target.id, "m": target.muscle_id},
        )


@event.listens_for(models.Exercise, "after_update")
def _exercise_primary_row_moves(mapper, connection, target):
    """A move to another muscle: the old muscle's row goes, the new one becomes ``primary``."""
    history = inspect(target).attrs.muscle_id.history
    if not history.has_changes():
        return
    for old in history.deleted:
        connection.execute(
            text("DELETE FROM exercise_muscles WHERE exercise_id = :e AND muscle_id = :m"),
            {"e": target.id, "m": old},
        )
    updated = connection.execute(
        text("UPDATE exercise_muscles SET role = 'primary' WHERE exercise_id = :e AND muscle_id = :m"),
        {"e": target.id, "m": target.muscle_id},
    )
    if not updated.rowcount:
        connection.execute(
            text("INSERT INTO exercise_muscles (exercise_id, muscle_id, role) VALUES (:e, :m, 'primary')"),
            {"e": target.id, "m": target.muscle_id},
        )


@event.listens_for(models.Muscle, "before_insert")
def _muscle_slug(mapper, connection, target):
    if not target.slug:
        target.slug = unique_slug(muscle_base_slug(target.name), _taken_slugs(connection, "muscles", target))


@event.listens_for(models.Muscle, "after_insert")
def _muscle_names(mapper, connection, target):
    ensure_muscle_names(connection, target.id, target.name)
