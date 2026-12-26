import json
import logging
import os
import re

from dotenv import load_dotenv

# Must run before any router imports — routers read settings at module level
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))

from fastapi import FastAPI  # noqa: E402
from fastapi.exception_handlers import http_exception_handler  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402
from slowapi import Limiter, _rate_limit_exceeded_handler  # noqa: E402
from slowapi.errors import RateLimitExceeded  # noqa: E402
from slowapi.middleware import SlowAPIMiddleware  # noqa: E402
from slowapi.util import get_remote_address  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from .config import settings  # noqa: E402
from .database import Base, SessionLocal, engine # noqa: E402
from . import messages  # noqa: E402
from . import indexes  # noqa: E402
from . import crypto  # noqa: E402
from . import startup_lock  # noqa: E402
from . import token_migration  # noqa: E402
from . import catalog  # noqa: E402  (registers the catalog tables and insert hooks before create_all)
from .routers import analytics, assistant, auth_health, auth_routes, exercise_requests, exercises, feedback, health_metrics, locales, users, weight, workout_health_sync, workouts  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Every sign-in stores OAuth tokens, and they are never stored in plain text: without a usable key, stop
# here, before the database is touched.
crypto.require_key()

# Several workers run this module's startup sequence: one at a time (PostgreSQL advisory lock).
_startup_lock = startup_lock.acquire(engine)

Base.metadata.create_all(bind=engine)

if _missing_health_env := settings.health_config_problems():
    logger.error("Google Health is the health provider but these variables are not set: %s", ", ".join(_missing_health_env))

# Lightweight additive column migrations for deployments whose schema predates
# a column. Every (table, column, type) here is a hardcoded constant defined in
# source — never user input — so this is not a SQL-injection vector. As
# defense-in-depth we still validate each identifier against a strict pattern
# before composing any DDL, and reject anything that does not match.
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLUMN_MIGRATIONS = [
    ("exercises", "video_url_1", "TEXT"),
    ("exercises", "video_url_2", "TEXT"),
    ("exercises", "image_url", "TEXT"),
    ("exercises", "media_fetched_at", "TIMESTAMP"),
    ("users", "height_cm", "FLOAT"),
    ("chat_usage", "window_start", "TIMESTAMP"),
    ("chat_messages", "cards", "JSON"),
    ("fitbit_data", "calendar_fix_applied", "BOOLEAN"),
]

