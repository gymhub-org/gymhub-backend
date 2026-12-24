"""Exercise and muscle names in the request locale on workouts, analytics and /exercises/unique."""
import pytest

from app import models
from app.catalog.models import ExerciseName

pytestmark = pytest.mark.anyio

ES = {"Accept-Language": "es"}
EN = {"Accept-Language": "en"}


@pytest.fixture
def named(db, sample_exercise, sample_muscle):
    """'press banca' / 'pecho' with English names added (the Spanish ones come from the stored names)."""
    for locale, name in (("en", "Bench Press"),):
        db.add(ExerciseName(exercise_id=sample_exercise.id, locale=locale, name=name, normalized=name.lower(), kind="name"))
    db.commit()
    return sample_exercise


async def _create(client, headers, exercise):
    resp = await client.post(
        "/workouts",
        headers=headers,
        json={
            "title": "Pecho",
            "start_time": "2026-05-01T10:00:00",
            "end_time": "2026-05-01T11:00:00",
            "exercise_sets": [{"exercise_id": exercise.id, "reps": 5, "weight_kg": 80, "is_completed": True}],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp


def _names(workout):
    ex = workout["exercise_sets"][0]["exercise"]
    return ex["name"], ex["display_name"], ex["muscle"]["name"], ex["muscle"]["display_name"]


async def test_workouts_carry_display_names_in_the_request_locale(client, auth_headers, named):
    created = await _create(client, {**auth_headers, **EN}, named)
    assert _names(created.json()) == ("press banca", "Bench Press", "pecho", "chest")

    listed = (await client.get("/workouts", headers={**auth_headers, **ES})).json()
    assert _names(listed[0]) == ("press banca", "press banca", "pecho", "pecho")
    listed_en = (await client.get("/workouts", headers={**auth_headers, **EN})).json()
    assert _names(listed_en[0]) == ("press banca", "Bench Press", "pecho", "chest")

    one = (await client.get(f"/workouts/{created.json()['id']}", headers={**auth_headers, **EN})).json()
    assert _names(one) == ("press banca", "Bench Press", "pecho", "chest")


async def test_update_returns_display_names(client, auth_headers, named):
    created = (await _create(client, auth_headers, named)).json()
    resp = await client.put(f"/workouts/{created['id']}", headers={**auth_headers, **EN}, json={
        "title": "Chest day", "start_time": "2026-05-01T10:00:00", "end_time": "2026-05-01T11:00:00",
        "exercise_sets": [{"exercise_id": named.id, "reps": 5, "weight_kg": 80, "is_completed": True}],
    })
    assert resp.status_code == 200
    assert _names(resp.json())[1] == "Bench Press"


async def test_the_user_locale_beats_accept_language_and_lang_beats_both(client, auth_headers, named, db):
    await _create(client, auth_headers, named)
    db.query(models.User).filter_by(email="user@test.com").update({"locale": "en"})
    db.commit()
    assert _names((await client.get("/workouts", headers={**auth_headers, **ES})).json()[0])[1] == "Bench Press"
    assert _names((await client.get("/workouts?lang=es", headers={**auth_headers, **EN})).json()[0])[1] == "press banca"


async def test_max_lifts_frequency_and_balance_have_display_names(client, auth_headers, named):
    await _create(client, auth_headers, named)
    lift = (await client.get("/analytics/max-lifts", headers={**auth_headers, **EN})).json()[0]
    assert (lift["exercise_name"], lift["exercise_display_name"], lift["muscle_name"], lift["muscle_display_name"]) == (
        "press banca", "Bench Press", "pecho", "chest")
    lift_es = (await client.get("/analytics/max-lifts", headers={**auth_headers, **ES})).json()[0]
    assert (lift_es["exercise_display_name"], lift_es["muscle_display_name"]) == ("press banca", "pecho")

    freq = (await client.get("/analytics/frequency?days=3650", headers={**auth_headers, **EN})).json()[0]
    assert (freq["exercise_name"], freq["exercise_display_name"], freq["muscle_display_name"]) == ("press banca", "Bench Press", "chest")

    balance = (await client.get("/analytics/muscle-balance?days=3650", headers={**auth_headers, **EN})).json()
    assert balance and {p["muscle"] for p in balance} == {"pecho"} and {p["muscle_display_name"] for p in balance} == {"chest"}


async def test_unique_exercises_have_display_names(client, auth_headers, named):
    en = (await client.get("/exercises/unique", headers={**auth_headers, **EN})).json()[0]
    assert (en["name"], en["display_name"], en["muscle_name"], en["muscle_display_name"]) == ("press banca", "Bench Press", "pecho", "chest")
    es = (await client.get("/exercises/unique", headers={**auth_headers, **ES})).json()[0]
    assert (es["display_name"], es["muscle_display_name"]) == ("press banca", "pecho")
