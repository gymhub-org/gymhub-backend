"""Health data: activities, sleep, daily summaries and weight."""
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import relationship

from .. import clock
from ..database import Base
from .ids import generate_uuid


class SleepLog(Base):
    """Fitbit sleep session for a user, synced daily."""
    __tablename__ = "sleep_logs"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    fitbit_log_id = Column(String, nullable=True, unique=True)
    date = Column(String, nullable=False)
    start_time = Column(DateTime, nullable=True)
    end_time = Column(DateTime, nullable=True)
    duration_ms = Column(Integer, default=0, nullable=False)
    efficiency = Column(Integer, default=0, nullable=False)
    minutes_asleep = Column(Integer, default=0, nullable=False)
    minutes_awake = Column(Integer, default=0, nullable=False)
    minutes_to_fall_asleep = Column(Integer, default=0, nullable=False)
    time_in_bed = Column(Integer, default=0, nullable=False)
    minutes_deep = Column(Integer, default=0, nullable=False)
    minutes_light = Column(Integer, default=0, nullable=False)
    minutes_rem = Column(Integer, default=0, nullable=False)
    minutes_wake = Column(Integer, default=0, nullable=False)
    is_main_sleep = Column(Boolean, default=True, nullable=False)
    log_type = Column(String, nullable=True)
    provider = Column(String, default="fitbit_legacy", server_default="fitbit_legacy", nullable=False)
    external_id = Column(String, nullable=True)  # Provider-neutral record id (mirrors fitbit_log_id for legacy rows)

    user = relationship("User")


class DailyHealth(Base):
    """Fitbit daily activity summary (steps, HR, calories, active minutes)."""
    __tablename__ = "daily_health"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    date = Column(String, nullable=False)
    steps = Column(Integer, default=0, nullable=False)
    floors = Column(Integer, default=0, nullable=False)
    resting_heart_rate = Column(Integer, default=0, nullable=False)
    calories_out = Column(Integer, default=0, nullable=False)
    minutes_sedentary = Column(Integer, default=0, nullable=False)
    minutes_lightly_active = Column(Integer, default=0, nullable=False)
    minutes_fairly_active = Column(Integer, default=0, nullable=False)
    minutes_very_active = Column(Integer, default=0, nullable=False)
    distance_km = Column(Float, default=0.0, nullable=False)
    provider = Column(String, default="fitbit_legacy", server_default="fitbit_legacy", nullable=False)

    user = relationship("User")


class HealthData(Base):
    """
    SQLAlchemy model for the health provider activity data of a workout (the table keeps its legacy name, `fitbit_data`).
    """
    __tablename__ = "fitbit_data"
    id = Column(String, primary_key=True, default=generate_uuid)
    workout_id = Column(String, ForeignKey("workouts.id", ondelete="CASCADE"), unique=True, nullable=False)
    provider_log_id = Column("fitbit_log_id", String, nullable=True)  # The provider's activity id
    calories = Column(Integer, default=0, nullable=False)
    heart_rate_avg = Column(Integer, default=0, nullable=False)
    duration_ms = Column(Integer, default=0, nullable=False)
    distance_km = Column(Float, default=0.0, nullable=False)
    elevation_gain_m = Column(Float, default=0.0, nullable=False)
    activity_name = Column(String, nullable=True)
    azm_fat_burn = Column(Integer, default=0, nullable=False)
    azm_cardio = Column(Integer, default=0, nullable=False)
    azm_peak = Column(Integer, default=0, nullable=False)
    has_gps = Column(Boolean, default=False, nullable=False)
    calendar_fix_applied = Column(Boolean, default=False, nullable=False, server_default=text("FALSE"))
    provider = Column(String, default="fitbit_legacy", server_default="fitbit_legacy", nullable=False)
    external_id = Column(String, nullable=True)  # Provider-neutral record id (mirrors provider_log_id for legacy rows)

    workout = relationship("Workout", back_populates="health_data")


class WeightLog(Base):
    """Manual daily weight and body fat % log for a user."""
    __tablename__ = "weight_logs"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date = Column(String, nullable=False)      # YYYY-MM-DD
    weight_kg = Column(Float, nullable=False)
    body_fat_pct = Column(Float, nullable=True)
    created_at = Column(DateTime, default=clock.utcnow)

    user = relationship("User")
    __table_args__ = (UniqueConstraint("user_id", "date", name="uq_weight_log_user_date"),)
