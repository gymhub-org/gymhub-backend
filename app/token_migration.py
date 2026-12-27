"""Encrypt the Google Calendar OAuth tokens that older versions stored as plain text.

``encrypt_calendar_tokens`` runs in ``app.migrate``, once per container start and before the workers,
inside its lock, and only touches values that are not encrypted yet. The previous version
cannot read encrypted tokens, so before rolling back to it, restore the plain values from the
running container (the scripts folder is not in the image, this module is)::

    python -m app.token_migration decrypt

No token, plain or encrypted, is ever logged. That includes database errors: SQLAlchemy prints the
bound parameters in them, so they are replaced by ``TokenMigrationError``.
"""
import logging
import sys
from typing import Callable, Optional

from sqlalchemy import String, column, select, table, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from . import crypto

logger = logging.getLogger(__name__)

# Plain ``String`` columns on purpose: the ORM model would encrypt and decrypt the values itself.
_TOKENS = table(
    "user_tokens",
    column("id", String),
    column("google_access_token", String),
    column("google_refresh_token", String),
)
_TOKEN_COLUMNS = (_TOKENS.c.google_access_token, _TOKENS.c.google_refresh_token)


class TokenMigrationError(RuntimeError):
    """The stored tokens could not be converted; nothing was changed."""


def _encrypted(value: str) -> Optional[str]:
    return None if crypto.looks_encrypted(value) else crypto.encrypt(value)


def _decrypted(value: str) -> Optional[str]:
    if not crypto.looks_encrypted(value):
        return None
    try:
        return crypto.decrypt(value)
    except crypto.UndecryptableTokenError:
        return None


def _convert(conn: Connection, convert: Callable[[str], Optional[str]]) -> int:
    """Replace every stored token by ``convert(token)`` in one transaction; ``None`` keeps it.

    A row is only written while it still holds the value that was read, so a token saved meanwhile
    by a container that is still serving is not overwritten.
    """
    changed = 0
    try:
        for row in conn.execute(select(_TOKENS)).all():
            for token_column in _TOKEN_COLUMNS:
                stored = row._mapping[token_column]
                converted = convert(stored) if stored else None
                if converted is None:
                    continue
                changed += conn.execute(
                    update(_TOKENS)
                    .where(_TOKENS.c.id == row.id, token_column == stored)
                    .values({token_column: converted})
                ).rowcount
        conn.commit()
    except SQLAlchemyError as error:
        conn.rollback()
        raise TokenMigrationError(
            f"Google Calendar tokens could not be converted ({type(error).__name__})"
        ) from None  # the original prints the tokens
    return changed


def _count_undecryptable(conn: Connection) -> int:
    values = [value for row in conn.execute(select(*_TOKEN_COLUMNS)) for value in row if value]
    conn.rollback()  # read only: do not leave a transaction open
    return sum(crypto.looks_encrypted(value) and _decrypted(value) is None for value in values)


def _warn_undecryptable(conn: Connection) -> None:
    if count := _count_undecryptable(conn):
        logger.error(
            "%d stored Google Calendar tokens cannot be decrypted with the current key; left unchanged", count
        )


def encrypt_calendar_tokens(conn: Connection) -> int:
    """Encrypt the plain tokens and return how many changed. Idempotent: safe on every start."""
    changed = _convert(conn, _encrypted)
    if changed:
        logger.info("Encrypted %d Google Calendar tokens", changed)
    _warn_undecryptable(conn)
    return changed


def decrypt_calendar_tokens(conn: Connection) -> int:
    """Undo :func:`encrypt_calendar_tokens` before a rollback; return how many tokens changed."""
    changed = _convert(conn, _decrypted)
    logger.info("Decrypted %d Google Calendar tokens", changed)
    _warn_undecryptable(conn)
    return changed


def _main(arguments: list[str]) -> None:
    if arguments != ["decrypt"]:
        sys.exit("usage: python -m app.token_migration decrypt")
    from . import startup_lock  # noqa: PLC0415 - only the command needs a database of its own
    from .database import engine  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO)
    crypto.require_key()
    lock = startup_lock.acquire(engine)
    try:
        with engine.connect() as conn:
            decrypt_calendar_tokens(conn)
    finally:
        startup_lock.release(lock)


if __name__ == "__main__":
    _main(sys.argv[1:])
