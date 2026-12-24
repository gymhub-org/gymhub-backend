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
    """The 12 production muscles and the 61 production exercise names (all of them mapped), with sets
    for two users over three months; every exercise has a numeric set and some a 0 placeholder."""
    muscles = {name: models.Muscle(name=name, kind="cardio" if name == "cardio" else "strength") for name in MUSCLES}
    muscles["cardio"] = models.Muscle(name="cardio", kind="cardio")
    db.add_all(muscles.values())
    db.flush()
    exercises = {}
    for entry in MAPPING["exercises"]:
        if entry["legacy"] == "cardio":
            continue  # created below with its own tracking type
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

def test_the_data_file_has_the_61_reviewed_exercises_with_unique_names_and_slugs():
    exercises = MAPPING["exercises"]
    assert len(exercises) == 61
    for key in ("legacy", "name_en", "slug"):
        assert len({e[key].lower() for e in exercises}) == 61
    assert {e["tracking_type"] for e in exercises} == {"weight_reps", "reps", "duration", "cardio"}
    assert {e["legacy"] for e in exercises if e["tracking_type"] == "reps"} == {
        "abdominales", "abdominales balanceo piernas"}
    assert ENTRIES["crunch"]["tracking_type"] == "weight_reps"  # its 11 legacy sets are 5 kg: they must keep counting
    assert ENTRIES["plancha"]["tracking_type"] == "duration"
    assert ENTRIES["rdl"]["move_to_muscle"] == "femoral" and ENTRIES["rdl"]["muscle"] == "cuadriceps"
    assert ENTRIES["pecho plano"]["name_en"] == "Pec Deck Fly" and ENTRIES["press banca"]["name_en"] == "Bench Press"
    assert ENTRIES["rueda"]["muscle"] == "hombro" and "move_to_muscle" not in ENTRIES["rueda"]
    # the owner folded polea baja into curl polea (Cable Curl), dropping per-workout duplicate logs
    merged = [e for e in exercises if "merge_into" in e]
    assert [(e["legacy"], e["merge_into"], e["dedupe_identical_per_workout"]) for e in merged] == [("polea baja", "curl polea", True)]
    assert ENTRIES["curl polea"]["name_en"] == "Cable Curl" and ENTRIES["curl polea"]["tracking_type"] == "weight_reps"
    assert MAPPING["muscle_merges"] == [{"from": "gluteo", "into": "gluteos"}]
    assert (ENTRIES["cardio"]["name_en"], ENTRIES["cardio"]["slug"], ENTRIES["cardio"]["tracking_type"]) == ("Cardio", "cardio", "cardio")


# ---- dry run, apply, idempotence -----------------------------------------------------------------

def test_dry_run_reports_everything_and_changes_nothing(owner_db):
    before = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=False)
    assert report["applied"] is False
    assert len(report["renamed"]) == 60 and report["not_found"] == [] and report["conflicts"] == []
    assert [m["from"] for m in report["merged"]] == ["polea baja"]
    assert _tables(owner_db) == before


def test_apply_renames_sets_the_en_name_and_keeps_the_spanish_name(owner_db):
    ids = {e.name: e.id for e in owner_db.query(models.Exercise)}
    catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    for legacy, entry in ENTRIES.items():
        if "merge_into" in entry:
            continue
        exercise = owner_db.get(models.Exercise, ids[legacy])
        assert (exercise.name, exercise.slug, exercise.tracking_type) == (entry["name_en"], entry["slug"], entry["tracking_type"])
        assert catalog.display_name(owner_db, exercise, "en") == entry["name_en"]
        assert catalog.display_name(owner_db, exercise, "es") == legacy  # the Spanish display name is kept
        # both spellings resolve in both locales, to the same exercise
        for text, locale in ((legacy, "es"), (legacy, "en"), (entry["name_en"], "en"), (entry["name_en"], "es")):
            res = catalog.resolve_exercise(owner_db, text, locale=locale)
            assert (res.status, res.match.id) == (catalog.MATCHED, exercise.id), (text, locale)
    cardio = owner_db.query(models.Exercise).filter_by(name="Cardio").one()
    assert (cardio.tracking_type, cardio.slug) == ("cardio", "cardio")
    assert catalog.display_name(owner_db, cardio, "en") == "Cardio" and catalog.display_name(owner_db, cardio, "es") == "cardio"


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


