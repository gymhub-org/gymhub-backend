"""The global exercise catalog and the requests to extend it (names live in ``app/catalog``)."""
from sqlalchemy import Column, DateTime, ForeignKey, String
from sqlalchemy.orm import column_property, relationship

from .. import clock
from ..database import Base
from .ids import generate_uuid


class Muscle(Base):
    """
    SQLAlchemy model for storing muscle groups.
    """
    __tablename__ = "muscles"
    id = Column(String, primary_key=True, default=generate_uuid)
    name = Column(String, unique=True, nullable=False) # e.g., "pecho", "hombro"
    slug = Column(String, nullable=True)  # English kebab-case identity; unique index made by catalog migrations
    kind = Column(String, nullable=True, default="strength")  # 'strength' | 'cardio'

    exercises = relationship("Exercise", back_populates="muscle", cascade="all, delete-orphan")


class Exercise(Base):
    """
    SQLAlchemy model for storing individual exercises.
    """
    __tablename__ = "exercises"
    id = Column(String, primary_key=True, default=generate_uuid)
    name = Column(String, unique=True, nullable=False)
    # active_history: the catalog hook that keeps ``exercise_muscles`` in step needs the previous muscle.
    muscle_id = column_property(
        Column(String, ForeignKey("muscles.id", ondelete="RESTRICT"), nullable=False), active_history=True
    )
    video_url_1 = Column(String, nullable=True)
    video_url_2 = Column(String, nullable=True)
    image_url = Column(String, nullable=True)
    # Last external media lookup (UTC); NULL = never fetched. Limits retries when nothing was found.
    media_fetched_at = Column(DateTime, nullable=True)

    # Catalog identity (see app/catalog). The unique index on ``slug`` is made by the catalog migrations.
    slug = Column(String, nullable=True)
    source = Column(String, nullable=True, default="custom")  # 'legacy' | 'free-exercise-db' | 'custom'
    source_id = Column(String, nullable=True)
    status = Column(String, nullable=True, default="active")  # 'active' | 'pending'
    # Library info as short codes; NULL for legacy and custom exercises.
    level = Column(String, nullable=True)
    equipment = Column(String, nullable=True)
    mechanic = Column(String, nullable=True)
    force = Column(String, nullable=True)
    category = Column(String, nullable=True)
    # How its sets are logged: weight_reps | reps | duration | weight_duration | cardio (see app/set_model.py).
    tracking_type = Column(String, nullable=True, default="weight_reps")

    muscle = relationship("Muscle", back_populates="exercises")
    # Deleting an exercise never deletes sets (they belong to users' workouts): the database
    # refuses it (ON DELETE RESTRICT) and the ORM does not try to nullify or remove them.
    sets = relationship("ExerciseSet", back_populates="exercise", cascade="save-update, merge", passive_deletes="all")


class ExerciseRequest(Base):
    """Pending request from a non-root user to add an exercise or a muscle group."""
    __tablename__ = "exercise_requests"

    id = Column(String, primary_key=True, default=generate_uuid)
    type = Column(String, nullable=False)  # "exercise" | "muscle_with_exercise"
    exercise_name = Column(String, nullable=False)
    muscle_id = Column(String, ForeignKey("muscles.id", ondelete="SET NULL"), nullable=True)
    muscle_name = Column(String, nullable=True)
    status = Column(String, default="pending")  # "pending" | "approved" | "rejected"
    rejection_reason = Column(String, nullable=True)
    exercise_id = Column(String, ForeignKey("exercises.id", ondelete="SET NULL"), nullable=True)
    requested_by_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    reviewed_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=clock.utcnow)
    reviewed_at = Column(DateTime, nullable=True)

    requested_by = relationship("User", foreign_keys=[requested_by_id])
    reviewed_by = relationship("User", foreign_keys=[reviewed_by_id])
    muscle = relationship("Muscle", foreign_keys=[muscle_id])
