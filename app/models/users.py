"""Accounts: the user, the connected services, consents and feedback."""
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text, false
from sqlalchemy.orm import deferred, relationship

from .. import clock
from ..crypto import EncryptedString
from ..database import Base
from .ids import generate_uuid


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


class UserFeedback(Base):
    """Feedback submitted by non-root users, visible to root admins."""
    __tablename__ = "user_feedback"
    id = Column(String, primary_key=True, default=generate_uuid)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    message = Column(Text, nullable=False)
    rating = Column(Integer, nullable=True)    # 1–5, optional
    created_at = Column(DateTime, default=clock.utcnow)

    user = relationship("User")
