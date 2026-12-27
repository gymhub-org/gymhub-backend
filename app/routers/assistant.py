"""AI assistant (GymChat) persistence: chat history, memory and rate-limit usage.

These endpoints own the chat_messages, chat_usage and chat_memories tables so
the AI server never touches the database directly — it reaches them through the
backend REST API like any other client, authenticated with the user's JWT.

Reading and writing need the ``ai_chat`` consent; deleting never does, so withdrawing it does not trap data.
"""

import logging
from datetime import timedelta
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from .. import consents, clock
from .. import auth, database, models, schemas
from ..config import settings
from ..workouts import applied_states

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assistant", tags=["assistant"])


def _is_root(user: models.User) -> bool:
    return bool(user.is_root) or settings.is_root_email(user.email)


def _is_plan(card: dict) -> bool:
    return card.get("kind") == "weekly_plan"


def _with_state(card: dict, states: dict) -> dict:
    """A plan card with the backend's own ``state``; whatever was stored under that key is dropped."""
    if not _is_plan(card):
        return card
    plain = {key: value for key, value in card.items() if key != "state"}
    state = states.get(plain["id"]) if isinstance(plain.get("id"), str) else None
    return {**plain, "state": state} if state else plain


# ---------------------------------------------------------------------------
# Chat history
# ---------------------------------------------------------------------------

@router.get("/history", dependencies=[consents.require(consents.AI_CHAT)], response_model=List[schemas.ChatMessageItem], response_model_exclude_none=True)
def get_history(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return the last CHAT_HISTORY_LIMIT messages for the user, oldest first."""
    rows = (
        db.query(models.ChatMessage)
        .filter(models.ChatMessage.user_id == current_user.id)
        .order_by(models.ChatMessage.created_at.desc())
        .limit(settings.CHAT_HISTORY_LIMIT)
        .all()
    )
    rows.reverse()
    states = applied_states(db, current_user.id, [
        card["id"] for r in rows for card in r.cards or [] if _is_plan(card) and isinstance(card.get("id"), str)
    ])
    # `cards` is omitted when empty so messages without cards keep their exact old shape.
    return [
        {"role": r.role, "content": r.content,
         **({"cards": [_with_state(card, states) for card in r.cards]} if r.cards else {})}
        for r in rows
    ]


@router.post("/history", dependencies=[consents.require(consents.AI_CHAT)], response_model=dict)
def save_message(
    message: schemas.ChatMessageCreate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Persist a chat message. A 'user' message also counts towards the rate limit."""
    now = clock.utcnow()
    db.add(
        models.ChatMessage(
            user_id=current_user.id,
            role=message.role,
            content=message.content,
            cards=message.cards or None,
            created_at=now,
        )
    )
    # Track usage independently of visible history so clearing the chat does
    # not reset the allowance. Root users are never rate-limited, so we skip
    # logging usage rows for them entirely.
    if message.role == "user" and not _is_root(current_user):
        window = timedelta(minutes=settings.CHAT_RATE_LIMIT_MINUTES)
        last = (
            db.query(models.ChatUsage)
            .filter(models.ChatUsage.user_id == current_user.id)
            .order_by(models.ChatUsage.created_at.desc())
            .first()
        )
        # Open a new window when there is no prior usage or the window anchored
        # at its first message has fully elapsed; otherwise stay in the current
        # window. Every message in the same window shares one window_start.
        if last is None or last.window_start is None or now >= last.window_start + window:
            window_start = now
        else:
            window_start = last.window_start
        db.add(
            models.ChatUsage(
                user_id=current_user.id,
                created_at=now,
                window_start=window_start,
            )
        )
    db.commit()
    return {"ok": True}


@router.delete("/history", status_code=status.HTTP_204_NO_CONTENT)
def clear_history(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Delete the user's entire chat history (rate-limit usage is preserved)."""
    db.query(models.ChatMessage).filter(
        models.ChatMessage.user_id == current_user.id
    ).delete()
    db.commit()


# ---------------------------------------------------------------------------
# Rate-limit usage
# ---------------------------------------------------------------------------

@router.get("/usage", dependencies=[consents.require(consents.AI_CHAT)], response_model=schemas.ChatUsageInfo)
def get_usage(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return the user's message usage in the current rate-limit window.

    The window is a fixed window anchored at its first message: it allows
    CHAT_RATE_LIMIT_COUNT messages and resets exactly CHAT_RATE_LIMIT_MINUTES
    after that first message. Root users are exempt (no limit).
    """
    if _is_root(current_user):
        return {"used": 0, "limit": None, "reset_at": None, "is_root": True}

    now = clock.utcnow()
    window = timedelta(minutes=settings.CHAT_RATE_LIMIT_MINUTES)
    last = (
        db.query(models.ChatUsage)
        .filter(models.ChatUsage.user_id == current_user.id)
        .order_by(models.ChatUsage.created_at.desc())
        .first()
    )
    # No usage yet, or the window anchored at the first message has elapsed:
    # the allowance is fully reset (a clean reset, not a sliding one).
    if last is None or last.window_start is None or now >= last.window_start + window:
        return {"used": 0, "limit": settings.CHAT_RATE_LIMIT_COUNT, "reset_at": None, "is_root": False}

    window_start = last.window_start
    used = (
        db.query(models.ChatUsage)
        .filter(
            models.ChatUsage.user_id == current_user.id,
            models.ChatUsage.window_start == window_start,
        )
        .count()
    )
    reset_at = (window_start + window).isoformat() + "Z"
    return {"used": used, "limit": settings.CHAT_RATE_LIMIT_COUNT, "reset_at": reset_at, "is_root": False}


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

@router.get("/memory", dependencies=[consents.require(consents.AI_CHAT)], response_model=List[schemas.ChatMemoryItem])
def get_memories(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return all stored memory facts for the user, oldest first."""
    rows = (
        db.query(models.ChatMemory)
        .filter(models.ChatMemory.user_id == current_user.id)
        .order_by(models.ChatMemory.created_at.asc())
        .all()
    )
    return [
        {"id": r.id, "key": r.key, "value": r.value, "created_at": str(r.created_at)}
        for r in rows
    ]


@router.post("/memory", dependencies=[consents.require(consents.AI_CHAT)], response_model=schemas.ChatMemoryItem)
def save_memory(
    memory: schemas.ChatMemoryCreate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Upsert a memory fact by key for the user."""
    now = clock.utcnow()
    existing = (
        db.query(models.ChatMemory)
        .filter(
            models.ChatMemory.user_id == current_user.id,
            models.ChatMemory.key == memory.key,
        )
        .first()
    )
    if existing:
        existing.value = memory.value
        existing.updated_at = now
        db.commit()
        db.refresh(existing)
        return {"id": existing.id, "key": existing.key, "value": existing.value, "created_at": str(existing.created_at)}

    mem = models.ChatMemory(
        user_id=current_user.id,
        key=memory.key,
        value=memory.value,
        created_at=now,
        updated_at=now,
    )
    db.add(mem)
    db.commit()
    db.refresh(mem)
    return {"id": mem.id, "key": mem.key, "value": mem.value, "created_at": str(mem.created_at)}


@router.delete("/memory/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_memory(
    memory_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Delete one of the user's memory facts."""
    mem = (
        db.query(models.ChatMemory)
        .filter(
            models.ChatMemory.id == memory_id,
            models.ChatMemory.user_id == current_user.id,
        )
        .first()
    )
    if not mem:
        raise HTTPException(status_code=404, detail="Memory not found")
    db.delete(mem)
    db.commit()
