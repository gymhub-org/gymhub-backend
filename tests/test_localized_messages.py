"""Error and success messages carry a stable code and follow the request locale (user, then Accept-Language)."""
import pytest

from app import messages, models

pytestmark = pytest.mark.anyio

URL = "/exercises/not-an-id/media"  # 404 "Exercise not found"


async def test_a_request_with_no_locale_keeps_the_original_text_and_gains_a_code(client, auth_headers):
    body = (await client.get(URL, headers=auth_headers)).json()
    assert body == {"detail": "Exercise not found", "code": "EXERCISE_NOT_FOUND"}


async def test_accept_language_picks_the_text(client, auth_headers):
    es = (await client.get(URL, headers={**auth_headers, "Accept-Language": "es-AR,es;q=0.9"})).json()
    en = (await client.get(URL, headers={**auth_headers, "Accept-Language": "en-US"})).json()
    assert es == {"detail": "Ejercicio no encontrado", "code": "EXERCISE_NOT_FOUND"}
    assert en == {"detail": "Exercise not found", "code": "EXERCISE_NOT_FOUND"}


async def test_the_user_locale_wins_over_accept_language(client, auth_headers, db):
    db.query(models.User).filter_by(email="user@test.com").update({"locale": "es"})
    db.commit()
    resp = await client.get(URL, headers={**auth_headers, "Accept-Language": "en"})
    assert resp.json()["detail"] == "Ejercicio no encontrado"
    db.query(models.User).filter_by(email="user@test.com").update({"locale": "en"})
    db.commit()
    resp = await client.get(URL, headers={**auth_headers, "Accept-Language": "es"})
    assert resp.json()["detail"] == "Exercise not found"


async def test_status_and_headers_of_the_error_are_kept(client):
    resp = await client.get("/exercises/muscles")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert resp.json()["code"] == "AUTH_NOT_AUTHENTICATED"


async def test_a_legacy_spanish_text_is_translated_to_english_on_request(client):
    resp = await client.post("/auth/refresh", headers={"Accept-Language": "en"})
    assert resp.json() == {"detail": "No active session", "code": "AUTH_NO_SESSION"}
    resp = await client.post("/auth/refresh", headers={"Accept-Language": "es"})
    assert resp.json() == {"detail": "No hay sesión activa", "code": "AUTH_NO_SESSION"}


async def test_an_error_that_is_not_in_the_table_is_left_alone(client, root_headers):
    resp = await client.post("/exercises/standardize", headers=root_headers, json={"standard_name": "x", "exercise_ids_to_merge": ["nope"], "muscle_id": "nope"})
    assert resp.status_code == 400 and "code" not in resp.json()


async def _merge(client, headers, muscle, db):
    a = models.Exercise(name="banca a", muscle_id=muscle.id)
    b = models.Exercise(name="banca b", muscle_id=muscle.id)
    db.add_all([a, b])
    db.commit()
    return await client.post(
        "/exercises/standardize",
        headers=headers,
        json={"standard_name": "Press", "exercise_ids_to_merge": [a.id, b.id], "muscle_id": muscle.id},
    )


async def test_standardize_answers_a_code_params_and_the_message_in_the_locale(client, root_headers, db, sample_muscle):
    resp = await _merge(client, {**root_headers, "Accept-Language": "es"}, sample_muscle, db)
    body = resp.json()
    assert body["code"] == "EXERCISES_MERGED"
    assert body["params"] == {"merged": 2, "standard_name": "Press", "workouts": 0}
    assert body["message"] == "Se unificaron 2 ejercicios en 'Press'. Se actualizaron 0 entrenamientos."


async def test_standardize_without_a_locale_keeps_the_english_text(client, root_headers, db, sample_muscle):
    body = (await _merge(client, root_headers, sample_muscle, db)).json()
    assert body["message"] == "Successfully merged 2 exercises into 'Press'. Updated 0 workouts."


def test_every_code_has_both_languages_and_the_same_placeholders():
    import re

    for m in messages.MESSAGES.values():
        assert m.en and m.es, m.code
        assert set(re.findall(r"{(\w+)}", m.en)) == set(re.findall(r"{(\w+)}", m.es)), m.code
    assert len({m.code for m in messages.MESSAGES.values()}) == len(messages.MESSAGES)


def test_a_text_is_matched_to_one_code_only():
    assert messages.code_for_text("Exercise with this name already exists") == "EXERCISE_NAME_TAKEN"
    assert messages.code_for_text("Usuario no encontrado") == "AUTH_USER_NOT_FOUND"
    assert messages.code_for_text("something else") is None
