"""``GET /users/me/export``: everything the user owns, no credentials and nothing of anybody else."""
import pytest

from app import export, models
from tests.test_account_deletion import _seed, _user_tables

SECTIONS = ("workouts", "sleep_logs", "daily_health", "weight_logs", "chat_messages", "chat_memories",
            "exercise_requests", "feedback", "consents")


def test_every_table_of_a_user_is_exported_or_excluded_with_a_reason():
    tables = _user_tables() - {"users"}
    assert set(export.EXPORTED) - {"users"} | set(export.EXCLUDED) == tables
    assert not set(export.EXPORTED) & set(export.EXCLUDED)
    assert all(export.EXCLUDED.values())


def test_every_column_of_an_exported_table_is_listed_as_exported_or_left_out():
    for name, (exported, omitted) in export.EXPORTED.items():
        columns = {column.key for column in models.Base.metadata.tables[name].columns}
        assert set(exported) | set(omitted) == columns, name
        assert not set(exported) & set(omitted), name


@pytest.mark.anyio
async def test_the_export_has_the_users_data_and_no_tokens_or_other_users(client, db, auth_headers, user_b_headers):
    mine, other = _seed(db, "user@test.com"), _seed(db, "user-b@test.com")
    db.add(models.ChatMessage(user_id=other, role="user", content="secret of b"))
    db.add(models.ChatMemory(user_id=mine, key="goal", value="mine only"))
    db.commit()

    resp = await client.get("/users/me/export", headers=auth_headers)

    assert resp.status_code == 200 and "attachment" in resp.headers["content-disposition"]
    body = resp.json()
    assert body["format_version"] == 1 and body["profile"]["email"] == "user@test.com"
    assert all(body[section] for section in SECTIONS), "every section has the seeded rows"
    assert len(body["workouts"]) == 2
    workout = next(w for w in body["workouts"] if w["sets"])
    assert workout["sets"][0]["exercise"] == "press" and workout["sets"][0]["muscle"] == "pecho"
    assert workout["health_data"]["calories"] == 1
    assert "mine only" in resp.text
    for secret in ("secret of b", "user-b@test.com", "acc", f"ref-{mine}", '"health"', mine, other):
        assert secret not in [*_strings(body)], secret
    assert not any("token" in key for key in _keys(body))


def _strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def _keys(value):
    if isinstance(value, dict):
        yield from value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _keys(item)


@pytest.mark.anyio
async def test_the_export_of_an_empty_account_is_valid(client, auth_headers):
    body = (await client.get("/users/me/export", headers=auth_headers)).json()

    assert body["workouts"] == [] and body["chat_messages"] == []
    assert len(body["consents"]) == 3


@pytest.mark.anyio
async def test_exporting_requires_login(client):
    assert (await client.get("/users/me/export")).status_code == 401
