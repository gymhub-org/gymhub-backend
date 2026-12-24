"""The locale of a request, as a dependency: ``?lang=`` -> the user's locale -> ``Accept-Language`` -> ``en``."""
from fastapi import Depends, Request

from . import auth, catalog, models


async def request_locale(request: Request, current_user: models.User = Depends(auth.get_current_user)) -> str:
    return catalog.resolve_locale(
        request.query_params.get("lang"), current_user.locale, request.headers.get("accept-language")
    )
