"""The library importer (catalog spec, phase 4a), run on the real vendored snapshot.

The golden set is the owner's real exercise list (after the 2b mapping, with its real-shaped sets).
The only hand-made library data is the tiny ``FakeSource`` that proves the importer is source-agnostic.
"""
import json
from collections import Counter

import pytest

from app import auth, catalog, models
from app.catalog.models import ExerciseInstruction, ExerciseMuscle, ExerciseName
from test_owner_mapping import owner_db  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio

GROUPS = ["pecho", "hombro", "triceps", "biceps", "espalda", "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos",
          "antebrazo", "aductores", "abductores"]
SOURCE = "free-exercise-db"

# Reviewed by hand: library id -> the owner's exercise (its legacy name) it must link to. The first 18 match by
# name; the other 28 are the library names the owner approved on 2026-12-24 as `aliases_en` (docs/owner-library-links.md).
GOLDEN_LINKS = {
    "Sit-Up": "abdominales",
    "Russian_Twist": "abdominales rusos",
    "Plank": "plancha",
    "EZ-Bar_Curl": "barra z",
    "Preacher_Curl": "curl banco scott",
    "Hack_Squat": "hacka",
    "Smith_Machine_Squat": "multipower",
    "Leg_Press": "prensa",
    "Barbell_Squat": "sentadilla libre",
    "Romanian_Deadlift": "rdl",
    "One-Arm_Dumbbell_Row": "remo unilateral",
    "Seated_Leg_Curl": "curl de femoral sentado",
    "Smith_Machine_Calf_Raise": "gemelos en multipower",
    "Glute_Kickback": "Patada de gluteos",
    "Incline_Dumbbell_Press": "pecho inclinado con mancuernas",
    "Dumbbell_Bench_Press": "press banca mancuernas",
    "Smith_Machine_Bench_Press": "pecho multi power",
    "Low_Cable_Crossover": "pecho bajo doble polea",
    "Hanging_Leg_Raise": "abdominales balanceo piernas",
    "Ab_Crunch_Machine": "abdominales en la maquina",
    "Crunches": "crunch",
    "Standing_Biceps_Cable_Curl": "curl polea",
    "Dumbbell_Bicep_Curl": "mancuernas",
    "Hammer_Curls": "martillo",
    "Leg_Extensions": "extension de cuadriceps",
    "Dumbbell_Lunges": "zancadas",
    "Wide-Grip_Lat_Pulldown": "jalon agarre largo",
    "Close-Grip_Front_Lat_Pulldown": "jalon agarre corto",
    "Seated_Cable_Rows": "remo agarre neutro",
    "Hyperextensions_Back_Extensions": "lumbares",
    "Lying_Leg_Curls": "curl de femoral",
    "Standing_Calf_Raises": "gemelos en maquina",
    "Barbell_Hip_Thrust": "hiptrust",
    "Side_Lateral_Raise": "elevaciones laterales",
    "Standing_Military_Press": "press militar",
    "Machine_Shoulder_Military_Press": "press militar maquina",
    "Barbell_Bench_Press_-_Medium_Grip": "press banca",
    "Barbell_Incline_Bench_Press_-_Medium_Grip": "pecho alto",
    "Leverage_Incline_Chest_Press": "pecho alto maquina",
    "Leverage_Chest_Press": "pecho plano hummer",
    "Butterfly": "pecho plano",
    "Single-Arm_Cable_Crossover": "pecho bajo unilateral polea",
    "Triceps_Pushdown": "polea",
    "EZ-Bar_Skullcrusher": "press frances",
    "Standing_Dumbbell_Triceps_Extension": "trofeo",
    "Cable_Rope_Overhead_Triceps_Extension": "trofeo en polea",
}


@pytest.fixture
def groups(db):
    """The 13 muscle groups and the cardio muscle, as a started application has them."""
    rows = [models.Muscle(name=n) for n in GROUPS] + [models.Muscle(name="cardio", kind="cardio")]
    db.add_all(rows)
    db.commit()
    return {m.slug: m for m in rows}


@pytest.fixture
def owner(owner_db):  # noqa: F811
    """The production-shaped catalog after the 2b mapping."""
    catalog.map_owner_history(owner_db, apply=True)
    return owner_db


def run(db, dry_run=False, source=None):
    return catalog.import_catalog(db, source or catalog.FreeExerciseDbSource(), dry_run=dry_run)


def snapshot_counts(db):
    return {t.__tablename__: db.query(t).count() for t in
            (models.Exercise, models.Muscle, ExerciseName, ExerciseMuscle, ExerciseInstruction, models.ExerciseSet)}


