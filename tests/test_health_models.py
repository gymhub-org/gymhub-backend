"""Neutral health columns, encrypted token storage and the additive migration."""

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text

from app import migrate, models
from app import crypto


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())


def test_encrypt_round_trip():
    token = crypto.encrypt("refresh-token-123")
    assert token != "refresh-token-123"
    assert crypto.decrypt(token) == "refresh-token-123"


def test_encrypt_requires_key(monkeypatch):
    monkeypatch.delenv("HEALTH_TOKEN_ENCRYPTION_KEY")
    with pytest.raises(crypto.EncryptionKeyError):
        crypto.encrypt("x")


def test_decrypt_with_wrong_key_raises(monkeypatch):
    token = crypto.encrypt("secret")
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(crypto.EncryptionKeyError):
        crypto.decrypt(token)


def test_user_tokens_store_health_tokens_encrypted(db):
    user = models.User(email="h@test.com", name="H")
    db.add(user)
    db.commit()
    db.add(
        models.UserTokens(
            user_id=user.id,
            health_user_id="h-1",
            health_legacy_user_id="legacy-1",
            health_access_token="access-plain",
            health_refresh_token="refresh-plain",
            health_scopes="a b",
        )
    )
    db.commit()

    raw = db.execute(
        text("SELECT health_access_token, health_refresh_token FROM user_tokens")
    ).one()
    assert "plain" not in raw[0] and "plain" not in raw[1]
    tokens = db.query(models.UserTokens).one()
    assert tokens.health_access_token == "access-plain"
    assert tokens.health_refresh_token == "refresh-plain"
    assert tokens.health_token_expires_at is None


def test_null_health_tokens_stay_null(db):
    user = models.User(email="n@test.com", name="N")
    db.add(user)
    db.commit()
    db.add(models.UserTokens(user_id=user.id))
    db.commit()
    assert db.query(models.UserTokens).one().health_refresh_token is None


def test_data_tables_default_to_legacy_provider(db):
    user = models.User(email="p@test.com", name="P")
    db.add(user)
    db.commit()
    db.add(models.SleepLog(user_id=user.id, date="2026-01-01"))
    db.add(models.DailyHealth(user_id=user.id, date="2026-01-01"))
    db.commit()
    assert db.query(models.SleepLog).one().provider == "fitbit_legacy"
    assert db.query(models.DailyHealth).one().provider == "fitbit_legacy"


def test_migration_adds_columns_and_backfills_legacy_rows():
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE user_tokens (id VARCHAR PRIMARY KEY, fitbit_id VARCHAR)"))
        conn.execute(
            text(
                "CREATE TABLE sleep_logs (id VARCHAR PRIMARY KEY, fitbit_log_id VARCHAR)"
            )
        )
        conn.execute(text("CREATE TABLE daily_health (id VARCHAR PRIMARY KEY)"))
        conn.execute(
            text("CREATE TABLE fitbit_data (id VARCHAR PRIMARY KEY, fitbit_log_id VARCHAR)")
        )
        conn.execute(text("INSERT INTO sleep_logs VALUES ('s1', 'f-99')"))
        conn.execute(text("INSERT INTO fitbit_data VALUES ('d1', 'f-7')"))
        conn.execute(text("INSERT INTO daily_health VALUES ('h1')"))
        conn.commit()

        migrate.apply_health_migrations(conn)
        migrate.apply_health_migrations(conn)  # idempotent

        assert conn.execute(text("SELECT provider, external_id FROM sleep_logs")).one() == (
            "fitbit_legacy",
            "f-99",
        )
        assert conn.execute(text("SELECT provider, external_id FROM fitbit_data")).one() == (
            "fitbit_legacy",
            "f-7",
        )
        assert conn.execute(text("SELECT provider FROM daily_health")).scalar() == "fitbit_legacy"
        conn.execute(text("SELECT health_user_id, health_token_expires_at FROM user_tokens"))


def test_google_health_config_problems(monkeypatch):
    from app.config import settings

    monkeypatch.setenv("HEALTH_PROVIDER", "google")
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("HEALTH_TOKEN_ENCRYPTION_KEY", raising=False)
    assert settings.health_config_problems() == [
        "GOOGLE_HEALTH_CLIENT_ID",
        "GOOGLE_HEALTH_CLIENT_SECRET",
        "HEALTH_TOKEN_ENCRYPTION_KEY",
    ]

    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_SECRET", "secret")
    monkeypatch.setenv("HEALTH_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    assert settings.health_config_problems() == []

    monkeypatch.setenv("HEALTH_PROVIDER", "garmin")
    monkeypatch.delenv("GOOGLE_HEALTH_CLIENT_ID")
    assert settings.health_config_problems() == []
