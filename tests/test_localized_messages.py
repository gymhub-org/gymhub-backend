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

    from app import i18n

    english = i18n.messages_for("en")
    assert english and len(messages.codes()) == len(english)
    for loc in i18n.supported_locales():
        texts = i18n.messages_for(loc)
        assert set(texts) == set(english), loc
        for code, text in texts.items():
            assert text, (loc, code)
            assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", english[code])), (loc, code)


def test_a_text_is_matched_to_one_code_only():
    assert messages.code_for_text("Exercise with this name already exists") == "EXERCISE_NAME_TAKEN"
    assert messages.code_for_text("Usuario no encontrado") == "AUTH_USER_NOT_FOUND"
    assert messages.code_for_text("something else") is None


async def test_the_rate_limit_answers_a_code_in_the_request_locale(client):
    from app.main import app
    from slowapi.errors import RateLimitExceeded
    from slowapi.wrappers import Limit
    from limits import parse
    from starlette.requests import Request

    handler = app.exception_handlers[RateLimitExceeded]
    limit = Limit(parse("1/minute"), lambda *_: "k", None, False, None, None, None, 1, False)
    app.state.limiter._inject_headers = lambda response, _limit: response  # no window state in this unit
    for lang, text in (("es", "Demasiadas solicitudes"), ("en", "Too many requests")):
        scope = {"type": "http", "headers": [(b"accept-language", lang.encode())], "state": {"view_rate_limit": None}, "app": app}
        resp = handler(Request(scope), RateLimitExceeded(limit))
        body = __import__("json").loads(resp.body)
        assert resp.status_code == 429 and body["code"] == "RATE_LIMITED" and body["detail"].startswith(text)


async def test_fixed_texts_that_the_ui_shows_are_translated(client, auth_headers):
    es = {**auth_headers, "Accept-Language": "es"}
    resp = await client.delete("/workouts/nope", headers=es)
    assert resp.json() == {"detail": "Entrenamiento no encontrado", "code": "WORKOUT_NOT_FOUND"}
    resp = await client.post("/auth/refresh", headers={"Accept-Language": "es"}, cookies={"refresh_token": "junk"})
    assert resp.json() == {"detail": "Token inválido", "code": "AUTH_INVALID_TOKEN"}
    resp = await client.post("/auth/refresh", headers={"Accept-Language": "en"}, cookies={"refresh_token": "junk"})
    assert resp.json() == {"detail": "Invalid token", "code": "AUTH_INVALID_TOKEN"}


async def test_logout_and_delete_answers_follow_the_locale(client, auth_headers, root_headers, db, sample_muscle):
    out = (await client.post("/auth/logout", headers={"Accept-Language": "en"})).json()
    assert out == {"message": "Signed out", "code": "SESSION_CLOSED"}
    out = (await client.post("/auth/logout", headers={"Accept-Language": "es"})).json()
    assert out["message"] == "Sesión cerrada"
    resp = await client.delete(f"/muscles/{sample_muscle.id}", headers={**root_headers, "Accept-Language": "es"})
    body = resp.json()
    assert body["code"] == "MUSCLE_DELETED" and body["params"] == {"name": sample_muscle.name}
    assert body["message"] == f"Grupo muscular '{sample_muscle.name}' eliminado"


def test_summaries_are_built_from_counts_in_the_locale():
    es = messages.health_sync_summary("es", 2, 1, 0, 1, 0, 0)
    en = messages.health_sync_summary("en", 2, 1, 0, 1, 0, 0)
    assert es["message"] == "Sincronización de salud: 2 emparejado(s), 1 actualizado(s) en Calendar, 1 sin coincidencia."
    assert en["message"] == "Health sync: 2 matched, 1 updated in Calendar, 1 without a match."
    assert messages.health_sync_summary("en", 0, 0, 0, 0, 0, 0)["code"] == "HEALTH_SYNC_NONE"
    assert messages.health_create_summary("es", 3, 1)["message"] == (
        "Sincronización de actividades de salud: 3 actividad(es) añadida(s) al calendario, 1 con error."
    )
    assert messages.health_create_summary("en", 0, 0)["message"] == "No new health activities found."
    cal = messages.calendar_sync_summary("es", "incremental", 4, 1, 2)
    assert cal["code"] == "CALENDAR_SYNC_INCREMENTAL" and "(1 entrenamientos huérfanos eliminados)" in cal["message"]
    assert messages.calendar_sync_summary(None, "full", 4, 0, 0)["message"] == (
        "Successfully synced 4 workouts from Google Calendar (full)"
    )


async def test_the_in_use_error_has_a_code_params_and_the_locale_text(client, root_headers, db, sample_muscle, sample_exercise, auth_headers):
    from datetime import datetime
    w = models.Workout(user_id=db.query(models.User).filter_by(email="user@test.com").one().id, start_time=datetime(2026, 1, 1), end_time=datetime(2026, 1, 1, 1), title="Push")
    db.add(w)
    db.flush()
    db.add(models.ExerciseSet(workout_id=w.id, exercise_id=sample_exercise.id, value="50", measurement="kg"))
    db.commit()
    resp = await client.delete(f"/exercises/{sample_exercise.id}", headers={**root_headers, "Accept-Language": "es"})
    body = resp.json()
    assert resp.status_code == 409 and body["code"] == "EXERCISE_IN_USE"
    assert body["detail"].startswith("El ejercicio ") and body["params"]["sets"] == 1