def library_exercises(db):
    return db.query(models.Exercise).filter(models.Exercise.source == SOURCE).all()


# ---- a full import into an empty catalog -----------------------------------------------------------------

def test_every_entry_is_created_or_skipped_with_a_reason_and_nothing_else(db, groups):
    report = run(db)
    assert report.entries == 713 and len(report.created) + len(report.skipped) == 713
    assert len(report.skipped) == 5 and {s["reason"] for s in report.skipped} == {"no primary muscle in our groups"}
    assert not (report.linked or report.conflicts or report.missing_muscles or report.unknown_values)
    assert set(report.unmapped_muscles) == {"neck"}
    assert len(library_exercises(db)) == len(report.created) == 708


def test_created_exercises_carry_their_identity_info_names_and_instructions(db, groups):
    run(db)
    exercise = db.query(models.Exercise).filter_by(source_id="Barbell_Deadlift").one()
    assert exercise.name == "Barbell Deadlift" and exercise.slug == "barbell-deadlift" and exercise.status == "active"
    assert exercise.source == SOURCE and exercise.tracking_type == "weight_reps"
    assert (exercise.level, exercise.equipment, exercise.mechanic, exercise.force, exercise.category) == (
        "intermediate", "barbell", "compound", "pull", "strength")
    names = db.query(ExerciseName).filter_by(exercise_id=exercise.id).all()
    assert [(n.locale, n.name, n.kind) for n in names] == [("en", "Barbell Deadlift", "name")]  # no Spanish name
    steps = db.get(ExerciseInstruction, (exercise.id, "en")).steps.split("\n")
    assert len(steps) > 1 and all(steps)
    without_steps = {e["id"] for e in catalog.load_free_exercise_db_snapshot()["exercises"] if not e["instructions"]}
    assert db.query(ExerciseInstruction).count() == len(library_exercises(db)) - len(
        [e for e in library_exercises(db) if e.source_id in without_steps]) == 706
    assert db.query(models.Exercise).filter(models.Exercise.slug.is_(None)).count() == 0


def test_muscle_rows_follow_the_invariants_for_every_exercise(db, groups):
    run(db)
    by_exercise: dict[str, list[ExerciseMuscle]] = {}
    for row in db.query(ExerciseMuscle):
        by_exercise.setdefault(row.exercise_id, []).append(row)
    for exercise in db.query(models.Exercise):
        rows = by_exercise[exercise.id]
        own = [r for r in rows if r.muscle_id == exercise.muscle_id]
        assert len(own) == 1 and own[0].role == "primary", exercise.name
        assert len({r.muscle_id for r in rows}) == len(rows)  # no (exercise, muscle) pair twice
    assert {r.muscle_id for rows in by_exercise.values() for r in rows} <= {m.id for m in groups.values()}


def test_a_barbell_deadlift_style_entry_gets_three_primary_rows_and_the_back_as_secondary(db, groups):
    run(db)
    exercise = db.query(models.Exercise).filter_by(source_id="Barbell_Deadlift").one()
    roles = {next(s for s, m in groups.items() if m.id == r.muscle_id): r.role
             for r in db.query(ExerciseMuscle).filter_by(exercise_id=exercise.id)}
    assert roles == {"glutes": "primary", "hamstrings": "primary", "quadriceps": "primary",
                     "calves": "secondary", "back": "secondary", "forearms": "secondary"}
    assert exercise.muscle_id == groups["glutes"].id  # the first primary of the library entry


def test_cardio_entries_live_under_the_cardio_muscle(db, groups):
    run(db)
    bike = db.query(models.Exercise).filter_by(source_id="Bicycling").one()
    assert bike.tracking_type == "cardio" and bike.muscle_id == groups["cardio"].id and bike.category == "cardio"
    roles = {r.muscle_id: r.role for r in db.query(ExerciseMuscle).filter_by(exercise_id=bike.id)}
    assert roles[groups["cardio"].id] == roles[groups["quadriceps"].id] == "primary"


def test_entries_skipped_for_unmapped_muscles_are_not_stored(db, groups):
    run(db)
    assert db.query(models.Exercise).filter_by(source_id="Isometric_Neck_Exercise_-_Sides").first() is None
    adduction = db.query(models.Exercise).filter_by(source_id="Cable_Hip_Adduction").one()
    assert adduction.muscle_id == groups["adductors"].id  # adductors are a group now


