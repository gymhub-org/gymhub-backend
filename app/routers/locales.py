from fastapi import APIRouter

from .. import i18n, schemas

router = APIRouter(tags=["locales"])


@router.get("/locales", response_model=list[schemas.LocaleInfo])
def list_locales():
    """The languages the API supports (one folder each under ``app/i18n/locales``). Public."""
    return [schemas.LocaleInfo(code=loc.code, native_name=loc.native_name, tag=loc.tag) for loc in i18n.locales()]
