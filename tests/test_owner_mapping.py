"""Owner history mapping (catalog spec, phase 2b): legacy Spanish names -> English catalog names."""
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import pytest

from app import catalog, models
from app.catalog.models import ExerciseName, MuscleName

pytestmark = pytest.mark.anyio

MAPPING = catalog.load_owner_mapping()
MUSCLES = ["abdomen", "abductores", "biceps", "cuadriceps", "espalda", "femoral", "gemelos", "gluteo", "gluteos", "hombro", "pecho", "triceps"]
ENTRIES = {e["legacy"]: e for e in MAPPING["exercises"]}


@pytest.fixture
def owner_db(db):
    """The 12 production muscles and the 61 production exercise names (60 mapped + cardio), with sets
    for two users over three months; every exercise has a numeric set and some a 0 placeholder."""
    muscles = {name: models.Muscle(name=name, kind="cardio" if name == "cardio" else "strength") for name in MUSCLES}
    muscles["cardio"] = models.Muscle(name="cardio", kind="cardio")
    db.add_all(muscles.values())
    db.flush()
    exercises = {}
    for entry in MAPPING["exercises"]:
        # the legacy tracking type is the column default; rdl lives under cuadriceps
        exercises[entry["legacy"]] = models.Exercise(name=entry["legacy"], muscle_id=muscles[entry["muscle"]].id)
        db.add(exercises[entry["legacy"]])
    exercises["cardio"] = models.Exercise(name="cardio", muscle_id=muscles["cardio"].id, tracking_type="cardio")
    db.add(exercises["cardio"])
    users = [models.User(email=f"u{n}@t.com", name=f"U{n}") for n in (1, 2)]
    db.add_all(users)
    db.flush()
    for u, user in enumerate(users):
        for month in (4, 5, 6):
            workout = models.Workout(user_id=user.id, title="W", start_time=datetime(2026, month, 3 + u, 10), end_time=datetime(2026, month, 3 + u, 11))
            db.add(workout)
            db.flush()
            for i, exercise in enumerate(exercises.values()):
                for n, value in enumerate((str(20 + i + month), "42.5", "0"), start=1):
                    unit = "reps" if ENTRIES.get(exercise.name, {}).get("tracking_type") == "reps" else "kg"
                    db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=exercise.id, value=value, measurement=unit, is_completed=True))
    db.commit()
    return db


def _snapshot(db):
    """Everything the mapping must not change, keyed so renames and merges can be folded."""
    rows = (
        db.query(models.Workout.user_id, models.Workout.start_time, models.Exercise.id, models.Muscle.name, models.ExerciseSet.id,
                 models.ExerciseSet.value, models.ExerciseSet.measurement)
        .join(models.ExerciseSet, models.ExerciseSet.workout_id == models.Workout.id)
        .join(models.Exercise, models.Exercise.id == models.ExerciseSet.exercise_id)
        .join(models.Muscle, models.Muscle.id == models.Exercise.muscle_id)
        .all()
    )
    return rows


def _tables(db):
    db.expire_all()
    return {
        "exercises": sorted((e.id, e.name, e.slug, e.muscle_id, e.tracking_type) for e in db.query(models.Exercise)),
        "muscles": sorted((m.id, m.name, m.slug) for m in db.query(models.Muscle)),
        "ex_names": sorted((n.exercise_id, n.locale, n.normalized, n.kind) for n in db.query(ExerciseName)),
        "mu_names": sorted((n.muscle_id, n.locale, n.normalized, n.kind) for n in db.query(MuscleName)),
        "sets": sorted((s.id, s.exercise_id, s.workout_id, s.value, s.measurement, s.set_number) for s in db.query(models.ExerciseSet)),
    }


# ---- the data file -------------------------------------------------------------------------------

