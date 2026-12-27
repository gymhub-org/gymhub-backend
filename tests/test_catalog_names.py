"""Name normalization and resolution (spec 2.3, PR 1b): table-driven, never fuzzy."""
import pytest

from app import catalog, models
from app.catalog.models import ExerciseName, MuscleName


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Press  de bánca.", "press de banca"),
        ("PRESS-DE-BANCA", "press de banca"),
        ("  Flexión! ", "flexion"),
        ("¿Tríceps?", "triceps"),
        ("ÑANDÚ", "nandu"),
        ("Lat   pull-down (cable)", "lat pull down cable"),
        ("45°", "45"),
        ("", ""),
        ("...", ""),
    ],
)
def test_normalize(raw, expected):
    assert catalog.normalize(raw) == expected


def _muscle(db, name):
    m = models.Muscle(name=name)
    db.add(m)
    db.commit()
    return m


def _exercise(db, name, muscle, *, names=()):
    """An exercise (its ``es`` name row comes from the insert hook) plus extra name rows."""
    ex = models.Exercise(name=name, muscle_id=muscle.id)
    db.add(ex)
    db.commit()
    for locale, text, kind in names:
        db.add(ExerciseName(exercise_id=ex.id, locale=locale, name=text, normalized=catalog.normalize(text), kind=kind))
    db.commit()
    return ex


@pytest.fixture
def chest(db):
    return _muscle(db, "pecho")


@pytest.fixture
def back(db):
    return _muscle(db, "espalda")


def _resolve(db, text, locale="es", muscle_id=None):
    return catalog.resolve_exercise(db, text, locale=locale, muscle_id=muscle_id)


@pytest.mark.parametrize("text", ["press banca", "Press Banca", "PRESS DE BANCA".replace(" DE", ""), "press-banca", " press  banca. "])
def test_accents_case_punctuation_and_spacing_do_not_matter(db, chest, text):
    bench = _exercise(db, "Press Banca", chest)

    result = _resolve(db, text)

    assert (result.status, result.match.id) == ("matched", bench.id)


def test_accents_in_the_stored_name_are_ignored_too(db, chest):
    ex = _exercise(db, "Extensión de tríceps", chest)

    assert _resolve(db, "extension de triceps").match.id == ex.id


def test_plural_resolves_only_when_stored_as_an_alias(db, chest):
    pull_up = _exercise(db, "dominada", chest)

    assert _resolve(db, "dominadas").status == "unknown"  # no stemming
    db.add(ExerciseName(exercise_id=pull_up.id, locale="es", name="dominadas",
                        normalized="dominadas", kind="alias"))
    db.commit()

    assert _resolve(db, "Dominadas").match.id == pull_up.id


def test_the_user_locale_wins_over_other_locales(db, chest):
    spanish = _exercise(db, "press", chest)  # es name 'press'
    english = _exercise(db, "bench", chest, names=[("en", "Press", "name")])

    assert _resolve(db, "press", locale="es").match.id == spanish.id
    assert _resolve(db, "press", locale="en").match.id == english.id


def test_other_locales_are_used_when_the_user_locale_has_no_match(db, chest):
    ex = _exercise(db, "sentadilla", chest, names=[("en", "squat", "name")])

    assert _resolve(db, "squat", locale="es").match.id == ex.id
    assert _resolve(db, "sentadilla", locale="en").match.id == ex.id


def test_several_exercises_are_narrowed_by_muscle(db, chest, back):
    on_chest = _exercise(db, "remo", chest)
    on_back = _exercise(db, "remo ", back, names=[])  # same es text, different muscle

    assert _resolve(db, "remo", muscle_id=back.id).match.id == on_back.id
    assert _resolve(db, "remo", muscle_id=chest.id).match.id == on_chest.id


def test_ambiguous_without_a_muscle_or_with_one_that_does_not_narrow(db, chest, back):
    legs = _muscle(db, "femoral")
    first = _exercise(db, "peso muerto", chest)
    second = _exercise(db, "Peso  muerto", back)

    for muscle_id in (None, legs.id):
        result = _resolve(db, "peso muerto", muscle_id=muscle_id)
        assert result.status == "ambiguous"
        assert result.match is None
        assert {c.id for c in result.candidates} == {first.id, second.id}


def test_ambiguity_inside_the_user_locale_is_not_widened_to_other_locales(db, chest, back):
    _exercise(db, "curl", chest)
    _exercise(db, "Curl", back)
    other = _exercise(db, "otro", chest, names=[("en", "curl", "name")])

    result = _resolve(db, "curl", locale="es")

    assert result.status == "ambiguous"
    assert other.id not in {c.id for c in result.candidates}


@pytest.mark.parametrize("text", ["", "   ", "...", "press banc", "pres banca", "banca", "press banca plano", "bench"])
def test_unknown_and_never_fuzzy(db, chest, text):
    _exercise(db, "press banca", chest)

    result = _resolve(db, text)

    assert result.status == "unknown"
    assert result.match is None and not result.candidates


