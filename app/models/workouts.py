"""Training sessions, their sets and the chat plans that created them."""
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, false
from sqlalchemy.orm import relationship

from .. import clock
from ..database import Base
from .ids import generate_uuid


class Workout(Base):
    """
    SQLAlchemy model for storing workout sessions.
    """
    __tablename__ = "workouts"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    start_time = Column(DateTime, nullable=False)
    end_time = Column(DateTime, nullable=False)
    google_event_id = Column(String, nullable=True) # ID of the corresponding Google Calendar event
    # True only when GymHub inserted that event: only those may be deleted with the account.
    google_event_created = Column(Boolean, nullable=False, default=False, server_default=false())
    title = Column(String, nullable=False)
    notes = Column(Text, nullable=True)  # free text of the session, never written to Calendar

    user = relationship("User", back_populates="workouts")
    exercise_sets = relationship("ExerciseSet", back_populates="workout", cascade="all, delete-orphan")
    health_data = relationship("HealthData", back_populates="workout", uselist=False, cascade="all, delete-orphan")


class ExerciseSet(Base):
    """
    SQLAlchemy model for storing individual sets within an exercise during a workout.
    """
    __tablename__ = "exercise_sets"
    id = Column(String, primary_key=True, default=generate_uuid)
    workout_id = Column(String, ForeignKey("workouts.id", ondelete="CASCADE"), nullable=False)
    exercise_id = Column(String, ForeignKey("exercises.id", ondelete="RESTRICT"), nullable=False)
    value = Column(String, nullable=False)  # single weight per set, e.g. "45" or "42.5"
    measurement = Column(String, nullable=False) # e.g., "kg", "rep", "s"
    is_completed = Column(Boolean, default=False, nullable=False)
    # Set model (spec 2.5): one row = one set. ``value`` / ``measurement`` above are the legacy pair.
    set_number = Column(Integer, nullable=True)  # 1, 2, 3... inside that exercise in that workout
    reps = Column(Integer, nullable=True)
    weight_kg = Column(Float, nullable=True)
    duration_s = Column(Float, nullable=True)
    distance_m = Column(Float, nullable=True)

    workout = relationship("Workout", back_populates="exercise_sets")
    exercise = relationship("Exercise", back_populates="sets")


class PlanApplication(Base):
    """The workouts a chat plan card created: the idempotency record of ``POST /workouts/plans``."""
    __tablename__ = "plan_applications"
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    card_id = Column(String, primary_key=True)
    workout_ids = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=clock.utcnow)