def test_the_data_file_has_the_60_reviewed_exercises_with_unique_names_and_slugs():
    exercises = MAPPING["exercises"]
    assert len(exercises) == 60
    for key in ("legacy", "name_en", "slug"):
        assert len({e[key].lower() for e in exercises}) == 60
    assert {e["tracking_type"] for e in exercises} == {"weight_reps", "reps", "duration"}
    assert {e["legacy"] for e in exercises if e["tracking_type"] == "reps"} == {
        "abdominales", "abdominales balanceo piernas", "crunch"}
    assert ENTRIES["plancha"]["tracking_type"] == "duration"
    assert ENTRIES["rdl"]["move_to_muscle"] == "femoral" and ENTRIES["rdl"]["muscle"] == "cuadriceps"
    assert ENTRIES["pecho plano"]["name_en"] == "Pec Deck Fly" and ENTRIES["press banca"]["name_en"] == "Bench Press"
    assert ENTRIES["rueda"]["muscle"] == "hombro" and "move_to_muscle" not in ENTRIES["rueda"]
    assert {e["legacy"] for e in exercises if "merge_into" in e} == set()  # curl polea and polea baja stay apart
    assert MAPPING["muscle_merges"] == [{"from": "gluteo", "into": "gluteos"}]
    assert "cardio" not in ENTRIES


# ---- dry run, apply, idempotence -----------------------------------------------------------------

def test_dry_run_reports_everything_and_changes_nothing(owner_db):
    before = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=False)
    assert report["applied"] is False
    assert len(report["renamed"]) == 60 and report["not_found"] == [] and report["conflicts"] == []
    assert _tables(owner_db) == before


def test_apply_renames_sets_the_en_name_and_keeps_the_spanish_name(owner_db):
    ids = {e.name: e.id for e in owner_db.query(models.Exercise)}
    catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    for legacy, entry in ENTRIES.items():
        exercise = owner_db.get(models.Exercise, ids[legacy])
        assert (exercise.name, exercise.slug, exercise.tracking_type) == (entry["name_en"], entry["slug"], entry["tracking_type"])
        assert catalog.display_name(owner_db, exercise, "en") == entry["name_en"]
        assert catalog.display_name(owner_db, exercise, "es") == legacy  # the Spanish display name is kept
        # both spellings resolve in both locales, to the same exercise
        for text, locale in ((legacy, "es"), (legacy, "en"), (entry["name_en"], "en"), (entry["name_en"], "es")):
            res = catalog.resolve_exercise(owner_db, text, locale=locale)
            assert (res.status, res.match.id) == (catalog.MATCHED, exercise.id), (text, locale)
    cardio = owner_db.query(models.Exercise).filter_by(name="cardio").one()
    assert cardio.tracking_type == "cardio"


def test_apply_moves_rdl_to_femoral_and_merges_the_gluteo_muscle_into_gluteos(owner_db):
    muscles = {m.name: m for m in owner_db.query(models.Muscle)}
    report = catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    rdl = owner_db.query(models.Exercise).filter_by(name="Romanian Deadlift").one()
    assert rdl.muscle_id == muscles["femoral"].id
    assert {e.name for e in owner_db.query(models.Exercise).filter_by(muscle_id=muscles["gluteos"].id)} == {
        "Bulgarian Split Squat", "Hip Thrust", "Glute Kickback", "Dumbbell Step-Up", "Cable Step-Up"}
    assert owner_db.query(models.Muscle).filter_by(name="gluteo").count() == 0
    assert owner_db.query(models.Muscle).filter_by(name="abductores").count() == 1  # left alone
    assert catalog.resolve_muscle(owner_db, "gluteo").match.id == muscles["gluteos"].id
    assert report["muscle_merges"] == [{"from": "gluteo", "into": "gluteos", "exercise_ids": report["muscle_merges"][0]["exercise_ids"]}]
    assert len(report["muscle_merges"][0]["exercise_ids"]) == 5


def test_rueda_stays_under_hombro_and_curl_polea_stays_apart_from_polea_baja(owner_db):
    catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    rueda = owner_db.query(models.Exercise).filter_by(name="Ab Wheel Rollout").one()
    assert rueda.muscle.name == "hombro"
    names = {e.name for e in owner_db.query(models.Exercise)}
    assert {"Cable Curl", "Low Cable Curl"} <= names


