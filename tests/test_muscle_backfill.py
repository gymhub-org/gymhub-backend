"""The three muscle groups added for the library (forearms, adductors, abductors) and their backfill."""
import json
import sys
from pathlib import Path

import pytest

from app import catalog, models
from app.catalog.models import ExerciseMuscle, MuscleName

SOURCE = "free-exercise-db"
OLD_GROUPS = ["pecho", "hombro", "triceps", "biceps", "espalda", "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos"]


def by_slug(db):
    return {m.slug: m for m in db.query(models.Muscle)}


# ---- the groups ---------------------------------------------------------------------------------------------

def test_startup_seed_creates_the_three_groups_with_slug_and_both_names(db):
    catalog.seed_muscles(db)
    db.flush()
    groups = by_slug(db)
    assert {"forearms", "adductors", "abductors"} <= set(groups)
    names = {(n.muscle_id, n.locale): n.name for n in db.query(MuscleName).filter_by(kind="name")}
    for slug, es in (("forearms", "antebrazo"), ("adductors", "aductores"), ("abductors", "abductores")):
        assert groups[slug].name == es
        assert names[(groups[slug].id, "es")] == es and names[(groups[slug].id, "en")] == slug


def test_seeding_twice_adds_nothing(db):
    catalog.seed_muscles(db)
    before = db.query(models.Muscle).count(), db.query(MuscleName).count()
    catalog.seed_muscles(db)
    assert (db.query(models.Muscle).count(), db.query(MuscleName).count()) == before


def test_the_abductores_muscle_production_already_has_becomes_the_abductors_group(db):
    legacy = models.Muscle(name="abductores")
    db.add(legacy)
    db.commit()
    legacy.slug = "abductores"  # what the old slug backfill gave it
    db.commit()
    catalog.seed_muscles(db)
    assert db.query(models.Muscle).filter_by(name="abductores").count() == 1
    assert db.get(models.Muscle, legacy.id).slug == "abductors"


def test_a_slug_someone_chose_is_not_overwritten(db):
    row = models.Muscle(name="abductores")
    db.add(row)
    db.commit()
    row.slug = "hip-abductors"
    db.commit()
    catalog.seed_muscles(db)
    assert db.get(models.Muscle, row.id).slug == "hip-abductors"


def test_the_library_maps_the_three_groups_and_leaves_only_the_neck_out():
    entries = {e.source_id: e for e in catalog.FreeExerciseDbSource().entries()}
    assert entries["Thigh_Adductor"].primary_muscles == ("adductors",)
    assert "forearms" in entries["Barbell_Deadlift"].secondary_muscles
    skipped = [e for e in entries.values() if not e.primary_muscles]
    assert skipped and all(e.unmapped_muscles == ("neck",) for e in skipped)


# ---- the backfill -------------------------------------------------------------------------------------------

@pytest.fixture
def imported_before(db):
    """A database imported when only the 10 groups existed (what production holds today)."""
    db.add_all([models.Muscle(name=n) for n in OLD_GROUPS] + [models.Muscle(name="cardio", kind="cardio")])
    db.commit()
    first = catalog.import_catalog(db, catalog.FreeExerciseDbSource(), dry_run=False)
    assert first.missing_muscles  # forearms / adductors / abductors do not exist yet
    for slug in ("forearms", "adductors", "abductors"):
        assert slug not in by_slug(db)
    return db


def new_rows(db):
    ids = {m.id for m in db.query(models.Muscle) if m.slug in ("forearms", "adductors", "abductors")}
    return db.query(ExerciseMuscle).filter(ExerciseMuscle.muscle_id.in_(ids)).count()


def test_dry_run_reports_and_writes_nothing(imported_before):
    db = imported_before
    catalog.seed_muscles(db)
    db.commit()
    report = catalog.backfill_muscle_groups(db, catalog.FreeExerciseDbSource(), dry_run=True)
    assert report.dry_run and report.rows_added["forearms"] > 0 and not report.missing_muscles
    assert new_rows(db) == 0


def test_apply_adds_the_rows_with_the_right_roles_and_a_rerun_changes_nothing(imported_before):
    db = imported_before
    catalog.seed_muscles(db)
    db.commit()
    dry = catalog.backfill_muscle_groups(db, catalog.FreeExerciseDbSource(), dry_run=True)
    applied = catalog.backfill_muscle_groups(db, catalog.FreeExerciseDbSource(), dry_run=False)
    assert {**dry.to_dict(), "dry_run": False} == applied.to_dict()
    assert new_rows(db) == sum(applied.rows_added.values()) > 0
    deadlift = db.query(models.Exercise).filter_by(source_id="Barbell_Deadlift").one()
    forearms = by_slug(db)["forearms"]
    row = db.query(ExerciseMuscle).filter_by(exercise_id=deadlift.id, muscle_id=forearms.id).one()
    assert row.role == "secondary"
    again = catalog.backfill_muscle_groups(db, catalog.FreeExerciseDbSource(), dry_run=False)
    assert again.rows_added == {} and new_rows(db) == sum(applied.rows_added.values())


def test_the_backfill_never_creates_or_changes_an_exercise(imported_before):
    db = imported_before
    catalog.seed_muscles(db)
    db.commit()
    before = {e.id: (e.name, e.muscle_id, e.slug) for e in db.query(models.Exercise)}
    report = catalog.backfill_muscle_groups(db, catalog.FreeExerciseDbSource(), dry_run=False)
    assert {e.id: (e.name, e.muscle_id, e.slug) for e in db.query(models.Exercise)} == before
    assert report.not_imported > 0  # entries whose primary is a new group stay out until the import is re-run


def test_without_the_groups_it_reports_them_missing_and_adds_nothing(imported_before):
    report = catalog.backfill_muscle_groups(imported_before, catalog.FreeExerciseDbSource(), dry_run=False)
    assert set(report.missing_muscles) == {"forearms", "adductors", "abductors"} and not report.rows_added


def test_the_script_is_a_dry_run_by_default_and_applies_only_on_request(imported_before, tmp_path):
    db = imported_before
    catalog.seed_muscles(db)
    db.commit()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import backfill_muscle_groups as script  # noqa: PLC0415

    class Session:  # the script closes its session: hand it a factory that keeps the test one open
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    dry_report = tmp_path / "dry.json"
    assert script.main(["--report", str(dry_report)], session_factory=Session()) == 0
    assert json.loads(dry_report.read_text())["dry_run"] is True and new_rows(db) == 0
    applied_report = tmp_path / "applied.json"
    assert script.main(["--apply", "--report", str(applied_report)], session_factory=Session()) == 0
    assert json.loads(applied_report.read_text())["dry_run"] is False and new_rows(db) > 0
