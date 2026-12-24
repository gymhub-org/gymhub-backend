import logging
from typing import Optional

import requests
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from sqlalchemy.orm import Session

from .. import auth, catalog, database, messages, models, schemas
from ..config import settings

logger = logging.getLogger(__name__)

GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_ID
GOOGLE_CLIENT_SECRET = settings.GOOGLE_CLIENT_SECRET
FRONTEND_URL = settings.FRONTEND_URL

router = APIRouter(prefix="/auth", tags=["auth"])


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
    )


@router.post("/google", response_model=schemas.Token)
async def google_auth(
    req: schemas.GoogleAuthRequest,
    response: Response,
    db: Session = Depends(database.get_db),
):
    """Exchange a Google authorization code for JWT tokens. Sets an HttpOnly refresh-token cookie."""
    token_url = "https://oauth2.googleapis.com/token"
    data = {
        "code": req.code,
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

    email = id_info["email"]
    name = id_info.get("name", "")
    picture = id_info.get("picture", "")
    google_id = id_info["sub"]

    user = db.query(models.User).filter(models.User.email == email).first()
    if not user:
        root_emails = settings.root_emails()
        is_root = 1 if email in root_emails else 0
        user = models.User(
            email=email,
            name=name,
            picture_url=picture,
            is_root=is_root,
            # Initial language from the Google account; the user can change it in Settings.
            locale=catalog.locale_from_tag(id_info.get("locale")),
        )
        db.add(user)
        db.flush()

    user_tokens = (
        db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    )
    if not user_tokens:
        user_tokens = models.UserTokens(user_id=user.id)
        db.add(user_tokens)

    user_tokens.google_id = google_id
    user_tokens.google_access_token = tokens["access_token"]
    if "refresh_token" in tokens:
        user_tokens.google_refresh_token = tokens["refresh_token"]

    db.commit()

    access_token = auth.create_access_token(data={"sub": user.email})
    refresh_token = auth.create_refresh_token(data={"sub": user.email})
    auth.set_refresh_cookie(response, refresh_token)

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _build_user_schema(user, user_tokens),
    }


@router.post("/refresh", response_model=schemas.Token)
async def refresh_access_token(
    refresh_token: Optional[str] = Cookie(None),
    db: Session = Depends(database.get_db),
):
    """Issue a new short-lived access token using the HttpOnly refresh-token cookie."""
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No hay sesión activa")

    email = auth.decode_refresh_token(refresh_token)
    user = db.query(models.User).filter(models.User.email == email).first()
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")

    user_tokens = (
        db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    )
    access_token = auth.create_access_token(data={"sub": email})
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _build_user_schema(user, user_tokens),
    }


@router.post("/logout")
async def logout(request: Request, response: Response):
    """Clear the refresh-token cookie to end the session."""
    auth.clear_refresh_cookie(response)
    return messages.message_fields(
        "SESSION_CLOSED", messages.request_locale(request), "Sesión cerrada"
    )


@router.get("/me", response_model=schemas.User)
async def read_users_me(current_user: models.User = Depends(auth.get_current_user)):
    """Return the current authenticated user's profile."""
    return _build_user_schema(current_user, current_user.tokens)


@router.put("/me", response_model=schemas.User)
async def update_profile(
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
