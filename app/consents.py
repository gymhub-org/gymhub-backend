"""Consent of a user to each purpose of data processing (GDPR articles 7 and 9).

A consent counts only while it is not withdrawn and was given to the current version of the text of its
purpose. Raise a version in ``CURRENT_VERSIONS`` when the text changes: everyone is then asked again.
Rows are never overwritten, so what was accepted and when stays provable.
"""
from typing import Literal, Optional, get_args

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from . import auth, clock, database, models

Purpose = Literal["health_sync", "ai_chat", "ai_health_data"]
HEALTH_SYNC: Purpose = "health_sync"
AI_CHAT: Purpose = "ai_chat"
# Sending health data to the AI model. The AI server reads it; chat itself works without it.
AI_HEALTH_DATA: Purpose = "ai_health_data"

CURRENT_VERSIONS: dict[str, str] = {purpose: "1" for purpose in get_args(Purpose)}


def _latest(db: Session, user_id: str, purpose: str) -> Optional[models.UserConsent]:
    return (
        db.query(models.UserConsent)
        .filter(models.UserConsent.user_id == user_id, models.UserConsent.purpose == purpose)
        .order_by(models.UserConsent.granted_at.desc())
        .first()
    )


def _counts(row: Optional[models.UserConsent]) -> bool:
    return bool(row and row.withdrawn_at is None and row.version == CURRENT_VERSIONS[row.purpose])


def has_consent(db: Session, user_id: str, purpose: Purpose) -> bool:
    return _counts(_latest(db, user_id, purpose))


def state(db: Session, user_id: str, purpose: str) -> dict:
    """What ``GET /users/me/consents`` says about one purpose: its latest grant, if any."""
    row = _latest(db, user_id, purpose)
    return {
        "purpose": purpose,
        "current_version": CURRENT_VERSIONS[purpose],
        "granted": _counts(row),
        "granted_version": row.version if row else None,
        "granted_at": row.granted_at if row else None,
        "withdrawn_at": row.withdrawn_at if row else None,
    }


def grant(db: Session, user_id: str, purpose: Purpose) -> None:
    """Record consent to the current version. Nothing changes if it is already in force."""
    if has_consent(db, user_id, purpose):
        return
    db.add(
        models.UserConsent(
            user_id=user_id, purpose=purpose, version=CURRENT_VERSIONS[purpose], granted_at=clock.utcnow()
        )
    )
    db.commit()


def withdraw(db: Session, user_id: str, purpose: Purpose) -> None:
    db.query(models.UserConsent).filter(
        models.UserConsent.user_id == user_id,
        models.UserConsent.purpose == purpose,
        models.UserConsent.withdrawn_at.is_(None),
    ).update({"withdrawn_at": clock.utcnow()})
    db.commit()


def require(purpose: Purpose):
    """Route dependency: 403 ``consent_required`` unless the signed-in user consents to ``purpose``."""

    def check(
        current_user: models.User = Depends(auth.get_current_user),
        db: Session = Depends(database.get_db),
    ) -> None:
        if not has_consent(db, current_user.id, purpose):
            raise HTTPException(status_code=403, detail={"code": "consent_required", "purpose": purpose})

    return Depends(check)
