from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from jose import jwt

from app import auth, models

SECRET_KEY = "your-secret-key-please-change-me"
ALGORITHM = "HS256"


@pytest.mark.anyio
async def test_get_me(client, auth_headers):
    response = await client.get("/auth/me", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == "user@test.com"
    assert data["name"] == "Test User"
    assert "id" in data
    assert "has_calendar" in data
    assert "health_connected" in data
    assert "fitbit_connected" not in data
    assert data["has_calendar"] is False
    assert data["health_connected"] is False


@pytest.mark.anyio
async def test_get_me_no_token(client):
    response = await client.get("/auth/me")
    assert response.status_code == 401


@pytest.mark.anyio
async def test_missing_auth_header_returns_401(client):
    response = await client.get("/workouts")
    assert response.status_code == 401


@pytest.mark.anyio
async def test_malformed_token_returns_401(client):
    response = await client.get(
        "/workouts",
        headers={"Authorization": "Bearer garbage"},
    )
    assert response.status_code == 401


@pytest.mark.anyio
async def test_expired_token_returns_401(client):
    expired_payload = {
        "sub": "ghost@test.com",
        "exp": datetime.utcnow() - timedelta(hours=1),
    }
    expired_token = jwt.encode(expired_payload, SECRET_KEY, algorithm=ALGORITHM)
    response = await client.get(
        "/workouts",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Refresh token
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_refresh_token(client):
    # Obtain a refresh cookie through the Google OAuth flow (the only login path)
    mock_google_response = MagicMock()
    mock_google_response.status_code = 200
    mock_google_response.json.return_value = {
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "id_token": "fake-id-token",
    }
    mock_id_info = {
        "email": "refresh@test.com",
        "name": "Refresh",
        "picture": "https://example.com/pic.jpg",
        "sub": "google-sub-refresh",
        "email_verified": True,
    }
    with (
        patch("app.routers.auth_routes.requests.post", return_value=mock_google_response),
        patch("app.routers.auth_routes.id_token.verify_oauth2_token", return_value=mock_id_info),
    ):
        login_resp = await client.post("/auth/google", json={"code": "fake-code"})
    refresh_cookie = login_resp.cookies.get("refresh_token")
    assert refresh_cookie is not None

    resp = await client.post("/auth/refresh", cookies={"refresh_token": refresh_cookie})
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert data["user"]["email"] == "refresh@test.com"


@pytest.mark.anyio
async def test_refresh_no_cookie(client):
    resp = await client.post("/auth/refresh")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_logout(client):
    resp = await client.post("/auth/logout")
    assert resp.status_code == 200
    assert resp.json()["message"] == "Sesión cerrada"


# ---------------------------------------------------------------------------
# Update profile (PUT /auth/me)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_update_profile_height(client, auth_headers):
    resp = await client.put(
        "/auth/me",
        headers=auth_headers,
        json={"height_cm": 178.5},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["height_cm"] == 178.5


# ---------------------------------------------------------------------------
# Google OAuth (mocked)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_google_auth_mock(client):
    mock_google_response = MagicMock()
    mock_google_response.status_code = 200
    mock_google_response.json.return_value = {
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "id_token": "fake-id-token",
    }

    mock_id_info = {
        "email": "google@test.com",
        "name": "Google User",
        "picture": "https://example.com/pic.jpg",
        "sub": "google-sub-123",
        "email_verified": True,
    }

    with (
        patch("app.routers.auth_routes.requests.post", return_value=mock_google_response),
        patch("app.routers.auth_routes.id_token.verify_oauth2_token", return_value=mock_id_info),
    ):
        resp = await client.post("/auth/google", json={"code": "fake-code"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["user"]["email"] == "google@test.com"
    assert "access_token" in data


@pytest.mark.anyio
async def test_google_auth_failure(client):
    mock_fail_response = MagicMock()
    mock_fail_response.status_code = 400
    mock_fail_response.text = "invalid_grant"

    with patch("app.routers.auth_routes.requests.post", return_value=mock_fail_response):
        resp = await client.post("/auth/google", json={"code": "bad-code"})

    assert resp.status_code == 400


@pytest.mark.anyio
async def test_missing_bearer_token_is_rejected(client):
    resp = await client.get("/auth/me")
    assert resp.status_code == 401


@pytest.mark.anyio
async def test_non_bearer_authorization_is_rejected(client):
    resp = await client.get("/auth/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert resp.status_code == 401


def _user_id(db) -> str:
    return db.query(models.User.id).filter(models.User.email == "user@test.com").scalar()


def _bearer(db, payload_extra: dict) -> dict:
    payload = {"sub": _user_id(db), "exp": datetime.utcnow() + timedelta(minutes=5)}
    payload.update(payload_extra)
    token = jwt.encode(payload, auth.SECRET_KEY, algorithm=auth.ALGORITHM)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.anyio
@pytest.mark.parametrize("token_type", ["refresh", "oauth_state"])
async def test_non_access_token_types_are_rejected(client, db, auth_headers, token_type):
    """Refresh and OAuth state tokens must not authenticate API calls."""
    response = await client.get("/auth/me", headers=_bearer(db, {"type": token_type}))
    assert response.status_code == 401


@pytest.mark.anyio
async def test_legacy_access_token_without_type_still_works(client, db, auth_headers):
    """Access tokens issued before the explicit type claim keep working."""
    response = await client.get("/auth/me", headers=_bearer(db, {}))
    assert response.status_code == 200


def test_new_access_tokens_carry_an_explicit_type():
    token = auth.create_access_token(data={"sub": "user@test.com"})
    assert jwt.get_unverified_claims(token)["type"] == "access"


@pytest.mark.anyio
async def test_real_refresh_token_cannot_call_api(client, db, auth_headers):
    token = auth.create_refresh_token(data={"sub": _user_id(db)})
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
