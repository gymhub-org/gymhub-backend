import logging
from typing import Optional

import requests
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from sqlalchemy.orm import Session

from .. import auth, catalog, database, messages, models, schemas
from ..config import settings
from ..locale import stated_locale
from ..services import google_calendar

logger = logging.getLogger(__name__)

GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_ID
GOOGLE_CLIENT_SECRET = settings.GOOGLE_CLIENT_SECRET
FRONTEND_URL = settings.FRONTEND_URL

router = APIRouter(prefix="/auth", tags=["auth"])

_CALENDAR = "https://www.googleapis.com/auth/calendar"
# What the app asks for instead of the full scope; together they cover every Calendar call made here.
_CALENDAR_SCOPES = {f"{_CALENDAR}.events", f"{_CALENDAR}.calendarlist.readonly", f"{_CALENDAR}.app.created"}


def _grants_calendar(tokens: dict) -> bool:
    """Whether a token response covers Calendar. Google always names the scopes; assume so if it did not."""
    if "scope" not in tokens:
        return True
    granted = set(tokens["scope"].split())
    return _CALENDAR in granted or _CALENDAR_SCOPES <= granted


def _store_calendar_tokens(user_tokens: models.UserTokens, tokens: dict) -> None:
    user_tokens.google_access_token = tokens["access_token"]
    if "refresh_token" in tokens:
        user_tokens.google_refresh_token = tokens["refresh_token"]


def _build_user_schema(
    user: models.User,
    user_tokens: Optional[models.UserTokens],
) -> schemas.User:
    """Build a schemas.User response from a DB user and their tokens."""
    return schemas.User(
        id=user.id,
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        is_root=user.is_root,
        has_calendar=bool(user_tokens and user_tokens.selected_calendar_id),
        health_connected=bool(user_tokens and user_tokens.health_user_id),
        health_reconnect_required=bool(
            user_tokens and user_tokens.fitbit_id and not user_tokens.health_user_id
        ),
        height_cm=user.height_cm,
        locale=user.locale,
        calendar_health_metrics=user.calendar_health_metrics,
    )


def _exchange_code(code: str) -> tuple[dict, dict]:
    """Exchange an authorization code; return Google's token response and the verified id token."""
    token_url = "https://oauth2.googleapis.com/token"
    data = {
        "code": code,
        "client_id": GOOGLE_CLIENT_ID,
        "client_secret": GOOGLE_CLIENT_SECRET,
        "redirect_uri": "postmessage",
        "grant_type": "authorization_code",
    }

    google_response = requests.post(token_url, data=data)
    if google_response.status_code != 200:
        logger.warning(
            "Google OAuth failed — client_id set: %s, status: %s, response: %s",
            bool(GOOGLE_CLIENT_ID),
            google_response.status_code,
            google_response.text,
        )
        raise HTTPException(
            status_code=400,
            detail="Could not exchange the Google code",
        )

    tokens = google_response.json()
    id_info = id_token.verify_oauth2_token(
        tokens["id_token"],
        google_requests.Request(),
        GOOGLE_CLIENT_ID,
        clock_skew_in_seconds=10,
    )
    return tokens, id_info


def _find_or_link_user(db: Session, google_sub: str, email: str, email_verified: bool) -> Optional[models.User]:
    """The user of a Google account: by ``sub``, else linking once by verified email. None for a new one.

    409 when the email belongs to a user that cannot be proven to be this account.
    """
    user = db.query(models.User).filter(models.User.google_sub == google_sub).first()
    if user:
        return user
    user = db.query(models.User).filter(models.User.email == email).first()
    if user:
        if user.google_sub or not email_verified:
            raise messages.CodedHTTPException(409, "GOOGLE_ACCOUNT_CONFLICT")
        user.google_sub = google_sub
    return user


def _refresh_profile(db: Session, user: models.User, email: str, name: str, picture: str) -> None:
    """Bring over what changed in Google; an email another user holds is left as it was.

    The caller passes a new email only when Google verified it.
    """
    if email != user.email and not db.query(models.User.id).filter(models.User.email == email).first():
        user.email = email
    user.name = name or user.name
    user.picture_url = picture or user.picture_url


