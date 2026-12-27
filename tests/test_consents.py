"""Consent per purpose: the endpoints, and the 403 of health sync and the assistant without it."""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app import consents, models
from app.workouts.service import _auto_sync_health

PURPOSES = ["health_sync", "ai_chat", "ai_health_data"]

HEALTH_ROUTES = [
    ("POST", "/health/sync"),
    ("GET", "/workouts/health-pending"),
    ("POST", "/workouts/sync-health-bulk"),
    ("POST", "/workouts/sync-health-create-missing"),
    ("POST", "/workouts/sync-gps-flags"),
    ("GET", "/workouts/any/route"),
    ("POST", "/workouts/any/sync-health"),
]
ASSISTANT_ROUTES = [
    ("GET", "/assistant/history", None),
    ("POST", "/assistant/history", {"role": "user", "content": "hi"}),
    ("GET", "/assistant/usage", None),
    ("GET", "/assistant/memory", None),
    ("POST", "/assistant/memory", {"key": "goal", "value": "strength"}),
]


def _user(db, email="user@test.com"):
    return db.query(models.User).filter_by(email=email).one()


def _forget_consents(db):
    db.query(models.UserConsent).delete()
    db.commit()


async def _states(client, headers):
    resp = await client.get("/users/me/consents", headers=headers)
    assert resp.status_code == 200
    return {c["purpose"]: c for c in resp.json()["consents"]}


@pytest.mark.anyio
async def test_a_new_user_has_every_purpose_listed_and_not_granted(client, db, auth_headers):
    _forget_consents(db)

    states = await _states(client, auth_headers)

    assert list(states) == PURPOSES
    for state in states.values():
        assert state == {
            "purpose": state["purpose"],
            "current_version": consents.CURRENT_VERSIONS[state["purpose"]],
            "granted": False,
            "granted_version": None,
            "granted_at": None,
            "withdrawn_at": None,
        }


@pytest.mark.anyio
async def test_granting_and_withdrawing_keeps_the_history(client, db, auth_headers):
    _forget_consents(db)
    version = consents.CURRENT_VERSIONS["ai_chat"]
    url = "/users/me/consents/ai_chat"

    granted = await client.put(url, json={"version": version}, headers=auth_headers)
    assert granted.status_code == 200
    assert granted.json()["granted"] is True and granted.json()["granted_at"].endswith("Z")
    assert (await client.put(url, json={"version": version}, headers=auth_headers)).status_code == 200
    assert db.query(models.UserConsent).count() == 1, "granting twice adds nothing"

    withdrawn = await client.delete(url, headers=auth_headers)
    assert withdrawn.status_code == 200
    state = (await _states(client, auth_headers))["ai_chat"]
    assert state["granted"] is False and state["granted_version"] == version
    assert state["withdrawn_at"].endswith("Z")

    await client.put(url, json={"version": version}, headers=auth_headers)
    rows = db.query(models.UserConsent).order_by(models.UserConsent.granted_at).all()
    assert [row.withdrawn_at is None for row in rows] == [False, True]
    assert (await _states(client, auth_headers))["ai_chat"]["withdrawn_at"] is None


@pytest.mark.anyio
async def test_a_new_text_version_asks_again(client, db, auth_headers, monkeypatch):
    monkeypatch.setitem(consents.CURRENT_VERSIONS, "ai_chat", "2")

    state = (await _states(client, auth_headers))["ai_chat"]
    assert state["granted"] is False and state["granted_version"] == "1" and state["current_version"] == "2"
    assert (await client.get("/assistant/history", headers=auth_headers)).status_code == 403

    stale = await client.put("/users/me/consents/ai_chat", json={"version": "1"}, headers=auth_headers)
    assert stale.status_code == 422
    await client.put("/users/me/consents/ai_chat", json={"version": "2"}, headers=auth_headers)
    assert (await client.get("/assistant/history", headers=auth_headers)).status_code == 200


