"""Catalog API (spec Phase 1, PR 1c): additive fields, name resolution, user locale."""
from unittest.mock import MagicMock, patch

import pytest

from app import auth, catalog, models
from app.catalog.models import ExerciseName

OLD_EXERCISE_KEYS = {"id", "name", "muscle_id", "muscle"}
OLD_MUSCLE_KEYS = {"id", "name"}


def _name(db, exercise, locale, text, kind="name"):
    db.add(ExerciseName(exercise_id=exercise.id, locale=locale, name=text,
                        normalized=catalog.normalize(text), kind=kind))
    db.commit()


@pytest.fixture
def squat(db, sample_muscle):
    ex = models.Exercise(name="sentadilla", muscle_id=sample_muscle.id)
    db.add(ex)
    db.commit()
    _name(db, ex, "en", "squat")
    _name(db, ex, "en", "squats", "alias")
    return ex


def _by_name(items):
    return {i["name"]: i for i in items}


# ---- GET /exercises and /muscles ---------------------------------------------


@pytest.mark.anyio
async def test_exercises_keep_every_old_field_and_add_slug_and_display_name(
    client, auth_headers, sample_exercise, sample_muscle
):
    body = (await client.get("/exercises", headers=auth_headers)).json()

    assert len(body) == 1
    item = body[0]
    assert OLD_EXERCISE_KEYS <= set(item)
    assert set(item) == OLD_EXERCISE_KEYS | {"slug", "display_name", "tracking_type"}
    assert item["id"] == sample_exercise.id
    assert item["name"] == "press banca"
    assert item["muscle_id"] == sample_muscle.id
    assert item["muscle"] == {"id": sample_muscle.id, "name": "pecho"}  # nested muscle unchanged
    assert item["slug"] == "press-banca"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "headers", "expected"),
    [
        ("", {}, "squat"),  # no locale anywhere -> en
        ("?lang=es", {}, "sentadilla"),
        ("?lang=en", {}, "squat"),
        ("?lang=xx", {}, "squat"),  # unsupported -> falls to en
        ("", {"Accept-Language": "es-ES,es;q=0.9"}, "sentadilla"),
        ("?lang=en", {"Accept-Language": "es"}, "squat"),  # ?lang= beats the header
    ],
)
async def test_exercise_display_name_follows_the_request_locale(
    client, auth_headers, squat, query, headers, expected
):
    body = (await client.get(f"/exercises{query}", headers={**auth_headers, **headers})).json()

    assert body[0]["display_name"] == expected
    assert body[0]["name"] == "sentadilla"  # the stored name never changes


@pytest.mark.anyio
async def test_exercise_without_a_translation_shows_its_stored_name(client, auth_headers, sample_exercise):
    body = (await client.get("/exercises?lang=en", headers=auth_headers)).json()

    assert body[0]["display_name"] == "press banca"


@pytest.mark.anyio
async def test_the_stored_user_locale_is_used_and_lang_overrides_it(client, auth_headers, squat, db):
    await client.put("/users/me/locale", json={"locale": "es"}, headers=auth_headers)

    assert (await client.get("/exercises", headers=auth_headers)).json()[0]["display_name"] == "sentadilla"
    assert (await client.get("/exercises?lang=en", headers=auth_headers)).json()[0]["display_name"] == "squat"


@pytest.mark.anyio
async def test_exercises_still_filter_by_muscle(client, auth_headers, squat, db):
    other = models.Muscle(name="espalda")
    db.add(other)
    db.commit()
    db.add(models.Exercise(name="remo", muscle_id=other.id))
    db.commit()

    body = (await client.get(f"/exercises?muscle_id={other.id}", headers=auth_headers)).json()

    assert [e["name"] for e in body] == ["remo"]


@pytest.mark.anyio
async def test_muscles_keep_old_fields_and_add_slug_and_display_name(client, db):
    for name in ("pecho", "Movilidad"):
        db.add(models.Muscle(name=name))
    db.commit()

    es = _by_name((await client.get("/muscles?lang=es")).json())
    en = _by_name((await client.get("/muscles?lang=en")).json())
    header = _by_name((await client.get("/muscles", headers={"Accept-Language": "es"})).json())

    assert OLD_MUSCLE_KEYS <= set(es["pecho"])
    assert set(es["pecho"]) == OLD_MUSCLE_KEYS | {"slug", "display_name"}
    assert (es["pecho"]["slug"], es["pecho"]["display_name"]) == ("chest", "pecho")
    assert en["pecho"]["display_name"] == "chest"
    assert header["pecho"]["display_name"] == "pecho"
    assert en["Movilidad"]["display_name"] == "Movilidad"  # custom muscle: no translation
    assert es["Movilidad"]["slug"] == "movilidad"