def test_resolving_writes_nothing(db, chest):
    _exercise(db, "press banca", chest)
    before = db.query(ExerciseName).count(), db.query(models.Exercise).count()

    _resolve(db, "never seen")
    _resolve(db, "press banca")

    assert (db.query(ExerciseName).count(), db.query(models.Exercise).count()) == before


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("pecho", "chest"), ("Hombros", "shoulders"), ("shoulders", "shoulders"),
        ("Abdominales", "abs"), ("abs", "abs"), ("gluteo", "glutes"), ("Glúteos", "glutes"),
        ("buceps", "biceps"), ("tríceps", "triceps"), ("calf", "calves"), ("quads", "quadriceps"),
    ],
)
def test_resolve_muscle_reads_names_and_aliases_of_every_locale(db, text, slug):
    for name in ("pecho", "hombro", "abdomen", "gluteos", "biceps", "triceps", "gemelos", "cuadriceps"):
        _muscle(db, name)

    result = catalog.resolve_muscle(db, text)

    assert (result.status, result.match.slug) == ("matched", slug)


@pytest.mark.parametrize("text", ["", "pierna", "pech", "xyz"])
def test_resolve_muscle_unknown(db, text):
    _muscle(db, "pecho")

    assert catalog.resolve_muscle(db, text).status == "unknown"


# ---- locale resolution -------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "user", "header", "expected"),
    [
        ("en", "es", "es", "en"),  # ?lang= first
        (None, "es", "en", "es"),  # then the stored user locale
        (None, None, "es-ES,es;q=0.9,en;q=0.8", "es"),  # then Accept-Language
        (None, None, "fr;q=0.9,en;q=0.5", "en"),  # unsupported entries are skipped
        (None, None, "en;q=0.4, es;q=0.9", "es"),  # q ordering
        (None, None, "es;q=0", "en"),
        (None, None, None, "en"),  # default
        ("xx", None, None, "en"),  # unsupported falls to en
        ("xx", "es", None, "es"),  # an unsupported step is skipped
        ("EN", None, None, "en"),
        (None, None, "*", "en"),
    ],
)
def test_locale_resolution_order(lang, user, header, expected):
    assert catalog.resolve_locale(lang, user, header) == expected


# ---- display names -----------------------------------------------------------


def test_display_name_prefers_locale_then_en_then_stored_name(db, chest):
    ex = _exercise(db, "sentadilla", chest, names=[("en", "squat", "name"), ("en", "squats", "alias")])
    bare = _exercise(db, "plancha", chest)

    assert catalog.display_name(db, ex, "es") == "sentadilla"
    assert catalog.display_name(db, ex, "en") == "squat"
    assert catalog.display_name(db, ex, "xx") == "squat"  # unsupported locale -> en
    assert catalog.display_name(db, bare, "en") == "plancha"  # no en row -> stored name


def test_display_names_covers_exercises_and_muscles_in_one_call(db, chest):
    ex = _exercise(db, "sentadilla", chest, names=[("en", "squat", "name")])

    names = catalog.display_names(db, [ex, chest], "en")

    assert names == {ex.id: "squat", chest.id: "chest"}
    assert catalog.display_names(db, [], "en") == {}


# ---- insert hooks ------------------------------------------------------------


def test_a_new_exercise_gets_a_slug_defaults_and_its_spanish_name(db, chest):
    ex = _exercise(db, "Press de Bánca", chest)
    db.refresh(ex)

    assert (ex.slug, ex.source, ex.status) == ("press-de-banca", "custom", "active")
    rows = db.query(ExerciseName).filter_by(exercise_id=ex.id).all()
    assert [(r.locale, r.name, r.normalized, r.kind) for r in rows] == [("es", "Press de Bánca", "press de banca", "name")]


def test_new_exercises_with_the_same_slug_get_a_suffix_even_in_one_flush(db, chest):
    first, second, third = (models.Exercise(name=n, muscle_id=chest.id) for n in ("curl", "Curl", "CURL"))
    db.add_all([first, second, third])
    db.commit()

    assert sorted(e.slug for e in (first, second, third)) == ["curl", "curl-2", "curl-3"]


def test_a_new_muscle_gets_slug_and_names_from_the_legacy_vocabulary(db):
    known, custom = _muscle(db, "pecho"), _muscle(db, "Movilidad")

    assert (known.slug, custom.slug) == ("chest", "movilidad")
    names = {(n.locale, n.name, n.kind) for n in db.query(MuscleName).filter_by(muscle_id=known.id)}
    assert {("es", "pecho", "name"), ("en", "chest", "name"), ("es", "pechos", "alias")} <= names
    assert {(n.locale, n.name) for n in db.query(MuscleName).filter_by(muscle_id=custom.id)} == {("es", "Movilidad")}


def test_deleting_an_exercise_deletes_its_name_rows(db, chest):
    ex = _exercise(db, "plancha", chest, names=[("en", "plank", "name")])

    db.delete(ex)
    db.commit()

    assert db.query(ExerciseName).count() == 0
