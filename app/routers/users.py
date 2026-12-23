from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import auth, database, models, schemas

router = APIRouter(prefix="/users", tags=["users"])


@router.put("/me/locale", response_model=schemas.UserLocale)
async def set_locale(
    update: schemas.UserLocaleUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Choose the language of the current user (``es`` or ``en``); 422 for anything else."""
    current_user.locale = update.locale
    db.commit()
    return {"locale": current_user.locale}
