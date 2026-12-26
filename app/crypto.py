"""Symmetric encryption for the third-party OAuth tokens stored at rest.

Google Calendar and Google Health tokens are encrypted with a Fernet key read from
``HEALTH_TOKEN_ENCRYPTION_KEY`` (see :mod:`app.config`; the name predates the Calendar
tokens). ``EncryptedString`` is a SQLAlchemy column type that encrypts on write and
decrypts on read, so callers keep working with plain strings and the database only
ever holds ciphertext.
"""
import logging
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from .config import settings

logger = logging.getLogger(__name__)

# Every Fernet token starts with the version byte 0x80 and the zero high bytes of its timestamp.
_FERNET_PREFIX = "gAAAAA"


class EncryptionKeyError(RuntimeError):
    """The encryption key is missing/invalid or cannot decrypt the stored value."""


class UndecryptableTokenError(EncryptionKeyError):
    """The stored value was not encrypted with the current key."""


def _fernet() -> Fernet:
    key = settings.HEALTH_TOKEN_ENCRYPTION_KEY
    if not key:
        raise EncryptionKeyError("HEALTH_TOKEN_ENCRYPTION_KEY is not set")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        raise EncryptionKeyError("HEALTH_TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from None


def require_key() -> None:
    """Raise ``EncryptionKeyError`` unless a usable key is configured."""
    _fernet()


def looks_encrypted(value: str) -> bool:
    """True when ``value`` has the shape of a Fernet token, whatever key made it."""
    return value.startswith(_FERNET_PREFIX)


def encrypt(value: str) -> str:
    """Return the Fernet token (URL-safe text) for ``value``."""
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    """Return the plaintext for a token produced by :func:`encrypt`."""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise UndecryptableTokenError("stored token cannot be decrypted with the current key") from None


class EncryptedString(TypeDecorator):
    """String column whose value is encrypted at rest. ``None`` stays ``None``.

    A value the current key cannot open reads as ``None``: the user has to reconnect, but the
    rest of the row (which every sign-in loads) stays usable. The stored value is not touched.
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else encrypt(value)

    def process_result_value(self, value: Optional[str], dialect) -> Optional[str]:
        if value is None:
            return None
        try:
            return decrypt(value)
        except UndecryptableTokenError as error:
            logger.error("%s; treated as missing", error)
            return None
