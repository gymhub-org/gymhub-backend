"""Google Calendar OAuth tokens at rest: encrypted column, startup migration and rollback.

The oracle is always the stored text, read with raw SQL that bypasses the ORM column type.
"""
import os
import pathlib
import subprocess
import sys
import traceback

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from app import crypto, models, token_migration

ACCESS = "ya29.plain-access"
REFRESH = "1//plain-refresh"
BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest.fixture
def conn():
    """A database holding the ``user_tokens`` columns the migration touches, as legacy plain text."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.connect() as connection:
        connection.execute(text(
            "CREATE TABLE user_tokens (id VARCHAR PRIMARY KEY, google_access_token VARCHAR, "
            "google_refresh_token VARCHAR, fitbit_access_token VARCHAR)"
        ))
        connection.commit()
        yield connection


def _insert(conn, row_id, access, refresh):
    conn.execute(
        text("INSERT INTO user_tokens VALUES (:i, :a, :r, 'fitbit-plain')"),
        {"i": row_id, "a": access, "r": refresh},
    )
    conn.commit()


def _stored(conn):
    rows = conn.execute(text("SELECT id, google_access_token, google_refresh_token FROM user_tokens ORDER BY id"))
    return {row[0]: (row[1], row[2]) for row in rows}


def _user_with_tokens(db, **tokens):
    user = models.User(email="cal@test.com", name="Cal")
    db.add(user)
    db.commit()
    db.add(models.UserTokens(user_id=user.id, **tokens))
    db.commit()
    return user


# -- Column ---------------------------------------------------------------------------------


def test_stored_tokens_are_not_the_plain_ones_and_read_back_plain(db):
    _user_with_tokens(db, google_access_token=ACCESS, google_refresh_token=REFRESH)

    access, refresh = db.execute(text("SELECT google_access_token, google_refresh_token FROM user_tokens")).one()
    assert crypto.decrypt(access) == ACCESS
    assert crypto.decrypt(refresh) == REFRESH
    assert ACCESS not in access and REFRESH not in refresh

    db.expire_all()
    tokens = db.query(models.UserTokens).one()
    assert (tokens.google_access_token, tokens.google_refresh_token) == (ACCESS, REFRESH)


def test_a_token_the_key_cannot_open_reads_as_missing_and_is_kept(db, monkeypatch, caplog):
    """A lost key means "reconnect", not a 500 on every request that loads the user's row."""
    right_key = os.environ["HEALTH_TOKEN_ENCRYPTION_KEY"]
    _user_with_tokens(db, google_access_token=ACCESS, google_refresh_token=REFRESH)

    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db.expire_all()
    tokens = db.query(models.UserTokens).one()
    assert tokens.google_access_token is None and tokens.google_refresh_token is None
    assert "cannot be decrypted" in caplog.text

    # Another column of the row is saved; the unreadable tokens stay, so restoring the key recovers them.
    tokens.selected_calendar_id = "cal"
    db.commit()
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", right_key)
    db.expire_all()
    assert db.query(models.UserTokens).one().google_refresh_token == REFRESH