def test_a_dry_run_changes_nothing_and_reports_what_an_apply_does(db, groups):
    before = snapshot_counts(db)
    dry = run(db, dry_run=True)
    assert snapshot_counts(db) == before and dry.dry_run
    applied = run(db)
    assert {**dry.to_dict(), "dry_run": False} == applied.to_dict()


def test_a_second_run_changes_nothing(db, groups):
    first = run(db)
    after_first = snapshot_counts(db)
    second = run(db)
    assert snapshot_counts(db) == after_first
    assert not (second.created or second.linked or second.updated or second.muscle_rows_added or second.primary_rows_added)
    assert second.unchanged == len(first.created) and len(second.skipped) == 5


def test_a_changed_library_entry_updates_its_exercise_without_duplicating_rows(db, groups, tmp_path):
    run(db)
    data = json.loads(catalog.FREE_EXERCISE_DB_SNAPSHOT.read_text(encoding="utf-8"))
    data["exercises"][0]["level"] = "expert"
    data["exercises"][0]["instructions"] = ["Only step."]
    changed = tmp_path / "snap.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    report = run(db, source=catalog.FreeExerciseDbSource(changed))
    assert report.updated == [data["exercises"][0]["id"]] and not report.created
    exercise = db.query(models.Exercise).filter_by(source_id=data["exercises"][0]["id"]).one()
    assert exercise.level == "expert" and db.get(ExerciseInstruction, (exercise.id, "en")).steps == "Only step."


# ---- the owner's real list -----------------------------------------------------------------------------------

def test_golden_the_owner_exercises_link_to_the_reviewed_library_entries(owner):
    legacy = {e["legacy"]: e for e in catalog.load_owner_mapping()["exercises"]}
    ids_by_legacy = {
        e["legacy"]: db_row.id
        for e in catalog.load_owner_mapping()["exercises"]
        for db_row in owner.query(models.Exercise).filter_by(slug=e["slug"]) if "merge_into" not in e
    }
    report = run(owner)
    assert {x["source_id"]: x["exercise"] for x in report.linked} == {
        lib_id: legacy[owner_legacy]["name_en"] for lib_id, owner_legacy in GOLDEN_LINKS.items()}
    for lib_id, owner_legacy in GOLDEN_LINKS.items():
        exercise = owner.query(models.Exercise).filter_by(source_id=lib_id).one()
        assert exercise.id == ids_by_legacy[owner_legacy]  # the owner's row, not a new one
        assert exercise.source == SOURCE
    assert not report.conflicts


def test_golden_a_link_keeps_the_owners_name_muscle_and_tracking_type_and_adds_the_library_info(owner):
    plank = owner.query(models.Exercise).filter_by(slug="plank").one()
    before = (plank.name, plank.muscle_id, plank.tracking_type, plank.slug)
    run(owner)
    owner.refresh(plank)
    assert (plank.name, plank.muscle_id, plank.tracking_type, plank.slug) == before
    assert plank.source_id == "Plank" and plank.level and plank.category == "strength"
    assert owner.get(ExerciseInstruction, (plank.id, "en")) is not None
    assert {n.locale for n in owner.query(ExerciseName).filter_by(exercise_id=plank.id)} == {"es", "en"}


def test_golden_exercises_without_a_match_stay_custom_and_nothing_is_lost(owner):
    legacy_before = {e.id: (e.name, e.muscle_id, e.slug) for e in owner.query(models.Exercise)}
    sets_before = owner.query(models.ExerciseSet).count()
    report = run(owner)
    for exercise_id, before in legacy_before.items():
        row = owner.get(models.Exercise, exercise_id)
        assert (row.name, row.muscle_id, row.slug) == before
    untouched = [e for e in owner.query(models.Exercise).filter(models.Exercise.id.in_(legacy_before))
                 if e.source != SOURCE]
    assert len(untouched) == len(legacy_before) - len(GOLDEN_LINKS) and untouched
    assert owner.query(models.ExerciseSet).count() == sets_before
    assert report.link_rate == round(len(GOLDEN_LINKS) / len(legacy_before), 2)


def test_golden_every_owner_exercise_gets_exactly_one_primary_row_for_its_muscle(owner):
    owners = owner.query(models.Exercise).count()
    owner.query(ExerciseMuscle).delete()  # rows the insert hook made: as if the exercises predate it
    owner.commit()
    report = run(owner)
    assert report.primary_rows_added == owners - len(GOLDEN_LINKS)  # the linked ones got theirs with the link
    for exercise in owner.query(models.Exercise):
        rows = owner.query(ExerciseMuscle).filter_by(exercise_id=exercise.id, muscle_id=exercise.muscle_id).all()
        assert [r.role for r in rows] == ["primary"], exercise.name


