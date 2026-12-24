"""Turkish case rules: ``İ``/``ı``/``I``/``i`` match one another in search, resolution and calendar matching."""
import pytest

from app import calendar_utils, catalog, models
from app.catalog.models import ExerciseName

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("text", ["SIRT", "sirt", "Sırt", "SİRT", "sırt", "Sirt"])
def test_every_spelling_of_sirt_normalizes_alike(text):
    assert catalog.normalize(text) == "sirt"


def test_turkish_letters_lose_their_marks_and_other_languages_are_untouched():
    assert catalog.normalize("Sıkıştırma İçin Çömelme Öğle Üç Ğ") == "sikistirma icin comelme ogle uc g"
    assert catalog.normalize("Press de bánca.") == "press de banca"
    assert catalog.normalize("Bench Press") == "bench press"


def test_fold_is_a_plain_lowercase_for_other_text():
    assert catalog.fold("ÁRBOL Ñ") == "árbol ñ"
    assert catalog.fold("İI") == "ii"


@pytest.fixture
def squat(db):
    muscle = models.Muscle(name="bacak-test")
    db.add(muscle)
    db.flush()
    exercise = models.Exercise(name="sıkıştırma", muscle_id=muscle.id)
    db.add(exercise)
    db.flush()
    text = "Dambıllı Sıkıştırma"
    db.add(ExerciseName(exercise_id=exercise.id, locale="tr", name=text, normalized=catalog.normalize(text), kind="name"))
    db.commit()
    return exercise


@pytest.mark.parametrize("query", ["dambıllı sıkıştırma", "DAMBILLI SIKISTIRMA", "DAMBİLLİ SİKİŞTİRMA", "dambilli sikistirma"])
def test_search_finds_a_turkish_name_however_it_is_typed(db, squat, query):
    page = catalog.search_exercises(db, query, "tr")
    assert squat.id in [hit.exercise.id for hit in page.items]


def test_resolution_matches_the_turkish_name_in_any_case(db, squat):
    for query in ("DAMBILLI SIKISTIRMA", "Dambıllı Sıkıştırma", "dambilli sikistirma"):
        resolution = catalog.resolve_exercise(db, query, locale="tr")
        assert resolution.status == catalog.MATCHED and resolution.match.id == squat.id, query


def test_the_turkish_legs_group_is_recognized_in_any_case(db):
    for word in ("Bacak", "BACAK", "bacaklar", "BACAKLAR"):
        assert calendar_utils.is_leg_group(word), word


def test_a_turkish_muscle_name_in_capitals_marks_an_event_as_a_workout(db):
    muscle = models.Muscle(name="Sırt")
    db.add(muscle)
    db.commit()
    assert calendar_utils.has_workout_format(db, "SIRT - çekiş 40kg")
    assert calendar_utils.has_workout_format(db, "sırt - çekiş 40kg")
