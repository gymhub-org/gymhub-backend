import json
import logging
import os
from contextlib import asynccontextmanager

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
from .config import settings  # noqa: E402
from . import crypto  # noqa: E402
from . import messages  # noqa: E402
from . import retention  # noqa: E402
from . import catalog  # noqa: E402, F401  (registers the catalog tables and insert hooks)
from .routers import analytics, assistant, auth_health, auth_routes, exercise_requests, exercises, feedback, health_metrics, locales, users, weight, workout_health_sync, workouts  # noqa: E402
from .log_safety import RedactExceptionMessages  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
# Unhandled errors are logged here and again by uvicorn; neither may repeat an exception message.
for _name in (__name__, "uvicorn.error"):
    logging.getLogger(_name).addFilter(RedactExceptionMessages())

# Every sign-in stores OAuth tokens, and they are never stored in plain text: without a usable key, stop here.
crypto.require_key()

if _missing_health_env := settings.health_config_problems():
    logger.error("Google Health is the health provider but these variables are not set: %s", ", ".join(_missing_health_env))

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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with retention.scheduled():  # the daily chat retention; never delays the start
        yield


app = FastAPI(title="GymHub Backend v2", lifespan=lifespan, **api_docs_config(settings.IS_PRODUCTION))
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
