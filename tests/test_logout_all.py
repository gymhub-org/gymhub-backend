"""``POST /auth/logout-all`` ends every session; ``POST /auth/logout`` only the browser's own."""
import pytest

from app import auth, models


def _session(db, email="user@test.com"):
    """The tokens one device holds after signing in."""
    user = db.query(models.User).filter_by(email=email).one()
    claims = auth.session_claims(user)
    return ({"Authorization": f"Bearer {auth.create_access_token(data=claims)}"},
            auth.create_refresh_token(data=claims))


async def _refresh(client, token):
    client.cookies.clear()
    return await client.post("/auth/refresh", cookies={"refresh_token": token})


@pytest.mark.anyio
async def test_signing_out_everywhere_ends_every_session_of_this_user_only(client, db, auth_headers, user_b_headers):
    headers, refresh = _session(db)
    other_device, other_refresh = _session(db)
    stranger, stranger_refresh = _session(db, "user-b@test.com")

    resp = await client.post("/auth/logout-all", headers=headers)

    assert resp.status_code == 200 and resp.json()["code"] == "ALL_SESSIONS_CLOSED"
    assert 'refresh_token=""' in resp.headers["set-cookie"]
    for token in (refresh, other_refresh):
        assert (await _refresh(client, token)).status_code == 401
    assert (await client.get("/auth/me", headers=other_device)).status_code == 401
    assert (await _refresh(client, stranger_refresh)).status_code == 200
    assert (await client.get("/auth/me", headers=stranger)).status_code == 200


@pytest.mark.anyio
async def test_signing_in_again_works_after_signing_out_everywhere(client, db, auth_headers):
    headers, _ = _session(db)
    await client.post("/auth/logout-all", headers=headers)
    db.expire_all()

    headers, refresh = _session(db)

    refreshed = await _refresh(client, refresh)
    assert refreshed.status_code == 200
    token = refreshed.json()["access_token"]
    assert (await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})).status_code == 200


@pytest.mark.anyio
async def test_a_normal_sign_out_does_not_close_the_other_sessions(client, db, auth_headers):
    _, other_refresh = _session(db)

    assert (await client.post("/auth/logout")).status_code == 200

    assert (await _refresh(client, other_refresh)).status_code == 200


@pytest.mark.anyio
async def test_signing_out_everywhere_requires_login(client):
    assert (await client.post("/auth/logout-all")).status_code == 401
