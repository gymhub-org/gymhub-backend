"""Regression: exercises imported by the script showed English steps with the profile in Spanish.

The Spanish names and steps are loaded by the application at start, which a script run inside the
running container does not trigger, so everything imported (or linked) after the last start had none
until the next restart. The script now loads them itself.
"""
import importlib.util
import json
from pathlib import Path


from app import catalog, models
from app.catalog.models import ExerciseInstruction
from test_catalog_import import owner  # noqa: F401  (fixture)
from test_owner_mapping import owner_db  # noqa: F401  (fixture)

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Factory:
    """The script closes its sessions and the test keeps one open: hand out the test session without closing."""

    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    def __enter__(self):
        return self.db

    def __exit__(self, *_):
        return False

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self.db, name)


def es_steps(source_id):
    entry = catalog.load_translation_file("es")["entries"][source_id]
    return [" ".join(step.split()) for step in entry["instructions"] if step.strip()]


def detail_steps(db, source_id, locale="es"):
    exercise = db.query(models.Exercise).filter_by(source_id=source_id).one()
    detail = catalog.get_exercise_detail(db, exercise.id, locale)
    return detail.instructions, detail.instructions_locale


def test_the_import_script_leaves_every_imported_exercise_with_its_spanish_steps(owner, tmp_path):  # noqa: F811
    db = owner
    catalog.seed_muscles(db)
    code = script("import_catalog").main(["--apply", "--report", str(tmp_path / "r.json")], session_factory=Factory(db))
    assert code == 0
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["translations"]["es"]["instructions_added"] > 600
    imported = db.query(models.Exercise).filter(models.Exercise.source == "free-exercise-db", models.Exercise.source_id.isnot(None))
    with_steps = [e for e in imported if es_steps(e.source_id)]
    assert len(with_steps) > 600
    for exercise in with_steps:
        assert db.get(ExerciseInstruction, (exercise.id, "es")) is not None, exercise.source_id
    # a created exercise and one linked to the owner's own exercise
    for source_id in ("3_4_Sit-Up", "Barbell_Squat"):
        steps, locale = detail_steps(db, source_id)
        assert locale == "es" and steps == es_steps(source_id), source_id
    assert detail_steps(db, "Barbell_Squat", "en")[1] == "en"


def test_a_dry_run_loads_no_translations(owner, tmp_path):  # noqa: F811
    db = owner
    catalog.seed_muscles(db)
    script("import_catalog").main(["--report", str(tmp_path / "r.json")], session_factory=Factory(db))
    assert "translations" not in json.loads((tmp_path / "r.json").read_text())
    assert db.query(ExerciseInstruction).filter_by(locale="es").count() == 0


def test_rerunning_the_import_fills_the_exercises_that_were_imported_without_steps_and_changes_nothing_else(owner, tmp_path):  # noqa: F811
    db = owner
    catalog.seed_muscles(db)
    main = script("import_catalog").main
    main(["--apply", "--report", str(tmp_path / "a.json")], session_factory=Factory(db))
    # the state production had: library imported, Spanish steps missing for most of it
    db.query(ExerciseInstruction).filter_by(locale="es").delete()
    db.commit()
    assert detail_steps(db, "Barbell_Squat")[1] == "en"
    main(["--apply", "--report", str(tmp_path / "b.json")], session_factory=Factory(db))
    assert detail_steps(db, "Barbell_Squat") == (es_steps("Barbell_Squat"), "es")
    count = db.query(ExerciseInstruction).filter_by(locale="es").count()
    again = main(["--apply", "--report", str(tmp_path / "c.json")], session_factory=Factory(db))
    assert again == 0 and db.query(ExerciseInstruction).filter_by(locale="es").count() == count
    assert json.loads((tmp_path / "c.json").read_text())["translations"]["es"]["instructions_added"] == 0
