"""The legacy Fitbit token columns hold nothing and are no longer read; the reconnection notice stays."""
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text

from app import models
from app.db_migrations import __file__ as migrations
from app.migrate import upgrade_schema


def test_the_migration_clears_every_fitbit_token_and_keeps_the_fitbit_id(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    config = Config()
    config.set_main_option("script_location", migrations.rsplit("/", 1)[0])
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0006")
        conn.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u', 'u@test.com', 0)"))
        conn.execute(text("INSERT INTO user_tokens (id, user_id, fitbit_id, fitbit_access_token, "
                          "fitbit_refresh_token) VALUES ('t', 'u', 'F1', 'a', 'r')"))

    with engine.begin() as conn:
        upgrade_schema(conn)

    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT fitbit_id, fitbit_access_token, fitbit_refresh_token FROM user_tokens")).one()
    assert tuple(row) == ("F1", None, None)


def test_the_token_columns_are_not_selected_so_a_later_release_can_drop_them():
    query = str(select(models.UserTokens))

    assert "fitbit_access_token" not in query and "fitbit_refresh_token" not in query
    assert "fitbit_id" in query


@pytest.mark.anyio
async def test_the_reconnection_notice_still_works(client, db, auth_headers):
    user = db.query(models.User).one()
    db.add(models.UserTokens(user_id=user.id, fitbit_id="F1"))
    db.commit()

    me = (await client.get("/auth/me", headers=auth_headers)).json()
    status = (await client.get("/auth/health/status", headers=auth_headers)).json()

    assert me["health_reconnect_required"] is True and status["reconnect_required"] is True