@router.post("/google", response_model=schemas.Token)
def google_auth(
    req: schemas.GoogleAuthRequest,
    response: Response,
    db: Session = Depends(database.get_db),
):
    """Exchange a Google authorization code for JWT tokens. Sets an HttpOnly refresh-token cookie."""
    tokens, id_info = _exchange_code(req.code)

    email = id_info["email"]
    name = id_info.get("name", "")
    picture = id_info.get("picture", "")
    google_id = id_info["sub"]

    email_verified = id_info.get("email_verified") is True
    user = _find_or_link_user(db, google_id, email, email_verified)
    if not user:
        is_root = 1 if email in settings.root_emails() else 0
        # Root routes also trust the address itself, so an unproven root address gets no account at all.
        if is_root and not email_verified:
            raise messages.CodedHTTPException(403, "GOOGLE_EMAIL_NOT_VERIFIED")
        user = models.User(
            email=email,
            google_sub=google_id,
            name=name,
            picture_url=picture,
            is_root=is_root,
            # Initial language from the Google account; the user can change it in Settings.
            locale=catalog.locale_from_tag(id_info.get("locale")),
        )
        db.add(user)
        db.flush()
    else:
        _refresh_profile(db, user, email if email_verified else user.email, name, picture)

    user_tokens = (
        db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    )
    if not user_tokens:
        user_tokens = models.UserTokens(user_id=user.id)
        db.add(user_tokens)

    user_tokens.google_id = google_id
    # A sign-in that did not ask for Calendar must not replace, or bring back, the Calendar tokens.
    if _grants_calendar(tokens):
        _store_calendar_tokens(user_tokens, tokens)

    db.commit()

    access_token = auth.create_access_token(data=auth.session_claims(user))
    refresh_token = auth.create_refresh_token(data=auth.session_claims(user))
    auth.set_refresh_cookie(response, refresh_token)

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _build_user_schema(user, user_tokens),
    }


@router.post("/calendar", response_model=schemas.User)
def connect_calendar(
    req: schemas.GoogleAuthRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Grant Calendar access to the signed-in user. Another Google account is refused: nothing is stored."""
    tokens, id_info = _exchange_code(req.code)
    user_tokens = db.query(models.UserTokens).filter(models.UserTokens.user_id == current_user.id).first()
    if current_user.google_sub:
        same_account = id_info["sub"] == current_user.google_sub
    elif user_tokens and user_tokens.google_id:
        same_account = id_info["sub"] == user_tokens.google_id
    else:
        same_account = id_info["email"] == current_user.email
    if not same_account:
        # Not revoked: revoking would also end the grant of that account if it is a GymHub user.
        raise messages.CodedHTTPException(409, "GOOGLE_ACCOUNT_MISMATCH")
    if not _grants_calendar(tokens):
        raise messages.CodedHTTPException(400, "CALENDAR_SCOPE_MISSING")

    if user_tokens is None:
        user_tokens = models.UserTokens(user_id=current_user.id)
        db.add(user_tokens)
    user_tokens.google_id = id_info["sub"]
    _store_calendar_tokens(user_tokens, tokens)
    db.commit()
    return _build_user_schema(current_user, user_tokens)


@router.delete("/calendar", response_model=schemas.Disconnected)
def disconnect_calendar(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """Forget the Calendar tokens, calendar choice and sync position. Events are left alone.

    The grant is revoked at Google only without a connected Google Health: revoking any token removes
    every grant of the Google Cloud project, which both OAuth clients belong to.
    """
    user_tokens = db.query(models.UserTokens).filter(models.UserTokens.user_id == current_user.id).first()
    revoked = False
    if user_tokens:
        token = user_tokens.google_refresh_token or user_tokens.google_access_token
        health_connected = user_tokens.health_refresh_token or user_tokens.health_access_token
        if not health_connected:
            revoked = google_calendar.revoke_grant(token)
        user_tokens.google_access_token = None
        user_tokens.google_refresh_token = None
        user_tokens.selected_calendar_id = None
        user_tokens.google_calendar_sync_token = None
        db.commit()
    message = messages.message_fields("CALENDAR_DISCONNECTED", locale, "Google Calendar disconnected")
    return {**message, "revoked_at_google": revoked}


@router.post("/refresh", response_model=schemas.Token)
def refresh_access_token(
    refresh_token: Optional[str] = Cookie(None),
    db: Session = Depends(database.get_db),
):
    """Issue a new short-lived access token using the HttpOnly refresh-token cookie."""
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No hay sesión activa")

    user = auth.user_of_refresh_token(db, refresh_token)

    user_tokens = (
        db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    )
    access_token = auth.create_access_token(data=auth.session_claims(user))
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _build_user_schema(user, user_tokens),
    }


@router.post("/logout")
def logout(request: Request, response: Response):
    """Clear the refresh-token cookie to end the session."""
    auth.clear_refresh_cookie(response)
    return messages.message_fields(
        "SESSION_CLOSED", messages.request_locale(request), "Sesión cerrada"
    )


@router.post("/logout-all", response_model=schemas.MessageOut)
def logout_everywhere(
    response: Response,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
    locale: Optional[str] = Depends(stated_locale),
):
    """End every session of the user, this one included."""
    current_user.session_version = models.User.session_version + 1
    db.commit()
    auth.clear_refresh_cookie(response)
    return messages.message_fields("ALL_SESSIONS_CLOSED", locale, "Signed out of every device")


@router.get("/me", response_model=schemas.User)
def read_users_me(current_user: models.User = Depends(auth.get_current_user)):
    """Return the current authenticated user's profile."""
    return _build_user_schema(current_user, current_user.tokens)


@router.put("/me", response_model=schemas.User)
def update_profile(
    update: schemas.UserUpdate,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Update optional user profile fields (height)."""
    if update.height_cm is not None:
        current_user.height_cm = update.height_cm
    db.commit()
    db.refresh(current_user)
    return _build_user_schema(current_user, current_user.tokens)
