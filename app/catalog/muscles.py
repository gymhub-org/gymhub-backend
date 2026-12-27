"""The default muscle groups and the startup seeding of them."""
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import models

# The muscles every installation has
VALID_MUSCLES = [
    "pecho", "hombro", "triceps", "biceps", "espalda",
    "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos",
    "antebrazo", "aductores", "abductores", "cuello",
]

def migrate_abdomen(db: Session) -> None:
    """Merge legacy 'abdominales' muscle group into 'abdomen'."""
    abdominales = db.query(models.Muscle).filter(models.Muscle.name == "abdominales").first()
    if not abdominales:
        return
    abdomen = db.query(models.Muscle).filter(models.Muscle.name == "abdomen").first()
    if abdomen:
        db.query(models.Exercise).filter(
            models.Exercise.muscle_id == abdominales.id
        ).update({"muscle_id": abdomen.id}, synchronize_session=False)
        db.delete(abdominales)
    else:
        abdominales.name = "abdomen"
    db.commit()


def _adopt_library_slug(db: Session, name: str, library_slug: str) -> None:
    """Production may already have the muscle, with a slug derived from its Spanish name.

    It is the same group, so it takes the library slug (only when that slug is free and the row still has
    the derived one, so a slug someone chose is never overwritten).
    """
    row = db.query(models.Muscle).filter(func.lower(models.Muscle.name) == name).first()
    if row is None or row.slug != name:
        return
    if db.query(models.Muscle).filter(models.Muscle.slug == library_slug).first() is None:
        row.slug = library_slug


def seed_muscles(db: Session) -> None:
    """Idempotently merge legacy muscles and create the missing default ones.

    Runs once at application startup, never inside a request.
    """
    migrate_abdomen(db)
    existing = {name.lower() for (name,) in db.query(models.Muscle.name).all()}
    for m_name in VALID_MUSCLES:
        if m_name not in existing:
            db.add(models.Muscle(name=m_name))
    _adopt_library_slug(db, "abductores", "abductors")
    _adopt_library_slug(db, "cuello", "neck")
    db.commit()
