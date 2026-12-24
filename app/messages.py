"""User-facing messages of the API in English and Spanish, keyed by a stable ``code``.

The frontend shows some ``detail`` / ``message`` strings to the user. Those keep their original
fields; the API now also answers a ``code`` (and ``params`` when the text has placeholders) so a
client can translate on its own, and renders the text in the request locale: the user's locale,
else ``Accept-Language``. A request that states no locale keeps the original text, so nothing that
read it before changes.
"""
from dataclasses import dataclass
from typing import Optional

from fastapi import Request

from . import catalog


@dataclass(frozen=True)
class Message:
    code: str
    en: str
    es: str
    # Texts raisers still write today, when they differ from ``en`` (matched exactly).
    legacy: tuple[str, ...] = ()

    def render(self, locale: str, **params) -> str:
        text = self.es if locale == "es" else self.en
        return text.format(**params) if params else text


_MESSAGES = [
    Message("AUTH_NOT_AUTHENTICATED", "Not authenticated", "No has iniciado sesión"),
    Message("AUTH_INVALID_CREDENTIALS", "Could not validate credentials", "No se pudo validar la sesión"),
    Message("AUTH_FORBIDDEN", "The user doesn't have enough privileges", "No tienes permisos para hacer esto"),
    Message("AUTH_NO_SESSION", "No active session", "No hay sesión activa", ("No hay sesión activa",)),
    Message("AUTH_USER_NOT_FOUND", "User not found", "Usuario no encontrado", ("Usuario no encontrado",)),
    Message("REQUEST_NOT_FOUND", "Request not found", "Solicitud no encontrada"),
    Message("REQUEST_NOT_YOURS", "Not your request", "Esta solicitud no es tuya"),
    Message("REQUEST_ONLY_PENDING_DELETE", "Only pending requests can be deleted", "Solo se pueden eliminar solicitudes pendientes"),
    Message("REQUEST_ONLY_PENDING_EDIT", "Only pending requests can be edited", "Solo se pueden editar solicitudes pendientes"),
    Message("MUSCLE_NAME_EMPTY", "Muscle name cannot be empty", "El nombre del grupo muscular no puede estar vacío"),
    Message("MUSCLE_EXISTS", "Muscle group already exists", "El grupo muscular ya existe"),
    Message("MUSCLE_NAME_TAKEN", "A muscle group with that name already exists", "Ya existe un grupo muscular con ese nombre"),
    Message("MUSCLE_CREATE_FAILED", "Could not create muscle group", "No se pudo crear el grupo muscular"),
    Message("MUSCLE_NOT_FOUND", "Muscle not found", "Grupo muscular no encontrado"),
    Message("TARGET_MUSCLE_NOT_FOUND", "Target muscle not found", "No se encontró el grupo muscular de destino"),
    Message("EXERCISE_NOT_FOUND", "Exercise not found", "Ejercicio no encontrado"),
    Message("EXERCISE_NAME_EMPTY", "Exercise name cannot be empty", "El nombre del ejercicio no puede estar vacío"),
    Message(
        "EXERCISE_NAME_TAKEN",
        "An exercise with that name already exists",
        "Ya existe un ejercicio con ese nombre",
        ("Exercise with this name already exists",),
    ),
    Message("EXERCISE_NOT_PENDING", "Exercise is not pending", "El ejercicio no está pendiente"),
    Message("MISSING_FIELDS", "Missing required fields", "Faltan campos obligatorios"),
    Message("CALENDAR_NOT_CONNECTED", "Google Calendar not connected.", "Google Calendar no está conectado."),
    Message(
        "CALENDAR_REAUTH_REQUIRED",
        "Google Calendar access denied — please re-authenticate",
        "Acceso a Google Calendar denegado: vuelve a iniciar sesión",
    ),
    Message(
        "EXERCISES_MERGED",
        "Successfully merged {merged} exercises into '{standard_name}'. Updated {workouts} workouts.",
        "Se unificaron {merged} ejercicios en '{standard_name}'. Se actualizaron {workouts} entrenamientos.",
    ),
]

MESSAGES = {m.code: m for m in _MESSAGES}
_BY_TEXT = {text: m for m in _MESSAGES for text in (m.en, *m.legacy) if "{" not in text}


def code_for_text(text: str) -> Optional[str]:
    """The code of a message an endpoint still raises as plain text, if it is in the table."""
    found = _BY_TEXT.get(text)
    return found.code if found else None


def render(code: str, locale: str, **params) -> str:
    return MESSAGES[code].render(locale, **params)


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