def test_rueda_stays_under_hombro_and_polea_baja_becomes_cable_curl_with_both_legacy_names_as_es_aliases(owner_db):
    catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    rueda = owner_db.query(models.Exercise).filter_by(name="Ab Wheel Rollout").one()
    assert rueda.muscle.name == "hombro"
    names = {e.name for e in owner_db.query(models.Exercise)}
    assert "Cable Curl" in names and "Low Cable Curl" not in names and "polea baja" not in names
    cable = owner_db.query(models.Exercise).filter_by(name="Cable Curl").one()
    for legacy in ("curl polea", "polea baja"):
        found = catalog.resolve_exercise(owner_db, legacy, locale="es")
        assert (found.status, found.match.id) == (catalog.MATCHED, cable.id)
        assert any(n.locale == "es" and n.normalized == legacy for n in owner_db.query(ExerciseName).filter_by(exercise_id=cable.id))
    assert catalog.display_name(owner_db, cable, "es") == "curl polea"


def test_apply_twice_is_idempotent(owner_db):
    catalog.map_owner_history(owner_db, apply=True)
    after_first = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=True)
    assert _tables(owner_db) == after_first
    assert not any(report[k] for k in ("renamed", "muscle_moved", "tracking_type", "merged", "deduped", "muscle_merges", "not_found", "conflicts"))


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
    low, cable = (owner_db.query(models.Exercise).filter_by(name=n).one().id for n in ("polea baja", "curl polea"))
    before = _fold(_snapshot(owner_db), {low: cable})  # different values in every fixture workout: nothing dropped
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
    freq_before["curl polea"] += freq_before.pop("polea baja")  # folded by the owner's merge
    lifts_before["curl polea"] = max(lifts_before["curl polea"], lifts_before.pop("polea baja"))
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


# ---- curl polea + polea baja: one exercise, duplicated logs dropped ----------------------------------

def _biceps_pair(db):
    return (db.query(models.Exercise).filter_by(name=n).one() for n in ("curl polea", "polea baja"))


def _replace_sets(db, exercise, workout_id, values):
    db.query(models.ExerciseSet).filter_by(exercise_id=exercise.id, workout_id=workout_id).delete()
    for value in values:
        db.add(models.ExerciseSet(workout_id=workout_id, exercise_id=exercise.id, value=value, measurement="kg", is_completed=True))
    db.commit()


@pytest.fixture
def duplicated_logs(owner_db):
    """Per user: the April workout logs the same values under both names (a duplicated log, in
    another order for polea baja), the May one logs different values, June has only curl polea."""
    cable, low = _biceps_pair(owner_db)
    workouts = {}
    for user in owner_db.query(models.User).order_by(models.User.email):
        april, may, june = (
            owner_db.query(models.Workout).filter_by(user_id=user.id).filter(models.Workout.start_time >= datetime(2026, m, 1), models.Workout.start_time < datetime(2026, m + 1, 1)).one()
            for m in (4, 5, 6)
        )
        _replace_sets(owner_db, cable, april.id, ["12.5", "15", "20"])
        _replace_sets(owner_db, low, april.id, ["20", "12.5", "15"])
        _replace_sets(owner_db, cable, may.id, ["12.5", "15", "20"])
        _replace_sets(owner_db, low, may.id, ["15"])
        owner_db.query(models.ExerciseSet).filter_by(exercise_id=low.id, workout_id=june.id).delete()
        owner_db.commit()
        workouts[user.email] = (april.id, may.id, june.id)
    return workouts


