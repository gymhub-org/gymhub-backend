"""Phase 4c backend: GET /exercises/search over names and aliases (catalog spec 2.2, 4c)."""
import pytest

from app import models
from test_catalog_import import owner  # noqa: F401  (fixture)
from test_owner_mapping import owner_db  # noqa: F401  (fixture)
from app.catalog.models import ExerciseName

pytestmark = pytest.mark.anyio


def name(db, exercise, locale, text, kind="name"):
    from app import catalog
    db.add(ExerciseName(exercise_id=exercise.id, locale=locale, name=text, normalized=catalog.normalize(text), kind=kind))


@pytest.fixture
def cat(db):
    pecho, espalda, hombro = (models.Muscle(name=n) for n in ("pecho", "espalda", "hombro"))
    db.add_all([pecho, espalda, hombro])
    db.flush()

    def make(legacy, muscle, equipment, en, es, aliases=(), status=None):
        # the insert hook gives every new exercise its `es` name row from ``legacy``
        ex = models.Exercise(name=legacy, muscle_id=muscle.id, equipment=equipment, status=status)
        db.add(ex)
        db.flush()
        name(db, ex, "en", en)
        for locale, text in aliases:
            name(db, ex, locale, text, "alias")
        return ex

    bench = make("press banca", pecho, "barbell", "Bench Press", "x", [("en", "Barbell Bench"), ("es", "Press de pecho")])
    incline = make("pecho alto", pecho, "barbell", "Incline Bench Press", "x")
    fly = make("aperturas", pecho, "dumbbell", "Dumbbell Fly", "x", [("es", "Cruces con mancuernas")])
    row = make("remo", espalda, "cable", "Seated Cable Row", "x")
    pull = make("jalón al pecho", espalda, "cable", "Lat Pulldown", "x")
    pending = make("press raro", pecho, None, "Weird Press", "x", status="pending")
    db.commit()
    return type("Cat", (), {"pecho": pecho, "espalda": espalda, "bench": bench, "incline": incline, "fly": fly,
                            "row": row, "pull": pull, "pending": pending})


async def search(client, headers, query="", **params):
    params = {"q": query, **params}
    response = await client.get("/exercises/search", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def ids(body):
    return [item["id"] for item in body["items"]]


async def test_a_name_or_alias_in_any_language_finds_the_exercise(client, auth_headers, cat):
    for text in ("bench press", "barbell bench", "press banca", "press de pecho"):
        assert cat.bench.id in ids(await search(client, auth_headers, text, lang="es")), text
    assert cat.bench.id in ids(await search(client, auth_headers, "bench press", lang="en"))


async def test_matching_ignores_case_and_accents(client, auth_headers, cat):
    assert ids(await search(client, auth_headers, "JALON AL PECHO"))[0] == cat.pull.id
    assert cat.pull.id in ids(await search(client, auth_headers, "jalón"))


async def test_every_word_must_match_in_any_order(client, auth_headers, cat):
    assert ids(await search(client, auth_headers, "bench incline")) == [cat.incline.id]
    assert ids(await search(client, auth_headers, "press zzz")) == []


async def test_the_users_locale_ranks_before_other_locales_and_exact_before_partial(client, auth_headers, cat):
    body = await search(client, auth_headers, "press", lang="es")
    assert set(ids(body)) == {cat.bench.id, cat.incline.id}  # pending is hidden
    exact = await search(client, auth_headers, "press banca", lang="es")
    assert ids(exact)[0] == cat.bench.id


async def test_results_carry_the_display_name_in_the_request_locale(client, auth_headers, cat):
    es = {i["id"]: i for i in (await search(client, auth_headers, "bench", lang="es"))["items"]}
    en = {i["id"]: i for i in (await search(client, auth_headers, "bench", lang="en"))["items"]}
    assert es[cat.bench.id]["display_name"] == "press banca" and en[cat.bench.id]["display_name"] == "Bench Press"
    assert es[cat.bench.id]["matched_name"] == "Bench Press"


async def test_filters_by_muscle_and_equipment(client, auth_headers, cat):
    by_muscle = await search(client, auth_headers, "", muscle=cat.espalda.id)
    assert set(ids(by_muscle)) == {cat.row.id, cat.pull.id}
    by_name = await search(client, auth_headers, "", muscle="Espalda")
    assert by_name["total"] == 2
    cables = await search(client, auth_headers, "", equipment="cable")
    assert set(ids(cables)) == {cat.row.id, cat.pull.id}
    both = await search(client, auth_headers, "row", muscle=cat.espalda.id, equipment="cable")
    assert ids(both) == [cat.row.id]
    assert ids(await search(client, auth_headers, "row", equipment="barbell")) == []


async def test_an_unknown_muscle_is_a_404(client, auth_headers, cat):
    response = await client.get("/exercises/search", params={"muscle": "nope"}, headers=auth_headers)
    assert response.status_code == 404


async def test_pagination_is_stable_and_reports_the_total(client, auth_headers, cat):
    first = await search(client, auth_headers, "", limit=2, offset=0, lang="en")
    second = await search(client, auth_headers, "", limit=2, offset=2, lang="en")
    third = await search(client, auth_headers, "", limit=2, offset=4, lang="en")
    assert first["total"] == 5 and first["limit"] == 2 and first["offset"] == 0
    assert len(first["items"]) == len(second["items"]) == 2 and len(third["items"]) == 1
    assert len(set(ids(first)) | set(ids(second)) | set(ids(third))) == 5
    assert [i["display_name"] for i in first["items"]] == sorted(i["display_name"] for i in first["items"])


async def test_limit_is_bounded(client, auth_headers, cat):
    response = await client.get("/exercises/search", params={"limit": 1000}, headers=auth_headers)
    assert response.status_code == 422


async def test_pending_exercises_are_for_root_only(client, auth_headers, root_headers, cat):
    assert cat.pending.id not in ids(await search(client, auth_headers, "weird"))
    found = (await search(client, root_headers, "weird"))["items"]
    assert [i["id"] for i in found] == [cat.pending.id] and found[0]["status"] == "pending"


async def test_wildcard_characters_in_the_query_are_literal(client, auth_headers, cat):
    assert ids(await search(client, auth_headers, "%")) == []
    assert ids(await search(client, auth_headers, "_")) == []


async def test_the_search_requires_authentication(client, cat):
    assert (await client.get("/exercises/search", params={"q": "bench"})).status_code in (401, 403)


async def test_a_name_in_the_request_locale_ranks_before_one_in_another_locale(client, auth_headers, db, cat):
    # "bench" is an en name of both; make it an es alias of the incline press only
    name(db, cat.incline, "es", "bench inclinado", "alias")
    db.commit()
    assert ids(await search(client, auth_headers, "bench", lang="es"))[0] == cat.incline.id
    assert ids(await search(client, auth_headers, "bench", lang="en"))[0] == cat.bench.id


async def test_on_the_real_library_a_spanish_or_english_text_finds_the_owner_exercise(client, auth_headers, owner):  # noqa: F811
    from test_catalog_import import run

    run(owner)
    bench = owner.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    assert ids(await search(client, auth_headers, "press banca", lang="es"))[0] == bench.id
    assert bench.id in ids(await search(client, auth_headers, "Barbell Bench Press Medium Grip", lang="es"))
    es = await search(client, auth_headers, "jalon", lang="es", muscle="espalda")
    assert es["total"] >= 3 and all(i["muscle"]["name"] == "espalda" for i in es["items"])
    assert (await search(client, auth_headers, "", equipment="kettlebells", limit=100))["total"] > 0
