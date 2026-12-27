from typing import Optional, get_args

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from .. import account, auth, consents, database, export, messages, models, schemas
from ..locale import stated_locale

router = APIRouter(prefix="/users", tags=["users"])


@router.delete("/me", response_model=schemas.AccountDeleted)
def delete_account(
    body: schemas.AccountDeletion,
    response: Response,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """Delete the account and everything that belongs to it; it cannot be undone.

    Google being unreachable does not stop it. The shared catalog stays.
    """
    events = {"deleted": 0, "not_deleted": 0}
    # Events first: revoking the tokens would leave no way to delete them.
    if body.delete_calendar_events:
        events = account.delete_calendar_events(db, current_user)
    account.revoke_google_grants(db, current_user)
    locale = locale or current_user.locale
    account.delete_rows(db, current_user.id)
    auth.clear_refresh_cookie(response)
    message = messages.message_fields("ACCOUNT_DELETED", locale, "Account deleted")
    return {**message, "calendar_events": events}


@router.get("/me/export")
def export_data(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Download everything the user owns as a versioned JSON document; no tokens or internal fields."""
    return StreamingResponse(
        export.export_stream(db, current_user),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="gymhub-export.json"'},
    )


@router.put("/me/calendar-health-metrics", response_model=schemas.CalendarHealthSetting)
def set_calendar_health_metrics(
    update: schemas.CalendarHealthSetting,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Allow or forbid health values in Calendar events; off by default."""
    current_user.calendar_health_metrics = update.calendar_health_metrics
    db.commit()
    return {"calendar_health_metrics": current_user.calendar_health_metrics}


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
