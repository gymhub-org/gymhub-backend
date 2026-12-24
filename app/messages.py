"""User-facing messages of the API, keyed by a stable ``code``; the texts live in ``i18n/locales/<locale>/messages.json``.

The frontend shows some ``detail`` / ``message`` strings to the user. Those keep their original
fields; the API now also answers a ``code`` (and ``params`` when the text has placeholders) so a
client can translate on its own, and renders the text in the request locale: the user's locale,
else ``Accept-Language``. A request that states no locale keeps the original text, so nothing that
read it before changes.
"""
from typing import Optional

from fastapi import HTTPException, Request

from . import catalog, i18n


# Texts raisers still write today, when they differ from the English text (matched exactly).
_LEGACY = {
    "AUTH_NO_SESSION": ("No hay sesión activa",),
    "AUTH_USER_NOT_FOUND": ("Usuario no encontrado",),
    "EXERCISE_NAME_TAKEN": ("Exercise with this name already exists",),
    "AUTH_INVALID_TOKEN": ("Token inválido",),
    "HEALTH_NOT_CONNECTED": ("Health provider not connected.",),
    "DATABASE_CLEARED": ("Base de datos limpiada correctamente",),
    "SESSION_CLOSED": ("Sesión cerrada",),
}


def codes() -> list[str]:
    """Every message code: the keys of the English file, the reference every locale falls back to."""
    return list(i18n.messages_for(i18n.DEFAULT_LOCALE))


_text_table: dict = {}


def _by_text() -> dict[str, str]:
    if _text_table.get("root") != i18n.LOCALES_DIR:
        _text_table.update(root=i18n.LOCALES_DIR, table=_build_text_table())
    return _text_table["table"]


def _build_text_table() -> dict[str, str]:
    english = i18n.messages_for(i18n.DEFAULT_LOCALE)
    table = {text: code for code, text in english.items() if "{" not in text}
    for code, texts in _LEGACY.items():
        table.update({text: code for text in texts})
    return table


def code_for_text(text: str) -> Optional[str]:
    """The code of a message an endpoint still raises as plain text, if it is in the table."""
    return _by_text().get(text)


def render(code: str, locale: str, **params) -> str:
    text = i18n.message_text(code, locale)
    return text.format(**params) if params else text


def stated_locale(user_locale: Optional[str], accept_language: Optional[str]) -> Optional[str]:
    """The locale the request asks for (user's, else ``Accept-Language``), or ``None`` when it states none."""
    if user_locale and catalog.locale_from_tag(user_locale):
        return catalog.resolve_locale(None, user_locale, None)
    if accept_language:
        return catalog.resolve_locale(None, None, accept_language)
    return None


def request_locale(request: Request) -> Optional[str]:
    """Locale stated by ``request``: the authenticated user's (set by ``auth``), else its header."""
    return stated_locale(getattr(request.state, "user_locale", None), request.headers.get("accept-language"))


def message_fields(code: str, locale: Optional[str], original: Optional[str] = None, **params) -> dict:
    """``{"message", "code", "params"?}``: text in ``locale``; the ``original`` text when no locale is stated."""
    text = original if (locale is None and original is not None) else render(code, locale or "en", **params)
    fields = {"message": text, "code": code}
    if params:
        fields["params"] = params
    return fields


def part_list(parts: list[tuple[str, int]], locale: str) -> str:
    """The comma-separated ``parts`` (``(code, count)``) in ``locale``."""
    return ", ".join(render(code, locale, n=n) for code, n in parts)


class CodedHTTPException(HTTPException):
    """An HTTP error whose text has placeholders: the handler renders ``code`` in the request locale."""

    def __init__(self, status_code: int, code: str, **params):
        super().__init__(status_code=status_code, detail=render(code, "en", **params))
        self.code = code
        self.params = params


def calendar_sync_summary(
    locale: Optional[str], sync_type: str, processed: int, deleted: int, kept_unchanged: int
) -> dict:
    """``{"message", "code"}`` of a calendar import: the summary text, in ``locale`` (English when none)."""
    code = "CALENDAR_SYNC_INCREMENTAL" if sync_type == "incremental" else "CALENDAR_SYNC_FULL"
    use = locale or "en"
    pieces = [render(code, use, processed=processed)]
    if deleted > 0:
        pieces.append(render("CALENDAR_SYNC_DELETED", use, deleted=deleted))
    if kept_unchanged > 0:
        pieces.append(render("CALENDAR_SYNC_KEPT", use, kept_unchanged=kept_unchanged))
    return {"message": " ".join(pieces), "code": code}


def health_sync_summary(
    locale: Optional[str], matched: int, calendar_updated: int, rematched: int, not_found: int, failed: int, pending: int
) -> dict:
    """``{"message", "code"}`` of a health bulk sync: its counts as text, in ``locale`` (English when none)."""
    parts = [("HEALTH_SYNC_MATCHED", matched)]
    if matched > 0:
        parts.append(("HEALTH_SYNC_CALENDAR_UPDATED", calendar_updated))
    parts += [
        ("HEALTH_SYNC_REMATCHED", rematched),
        ("HEALTH_SYNC_NOT_FOUND", not_found),
        ("HEALTH_SYNC_FAILED", failed),
        ("HEALTH_SYNC_PENDING", pending),
    ]
    shown = [(code, n) for code, n in parts if n > 0]
    use = locale or "en"
    if not shown:
        return {"message": render("HEALTH_SYNC_NONE", use), "code": "HEALTH_SYNC_NONE"}
    return {"message": render("HEALTH_SYNC_PARTS", use, parts=part_list(shown, use)), "code": "HEALTH_SYNC_PARTS"}


def health_create_summary(locale: Optional[str], added: int, failed: int) -> dict:
    """``{"message", "code"}`` of the create-missing health sync, in ``locale`` (English when none)."""
    use = locale or "en"
    shown = [(c, n) for c, n in (("HEALTH_CREATE_ADDED", added), ("HEALTH_SYNC_FAILED", failed)) if n > 0]
    if not shown:
        return {"message": render("HEALTH_CREATE_NONE", use), "code": "HEALTH_CREATE_NONE"}
    return {"message": render("HEALTH_CREATE_PARTS", use, parts=part_list(shown, use)), "code": "HEALTH_CREATE_PARTS"}