# Provider-neutral health columns. Rows that predate them are legacy Fitbit data.
_HEALTH_COLUMN_MIGRATIONS = [
    ("user_tokens", "health_user_id", "VARCHAR"),
    ("user_tokens", "health_legacy_user_id", "VARCHAR"),
    ("user_tokens", "health_access_token", "VARCHAR"),
    ("user_tokens", "health_refresh_token", "VARCHAR"),
    ("user_tokens", "health_token_expires_at", "TIMESTAMP"),
    ("user_tokens", "health_scopes", "VARCHAR"),
    ("user_tokens", "health_last_synced_at", "TIMESTAMP"),
    ("sleep_logs", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("sleep_logs", "external_id", "VARCHAR"),
    ("daily_health", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("fitbit_data", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("fitbit_data", "external_id", "VARCHAR"),
]


def _add_column_if_missing(conn, table: str, column: str, col_type: str) -> None:
    """Add a column via ALTER TABLE, ignoring the error if it already exists.

    Identifiers are validated against `_SAFE_IDENTIFIER` first; the column type
    comes from the trusted constant list above, so no value is interpolated
    from external input.
    """
    if not (_SAFE_IDENTIFIER.match(table) and _SAFE_IDENTIFIER.match(column)):
        raise ValueError(f"Unsafe identifier in migration: {table}.{column}")
    try:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
        conn.commit()
    except SQLAlchemyError:
        # Column already present (or otherwise non-applicable) — safe to skip.
        conn.rollback()


def apply_health_migrations(conn) -> None:
    """Add the neutral health columns and backfill ``external_id`` from legacy ids.

    Idempotent: safe to run on every startup.
    """
    for table, column, col_type in _HEALTH_COLUMN_MIGRATIONS:
        _add_column_if_missing(conn, table, column, col_type)
    for table in ("sleep_logs", "fitbit_data"):
        try:
            conn.execute(text(
                f"UPDATE {table} SET external_id = fitbit_log_id "
                "WHERE external_id IS NULL AND fitbit_log_id IS NOT NULL"
            ))
            conn.commit()
        except SQLAlchemyError:
            conn.rollback()


with engine.connect() as conn:
    for _table, _column, _type in _COLUMN_MIGRATIONS:
        _add_column_if_missing(conn, _table, _column, _type)
    apply_health_migrations(conn)
    token_migration.encrypt_calendar_tokens(conn)
    # The ORM selects the catalog columns, so they must exist before anything queries it.
    catalog.ensure_catalog_schema(conn)
    try:
        conn.execute(text(
            "ALTER TABLE exercise_requests ADD COLUMN exercise_id VARCHAR "
            "REFERENCES exercises(id) ON DELETE SET NULL"
        ))
        conn.commit()
    except SQLAlchemyError:
        conn.rollback()
    # Backfill: create missing exercises for approved requests where exercise_id is NULL
    try:
        orphans = conn.execute(text(
            "SELECT er.id, er.type, er.exercise_name, er.muscle_id, er.muscle_name "
            "FROM exercise_requests er "
            "WHERE er.status = 'approved' AND er.exercise_id IS NULL"
        )).fetchall()
        for row in orphans:
            existing = conn.execute(
                text("SELECT id FROM exercises WHERE name = :name"),
                {"name": row.exercise_name},
            ).fetchone()
            if existing:
                ex_id = existing[0]
            else:
                muscle_id = row.muscle_id
                if not muscle_id and row.muscle_name:
                    m = conn.execute(
                        text("SELECT id FROM muscles WHERE name = :n"),
                        {"n": row.muscle_name},
                    ).fetchone()
                    if m:
                        muscle_id = m[0]
                if not muscle_id:
                    continue
                import uuid as _uuid
                ex_id = str(_uuid.uuid4())
                conn.execute(
                    text("INSERT INTO exercises (id, name, muscle_id) VALUES (:id, :name, :muscle_id)"),
                    {"id": ex_id, "name": row.exercise_name, "muscle_id": muscle_id},
                )
            conn.execute(
                text("UPDATE exercise_requests SET exercise_id = :ex_id WHERE id = :req_id"),
                {"ex_id": ex_id, "req_id": row.id},
            )
        conn.commit()
    except Exception:  # deliberate: startup migration: never stop the API from starting
        conn.rollback()

_rate_limits = [] if settings.TESTING else ["60/minute"]
limiter = Limiter(key_func=get_remote_address, default_limits=_rate_limits)

def _is_client_disconnect(exc: BaseException) -> bool:
    """True when *exc* (or every leaf of an ExceptionGroup) is a client
    disconnect — the browser closing the connection mid-response. These are
    not server errors and must not be logged as unhandled exceptions."""
    sub = getattr(exc, "exceptions", None)
    if sub:
        return all(_is_client_disconnect(e) for e in sub)
    return type(exc).__name__ in ("ClientDisconnect", "ClientDisconnected")


class SuppressClientDisconnectMiddleware:
    """Swallow client-disconnect errors so a browser closing a connection
    mid-response (closing the chat panel, reloading, navigating away) does not
    bubble up as a noisy unhandled-exception traceback. Any other exception is
    re-raised untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        except BaseException as exc:
            if _is_client_disconnect(exc):
                return
            raise


def api_docs_config(is_production: bool) -> dict:
    """Return FastAPI kwargs that hide Swagger UI, ReDoc and the OpenAPI schema in production."""
    if not is_production:
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


with SessionLocal() as _seed_db:
    catalog.seed_muscles(_seed_db)

with engine.connect() as _catalog_conn:
    catalog.apply_catalog_migrations(_catalog_conn)
    indexes.ensure_indexes(_catalog_conn)

# Translated names and steps of the library exercises (every locale folder with a catalog.json) (idempotent; does nothing until the library is imported)
catalog.load_all_translations(SessionLocal)

startup_lock.release(_startup_lock)

app = FastAPI(title="GymHub Backend v2", **api_docs_config(settings.IS_PRODUCTION))
app.state.limiter = limiter


def _rate_limited(request, exc):
    """The 429 of ``slowapi`` with a stable code and a text in the request locale."""
    response = _rate_limit_exceeded_handler(request, exc)
    text = messages.render("RATE_LIMITED", messages.request_locale(request) or "en")
    body = {"detail": text, "code": "RATE_LIMITED"}
    response.body = json.dumps(body).encode()
    response.headers["content-length"] = str(len(response.body))
    return response


app.add_exception_handler(RateLimitExceeded, _rate_limited)

# CORS configuration
FRONTEND_URL = settings.FRONTEND_URL
origins = list(
    {
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        FRONTEND_URL,
    }
)

app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Added last so it is the outermost user middleware: it catches client
# disconnects propagating from the inner layers before they reach the error
# middleware and uvicorn.
app.add_middleware(SuppressClientDisconnectMiddleware)

@app.exception_handler(StarletteHTTPException)
async def http_exception_with_code(request, exc):
    """Add a stable ``code`` to the errors whose text is in ``app.messages``, in the request locale.

    The ``detail`` field stays; it is rendered in the locale the request states (user's, else
    ``Accept-Language``) and left as raised when it states none.
    """
    if isinstance(exc, messages.CodedHTTPException):
        locale = messages.request_locale(request)
        content = messages.message_fields(exc.code, locale, exc.detail, **exc.params)
        content = {"detail": content["message"], "code": exc.code, **({"params": exc.params} if exc.params else {})}
        return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)
    if isinstance(exc.detail, str):
        code = messages.code_for_text(exc.detail)
        if code:
            locale = messages.request_locale(request)
            detail = messages.render(code, locale) if locale else exc.detail
            return JSONResponse(
                status_code=exc.status_code, content={"detail": detail, "code": code}, headers=exc.headers
            )
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    # A client that disconnects mid-response is not a server error; stay quiet
    # and do not attempt to write to a closed connection.
    if _is_client_disconnect(exc):
        return Response(status_code=204)

    logger.exception("Unhandled exception")

    # Ensure CORS headers are present even on error
    origin = request.headers.get("origin")
    headers = {}
    if origin in origins:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"

    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
        headers=headers
    )

# Include routers — workout_health_sync before workouts so specific paths match before /{workout_id}
app.include_router(auth_routes.router)
app.include_router(users.router)
app.include_router(auth_health.router)
app.include_router(exercises.router)
app.include_router(exercise_requests.router)
app.include_router(health_metrics.router)
app.include_router(workout_health_sync.router)
app.include_router(workouts.router)
app.include_router(analytics.router)
app.include_router(weight.router)
app.include_router(feedback.router)
app.include_router(locales.router)
app.include_router(assistant.router)

@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "service": "gymhub-backend",
        "version": settings.APP_VERSION,
        "commit": settings.GIT_COMMIT,
    }
