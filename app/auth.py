from datetime import timedelta
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from . import clock
from . import database, models
from .config import settings

load_dotenv()

SECRET_KEY = settings.SECRET_KEY
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY environment variable is not set")

REFRESH_SECRET_KEY = settings.REFRESH_SECRET_KEY
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60
REFRESH_TOKEN_EXPIRE_DAYS = 30
OAUTH_STATE_EXPIRE_MINUTES = 10
_OAUTH_STATE_TYPE = "oauth_state"
_ACCESS_TOKEN_TYPE = "access"
# Token types that must never authenticate an API call. Access tokens issued
# before the explicit ``type`` claim existed carry no type and stay valid.
_NON_ACCESS_TOKEN_TYPES = frozenset({"refresh", _OAUTH_STATE_TYPE})

_PRODUCTION = settings.IS_PRODUCTION
_COOKIE_SAMESITE = "none" if _PRODUCTION else "lax"

# Authentication is Google-only: clients send the JWT issued by /auth/google
# as a plain bearer token. There is no username/password flow.
bearer_scheme = HTTPBearer(auto_error=False)


def session_claims(user: models.User) -> dict:
    """What identifies a session in the tokens: the user and the session version at sign-in."""
    return {"sub": user.id, "sv": user.session_version}


def _is_current(user: models.User, payload: dict) -> bool:
    """False for a token issued before the last "sign out everywhere". No claim counts as version 0."""
    return payload.get("sv", 0) == user.session_version


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = clock.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire, "type": _ACCESS_TOKEN_TYPE})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def create_refresh_token(data: dict) -> str:
    to_encode = {
        **data.copy(),
        "exp": clock.utcnow() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        "type": "refresh",
    }
    return jwt.encode(to_encode, REFRESH_SECRET_KEY, algorithm=ALGORITHM)


def user_of_refresh_token(db: Session, token: str) -> models.User:
    """Validate a refresh token and return its user; 401 when the session was ended."""
    try:
        payload = jwt.decode(token, REFRESH_SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "refresh":
            raise HTTPException(status_code=401, detail="Token inválido")
        user_id: str = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="Token inválido")
    except JWTError:
        raise HTTPException(status_code=401, detail="Token inválido")
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")
    if not _is_current(user, payload):
        raise HTTPException(status_code=401, detail="Token inválido")
    return user


def create_oauth_state(user_id: str) -> str:
    """Sign a short-lived OAuth ``state`` that binds a third-party callback to a user."""
    to_encode = {
        "sub": user_id,
        "type": _OAUTH_STATE_TYPE,
        "exp": clock.utcnow() + timedelta(minutes=OAUTH_STATE_EXPIRE_MINUTES),
    }
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_oauth_state(state: str) -> str:
    """Validate an OAuth ``state`` from :func:`create_oauth_state` and return the user id."""
    invalid_state = HTTPException(status_code=400, detail="Invalid OAuth state")
    try:
        payload = jwt.decode(state, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise invalid_state
    user_id = payload.get("sub")
    if payload.get("type") != _OAUTH_STATE_TYPE or not user_id:
        raise invalid_state
    return user_id


def set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="refresh_token",
        value=token,
        httponly=True,
        secure=_PRODUCTION,
        samesite=_COOKIE_SAMESITE,
        max_age=REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
        path="/auth/refresh",
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key="refresh_token",
        path="/auth/refresh",
        secure=_PRODUCTION,
        samesite=_COOKIE_SAMESITE,
    )


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(database.get_db),
) -> models.User:
    token = credentials.credentials if credentials else None
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") in _NON_ACCESS_TOKEN_TYPES:
            raise credentials_exception
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = db.query(models.User).filter(models.User.id == user_id).first()
    if user is None or not _is_current(user, payload):
        raise credentials_exception
    # Read by the error handler, so errors answer in the user's language.
    request.state.user_locale = user.locale
    return user


async def get_current_root_user(
    current_user: models.User = Depends(get_current_user),
) -> models.User:
    root_emails = settings.root_emails()
    if current_user.email not in root_emails and current_user.is_root == 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The user doesn't have enough privileges",
        )
    return current_user
