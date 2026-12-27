"""Add the library's neck exercises to databases that imported the library without them (owner decision).

Revision ID: 0012
Revises: 0011

Data only, and only where the library has been imported: elsewhere ``scripts/import_catalog.py`` brings them
with everything else. It inserts what that script would (names and aliases in every shipped locale, tracking
type, muscles, instructions; the library has no media, the app looks it up on demand) and never changes an
existing exercise. The translations go in here: the catalog step of ``app.migrate`` runs before they are loaded
and would give these exercises an English display name in Spanish. SQL rather than the ORM, so later model
changes do not break it.
"""
import logging
import uuid

import sqlalchemy as sa
from alembic import op

from app import catalog, i18n
from app.catalog.identity import slugify, unique_slug

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_SOURCE = "free-exercise-db"
_NECK_IDS = (
    "Isometric_Neck_Exercise_-_Front_And_Back",
    "Isometric_Neck_Exercise_-_Sides",
    "Lying_Face_Down_Plate_Neck_Resistance",
    "Lying_Face_Up_Plate_Neck_Resistance",
    "Seated_Head_Harness_Neck_Resistance",
)


def _scalar(conn, sql: str, **params):
    return conn.execute(sa.text(sql), params).scalar()


def _neck_muscle(conn) -> str:
    found = (_scalar(conn, "SELECT id FROM muscles WHERE slug = 'neck'")
             or _scalar(conn, "SELECT id FROM muscles WHERE lower(name) = 'cuello'"))
    if found:
        return found
    muscle_id = str(uuid.uuid4())
    # Its translated names are added by the catalog step of ``app.migrate``.
    conn.execute(sa.text("INSERT INTO muscles (id, name, slug) VALUES (:id, 'cuello', 'neck')"), {"id": muscle_id})
    return muscle_id


def _taken(conn, name: str, muscle_id: str) -> bool:
    """The name is in use, or an exercise of the group already answers to it."""
    return bool(
        _scalar(conn, "SELECT COUNT(*) FROM exercises WHERE name = :name", name=name)
        or _scalar(conn, "SELECT COUNT(*) FROM exercise_names n JOIN exercises e ON e.id = n.exercise_id "
                         "WHERE n.normalized = :n AND e.muscle_id = :m", n=catalog.normalize(name), m=muscle_id))


def _insert(conn, entry, muscle_id: str) -> None:
    taken = {row[0] for row in conn.execute(sa.text("SELECT slug FROM exercises WHERE slug IS NOT NULL"))}
    exercise = {
        "id": str(uuid.uuid4()), "name": entry.name, "muscle_id": muscle_id,
        "slug": unique_slug(slugify(entry.name), taken), "source": _SOURCE,
        "source_id": entry.source_id, "status": "active", "tracking_type": entry.tracking_type,
        "category": entry.category, "level": entry.level, "equipment": entry.equipment,
        "mechanic": entry.mechanic, "force": entry.force,
    }
    columns = ", ".join(exercise)  # constant keys
    values = ", ".join(f":{key}" for key in exercise)
    conn.execute(sa.text(f"INSERT INTO exercises ({columns}) VALUES ({values})"), exercise)
    ids = {"e": exercise["id"], "m": muscle_id}
    conn.execute(sa.text("INSERT INTO exercise_muscles (exercise_id, muscle_id, role) VALUES (:e, :m, 'primary')"), ids)
    for locale, names, steps in [("en", [entry.name], entry.instructions), *_translations(entry.source_id)]:
        _insert_texts(conn, exercise["id"], locale, names, steps)


def _translations(source_id: str):
    """``(locale, [name, *aliases], steps)`` of every shipped translation of a library exercise."""
    for locale in i18n.supported_locales():
        if locale == i18n.DEFAULT_LOCALE or not catalog.translation_file(locale).exists():
            continue
        found = catalog.load_translation_file(locale)["entries"].get(source_id)
        if found:
            yield locale, [found["name"], *found.get("aliases", [])], found.get("instructions", [])


def _insert_texts(conn, exercise_id: str, locale: str, names: list[str], steps) -> None:
    """The first name is the displayed one, the rest are aliases; one step per line."""
    seen: set[str] = set()
    for name in names:
        normalized = catalog.normalize(name)
        if not normalized or normalized in seen:
            continue
        conn.execute(sa.text(
            "INSERT INTO exercise_names (id, exercise_id, locale, name, normalized, kind) "
            "VALUES (:id, :e, :l, :name, :n, :k)"
        ), {"id": str(uuid.uuid4()), "e": exercise_id, "l": locale, "name": name.strip(), "n": normalized,
            "k": "alias" if seen else "name"})
        seen.add(normalized)
    text = "\n".join(" ".join(step.split()) for step in steps if step.strip())
    if text:
        conn.execute(sa.text(
            "INSERT INTO exercise_instructions (exercise_id, locale, steps) VALUES (:e, :l, :s)"
        ), {"e": exercise_id, "l": locale, "s": text})


def upgrade() -> None:
    conn = op.get_bind()
    if not _scalar(conn, "SELECT COUNT(*) FROM exercises WHERE source = :s", s=_SOURCE):
        return
    entries = [e for e in catalog.FreeExerciseDbSource().entries() if e.source_id in _NECK_IDS]
    muscle_id = _neck_muscle(conn)
    for entry in entries:
        if _scalar(conn, "SELECT COUNT(*) FROM exercises WHERE source_id = :i", i=entry.source_id):
            continue
        if _taken(conn, entry.name, muscle_id):
            logger.warning("Library exercise %s not added: its name is already in use", entry.source_id)
            continue
        _insert(conn, entry, muscle_id)


def downgrade() -> None:
    """Nothing to undo: the previous release reads these exercises, and somebody may have logged sets."""