def test_golden_46_of_60_link_so_the_link_rate_is_no_longer_flagged(owner):
    report = run(owner)
    assert len(report.linked) == 46 and report.link_rate == 0.77 and not report.low_link_rate


def test_golden_every_approved_alias_links_and_the_three_duplicates_are_gone(owner):
    report = run(owner)
    assert not report.conflicts
    # the 3 plural duplicates are gone; the one left is a reviewed false positive: "Leverage Decline Chest
    # Press" (a decline machine press) is similar to the approved alias "Leverage Incline Chest Press"
    assert [(d["name"], d["exercise"]) for d in report.possible_duplicates] == [
        ("Leverage Decline Chest Press", "Incline Machine Press")]
    for name in ("Hammer Curls", "Leg Extensions", "Lying Leg Curls"):  # the three that used to be duplicates
        assert owner.query(models.Exercise).filter_by(name=name).first() is None


def test_golden_the_rejected_proposals_stay_unlinked(owner):
    run(owner)
    for slug in ("lat-pulldown-neutral-grip", "plate-loaded-row", "deadlift", "ab-wheel-rollout", "bulgarian-split-squat"):
        exercise = owner.query(models.Exercise).filter_by(slug=slug).first()
        assert exercise is not None and exercise.source != SOURCE, slug


def test_golden_a_linked_exercise_gets_the_library_steps_and_secondary_muscles(owner):
    run(owner)
    bench = owner.query(models.Exercise).filter_by(source_id="Barbell_Bench_Press_-_Medium_Grip").one()
    assert bench.name == "Bench Press" and bench.slug == "bench-press"
    roles = {m.slug: r.role for r in owner.query(ExerciseMuscle).filter_by(exercise_id=bench.id)
             for m in owner.query(models.Muscle).filter_by(id=r.muscle_id)}
    assert roles == {"chest": "primary", "shoulders": "secondary", "triceps": "secondary"}
    steps = owner.get(ExerciseInstruction, (bench.id, "en")).steps.split("\n")
    assert len(steps) == 5 and steps[0].startswith("Lie back on a flat bench")


def test_golden_auto_link_never_crosses_muscle_groups(owner):
    rdl = owner.query(models.Exercise).filter_by(slug="romanian-deadlift").one()
    rdl.muscle_id = owner.query(models.Muscle).filter_by(slug="quadriceps").one().id  # the pre-2b muscle
    owner.commit()
    report = run(owner)
    assert "Romanian_Deadlift" not in {x["source_id"] for x in report.linked}
    assert any(c["source_id"] == "Romanian_Deadlift" and "cannot be linked" in c["reason"] for c in report.conflicts)
    assert owner.query(models.Exercise).filter_by(source_id="Romanian_Deadlift").first() is None
    assert owner.get(models.Exercise, rdl.id).source != SOURCE


async def test_golden_analytics_and_sets_are_identical_before_and_after_the_import(owner, client):
    async def snapshot():
        out = {}
        for email in ("u1@t.com", "u2@t.com"):
            user_id = owner.query(models.User.id).filter(models.User.email == email).scalar()
            headers = {"Authorization": f"Bearer {auth.create_access_token(data={'sub': user_id})}"}
            for path in ("summary", "muscle-balance", "max-lifts", "frequency", "volume-trend"):
                response = await client.get(f"/analytics/{path}", headers=headers)
                assert response.status_code == 200, path
                out[(email, path)] = response.json()
        return out

    before = await snapshot()
    sets_before = sorted((s.id, s.exercise_id, s.value, s.measurement) for s in owner.query(models.ExerciseSet))
    run(owner)
    after = await snapshot()
    assert after == before
    assert sorted((s.id, s.exercise_id, s.value, s.measurement) for s in owner.query(models.ExerciseSet)) == sets_before


# ---- conflicts and edge cases -----------------------------------------------------------------------------------

def test_a_pending_exercise_is_never_linked_and_its_name_is_reported_as_a_conflict(db, groups):
    pending = models.Exercise(name="Plank", muscle_id=groups["abs"].id, status="pending", source="custom")
    db.add(pending)
    db.commit()
    report = run(db)
    assert any(c["source_id"] == "Plank" and c["exercise_status"] == "pending" for c in report.conflicts)
    assert db.get(models.Exercise, pending.id).source == "custom" and db.get(models.Exercise, pending.id).source_id is None


