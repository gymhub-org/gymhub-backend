"""OAuth routes of the Google Health connection (``/auth/health``).

The provider is always ``google`` here. Tokens are stored encrypted in the neutral ``health_*``
columns of ``UserTokens``.
"""
import logging
from datetime import timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .. import clock
from .. import auth, database, messages, models, schemas
from ..locale import stated_locale
from ..health import HealthProviderError, get_health_provider
from ..health.google_health import SCOPES
from ..config import settings

logger = logging.getLogger(__name__)

FRONTEND_URL = settings.FRONTEND_URL
PROVIDER = "google"
# The location scope is optional (routes only); losing any other scope breaks the sync.
CORE_SCOPES = SCOPES[:3]
LOCATION_SCOPE = SCOPES[3]

router = APIRouter(prefix="/auth/health", tags=["auth"])


def _get_tokens(db: Session, user_id: str) -> Optional[models.UserTokens]:
    return db.query(models.UserTokens).filter(models.UserTokens.user_id == user_id).first()


def _granted(tokens: Optional[models.UserTokens]) -> set[str]:
    return set((tokens.health_scopes or "").split()) if tokens else set()


def _error_redirect(reason: str) -> RedirectResponse:
    return RedirectResponse(url=f"{FRONTEND_URL}/health-error?reason={quote(reason, safe='')}")


@router.get("")
def health_auth_init(current_user: models.User = Depends(auth.get_current_user)):
    """Return the Google authorization URL (also used to grant newly required scopes)."""
    provider = get_health_provider(None, models.UserTokens(), PROVIDER)
    return {"url": provider.build_authorize_url(auth.create_oauth_state(str(current_user.id)))}


@router.get("/callback")
def health_callback(
    state: str,
    code: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(database.get_db),
):
    """Exchange the authorization code, store the tokens and send the user back to the app."""
    user_id = auth.decode_oauth_state(state)
    if error or not code:
        return _error_redirect((error or "missing_code").upper())

    provider = get_health_provider(db, models.UserTokens(), PROVIDER)
    try:
        result = provider.exchange_code(code)
    except HealthProviderError as failure:
        logger.warning("Google Health code exchange failed: %s", failure.code)
        return _error_redirect(failure.code)

    if not set(CORE_SCOPES) <= set((result.scopes or "").split()):
        return _error_redirect("SCOPES_MISSING")

    tokens = _get_tokens(db, user_id)
    if tokens is None:
        tokens = models.UserTokens(user_id=user_id)
        db.add(tokens)
    tokens.health_user_id = result.provider_user_id
    tokens.health_legacy_user_id = result.legacy_user_id
    tokens.health_access_token = result.access_token
    tokens.health_refresh_token = result.refresh_token
    tokens.health_scopes = result.scopes
    tokens.health_token_expires_at = clock.utcnow() + timedelta(seconds=result.expires_in or 3600)
    # Legacy Fitbit tokens cannot be migrated and the legacy API is off: drop them.
    tokens.fitbit_id = None
    tokens.fitbit_access_token = None
    tokens.fitbit_refresh_token = None
    db.commit()
    return RedirectResponse(url=f"{FRONTEND_URL}/health-success")


@router.get("/status")
def health_status(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Connection state used by the frontend to show connect / reconnect / scope prompts."""
    tokens = _get_tokens(db, current_user.id)
    connected = bool(tokens and tokens.health_user_id)
    granted = _granted(tokens)
    return {
        "provider": PROVIDER,
        "connected": connected,
        "reconnect_required": bool(tokens and tokens.fitbit_id and not connected),
        "has_location_scope": connected and LOCATION_SCOPE in granted,
        "missing_scopes": [s for s in CORE_SCOPES if s not in granted] if connected else [],
    }


def _delete_synced_data(db: Session, user_id: str) -> dict:
    """Delete what came from the health provider; return the number of rows of each kind."""
    workouts = db.query(models.Workout.id).filter(models.Workout.user_id == user_id)
    rows = {
        "sleep_logs": db.query(models.SleepLog).filter(models.SleepLog.user_id == user_id),
        "daily_health": db.query(models.DailyHealth).filter(models.DailyHealth.user_id == user_id),
        "workout_health_data": db.query(models.HealthData).filter(models.HealthData.workout_id.in_(workouts)),
    }
    return {name: query.delete(synchronize_session=False) for name, query in rows.items()}


@router.delete("", response_model=schemas.HealthDisconnected)
def health_disconnect(
    delete_data: bool = False,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """Forget the Google Health tokens.

    Synced data is kept unless ``delete_data`` is true. Workouts, their sets and weight logs always stay.
    The grant is revoked at Google only without a connected Calendar: revoking any token removes every
    grant of the Google Cloud project, which both OAuth clients belong to.
    """
    tokens = _get_tokens(db, current_user.id)
    revoked = False
    calendar_connected = tokens and (tokens.google_refresh_token or tokens.google_access_token)
    if tokens and (tokens.health_refresh_token or tokens.health_access_token) and not calendar_connected:
        provider = get_health_provider(db, tokens, PROVIDER)
        try:
            revoked = bool(provider.revoke(tokens.health_refresh_token or tokens.health_access_token))
        except Exception:  # deliberate: tokens are forgotten locally even if Google cannot be reached
            # Forget the tokens locally even if Google cannot be reached.
            logger.warning("Google Health token revocation failed", exc_info=True)
    if tokens:
        tokens.health_user_id = None
        tokens.health_legacy_user_id = None
        tokens.health_access_token = None
        tokens.health_refresh_token = None
        tokens.health_token_expires_at = None
        tokens.health_scopes = None
    deleted = {"sleep_logs": 0, "daily_health": 0, "workout_health_data": 0}
    if delete_data:
        deleted = _delete_synced_data(db, current_user.id)
        if tokens:
            tokens.health_last_synced_at = None
    db.commit()
    message = messages.message_fields("HEALTH_DISCONNECTED", locale, "Google Health disconnected")
    return {**message, "revoked_at_google": revoked, "deleted": deleted}
