from typing import get_args

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import auth, consents, database, models, schemas

router = APIRouter(prefix="/users", tags=["users"])


@router.put("/me/locale", response_model=schemas.UserLocale)
def set_locale(
    update: schemas.UserLocaleUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Choose the language of the current user (``es`` or ``en``); 422 for anything else."""
    current_user.locale = update.locale
    db.commit()
    return {"locale": current_user.locale}


@router.get("/me/consents", response_model=schemas.ConsentList)
def list_consents(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Every purpose with the current state of the user's consent to it."""
    return {"consents": [consents.state(db, current_user.id, p) for p in get_args(consents.Purpose)]}


@router.put("/me/consents/{purpose}", response_model=schemas.ConsentState)
def grant_consent(
    purpose: consents.Purpose,
    body: schemas.ConsentGrant,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Consent to the current text of a purpose; 422 for any other version."""
    if body.version != consents.CURRENT_VERSIONS[purpose]:
        raise HTTPException(status_code=422, detail="That is not the current version of the consent text")
    consents.grant(db, current_user.id, purpose)
    return consents.state(db, current_user.id, purpose)


@router.delete("/me/consents/{purpose}", response_model=schemas.ConsentState)
def withdraw_consent(
    purpose: consents.Purpose,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Withdraw consent; it takes effect on the next request and the history is kept."""
    consents.withdraw(db, current_user.id, purpose)
    return consents.state(db, current_user.id, purpose)