def test_apply_twice_is_idempotent(owner_db):
    catalog.map_owner_history(owner_db, apply=True)
    after_first = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=True)
    assert _tables(owner_db) == after_first
    assert not any(report[k] for k in ("renamed", "muscle_moved", "tracking_type", "merged", "muscle_merges", "not_found", "conflicts"))


def test_a_legacy_name_missing_from_the_database_is_reported_not_fatal(owner_db):
    owner_db.query(models.ExerciseSet).filter(models.ExerciseSet.exercise_id == owner_db.query(models.Exercise).filter_by(name="trofeo").one().id).delete()
    owner_db.query(models.Exercise).filter_by(name="trofeo").delete()
    owner_db.commit()
    report = catalog.map_owner_history(owner_db, apply=True)
    assert report["not_found"] == ["trofeo"] and len(report["renamed"]) == 59


def test_an_english_name_already_taken_by_another_exercise_is_a_conflict_and_changes_nothing_for_it(owner_db):
    muscle = owner_db.query(models.Muscle).filter_by(name="pecho").one()
    owner_db.add(models.Exercise(name="Bench Press", muscle_id=muscle.id))
    owner_db.commit()
    report = catalog.map_owner_history(owner_db, apply=True)
    assert [c["legacy"] for c in report["conflicts"]] == ["press banca"]
    assert owner_db.query(models.Exercise).filter_by(name="press banca").count() == 1


# ---- invariants: nothing about the history changes -----------------------------------------------

def _fold(rows, merged_into=None):
    merged_into = merged_into or {}
    return [(u, t, merged_into.get(ex, ex), m, sid, v, unit) for u, t, ex, m, sid, v, unit in rows]


MUSCLE_AFTER = {"gluteo": "gluteos"}  # exercise-level exceptions are applied by rdl_id below


def _invariants(rows, muscle_of):
    sets_per_user = Counter(r[0] for r in rows)
    per_month_muscle = Counter((r[0], r[1].strftime("%Y-%m"), muscle_of(r)) for r in rows)
    sums = defaultdict(float)
    for r in rows:
        try:
            sums[(r[0], r[6])] += float(r[5])
        except ValueError:
            pass
    maxima = defaultdict(float)
    for r in rows:
        maxima[r[2]] = max(maxima[r[2]], float(r[5]))
    return sets_per_user, per_month_muscle, dict(sums), dict(maxima), {r[4] for r in rows}


def test_every_set_stays_with_its_owner_and_the_numbers_do_not_move(owner_db):
    rdl = owner_db.query(models.Exercise).filter_by(name="rdl").one().id
    before = _snapshot(owner_db)
    workouts = owner_db.query(models.Workout).count()
    catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    after = _snapshot(owner_db)
    # the owner-approved muscle reassignments are the only expected differences in the muscle key
    expected_muscle = lambda r: "femoral" if r[2] == rdl else MUSCLE_AFTER.get(r[3], r[3])  # noqa: E731
    b = _invariants(before, expected_muscle)
    a = _invariants(after, lambda r: r[3])
    assert a == b
    assert owner_db.query(models.Workout).count() == workouts
    assert owner_db.query(models.ExerciseSet).count() == len(before)  # no data is deleted, placeholders included
    assert sum(1 for r in after if r[5] == "0") == sum(1 for r in before if r[5] == "0")


