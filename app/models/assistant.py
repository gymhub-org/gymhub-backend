"""AI assistant (GymChat). The backend owns the persistence, so the AI server never touches the
database: it reaches these through the REST API."""
from sqlalchemy import Column, DateTime, ForeignKey, Index, JSON, String, Text

from .. import clock
from ..database import Base
from .ids import generate_uuid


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
