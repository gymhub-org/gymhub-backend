"""/auth/health: authorize, signed-state callback, status and disconnect."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from jose import jwt

from app import auth, models
from app.health.google_health import SCOPES

CORE_SCOPES = " ".join(SCOPES[:3])
ALL_SCOPES = " ".join(SCOPES)


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = ""
        self.headers = {}

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr("app.routers.auth_health.FRONTEND_URL", "https://app.example.com")


@pytest.fixture
def google(monkeypatch):
    """Fake Google endpoints; ``state`` holds the knobs a test can change."""
    state = {
        "token": FakeResponse(
            200,
            {"access_token": "acc", "refresh_token": "ref", "expires_in": 3599, "scope": ALL_SCOPES},
        ),
        "identity": FakeResponse(200, {"healthUserId": "H1", "legacyUserId": "L1"}),
        "revoked": [],
    }

    def fake(method, url, **kwargs):
        if "oauth2.googleapis.com/token" in url:
            return state["token"]
        if url.endswith("/identity"):
            return state["identity"]
        if "oauth2.googleapis.com/revoke" in url:
            state["revoked"].append(kwargs["data"]["token"])
            return FakeResponse(200)
        raise AssertionError(url)

    monkeypatch.setattr("app.health.google_http.requests.request", fake)
    return state


def _user(db, email="user@test.com"):
    return db.query(models.User).filter(models.User.email == email).first()


@pytest.mark.anyio
async def test_authorize_returns_google_url_with_signed_state(client, db, auth_headers):
    user = _user(db)
    resp = await client.get("/auth/health", headers=auth_headers)

    assert resp.status_code == 200
    url = resp.json()["url"]
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["access_type"] == ["offline"] and query["prompt"] == ["consent"]
    assert query["redirect_uri"][0].endswith("/auth/health/callback")
    assert auth.decode_oauth_state(query["state"][0]) == user.id


@pytest.mark.anyio
async def test_authorize_requires_login(client):
    assert (await client.get("/auth/health")).status_code == 401


@pytest.mark.anyio
async def test_callback_stores_encrypted_tokens_and_clears_legacy(client, db, auth_headers, google):
    user = _user(db)
    db.add(
        models.UserTokens(
            user_id=user.id, fitbit_id="OLD", fitbit_access_token="a", fitbit_refresh_token="r"
        )
    )
    db.commit()

    resp = await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )

    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "https://app.example.com/health-success"
    tokens = db.query(models.UserTokens).one()
    assert tokens.health_user_id == "H1" and tokens.health_legacy_user_id == "L1"
    assert tokens.health_access_token == "acc" and tokens.health_refresh_token == "ref"
    assert tokens.health_scopes == ALL_SCOPES
    assert tokens.health_token_expires_at > datetime.utcnow() + timedelta(minutes=30)
    assert tokens.fitbit_id is None
    assert tokens.fitbit_access_token is None and tokens.fitbit_refresh_token is None


@pytest.mark.anyio
async def test_callback_creates_tokens_row_when_missing(client, db, auth_headers, google):
    user = _user(db)
    await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    assert db.query(models.UserTokens).filter_by(user_id=user.id).one().health_user_id == "H1"


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["raw-user-id", "garbage"])
async def test_callback_rejects_untrusted_state(client, db, auth_headers, google, state):
    user = _user(db)
    resp = await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": user.id if state == "raw-user-id" else state},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert db.query(models.UserTokens).count() == 0


def _signed_state(user_id, *, key=None, token_type="oauth_state", expires_in=timedelta(minutes=5)):
    claims = {"sub": user_id, "type": token_type, "exp": datetime.now(timezone.utc) + expires_in}
    return jwt.encode(claims, key or auth.SECRET_KEY, algorithm=auth.ALGORITHM)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "forgery",
    [
        {"expires_in": timedelta(minutes=-1)},
        {"key": "a-different-signing-key"},
        {"token_type": "access"},
    ],
    ids=["expired", "wrong-key", "wrong-type"],
)
async def test_callback_rejects_expired_or_forged_state(client, db, auth_headers, google, forgery):
    user = _user(db)
    resp = await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": _signed_state(user.id, **forgery)},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_callback_user_denied_consent_redirects_with_reason(client, db, auth_headers, google):
    user = _user(db)
    resp = await client.get(
        "/auth/health/callback",
        params={"error": "access_denied", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    assert resp.headers["location"] == "https://app.example.com/health-error?reason=ACCESS_DENIED"
    assert db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_callback_error_reason_is_url_encoded(client, db, auth_headers, google):
    user = _user(db)
    resp = await client.get(
        "/auth/health/callback",
        params={"error": "x&evil=1#frag y", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    assert resp.headers["location"] == (
        "https://app.example.com/health-error?reason=X%26EVIL%3D1%23FRAG%20Y"
    )


@pytest.mark.anyio
async def test_callback_account_not_linked_redirects_with_reason(client, db, auth_headers, google):
    user = _user(db)
    google["identity"] = FakeResponse(
        400, {"error": {"details": [{"reason": "ACCOUNT_NOT_LINKED"}]}}
    )
    resp = await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    assert resp.headers["location"] == (
        "https://app.example.com/health-error?reason=GOOGLE_HEALTH_ACCOUNT_NOT_LINKED"
    )
    assert db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_callback_missing_core_scope_is_not_stored(client, db, auth_headers, google):
    user = _user(db)
    google["token"] = FakeResponse(
        200,
        {"access_token": "a", "refresh_token": "r", "expires_in": 10, "scope": SCOPES[0]},
    )
    resp = await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    assert resp.headers["location"].endswith("/health-error?reason=SCOPES_MISSING")
    assert db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_status_reports_connection_and_location_scope(client, db, auth_headers, google):
    user = _user(db)
    status = (await client.get("/auth/health/status", headers=auth_headers)).json()
    assert status == {
        "connected": False,
        "reconnect_required": False,
        "has_location_scope": False,
        "missing_scopes": [],
        "provider": "google",
    }

    await client.get(
        "/auth/health/callback",
        params={"code": "c", "state": auth.create_oauth_state(user.id)},
        follow_redirects=False,
    )
    status = (await client.get("/auth/health/status", headers=auth_headers)).json()
    assert status["connected"] is True and status["has_location_scope"] is True

    tokens = db.query(models.UserTokens).one()
    tokens.health_scopes = CORE_SCOPES
    db.commit()
    status = (await client.get("/auth/health/status", headers=auth_headers)).json()
    assert status["has_location_scope"] is False


@pytest.mark.anyio
async def test_status_flags_legacy_users_for_reconnect(client, db, auth_headers):
    user = _user(db)
    db.add(models.UserTokens(user_id=user.id, fitbit_id="OLD", fitbit_refresh_token="r"))
    db.commit()
    status = (await client.get("/auth/health/status", headers=auth_headers)).json()
    assert status["connected"] is False and status["reconnect_required"] is True


@pytest.mark.anyio
async def test_disconnect_revokes_and_clears_tokens_but_keeps_data(client, db, auth_headers, google):
    user = _user(db)
    db.add(
        models.UserTokens(
            user_id=user.id,
            health_user_id="H1",
            health_access_token="acc",
            health_refresh_token="ref",
            health_scopes=ALL_SCOPES,
        )
    )
    db.add(models.SleepLog(user_id=user.id, date="2026-01-01"))
    db.commit()

    resp = await client.delete("/auth/health", headers=auth_headers)

    assert resp.status_code == 200
    assert google["revoked"] == ["ref"]
    tokens = db.query(models.UserTokens).one()
    assert tokens.health_user_id is None and tokens.health_access_token is None
    assert tokens.health_refresh_token is None and tokens.health_scopes is None
    assert db.query(models.SleepLog).count() == 1


@pytest.mark.anyio
async def test_disconnect_clears_tokens_even_if_revoke_fails(
    client, db, auth_headers, google, monkeypatch
):
    user = _user(db)
    db.add(
        models.UserTokens(
            user_id=user.id,
            health_user_id="H1",
            health_access_token="acc",
            health_refresh_token="ref",
            health_scopes=ALL_SCOPES,
        )
    )
    db.commit()

    def boom(self, token):
        raise RuntimeError("revoke unavailable")

    monkeypatch.setattr("app.health.google_health.GoogleHealthProvider.revoke", boom)

    resp = await client.delete("/auth/health", headers=auth_headers)

    assert resp.status_code == 200
    tokens = db.query(models.UserTokens).one()
    assert tokens.health_access_token is None and tokens.health_refresh_token is None
    assert tokens.health_user_id is None and tokens.health_scopes is None


@pytest.mark.anyio
async def test_disconnect_without_connection_is_ok(client, auth_headers):
    assert (await client.delete("/auth/health", headers=auth_headers)).status_code == 200


@pytest.mark.anyio
async def test_me_exposes_health_flags(client, db, auth_headers):
    user = _user(db)
    me = (await client.get("/auth/me", headers=auth_headers)).json()
    assert me["health_connected"] is False and me["health_reconnect_required"] is False

    db.add(models.UserTokens(user_id=user.id, fitbit_id="OLD"))
    db.commit()
    me = (await client.get("/auth/me", headers=auth_headers)).json()
    assert me["health_reconnect_required"] is True and me["health_connected"] is False

    tokens = db.query(models.UserTokens).one()
    tokens.health_user_id = "H1"
    db.commit()
    me = (await client.get("/auth/me", headers=auth_headers)).json()
    assert me["health_connected"] is True and "fitbit_connected" not in me