async def test_frequency_and_max_lifts_are_equal_after_folding_the_renames(client, owner_db):
    from app import auth

    user = owner_db.query(models.User).filter_by(email="u1@t.com").one()
    headers = {"Authorization": f"Bearer {auth.create_access_token(data={'sub': user.email})}"}
    fold = {e["legacy"]: e["name_en"] for e in MAPPING["exercises"]}
    changes_metric = {e["name_en"] for e in MAPPING["exercises"] if e["tracking_type"] != "weight_reps"}
    freq_before = {r["exercise_name"]: r["count"] for r in (await client.get("/analytics/frequency?days=3650", headers=headers)).json()}
    lifts_before = {r["exercise_name"]: r["max_value"] for r in (await client.get("/analytics/max-lifts", headers=headers)).json()}
    catalog.map_owner_history(owner_db, apply=True)
    freq_after = {r["exercise_name"]: r["count"] for r in (await client.get("/analytics/frequency?days=3650", headers=headers)).json()}
    lifts_after = {r["exercise_name"]: r["max_value"] for r in (await client.get("/analytics/max-lifts", headers=headers)).json()}
    assert freq_after == {fold.get(k, k): v for k, v in freq_before.items()}
    same_metric = {fold.get(k, k): v for k, v in lifts_before.items() if fold.get(k, k) not in changes_metric}
    assert {k: v for k, v in lifts_after.items() if k not in changes_metric} == same_metric


# ---- merging duplicate groups through catalog.merge -----------------------------------------------

def test_a_merge_group_goes_through_catalog_merge_and_reports_every_moved_set_id(owner_db):
    mapping = {
        "muscle_merges": [],
        "exercises": [
            {"legacy": "press banca", "muscle": "pecho", "slug": "bench-press", "name_en": "Bench Press", "tracking_type": "weight_reps"},
            {"legacy": "pecho plano", "muscle": "pecho", "slug": "bench-press-flat", "name_en": "Flat Bench", "tracking_type": "weight_reps",
             "merge_into": "press banca"},
        ],
    }
    keep = owner_db.query(models.Exercise).filter_by(name="press banca").one().id
    old = owner_db.query(models.Exercise).filter_by(name="pecho plano").one().id
    old_sets = {s.id for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=old)}
    before = _snapshot(owner_db)
    report = catalog.map_owner_history(owner_db, mapping, apply=True)
    owner_db.expire_all()
    assert report["merged"] == [{"from": "pecho plano", "from_id": old, "into": "press banca", "into_id": keep, "set_ids": sorted(old_sets)}]
    assert owner_db.get(models.Exercise, old) is None
    assert {s.id for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=keep)} >= old_sets
    assert catalog.resolve_exercise(owner_db, "pecho plano", locale="es").match.id == keep
    assert catalog.resolve_exercise(owner_db, "Flat Bench", locale="en").match.id == keep
    # folded by exercise, the invariants hold
    a = _invariants(_snapshot(owner_db), lambda r: r[3])
    b = _invariants(_fold(before, {old: keep}), lambda r: r[3])
    assert a == b


def test_a_merge_across_muscles_is_reported_as_a_conflict_unless_flagged(owner_db):
    mapping = {
        "muscle_merges": [],
        "exercises": [
            {"legacy": "press banca", "muscle": "pecho", "slug": "bench-press", "name_en": "Bench Press", "tracking_type": "weight_reps"},
            {"legacy": "remo agarre corto", "muscle": "espalda", "slug": "row", "name_en": "Row", "tracking_type": "weight_reps", "merge_into": "press banca"},
        ],
    }
    report = catalog.map_owner_history(owner_db, mapping, apply=True)
    assert [c["legacy"] for c in report["conflicts"]] == ["remo agarre corto"]
    assert owner_db.query(models.Exercise).filter_by(name="remo agarre corto").count() == 1


# ---- the command line ------------------------------------------------------------------------------

def _script():
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "scripts" / "map_owner_history.py"
    spec = importlib.util.spec_from_file_location("map_owner_history", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_defaults_to_a_dry_run_and_writes_the_report(owner_db, tmp_path):
    script = _script()
    out = tmp_path / "report.json"
    before = _tables(owner_db)
    assert script.main(["--report", str(out)], session_factory=lambda: owner_db) == 0
    assert json.loads(out.read_text())["applied"] is False and _tables(owner_db) == before
    assert script.main(["--apply", "--report", str(out)], session_factory=lambda: owner_db) == 0
    assert json.loads(out.read_text())["applied"] is True and _tables(owner_db) != before