def test_an_identical_workout_ends_with_one_copy_and_a_different_one_keeps_everything(owner_db, duplicated_logs):
    cable, low = _biceps_pair(owner_db)
    cable_id, low_id = cable.id, low.id
    low_april = {
        wid: sorted(s.id for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=low_id, workout_id=wid))
        for wid, _m, _j in duplicated_logs.values()
    }
    keep_before = {s.id for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=cable_id)}
    low_may = {s.id for wid in (m for _a, m, _j in duplicated_logs.values()) for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=low_id, workout_id=wid)}
    report = catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    # identical April workouts: only the curl polea rows remain; the polea baja ids are the ones reported
    assert sorted((d["workout_id"], d["dropped_set_ids"]) for d in report["deduped"]) == sorted(low_april.items())
    for wid in low_april:
        assert sorted(s.value for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=cable_id, workout_id=wid)) == ["12.5", "15", "20"]
    # different May workouts: every row of both stays, all under Cable Curl
    for _a, may, _j in duplicated_logs.values():
        assert sorted(s.value for s in owner_db.query(models.ExerciseSet).filter_by(exercise_id=cable_id, workout_id=may)) == ["12.5", "15", "15", "20"]
    # no set was lost besides the reported ones, and the kept ones are untouched
    dropped = {i for d in report["deduped"] for i in d["dropped_set_ids"]}
    assert dropped.isdisjoint({s.id for s in owner_db.query(models.ExerciseSet)})
    assert keep_before <= {s.id for s in owner_db.query(models.ExerciseSet)} and low_may <= {s.id for s in owner_db.query(models.ExerciseSet)}
    assert set(report["merged"][0]["set_ids"]) == low_may  # only the kept polea baja rows moved
    assert len(dropped) == 3 * len(duplicated_logs)


def test_invariants_hold_after_folding_adjusted_only_by_the_reported_duplicates(owner_db, duplicated_logs):
    cable, low = _biceps_pair(owner_db)
    cable_id, low_id = cable.id, low.id
    before = _snapshot(owner_db)
    report = catalog.map_owner_history(owner_db, apply=True)
    owner_db.expire_all()
    dropped = {i for d in report["deduped"] for i in d["dropped_set_ids"]}
    assert len(dropped) == 6
    expected = [r for r in _fold(before, {low_id: cable_id}) if r[4] not in dropped]
    rdl = owner_db.query(models.Exercise).filter_by(name="Romanian Deadlift").one().id
    expected_muscle = lambda r: "femoral" if r[2] == rdl else MUSCLE_AFTER.get(r[3], r[3])  # noqa: E731
    assert _invariants(_snapshot(owner_db), lambda r: r[3]) == _invariants(expected, expected_muscle)
    assert owner_db.query(models.Workout).count() == 6


def test_the_dry_run_shows_the_dropped_set_ids_before_anything_is_written(owner_db, duplicated_logs):
    before = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=False)
    assert len(report["deduped"]) == 2 and sum(len(d["dropped_set_ids"]) for d in report["deduped"]) == 6
    assert _tables(owner_db) == before


def test_applying_twice_with_duplicated_logs_is_idempotent(owner_db, duplicated_logs):
    catalog.map_owner_history(owner_db, apply=True)
    after_first = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, apply=True)
    assert _tables(owner_db) == after_first and report["deduped"] == [] and report["merged"] == []


def test_a_failed_merge_does_not_drop_the_duplicates(owner_db, duplicated_logs):
    mapping = catalog.load_owner_mapping()
    for entry in mapping["exercises"]:
        if entry["legacy"] == "polea baja":
            entry["muscle"] = "biceps"
            entry["merge_into"] = "remo agarre corto"  # another muscle: refused
    before = _tables(owner_db)
    report = catalog.map_owner_history(owner_db, mapping, apply=True)
    assert [c["legacy"] for c in report["conflicts"]] == ["polea baja"] and report["deduped"] == []
    assert owner_db.query(models.Exercise).filter_by(name="polea baja").count() == 1
    assert {s[0] for s in _tables(owner_db)["sets"]} == {s[0] for s in before["sets"]}


