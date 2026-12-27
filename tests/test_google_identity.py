"""Accounts are identified by Google's ``sub``; the token subject is the internal user id."""
from unittest.mock import MagicMock, patch

import pytest
from alembic import command
from jose import jwt
from sqlalchemy import create_engine, text

from app import auth, models
from app.migrate import upgrade_schema


async def _sign_in(client, email="user@test.com", sub="g-1", verified=True, name="New Name", picture="pic"):
    info = {"email": email, "sub": sub, "email_verified": verified, "name": name, "picture": picture}
    body = {"access_token": "a", "id_token": "x", "scope": "openid email"}
    with (
        patch("app.routers.auth_routes.requests.post",
              return_value=MagicMock(status_code=200, json=lambda: body)),
        patch("app.routers.auth_routes.id_token.verify_oauth2_token", return_value=info),
    ):
        return await client.post("/auth/google", json={"code": "c"})


def _user(db, **values):
    user = models.User(**{"email": "user@test.com", "name": "Old", **values})
    db.add(user)
    db.commit()
    return user


@pytest.mark.anyio
async def test_a_user_who_changes_the_google_email_keeps_the_account(client, db):
    user_id = _user(db, google_sub="g-1").id

    resp = await _sign_in(client, email="new@test.com")

    assert resp.status_code == 200 and resp.json()["user"]["id"] == user_id
    db.expire_all()
    user = db.query(models.User).one()
    assert (user.email, user.name, user.picture_url) == ("new@test.com", "New Name", "pic")


@pytest.mark.anyio
async def test_an_existing_user_is_linked_by_verified_email_without_duplicates(client, db):
    _user(db)

    first = await _sign_in(client)
    second = await _sign_in(client)

    assert first.status_code == second.status_code == 200
    assert [u.google_sub for u in db.query(models.User)] == ["g-1"]


@pytest.mark.anyio
@pytest.mark.parametrize("stored, verified", [(None, False), ("g-other", True)])
async def test_an_email_is_not_enough_to_take_an_account(client, db, stored, verified):
    _user(db, google_sub=stored)

    resp = await _sign_in(client, verified=verified)

    assert resp.status_code == 409 and resp.json()["code"] == "GOOGLE_ACCOUNT_CONFLICT"
    db.expire_all()
    assert db.query(models.User).one().google_sub == stored


@pytest.mark.anyio
async def test_an_email_already_used_by_another_account_is_not_taken_over(client, db):
    _user(db, google_sub="g-1")
    _user(db, email="taken@test.com", google_sub="g-2")

    resp = await _sign_in(client, email="taken@test.com")

    assert resp.status_code == 200 and resp.json()["user"]["email"] == "user@test.com"


@pytest.mark.anyio
async def test_the_token_subject_is_the_user_id(client, db):
    resp = await _sign_in(client)
    token = resp.json()["access_token"]

    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    refreshed = await client.post("/auth/refresh", cookies={"refresh_token": resp.cookies["refresh_token"]})

    assert me.status_code == 200 and refreshed.status_code == 200
    assert jwt.get_unverified_claims(resp.cookies["refresh_token"])["sub"] == me.json()["id"]


@pytest.mark.anyio
async def test_sessions_issued_with_the_email_have_to_sign_in_again(client, db):
    _user(db)
    access = auth.create_access_token(data={"sub": "user@test.com"})
    refresh = auth.create_refresh_token(data={"sub": "user@test.com"})

    assert (await client.get("/auth/me", headers={"Authorization": f"Bearer {access}"})).status_code == 401
    assert (await client.post("/auth/refresh", cookies={"refresh_token": refresh})).status_code == 401


def test_the_migration_links_the_accounts_that_recorded_a_google_id(tmp_path):
    from alembic.config import Config

    from app.db_migrations import __file__ as migrations

    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    config = Config()
    config.set_main_option("script_location", migrations.rsplit("/", 1)[0])
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0004")
        for user, google_id in (("a", "g-a"), ("b", "shared"), ("c", "shared"), ("d", None)):
            conn.execute(text("INSERT INTO users (id, email, is_root) VALUES (:u, :u, 0)"), {"u": user})
            conn.execute(text("INSERT INTO user_tokens (id, user_id, google_id) VALUES (:u, :u, :g)"),
                         {"u": user, "g": google_id})

    with engine.begin() as conn:
        upgrade_schema(conn)

    with engine.connect() as conn:
        linked = dict(conn.execute(text("SELECT id, google_sub FROM users")).all())
    assert linked == {"a": "g-a", "b": None, "c": None, "d": None}


@pytest.mark.anyio
async def test_an_unverified_new_email_is_not_copied(client, db):
    _user(db, google_sub="g-1")

    resp = await _sign_in(client, email="someone-else@test.com", verified=False)

    assert resp.status_code == 200 and resp.json()["user"]["email"] == "user@test.com"
    db.expire_all()
    assert db.query(models.User).one().email == "user@test.com"


@pytest.mark.anyio
async def test_a_new_account_is_root_only_with_a_verified_email(client, db, monkeypatch):
    monkeypatch.setenv("ROOT_EMAILS", "boss@test.com")

    resp = await _sign_in(client, email="boss@test.com", sub="g-boss")

    assert resp.status_code == 200 and resp.json()["user"]["is_root"] == 1


@pytest.mark.anyio
async def test_an_unverified_root_email_gets_no_account(client, db, monkeypatch):
    # Root routes also trust the address itself (ROOT_EMAILS), so is_root=0 alone would not be enough.
    monkeypatch.setenv("ROOT_EMAILS", "boss@test.com")

    resp = await _sign_in(client, email="boss@test.com", sub="g-fake", verified=False)

    assert resp.status_code == 403 and resp.json()["code"] == "GOOGLE_EMAIL_NOT_VERIFIED"
    assert db.query(models.User).count() == 0


@pytest.mark.anyio
async def test_an_unverified_sign_up_is_rejected(client, db):
    resp = await _sign_in(client, verified=False)

    assert resp.status_code == 403 and resp.json()["code"] == "GOOGLE_EMAIL_NOT_VERIFIED"
    assert "set-cookie" not in resp.headers
    assert db.query(models.User).count() == 0 and db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_a_linked_account_signs_in_without_a_verified_email(client, db):
    user_id = _user(db, google_sub="g-1").id

    resp = await _sign_in(client, verified=False)

    assert resp.status_code == 200 and resp.json()["user"]["id"] == user_id
