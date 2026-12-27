
from sqlalchemy import Column, String, Integer, Float, DateTime, ForeignKey, Boolean, Text, UniqueConstraint, Index, JSON, false, text
from sqlalchemy.orm import column_property, relationship, deferred
import uuid
from . import clock
from .crypto import EncryptedString
from .database import Base

# Helper function to generate UUIDs for primary keys
def generate_uuid():
    return str(uuid.uuid4())

class User(Base):
    """
    SQLAlchemy model for storing user information.
    Users authenticate only through Google OAuth.
    """
    __tablename__ = "users"
    id = Column(String, primary_key=True, default=generate_uuid) # UUID as primary key
    email = Column(String, unique=True, index=True, nullable=False)
    # Google's stable account id (``sub``): the email can change or be reassigned. NULL until linked.
    google_sub = Column(String, unique=True, index=True, nullable=True)
    name = Column(String, nullable=True)
    picture_url = Column(String, nullable=True)
    is_root = Column(Integer, default=0) # 0 for regular user, 1 for root/admin
    height_cm = Column(Float, nullable=True)
    locale = Column(String, nullable=True)  # 'es' | 'en' | ...; NULL = not chosen yet
    # Carried by the tokens; raising it ends every session of the user.
    session_version = Column(Integer, nullable=False, default=0, server_default="0")
    # Whether health values may be written into Calendar events, which are often shared. Off by default.
    calendar_health_metrics = Column(Boolean, nullable=False, default=False, server_default=false())

    tokens = relationship("UserTokens", back_populates="user", uselist=False, cascade="all, delete-orphan")
    workouts = relationship("Workout", back_populates="user", cascade="all, delete-orphan")

class UserTokens(Base):
    """
    SQLAlchemy model for storing user authentication tokens for third-party services (Google, Fitbit).
    """
    __tablename__ = "user_tokens"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    selected_calendar_id = Column(String, nullable=True) # Google Calendar ID for syncing

    google_id = Column(String, nullable=True)
    # Google Calendar tokens, encrypted at rest (older plain rows: ``app/token_migration.py``).
    google_access_token = Column(EncryptedString, nullable=True)
    google_refresh_token = Column(EncryptedString, nullable=True)
    
    fitbit_id = Column(String, nullable=True)
    # Unused and cleared (revision 0007). Deferred, so no query selects them; drop them in a later release.
    fitbit_access_token = deferred(Column(String, nullable=True))
    fitbit_refresh_token = deferred(Column(String, nullable=True))

    # Provider-neutral health credentials (Google Health). Tokens are encrypted at rest.
    health_user_id = Column(String, nullable=True)
    health_legacy_user_id = Column(String, nullable=True)  # Fitbit user id, relates old data
    health_access_token = Column(EncryptedString, nullable=True)
    health_refresh_token = Column(EncryptedString, nullable=True)
    health_token_expires_at = Column(DateTime, nullable=True)
    health_scopes = Column(String, nullable=True)
    health_last_synced_at = Column(DateTime, nullable=True)  # last fully successful POST /health/sync (naive UTC)

    google_calendar_sync_token = Column(String, nullable=True)

    user = relationship("User", back_populates="tokens")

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


class UserConsent(Base):
    """One grant of consent to a purpose; withdrawing it dates the row instead of deleting it."""
    __tablename__ = "user_consents"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    purpose = Column(String, nullable=False)
    version = Column(String, nullable=False)  # version of the text the user accepted
    granted_at = Column(DateTime, nullable=False, default=clock.utcnow)
    withdrawn_at = Column(DateTime, nullable=True)
    __table_args__ = (Index("ix_user_consents_user_purpose", "user_id", "purpose"),)


class PlanApplication(Base):
    """The workouts a chat plan card created: the idempotency record of ``POST /workouts/plans``."""
    __tablename__ = "plan_applications"
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    card_id = Column(String, primary_key=True)
    workout_ids = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=clock.utcnow)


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


class UserFeedback(Base):
    """Feedback submitted by non-root users, visible to root admins."""
    __tablename__ = "user_feedback"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    message = Column(Text, nullable=False)
    rating = Column(Integer, nullable=True)    # 1–5, optional
    created_at = Column(DateTime, default=clock.utcnow)

    user = relationship("User")


# ---------------------------------------------------------------------------
# AI assistant (GymChat) — persistence owned by the backend so the AI server
# never touches the database directly; it reaches these through the REST API.
# ---------------------------------------------------------------------------

class ChatMessage(Base):
    """Flat AI-chat history: one row per message, ordered by timestamp."""
    __tablename__ = "chat_messages"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = Column(String, nullable=False)
    content = Column(String, nullable=False)
    # Opaque card envelopes of an assistant message (nullable; the AI server owns their schema).
    cards = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=clock.utcnow)
    __table_args__ = (Index("ix_chat_messages_user_created", "user_id", "created_at"),)


class ChatUsage(Base):
    """Append-only log of user message timestamps for AI-chat rate limiting.

    Decoupled from ChatMessage on purpose: clearing the visible chat history
    must not reset the user's message allowance.
    """
    __tablename__ = "chat_usage"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=clock.utcnow)
    # First message of the rate-limit window this row belongs to. The window is
    # anchored at its first message and resets exactly RATE_LIMIT_HOURS later,
    # so every message in the same burst shares one window_start. Nullable for
    # rows created before this column existed (treated as an elapsed window).
    window_start = Column(DateTime, nullable=True)
    __table_args__ = (Index("ix_chat_usage_user_created", "user_id", "created_at"),)


class ChatMemory(Base):
    """Persistent facts the AI assistant has saved about a user (upsert by key)."""
    __tablename__ = "chat_memories"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    key = Column(String, nullable=False)
    value = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=clock.utcnow)
    updated_at = Column(DateTime, nullable=False, default=clock.utcnow)