def test_an_alias_in_any_locale_links_when_the_muscle_matches(db, groups):
    custom = models.Exercise(name="abdominales rusos", muscle_id=groups["abs"].id, source="custom")
    db.add(custom)
    db.flush()
    db.add(ExerciseName(exercise_id=custom.id, locale="es", name="Russian Twist", normalized="russian twist", kind="alias"))
    db.commit()
    report = run(db)
    assert [x["source_id"] for x in report.linked] == ["Russian_Twist"]
    assert db.get(models.Exercise, custom.id).name == "abdominales rusos"


def test_two_candidates_in_the_same_group_are_a_conflict_not_a_guess(db, groups):
    abs_id = groups["abs"].id
    for name in ("a", "b"):
        ex = models.Exercise(name=name, muscle_id=abs_id, source="custom")
        db.add(ex)
        db.flush()
        db.add(ExerciseName(exercise_id=ex.id, locale="es", name="Plank", normalized="plank", kind="alias"))
    db.commit()
    report = run(db)
    assert any(c["source_id"] == "Plank" and "several" in c["reason"] for c in report.conflicts)
    assert db.query(models.Exercise).filter_by(source_id="Plank").first() is None


def test_a_missing_muscle_skips_the_entries_that_need_it_and_is_reported(db, groups):
    db.delete(groups["cardio"])
    db.commit()
    report = run(db)
    assert "cardio" in report.missing_muscles
    assert any(s["source_id"] == "Bicycling" and s["reason"] == "primary muscle missing in the database" for s in report.skipped)
    assert db.query(models.Exercise).filter_by(source_id="Bicycling").first() is None


def test_a_custom_exercise_with_sets_is_left_exactly_as_it_was(db, groups):
    custom = models.Exercise(name="Mi ejercicio raro", muscle_id=groups["chest"].id, source="custom")
    user = models.User(email="x@t.com", name="X")
    db.add_all([custom, user])
    db.flush()
    from datetime import datetime

    workout = models.Workout(user_id=user.id, title="W", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11))
    db.add(workout)
    db.flush()
    db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=custom.id, value="50", measurement="kg"))
    db.commit()
    run(db)
    db.refresh(custom)
    assert (custom.name, custom.source, custom.source_id, custom.level, custom.status) == ("Mi ejercicio raro", "custom", None, None, "active")
    assert db.query(models.ExerciseSet).count() == 1


# ---- the importer does not depend on the library ---------------------------------------------------------------

class FakeSource(catalog.CatalogSource):
    """The one hand-made fixture: two entries from an imaginary library."""

    name = "fake-library"

    def entries(self):
        return [
            catalog.CatalogEntry("f1", "Imaginary Press", "weight_reps", category="strength",
                                 primary_muscles=("chest",), secondary_muscles=("triceps",),
                                 instructions=("Do it.", "Do it again.")),
            catalog.CatalogEntry("f2", "Imaginary Hold", "duration", primary_muscles=("abs",)),
            catalog.CatalogEntry("f3", "Nothing", "reps", unmapped_muscles=("neck",)),
        ]


def test_the_importer_works_with_any_source(db, groups):
    report = run(db, source=FakeSource())
    assert report.source == "fake-library" and [c["source_id"] for c in report.created] == ["f1", "f2"]
    assert [s["source_id"] for s in report.skipped] == ["f3"] and report.unmapped_muscles == {"neck": 1}
    press = db.query(models.Exercise).filter_by(source_id="f1").one()
    assert press.source == "fake-library" and press.tracking_type == "weight_reps" and press.muscle_id == groups["chest"].id
    assert db.get(ExerciseInstruction, (press.id, "en")).steps == "Do it.\nDo it again."
    assert {r.role for r in db.query(ExerciseMuscle).filter_by(exercise_id=press.id)} == {"primary", "secondary"}


# ---- the command ----------------------------------------------------------------------------------------------------

def test_the_script_is_a_dry_run_by_default_and_applies_only_on_request(db, groups, tmp_path):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("import_catalog", Path(__file__).resolve().parent.parent / "scripts" / "import_catalog.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    factory = lambda: db  # noqa: E731
    report_path = tmp_path / "report.json"
    before = snapshot_counts(db)
    assert script.main(["--report", str(report_path)], session_factory=factory) == 0
    assert snapshot_counts(db) == before and json.loads(report_path.read_text())["dry_run"] is True
    assert script.main(["--apply", "--report", str(report_path)], session_factory=factory) == 0
    assert snapshot_counts(db) != before and json.loads(report_path.read_text())["dry_run"] is False
    assert Counter(e.source for e in db.query(models.Exercise))[SOURCE] == 708
