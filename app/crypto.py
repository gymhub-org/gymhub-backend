"""Symmetric encryption for health provider tokens stored at rest.

Tokens are encrypted with a Fernet key read from ``HEALTH_TOKEN_ENCRYPTION_KEY``
(see :mod:`app.config`). ``EncryptedString`` is a SQLAlchemy column type that
encrypts on write and decrypts on read, so callers keep working with plain
strings and the database only ever holds ciphertext.
"""
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from .config import settings


class EncryptionKeyError(RuntimeError):
    """The encryption key is missing/invalid or cannot decrypt the stored value."""


def _fernet() -> Fernet:
    key = settings.HEALTH_TOKEN_ENCRYPTION_KEY
    if not key:
        raise EncryptionKeyError("HEALTH_TOKEN_ENCRYPTION_KEY is not set")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        raise EncryptionKeyError("HEALTH_TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from None


def encrypt(value: str) -> str:
    """Return the Fernet token (URL-safe text) for ``value``."""
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    """Return the plaintext for a token produced by :func:`encrypt`."""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise EncryptionKeyError("stored token cannot be decrypted with the current key") from None


class EncryptedString(TypeDecorator):
    """String column whose value is encrypted at rest. ``None`` stays ``None``."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else encrypt(value)

    def process_result_value(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else decrypt(value)