@pytest.mark.anyio
async def test_me_still_answers_when_the_stored_token_cannot_be_opened(client, db, auth_headers, monkeypatch):
    user = db.query(models.User).one()
    db.add(models.UserTokens(user_id=user.id, google_access_token=ACCESS, selected_calendar_id="cal"))
    db.commit()
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db.expire_all()

    response = await client.get("/auth/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["has_calendar"] is True


# -- Startup migration ----------------------------------------------------------------------


def test_legacy_plain_rows_are_encrypted(conn):
    _insert(conn, "both", ACCESS, REFRESH)
    _insert(conn, "access-only", "ya29.other", None)
    _insert(conn, "empty", None, None)

    assert token_migration.encrypt_calendar_tokens(conn) == 3

    stored = _stored(conn)
    assert [crypto.decrypt(value) for value in stored["both"]] == [ACCESS, REFRESH]
    assert crypto.decrypt(stored["access-only"][0]) == "ya29.other"
    assert stored["access-only"][1] is None
    assert stored["empty"] == (None, None)
    assert conn.execute(text("SELECT DISTINCT fitbit_access_token FROM user_tokens")).scalar() == "fitbit-plain"


def test_a_second_run_changes_nothing(conn):
    _insert(conn, "both", ACCESS, REFRESH)
    token_migration.encrypt_calendar_tokens(conn)
    before = _stored(conn)

    assert token_migration.encrypt_calendar_tokens(conn) == 0
    assert _stored(conn) == before


def test_a_half_migrated_row_only_gets_its_plain_token_encrypted(conn):
    already = crypto.encrypt(ACCESS)
    _insert(conn, "half", already, REFRESH)

    assert token_migration.encrypt_calendar_tokens(conn) == 1
    access, refresh = _stored(conn)["half"]
    assert access == already
    assert crypto.decrypt(refresh) == REFRESH


def test_tokens_of_another_key_are_never_encrypted_twice(conn, monkeypatch, caplog):
    foreign = crypto.encrypt(ACCESS)
    _insert(conn, "foreign", foreign, None)
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())

    assert token_migration.encrypt_calendar_tokens(conn) == 0
    assert _stored(conn)["foreign"][0] == foreign
    assert "1 stored Google Calendar tokens cannot be decrypted" in caplog.text


def test_the_migration_never_logs_a_token(conn, caplog):
    caplog.set_level("DEBUG")
    _insert(conn, "both", ACCESS, REFRESH)
    token_migration.encrypt_calendar_tokens(conn)

    assert "2 Google Calendar tokens" in caplog.text
    for secret in (ACCESS, REFRESH, *_stored(conn)["both"]):
        assert secret not in caplog.text


def test_a_database_error_rolls_back_and_does_not_carry_the_token(conn):
    _insert(conn, "a", ACCESS, None)
    _insert(conn, "b", "ya29.second", None)
    conn.execute(text(
        "CREATE TRIGGER refuse BEFORE UPDATE ON user_tokens WHEN OLD.id = 'b' "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    ))
    conn.commit()

    with pytest.raises(token_migration.TokenMigrationError) as failure:
        token_migration.encrypt_calendar_tokens(conn)

    assert _stored(conn) == {"a": (ACCESS, None), "b": ("ya29.second", None)}
    # SQLAlchemy errors print the bound parameters, so the original must not reach the traceback.
    printed = "".join(traceback.format_exception(failure.value))
    assert "could not be converted" in printed
    assert "ya29" not in printed


# -- Rollback -------------------------------------------------------------------------------


def test_decrypt_restores_the_plain_tokens_for_a_rollback(conn):
    _insert(conn, "both", ACCESS, REFRESH)
    _insert(conn, "plain", "ya29.never-migrated", None)
    token_migration.encrypt_calendar_tokens(conn)
    conn.execute(text("UPDATE user_tokens SET google_access_token = 'ya29.new' WHERE id = 'plain'"))
    conn.commit()

    assert token_migration.decrypt_calendar_tokens(conn) == 2
    assert _stored(conn) == {"both": (ACCESS, REFRESH), "plain": ("ya29.new", None)}
    assert token_migration.decrypt_calendar_tokens(conn) == 0


# -- Missing key ----------------------------------------------------------------------------


@pytest.mark.parametrize("key, reason", [("", "is not set"), ("not-a-fernet-key", "is not a valid Fernet key")])
def test_the_api_refuses_to_start_without_a_usable_key(key, reason):
    # The variable is set, even if empty, so a developer's .env cannot fill it in.
    env = {**os.environ, "DATABASE_URL": "sqlite://", "HEALTH_TOKEN_ENCRYPTION_KEY": key}
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"], cwd=BACKEND_ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode != 0
    assert f"HEALTH_TOKEN_ENCRYPTION_KEY {reason}" in result.stderr