# ---- GET /exercises/resolve ----------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["squat", "Squats", "SENTADILLA", "sentadilla."])
async def test_resolve_matches_names_and_aliases_in_any_locale(client, auth_headers, squat, text):
    resp = await client.get("/exercises/resolve", params={"text": text}, headers=auth_headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "matched"
    assert body["exercise"]["id"] == squat.id
    assert set(body["exercise"]) >= {"id", "name", "slug", "display_name", "muscle"}
    assert "candidates" not in body


@pytest.mark.anyio
async def test_resolve_display_name_follows_lang(client, auth_headers, squat):
    body = (await client.get("/exercises/resolve", params={"text": "squat", "lang": "es"}, headers=auth_headers)).json()

    assert body["exercise"]["display_name"] == "sentadilla"


@pytest.mark.anyio
async def test_resolve_prefers_the_locale_of_the_request(client, auth_headers, db, sample_muscle):
    spanish = models.Exercise(name="press", muscle_id=sample_muscle.id)
    english = models.Exercise(name="bench", muscle_id=sample_muscle.id)
    db.add_all([spanish, english])
    db.commit()
    _name(db, english, "en", "press")

    es = (await client.get("/exercises/resolve", params={"text": "press", "lang": "es"}, headers=auth_headers)).json()
    en = (await client.get("/exercises/resolve", params={"text": "press", "lang": "en"}, headers=auth_headers)).json()

    assert (es["exercise"]["id"], en["exercise"]["id"]) == (spanish.id, english.id)


@pytest.mark.anyio
async def test_resolve_unknown_has_no_exercise_and_is_never_fuzzy(client, auth_headers, squat):
    for text in ("squa", "sentadillas", "something else"):
        body = (await client.get("/exercises/resolve", params={"text": text}, headers=auth_headers)).json()
        assert body == {"status": "unknown"}


@pytest.fixture
def two_rows(db, sample_muscle):
    """The same text on two exercises of different muscles."""
    other = models.Muscle(name="espalda")
    db.add(other)
    db.commit()
    first = models.Exercise(name="remo", muscle_id=sample_muscle.id)
    second = models.Exercise(name="Remo ", muscle_id=other.id)
    db.add_all([first, second])
    db.commit()
    return first, second, other


@pytest.mark.anyio
async def test_resolve_ambiguous_returns_the_candidates_and_writes_nothing(client, auth_headers, db, two_rows):
    first, second, _ = two_rows
    before = (db.query(models.Exercise).count(), db.query(ExerciseName).count(), db.query(models.ExerciseSet).count())

    resp = await client.get("/exercises/resolve", params={"text": "remo"}, headers=auth_headers)

    body = resp.json()
    assert body["status"] == "ambiguous"
    assert "exercise" not in body
    assert {c["id"] for c in body["candidates"]} == {first.id, second.id}
    assert all({"slug", "display_name", "muscle"} <= set(c) for c in body["candidates"])
    assert (db.query(models.Exercise).count(), db.query(ExerciseName).count(), db.query(models.ExerciseSet).count()) == before


@pytest.mark.anyio
async def test_resolve_narrows_by_muscle_id_or_muscle_name(client, auth_headers, two_rows):
    first, second, other = two_rows

    by_id = await client.get("/exercises/resolve", params={"text": "remo", "muscle": other.id}, headers=auth_headers)
    by_name = await client.get("/exercises/resolve", params={"text": "remo", "muscle": "Espalda"}, headers=auth_headers)
    by_alias = await client.get("/exercises/resolve", params={"text": "remo", "muscle": "pechos"}, headers=auth_headers)

    assert by_id.json()["exercise"]["id"] == second.id
    assert by_name.json()["exercise"]["id"] == second.id
    assert by_alias.json()["exercise"]["id"] == first.id


@pytest.mark.anyio
async def test_resolve_with_a_muscle_that_does_not_exist_is_404(client, auth_headers, squat):
    resp = await client.get("/exercises/resolve", params={"text": "squat", "muscle": "nope"}, headers=auth_headers)

    assert resp.status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize("params", [{}, {"text": ""}, {"text": "x" * 201}])
async def test_resolve_rejects_a_missing_empty_or_huge_text(client, auth_headers, params):
    resp = await client.get("/exercises/resolve", params=params, headers=auth_headers)

    assert resp.status_code == 422


@pytest.mark.anyio
async def test_resolve_requires_a_token(client, squat):
    assert (await client.get("/exercises/resolve", params={"text": "squat"})).status_code == 401


@pytest.mark.anyio
async def test_a_blank_text_is_unknown(client, auth_headers, squat):
    body = (await client.get("/exercises/resolve", params={"text": "   "}, headers=auth_headers)).json()

    assert body == {"status": "unknown"}


# ---- PUT /users/me/locale -----------------------------------------------------


@pytest.mark.anyio
async def test_locale_defaults_to_null_and_reads_back_after_each_change(client, auth_headers):
    assert (await client.get("/auth/me", headers=auth_headers)).json()["locale"] is None

    first = await client.put("/users/me/locale", json={"locale": "es"}, headers=auth_headers)
    assert first.status_code == 200 and first.json() == {"locale": "es"}
    assert (await client.get("/auth/me", headers=auth_headers)).json()["locale"] == "es"

    await client.put("/users/me/locale", json={"locale": "EN"}, headers=auth_headers)  # case-insensitive
    assert (await client.get("/auth/me", headers=auth_headers)).json()["locale"] == "en"


@pytest.mark.anyio
@pytest.mark.parametrize("body", [{"locale": "xx"}, {"locale": ""}, {"locale": "es-ES"}, {"locale": 5}, {"locale": None}, {}])
async def test_an_invalid_locale_is_422_and_keeps_the_stored_one(client, auth_headers, body):
    await client.put("/users/me/locale", json={"locale": "es"}, headers=auth_headers)

    resp = await client.put("/users/me/locale", json=body, headers=auth_headers)

    assert resp.status_code == 422
    assert (await client.get("/auth/me", headers=auth_headers)).json()["locale"] == "es"


@pytest.mark.anyio
async def test_a_locale_belongs_to_its_user(client, auth_headers, user_b_headers):
    await client.put("/users/me/locale", json={"locale": "es"}, headers=auth_headers)

    assert (await client.get("/auth/me", headers=user_b_headers)).json()["locale"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-valid-token"}])
async def test_setting_the_locale_without_a_valid_token_is_401(client, headers):
    resp = await client.put("/users/me/locale", json={"locale": "es"}, headers=headers)

    assert resp.status_code == 401


# ---- Google locale at first login ---------------------------------------------


async def _google_login(client, email, **claims):
    google = MagicMock(status_code=200)
    google.json.return_value = {"access_token": "a", "refresh_token": "r", "id_token": "i"}
    info = {"email": email, "name": "N", "picture": "", "sub": f"sub-{email}", "email_verified": True, **claims}
    with (
        patch("app.routers.auth_routes.requests.post", return_value=google),
        patch("app.routers.auth_routes.id_token.verify_oauth2_token", return_value=info),
    ):
        return await client.post("/auth/google", json={"code": "c"})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("claims", "expected"),
    [({"locale": "es"}, "es"), ({"locale": "es-419"}, "es"), ({"locale": "en_GB"}, "en"),
     ({"locale": "fr"}, None), ({"locale": ""}, None), ({}, None)],
)
async def test_first_login_stores_the_supported_google_locale(client, db, claims, expected):
    resp = await _google_login(client, "new@test.com", **claims)

    assert resp.status_code == 200
    assert resp.json()["user"]["locale"] == expected
    stored = db.query(models.User).filter(models.User.email == "new@test.com").one().locale
    assert stored == expected


@pytest.mark.anyio
async def test_a_later_login_never_overwrites_the_chosen_locale(client, db):
    await _google_login(client, "again@test.com", locale="es")
    user = db.query(models.User).filter(models.User.email == "again@test.com").one()
    token = {"Authorization": "Bearer " + auth.create_access_token(data={"sub": user.id})}
    await client.put("/users/me/locale", json={"locale": "en"}, headers=token)

    await _google_login(client, "again@test.com", locale="es")

    db.refresh(user)
    assert user.locale == "en"
