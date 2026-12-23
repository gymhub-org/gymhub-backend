"""Tables owned by the catalog package.

The two name tables hold every spelling of an exercise or muscle per locale: one ``name`` row
(the display name for that locale) and any number of ``alias`` rows (plural, synonym, typo).
``exercise_muscles`` and ``exercise_instructions`` are created here and filled by the library
import (catalog spec, Phase 4).
"""
from sqlalchemy import Column, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import backref, relationship

from ..database import Base
from ..models import generate_uuid

KIND_NAME = "name"
KIND_ALIAS = "alias"


class ExerciseName(Base):
    __tablename__ = "exercise_names"
    __table_args__ = (UniqueConstraint("exercise_id", "locale", "normalized"),)

    id = Column(String, primary_key=True, default=generate_uuid)
    exercise_id = Column(String, ForeignKey("exercises.id", ondelete="CASCADE"), nullable=False, index=True)
    locale = Column(String, nullable=False)
    name = Column(String, nullable=False)
    normalized = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False, default=KIND_NAME)  # 'name' | 'alias'

    exercise = relationship(
        "Exercise", backref=backref("names", cascade="all, delete-orphan")
    )


class MuscleName(Base):
    __tablename__ = "muscle_names"
    __table_args__ = (UniqueConstraint("muscle_id", "locale", "normalized"),)

    id = Column(String, primary_key=True, default=generate_uuid)
    muscle_id = Column(String, ForeignKey("muscles.id", ondelete="CASCADE"), nullable=False, index=True)
    locale = Column(String, nullable=False)
    name = Column(String, nullable=False)
    normalized = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False, default=KIND_NAME)

    muscle = relationship(
        "Muscle", backref=backref("names", cascade="all, delete-orphan")
    )


class ExerciseMuscle(Base):
    """All muscles of an exercise with their role (``primary`` | ``secondary``)."""

    __tablename__ = "exercise_muscles"

    exercise_id = Column(String, ForeignKey("exercises.id", ondelete="CASCADE"), primary_key=True)
    muscle_id = Column(String, ForeignKey("muscles.id", ondelete="CASCADE"), primary_key=True)
    role = Column(String, nullable=False)


class ExerciseInstruction(Base):
    """Instructions of an exercise in one locale, one step per line."""

    __tablename__ = "exercise_instructions"

    exercise_id = Column(String, ForeignKey("exercises.id", ondelete="CASCADE"), primary_key=True)
    locale = Column(String, primary_key=True)
    steps = Column(Text, nullable=False)
