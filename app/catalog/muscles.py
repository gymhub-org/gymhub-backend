"""The default muscle groups and the startup seeding of them."""
from sqlalchemy.orm import Session

from .. import models

# The muscles every installation has
VALID_MUSCLES = [
    "pecho", "hombro", "triceps", "biceps", "espalda",
    "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos"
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


def seed_muscles(db: Session) -> None:
    """Idempotently merge legacy muscles and create the missing default ones.

    Runs once at application startup, never inside a request.
    """
    migrate_abdomen(db)
    existing = {name for (name,) in db.query(models.Muscle.name).all()}
    for m_name in VALID_MUSCLES:
        if m_name not in existing:
            db.add(models.Muscle(name=m_name))
    db.commit()
