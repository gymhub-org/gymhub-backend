"""User-facing messages of the API in English and Spanish, keyed by a stable ``code``.

The frontend shows some ``detail`` / ``message`` strings to the user. Those keep their original
fields; the API now also answers a ``code`` (and ``params`` when the text has placeholders) so a
client can translate on its own, and renders the text in the request locale: the user's locale,
else ``Accept-Language``. A request that states no locale keeps the original text, so nothing that
read it before changes.
"""
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException, Request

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
    Message("AUTH_INVALID_TOKEN", "Invalid token", "Token inválido", ("Token inválido",)),
    Message("AUTH_INVALID_OAUTH_STATE", "Invalid OAuth state", "Estado de OAuth no válido"),
    Message("AUTH_GOOGLE_EXCHANGE_FAILED", "Could not exchange the Google code", "No se pudo canjear el código de Google"),
    Message("RATE_LIMITED", "Too many requests: try again in a moment", "Demasiadas solicitudes: inténtalo de nuevo en un momento"),
    Message("MEMORY_NOT_FOUND", "Memory not found", "Recuerdo no encontrado"),
    Message("ENTRY_NOT_FOUND", "Entry not found", "Registro no encontrado"),
    Message("WORKOUT_NOT_FOUND", "Workout not found", "Entrenamiento no encontrado"),
    Message(
        "HEALTH_NOT_CONNECTED",
        "Health provider not connected",
        "El proveedor de salud no está conectado",
        ("Health provider not connected.",),
    ),
    Message(
        "HEALTH_TOKEN_INVALID",
        "Health provider not connected or token invalid",
        "El proveedor de salud no está conectado o el token no es válido",
    ),
    Message(
        "HEALTH_NO_MATCHING_ACTIVITY",
        "No matching health activity found for this workout time",
        "No hay ninguna actividad de salud que coincida con el horario de este entrenamiento",
    ),
    Message("GPS_ROUTE_UNAVAILABLE", "No GPS route available for this workout", "Este entrenamiento no tiene ruta GPS"),
    Message(
        "GPS_NO_TRACKPOINTS",
        "No GPS trackpoints found — reconnect the health provider with location scope",
        "No se encontraron puntos GPS: reconecta el proveedor de salud con permiso de ubicación",
    ),
    Message(
        "GOOGLE_CREDENTIALS_MISSING",
        "Google credentials missing — please re-authenticate",
        "Faltan las credenciales de Google: vuelve a iniciar sesión",
    ),
    Message(
        "GOOGLE_CREDENTIALS_EXPIRED",
        "Google credentials expired — please re-authenticate",
        "Las credenciales de Google han caducado: vuelve a iniciar sesión",
    ),
    Message(
        "GOOGLE_REFRESH_FAILED",
        "Could not refresh Google credentials.",
        "No se pudieron renovar las credenciales de Google.",
    ),
    Message("CALENDAR_CREATE_FAILED", "Failed to create calendar", "No se pudo crear el calendario"),
    Message("CALENDARS_FETCH_FAILED", "Failed to fetch calendars", "No se pudieron cargar los calendarios"),
    Message("CALENDAR_EVENTS_FETCH_FAILED", "Failed to fetch calendar events", "No se pudieron cargar los eventos del calendario"),
    Message(
        "MUSCLE_IN_USE",
        "Muscle group '{name}' is in use by {sets} set(s) from {users} user(s); nothing was deleted",
        "El grupo muscular '{name}' está en uso en {sets} serie(s) de {users} usuario(s); no se eliminó nada",
    ),
    Message(
        "EXERCISE_IN_USE",
        "Exercise '{name}' is in use by {sets} set(s) from {users} user(s); nothing was deleted",
        "El ejercicio '{name}' está en uso en {sets} serie(s) de {users} usuario(s); no se eliminó nada",
    ),
    Message("MUSCLE_DELETED", "Muscle group '{name}' deleted", "Grupo muscular '{name}' eliminado"),
    Message("EXERCISE_DELETED", "Exercise '{name}' deleted", "Ejercicio '{name}' eliminado"),
    Message("DATABASE_CLEARED", "Database cleared", "Base de datos limpiada correctamente", ("Base de datos limpiada correctamente",)),
    Message("SESSION_CLOSED", "Signed out", "Sesión cerrada", ("Sesión cerrada",)),
    Message("HEALTH_DISCONNECTED", "Google Health disconnected", "Google Health desconectado"),
    Message("CALENDAR_UPDATED", "Calendar updated", "Calendario actualizado"),
    Message("WORKOUT_DELETED", "Workout deleted", "Entrenamiento eliminado"),
    Message(
        "CALENDAR_SYNC_FULL",
        "Successfully synced {processed} workouts from Google Calendar (full)",
        "Se sincronizaron {processed} entrenamientos desde Google Calendar (completa)",
    ),
    Message(
        "CALENDAR_SYNC_INCREMENTAL",
        "Successfully synced {processed} workouts from Google Calendar (incremental)",
        "Se sincronizaron {processed} entrenamientos desde Google Calendar (incremental)",
    ),
    Message("CALENDAR_SYNC_DELETED", "(deleted {deleted} orphaned workouts)", "({deleted} entrenamientos huérfanos eliminados)"),
    Message(
        "CALENDAR_SYNC_KEPT",
        "({kept_unchanged} kept unchanged: unrecognised exercise lines in the event)",
        "({kept_unchanged} se dejaron sin cambios: líneas de ejercicio no reconocidas en el evento)",
    ),
    Message("HEALTH_SYNC_NONE", "Health sync completed.", "Sincronización de salud completada."),
    Message("HEALTH_SYNC_PARTS", "Health sync: {parts}.", "Sincronización de salud: {parts}."),
    Message("HEALTH_SYNC_MATCHED", "{n} matched", "{n} emparejado(s)"),
    Message("HEALTH_SYNC_CALENDAR_UPDATED", "{n} updated in Calendar", "{n} actualizado(s) en Calendar"),
    Message("HEALTH_SYNC_REMATCHED", "{n} re-matched (new data)", "{n} re-emparejado(s) (datos nuevos)"),
    Message("HEALTH_SYNC_NOT_FOUND", "{n} without a match", "{n} sin coincidencia"),
    Message("HEALTH_SYNC_FAILED", "{n} failed", "{n} con error"),
    Message("HEALTH_SYNC_PENDING", "{n} pending (rate limit)", "{n} pendientes (límite de peticiones)"),
    Message("HEALTH_CREATE_NONE", "No new health activities found.", "No se encontraron actividades de salud nuevas."),
    Message("HEALTH_CREATE_PARTS", "Health activity sync: {parts}.", "Sincronización de actividades de salud: {parts}."),
    Message("HEALTH_CREATE_ADDED", "{n} activity(ies) added to the calendar", "{n} actividad(es) añadida(s) al calendario"),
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
