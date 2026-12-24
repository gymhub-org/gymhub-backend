"""Phase 4b: the Spanish translation file and its loader, run on the real vendored library and owner list."""
import json
import shutil

import pytest

from app import catalog, models
from app.catalog.models import ExerciseInstruction, ExerciseName
from test_catalog_import import GOLDEN_LINKS, SOURCE, owner, run  # noqa: F401  (fixtures and helpers)
from test_owner_mapping import owner_db  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio


def spanish():
    return catalog.load_translation_file("es")


@pytest.fixture
def imported(owner):  # noqa: F811
    catalog.seed_muscles(owner)  # startup adds the groups the owner's database lacked (forearms, adductors)
    run(owner)
    return owner


def test_every_snapshot_entry_has_a_spanish_name_and_steps():
    entries = spanish()["entries"]
    snapshot = catalog.load_free_exercise_db_snapshot()["exercises"]
    assert set(entries) == {e["id"] for e in snapshot}
    for e in snapshot:
        translated = entries[e["id"]]
        assert translated["name"].strip()
        assert len(translated["instructions"]) == len(e["instructions"]), e["id"]
        # a blank step is blank in the source too (and the loader skips it); an empty list stays empty
        assert [bool(x.strip()) for x in translated["instructions"]] == [bool(x.strip()) for x in e["instructions"]], e["id"]


def test_no_spanish_name_or_alias_is_shared_by_two_exercises():
    seen = {}
    for source_id, entry in spanish()["entries"].items():
        for text in [entry["name"], *entry["aliases"]]:
            key = catalog.normalize(text)
            assert seen.setdefault(key, source_id) == source_id, (text, source_id, seen[key])


def test_only_the_46_linked_owner_exercises_are_reviewed_and_keep_the_owner_name():
    entries = spanish()["entries"]
    reviewed = {k for k, v in entries.items() if v["reviewed"]}
    assert reviewed == set(GOLDEN_LINKS)
    for source_id, legacy in GOLDEN_LINKS.items():
        assert entries[source_id]["name"] == legacy


def test_the_loader_writes_a_spanish_name_and_steps_for_every_imported_exercise(imported):
    report = catalog.load_translations(imported, "es")
    # 5 library entries are skipped by the import (neck only), so they are not in the catalog
    assert len(report.missing) == 5 and report.reviewed == 46
    created = imported.query(models.Exercise).filter(models.Exercise.source == SOURCE).count()
    assert created == 708
    # Iron_Cross and Side_Jackknife have no steps in the library either
    assert imported.query(ExerciseInstruction).filter_by(locale="es").count() == 706
    for exercise in imported.query(models.Exercise).filter(models.Exercise.source == SOURCE):
        assert catalog.display_name(imported, exercise, "es")


def test_the_loader_twice_is_the_same_state(imported):
    catalog.load_translations(imported, "es")
    before = (imported.query(ExerciseName).count(), imported.query(ExerciseInstruction).count())
    second = catalog.load_translations(imported, "es")
    assert (second.names_added, second.aliases_added, second.instructions_added) == (0, 0, 0)
    assert (imported.query(ExerciseName).count(), imported.query(ExerciseInstruction).count()) == before


def test_a_dry_run_writes_nothing(imported):
    before = (imported.query(ExerciseName).count(), imported.query(ExerciseInstruction).count())
    report = catalog.load_translations(imported, "es", dry_run=True)
    assert report.instructions_added == 706
    assert (imported.query(ExerciseName).count(), imported.query(ExerciseInstruction).count()) == before


def test_the_owner_names_of_linked_exercises_are_never_overwritten(imported):
    names = lambda: {(n.exercise_id, n.name) for n in imported.query(ExerciseName).filter_by(locale="es", kind="name")}  # noqa: E731
    before = names()
    catalog.load_translations(imported, "es")
    assert before <= names()  # every earlier es name row is still there, unchanged
    bench = imported.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    assert catalog.display_name(imported, bench, "es") == "press banca"
    es = [(n.name, n.kind) for n in imported.query(ExerciseName).filter_by(exercise_id=bench.id, locale="es")]
    assert ("press banca", "name") in es and ("press de banca", "alias") in es
    assert imported.query(ExerciseName).filter_by(exercise_id=bench.id, locale="es", kind="name").count() == 1


def test_a_machine_translated_library_exercise_gets_its_spanish_name_as_the_display_name(imported):
    catalog.load_translations(imported, "es")
    ab = imported.query(models.Exercise).filter_by(source_id="Ab_Roller").one()
    assert catalog.display_name(imported, ab, "es") == "rueda abdominal"
    assert catalog.display_name(imported, ab, "en") == "Ab Roller"
    found = catalog.resolve_exercise(imported, "Rueda  Abdominal", locale="es")
    assert found.match.id == ab.id


def test_existing_spanish_steps_and_other_locales_are_not_touched(imported):
    bench = imported.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    imported.add(ExerciseInstruction(exercise_id=bench.id, locale="es", steps="Mis pasos."))
    imported.commit()
    english = imported.get(ExerciseInstruction, (bench.id, "en")).steps
    report = catalog.load_translations(imported, "es")
    assert report.instructions_kept == 1
    assert imported.get(ExerciseInstruction, (bench.id, "es")).steps == "Mis pasos."
    assert imported.get(ExerciseInstruction, (bench.id, "en")).steps == english


def test_entries_whose_exercise_is_not_in_the_catalog_are_only_counted(owner):  # noqa: F811
    report = catalog.load_translations(owner, "es")
    assert len(report.missing) == 713 and report.instructions_added == 0
    assert owner.query(ExerciseInstruction).filter_by(locale="es").count() == 0


def test_the_loader_never_deletes_rows_added_by_merge(imported):
    bench = imported.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    imported.add(ExerciseName(exercise_id=bench.id, locale="es", name="banca plana", normalized="banca plana", kind="alias"))
    imported.commit()
    catalog.load_translations(imported, "es")
    assert imported.query(ExerciseName).filter_by(exercise_id=bench.id, normalized="banca plana").count() == 1


async def test_the_detail_endpoint_serves_spanish_and_english_steps(client, auth_headers, imported):
    catalog.load_translations(imported, "es")
    bench = imported.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    es = (await client.get(f"/exercises/{bench.id}?lang=es", headers=auth_headers)).json()
    en = (await client.get(f"/exercises/{bench.id}?lang=en", headers=auth_headers)).json()
    assert es["instructions_locale"] == "es" and en["instructions_locale"] == "en"
    assert es["display_name"] == "press banca" and en["display_name"] == "Bench Press"
    assert es["instructions"][0].startswith("Túmbate") and en["instructions"][0].startswith("Lie back")
    assert len(es["instructions"]) == len(en["instructions"]) == 5


def test_a_new_locale_needs_only_a_file(imported, tmp_path):
    data = json.loads(json.dumps(spanish()))
    data["header"]["locale"] = "xx"
    path = tmp_path / "xx.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    report = catalog.load_translations(imported, "xx", path=path)
    assert report.instructions_added == 706
    assert imported.query(ExerciseInstruction).filter_by(locale="xx").count() == 706


def test_a_file_for_another_locale_is_refused(tmp_path):
    path = tmp_path / "es.json"
    shutil.copy(catalog.translation_file("es"), path)
    with pytest.raises(ValueError):
        catalog.load_translation_file("en", path)
