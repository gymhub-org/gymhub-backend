"""Phase 6a: GET /exercises/{id} through catalog.get_exercise_detail (catalog spec 2.4, 6a)."""
import pytest

from app import models
from app.catalog.models import ExerciseInstruction, ExerciseMuscle, ExerciseName

pytestmark = pytest.mark.anyio

INFO = dict(level="beginner", equipment="barbell", mechanic="compound", force="push", category="strength")


@pytest.fixture
def lib(db):
    pecho, triceps, hombro = (models.Muscle(name=n) for n in ("pecho", "triceps", "hombro"))
    db.add_all([pecho, triceps, hombro])
    db.flush()
    legacy = models.Exercise(name="remo", muscle_id=pecho.id)
    full = models.Exercise(name="press banca", muscle_id=pecho.id, source="free-exercise-db", **INFO)
    db.add_all([legacy, full])
    db.flush()
    db.add(ExerciseName(exercise_id=full.id, locale="en", name="Bench Press", normalized="bench press", kind="name"))
    db.add_all([
        ExerciseMuscle(exercise_id=full.id, muscle_id=pecho.id, role="primary"),
        ExerciseMuscle(exercise_id=full.id, muscle_id=hombro.id, role="secondary"),
        ExerciseMuscle(exercise_id=full.id, muscle_id=triceps.id, role="secondary"),
        ExerciseInstruction(exercise_id=full.id, locale="en", steps="Lie on the bench.\n\nLower the bar.\n  Press up.  \n"),
        ExerciseInstruction(exercise_id=full.id, locale="es", steps="Túmbate en el banco.\nBaja la barra."),
    ])
    db.commit()
    return type("Lib", (), {"legacy": legacy, "full": full, "pecho": pecho, "triceps": triceps, "hombro": hombro})


def get(client, headers, exercise, query=""):
    return client.get(f"/exercises/{exercise.id}{query}", headers=headers)


async def test_a_legacy_exercise_returns_one_primary_muscle_and_empty_info_and_instructions(client, auth_headers, lib):
    body = (await get(client, auth_headers, lib.legacy, "?lang=en")).json()
    assert body["id"] == lib.legacy.id and body["name"] == "remo" and body["slug"]
    assert body["tracking_type"] == "weight_reps"
    assert [(m["slug"], m["display_name"], m["role"]) for m in body["muscles"]] == [("chest", "chest", "primary")]
    assert body["info"] == {"level": None, "equipment": None, "mechanic": None, "force": None, "category": None}
    assert body["instructions"] == [] and body["instructions_locale"] is None


async def test_muscles_come_with_their_roles_primary_first(client, auth_headers, lib):
    body = (await get(client, auth_headers, lib.full, "?lang=en")).json()
    assert [(m["slug"], m["role"]) for m in body["muscles"]] == [
        ("chest", "primary"), ("shoulders", "secondary"), ("triceps", "secondary")]
    # the primary row equals the exercise's muscle_id
    assert body["muscles"][0]["slug"] == lib.pecho.slug


async def test_info_codes_are_returned_as_stored(client, auth_headers, lib):
    assert (await get(client, auth_headers, lib.full)).json()["info"] == INFO


async def test_instructions_are_one_step_per_line_in_the_request_locale(client, auth_headers, lib):
    es = (await get(client, auth_headers, lib.full, "?lang=es")).json()
    assert es["instructions"] == ["Túmbate en el banco.", "Baja la barra."] and es["instructions_locale"] == "es"
    assert es["display_name"] == "press banca" and es["muscles"][0]["display_name"] == "pecho"
    en = (await get(client, auth_headers, lib.full, "?lang=en")).json()
    assert en["instructions"] == ["Lie on the bench.", "Lower the bar.", "Press up."] and en["instructions_locale"] == "en"
    assert en["display_name"] == "Bench Press" and en["muscles"][0]["display_name"] == "chest"


async def test_a_locale_without_instructions_falls_back_to_english(client, auth_headers, lib):
    body = (await get(client, auth_headers, lib.full, "?lang=fr")).json()
    assert body["instructions"][0] == "Lie on the bench." and body["instructions_locale"] == "en"


async def test_the_locale_comes_from_the_user_then_accept_language(client, auth_headers, db, lib):
    resp = await client.get(f"/exercises/{lib.full.id}", headers={**auth_headers, "Accept-Language": "es"})
    assert resp.json()["instructions_locale"] == "es"
    user = db.query(models.User).filter_by(email="user@test.com").one()
    user.locale = "en"
    db.commit()
    resp = await client.get(f"/exercises/{lib.full.id}", headers={**auth_headers, "Accept-Language": "es"})
    assert resp.json()["instructions_locale"] == "en"


async def test_exercise_muscles_rows_that_do_not_exist_fall_back_to_muscle_id(client, auth_headers, db, lib):
    db.query(ExerciseMuscle).filter_by(exercise_id=lib.full.id).delete()
    db.commit()
    body = (await get(client, auth_headers, lib.full, "?lang=en")).json()
    assert [(m["slug"], m["role"]) for m in body["muscles"]] == [("chest", "primary")]


async def test_a_missing_id_is_404(client, auth_headers, lib):
    assert (await client.get("/exercises/does-not-exist", headers=auth_headers)).status_code == 404


async def test_it_needs_a_logged_in_user(client, lib):
    assert (await client.get(f"/exercises/{lib.full.id}")).status_code in (401, 403)


async def test_a_pending_exercise_is_visible_to_root_only(client, auth_headers, root_headers, db, lib):
    lib.full.status = "pending"
    db.commit()
    assert (await get(client, auth_headers, lib.full)).status_code == 404
    resp = await get(client, root_headers, lib.full)
    assert resp.status_code == 200 and resp.json()["id"] == lib.full.id


async def test_the_old_endpoints_are_unchanged(client, auth_headers, root_headers, lib):
    listed = (await client.get("/exercises", headers=auth_headers)).json()
    assert {e["name"] for e in listed} == {"remo", "press banca"} and "instructions" not in listed[0]
    assert (await client.get("/exercises/unique", headers=auth_headers)).status_code == 200
    assert (await client.get("/exercises/pending", headers=root_headers)).status_code == 200
    assert (await client.get("/exercises/resolve?text=remo", headers=auth_headers)).json()["status"] == "matched"
    assert (await client.get(f"/exercises/{lib.full.id}/media", headers=auth_headers)).status_code == 200