@pytest.mark.anyio
async def test_one_user_cannot_see_or_change_the_consents_of_another(client, db, auth_headers, user_b_headers):
    await client.delete("/users/me/consents/ai_chat", headers=user_b_headers)

    assert (await _states(client, auth_headers))["ai_chat"]["granted"] is True
    assert (await _states(client, user_b_headers))["ai_chat"]["granted"] is False
    assert (await client.get("/assistant/history", headers=user_b_headers)).status_code == 403
    assert (await client.get("/assistant/history", headers=auth_headers)).status_code == 200


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method,url,body",
    [
        ("PUT", "/users/me/consents/marketing", {"version": "1"}),
        ("DELETE", "/users/me/consents/marketing", None),
        ("PUT", "/users/me/consents/ai_chat", {}),
        ("PUT", "/users/me/consents/ai_chat", {"version": "99"}),
    ],
)
async def test_invalid_input_is_refused(client, db, auth_headers, method, url, body):
    _forget_consents(db)

    resp = await client.request(method, url, json=body, headers=auth_headers)

    assert resp.status_code == 422
    assert db.query(models.UserConsent).count() == 0


@pytest.mark.anyio
async def test_consent_endpoints_require_login(client):
    assert (await client.get("/users/me/consents")).status_code == 401
    assert (await client.put("/users/me/consents/ai_chat", json={"version": "1"})).status_code == 401
    assert (await client.delete("/users/me/consents/ai_chat")).status_code == 401


@pytest.mark.anyio
@pytest.mark.parametrize("method,url", HEALTH_ROUTES)
async def test_health_sync_is_refused_from_the_request_after_withdrawing(client, db, auth_headers, method, url):
    before = await client.request(method, url, headers=auth_headers)
    assert before.status_code != 403

    await client.delete("/users/me/consents/health_sync", headers=auth_headers)
    resp = await client.request(method, url, headers=auth_headers)

    assert resp.status_code == 403
    assert resp.json() == {"detail": {"code": "consent_required", "purpose": "health_sync"}}


@pytest.mark.anyio
@pytest.mark.parametrize("method,url,body", ASSISTANT_ROUTES)
async def test_the_assistant_is_refused_without_consent(client, db, auth_headers, method, url, body):
    await client.delete("/users/me/consents/ai_chat", headers=auth_headers)

    resp = await client.request(method, url, json=body, headers=auth_headers)

    assert resp.status_code == 403
    assert resp.json() == {"detail": {"code": "consent_required", "purpose": "ai_chat"}}
    assert db.query(models.ChatMessage).count() == 0 and db.query(models.ChatMemory).count() == 0


@pytest.mark.anyio
async def test_stored_chat_data_can_still_be_deleted_after_withdrawing(client, db, auth_headers):
    saved = await client.post("/assistant/memory", json={"key": "k", "value": "v"}, headers=auth_headers)
    await client.delete("/users/me/consents/ai_chat", headers=auth_headers)

    assert (await client.delete("/assistant/history", headers=auth_headers)).status_code == 204
    assert (await client.delete(f"/assistant/memory/{saved.json()['id']}", headers=auth_headers)).status_code == 204


@pytest.mark.anyio
async def test_saving_a_workout_does_not_read_health_data_without_consent(client, db, auth_headers):
    user = _user(db)
    tokens = models.UserTokens(user_id=user.id, health_user_id="h")
    workout = models.Workout(
        user_id=user.id, title="Run", start_time=datetime(2026, 1, 1, 10), end_time=datetime(2026, 1, 1, 11)
    )
    db.add_all([tokens, workout])
    db.commit()
    provider = MagicMock()
    provider.is_connected.return_value = True
    provider.find_activity.return_value = None

    with patch("app.workouts.service.get_health_provider", return_value=provider):
        _auto_sync_health(db, workout, tokens)
        assert provider.find_activity.call_count == 1

        await client.delete("/users/me/consents/health_sync", headers=auth_headers)
        _auto_sync_health(db, workout, tokens)

    assert provider.find_activity.call_count == 1
