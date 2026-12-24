"""The locale of a request, as a dependency: ``?lang=`` -> the user's locale -> ``Accept-Language`` -> ``en``."""
from typing import Optional

from fastapi import Depends, Request

from . import auth, catalog, messages, models


async def request_locale(request: Request, current_user: models.User = Depends(auth.get_current_user)) -> str:
    return catalog.resolve_locale(
        request.query_params.get("lang"), current_user.locale, request.headers.get("accept-language")
    )


async def stated_locale(request: Request, current_user: models.User = Depends(auth.get_current_user)) -> Optional[str]:
    """The locale the request states (the user's, else ``Accept-Language``), ``None`` when it states none."""
    return messages.stated_locale(current_user.locale, request.headers.get("accept-language"))