def test_the_renamed_cardio_exercise_is_still_found_by_the_cardio_service_and_the_migration(owner_db):
    from types import SimpleNamespace

    from app.services.cardio import record_cardio_set

    catalog.map_owner_history(owner_db, apply=True)
    workout = owner_db.query(models.Workout).first()
    owner_db.query(models.ExerciseSet).filter_by(workout_id=workout.id).delete()
    health = SimpleNamespace(activity_name="Run", duration_ms=1_800_000, distance_km=5.2)
    row = record_cardio_set(owner_db, workout, health)
    owner_db.commit()
    assert row is not None and row.exercise.name == "Cardio" and row.duration_s == 1800


def test_the_approved_library_names_are_written_as_en_aliases_once(owner_db):
    catalog.map_owner_history(owner_db, apply=True)
    bench = owner_db.query(models.Exercise).filter_by(slug="bench-press").one()
    aliases = lambda: sorted(  # noqa: E731
        (n.locale, n.name, n.kind) for n in owner_db.query(ExerciseName).filter_by(exercise_id=bench.id))
    assert ("en", "Barbell Bench Press - Medium Grip", "alias") in aliases()
    before = aliases()
    catalog.map_owner_history(owner_db, apply=True)
    assert aliases() == before
    approved = [e for e in MAPPING["exercises"] if e["aliases_en"]]
    assert len(approved) == 28


# ---- restoring exercises that were deleted by mistake ---------------------------------------------------------

STEP_UPS = ("Step Up mancuernas", "Step Up polea")


def delete_legacy_exercises(db, names):
    for name in names:
        exercise = db.query(models.Exercise).filter_by(name=name).one()
        db.query(models.ExerciseSet).filter_by(exercise_id=exercise.id).delete()
        db.delete(exercise)
    db.commit()


def test_a_deleted_exercise_is_only_reported_unless_it_is_named_to_be_created(owner_db):
    delete_legacy_exercises(owner_db, STEP_UPS)
    report = catalog.map_owner_history(owner_db, apply=True)
    assert set(STEP_UPS) <= set(report["not_found"]) and report["created"] == []
    assert owner_db.query(models.Exercise).filter_by(name="Cable Step-Up").count() == 0


def test_create_missing_restores_the_named_exercises_with_their_names_and_muscle_and_is_idempotent(owner_db):
    delete_legacy_exercises(owner_db, STEP_UPS)
    first = catalog.map_owner_history(owner_db, apply=True, create_missing=STEP_UPS)
    assert sorted(c["legacy"] for c in first["created"]) == sorted(STEP_UPS) and first["conflicts"] == []
    assert not set(STEP_UPS) & set(first["not_found"])
    cable = owner_db.query(models.Exercise).filter_by(name="Cable Step-Up").one()
    assert (cable.slug, cable.source, cable.status, cable.tracking_type) == ("cable-step-up", "legacy", "active", "weight_reps")
    assert owner_db.get(models.Muscle, cable.muscle_id).name == "gluteos"
    names = {(n.locale, n.name) for n in owner_db.query(ExerciseName).filter_by(exercise_id=cable.id)}
    assert {("es", "Step Up polea"), ("en", "Cable Step-Up")} <= names
    count = owner_db.query(models.Exercise).count()
    second = catalog.map_owner_history(owner_db, apply=True, create_missing=STEP_UPS)
    assert second["created"] == [] and owner_db.query(models.Exercise).count() == count


def test_a_dry_run_with_create_missing_writes_nothing(owner_db):
    delete_legacy_exercises(owner_db, STEP_UPS)
    count = owner_db.query(models.Exercise).count()
    report = catalog.map_owner_history(owner_db, apply=False, create_missing=STEP_UPS)
    assert len(report["created"]) == 2 and owner_db.query(models.Exercise).count() == count
