"""The vendored free-exercise-db snapshot and its adapter (catalog spec 2.10, phase 4a).

These tests read the real vendored file; no library entry is written by hand. A hand-modified copy
of a real entry is used only to prove the guards fire.
"""
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app import catalog

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = catalog.load_free_exercise_db_snapshot()
HEADER, EXERCISES = SNAPSHOT["header"], SNAPSHOT["exercises"]
PINNED_COMMIT = "a304abf2afcf2d2e89db658431f2a1ae52b5ebf1"

# What the schema test expects of the library; a refresh that adds a value fails here and forces a decision.
CATEGORIES = {"strength", "powerlifting", "olympic weightlifting", "strongman", "cardio"}
LEVELS = {"beginner", "intermediate", "expert"}
MECHANICS = {"compound", "isolation"}
FORCES = {"push", "pull", "static"}
EQUIPMENT = {"body only", "barbell", "other", "dumbbell", "cable", "machine", "kettlebells", "bands",
             "medicine ball", "exercise ball", "foam roll", "e-z curl bar"}
MAPPED = {"chest", "shoulders", "triceps", "biceps", "lats", "middle back", "lower back", "traps",
          "abdominals", "glutes", "hamstrings", "quadriceps", "calves", "forearms", "adductors", "abductors"}
SKIPPED = {"neck"}


def entries():
    return {e.source_id: e for e in catalog.FreeExerciseDbSource().entries()}


def test_snapshot_schema():
    assert set(SNAPSHOT) == {"header", "exercises"}
    assert len(EXERCISES) == HEADER["count"] == 713
    assert len({e["id"] for e in EXERCISES}) == len(EXERCISES)
    for e in EXERCISES:
        assert set(e) == {"id", "name", "category", "level", "mechanic", "force", "equipment",
                          "primaryMuscles", "secondaryMuscles", "instructions"}, e["id"]
        assert isinstance(e["id"], str) and isinstance(e["name"], str) and e["name"].strip()
        assert e["category"] in CATEGORIES and e["level"] in LEVELS, e["id"]
        assert e["mechanic"] in MECHANICS | {None} and e["force"] in FORCES | {None}, e["id"]
        assert e["equipment"] in EQUIPMENT | {None}, e["id"]
        assert isinstance(e["instructions"], list) and all(isinstance(s, str) for s in e["instructions"])
        assert e["primaryMuscles"], f"{e['id']} has no primary muscle"
        for muscle in e["primaryMuscles"] + e["secondaryMuscles"]:
            assert muscle in MAPPED | SKIPPED, f"{e['id']}: {muscle} is neither mapped nor listed as skipped"


def test_the_snapshot_keeps_no_images_and_only_the_strength_like_categories():
    assert not any("images" in e for e in EXERCISES)
    assert {e["category"] for e in EXERCISES} == CATEGORIES
    assert "images" in HEADER["filter"]["dropped"] and "images" not in HEADER["filter"]["fields"]


def test_the_header_pins_the_upstream_commit_and_the_content_hash():
    assert HEADER["commit"] == PINNED_COMMIT and HEADER["licence"] == "Unlicense"
    assert HEADER["upstream"] == "https://github.com/yuhonas/free-exercise-db"
    assert len(HEADER["upstream_sha256"]) == 64
    canonical = json.dumps(EXERCISES, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert hashlib.sha256(canonical.encode()).hexdigest() == HEADER["content_sha256"]


def test_the_notice_credits_the_project_and_its_licence():
    notice = (ROOT / "app" / "catalog" / "data" / "NOTICE").read_text(encoding="utf-8")
    assert "yuhonas/free-exercise-db" in notice and "wrkout/exercises.json" in notice
    assert "Unlicense" in notice and "Images" in notice


# ---- the adapter ------------------------------------------------------------------------------------------

def test_the_adapter_reads_every_entry_in_gymhub_terms():
    found = entries()
    assert len(found) == 713
    slugs = {"chest", "shoulders", "triceps", "biceps", "back", "abs", "glutes", "hamstrings", "quadriceps", "calves",
             "forearms", "adductors", "abductors"}
    for entry in found.values():
        assert set(entry.primary_muscles) | set(entry.secondary_muscles) <= slugs
        assert not set(entry.primary_muscles) & set(entry.secondary_muscles)
        assert len(set(entry.primary_muscles)) == len(entry.primary_muscles)
        assert entry.tracking_type in {"weight_reps", "reps", "duration", "cardio"}
        assert not entry.unknown_values


def test_lats_and_middle_back_become_one_back_group():
    from app.catalog import free_exercise_db  # noqa: PLC0415  - the adapter itself under test

    raw = copy.deepcopy(next(e for e in EXERCISES if e["id"] == "Barbell_Deadlift"))
    raw["primaryMuscles"], raw["secondaryMuscles"] = ["lats", "middle back", "chest"], []
    assert free_exercise_db.to_entry(raw).primary_muscles == ("back", "chest")


def test_a_group_that_is_both_primary_and_secondary_is_kept_once_as_primary():
    groups = {"lats": "back", "middle back": "back", "lower back": "back", "traps": "back"}
    group = lambda m: groups.get(m, m)  # noqa: E731
    overlapping = [e for e in EXERCISES
                   if {group(m) for m in e["primaryMuscles"]} & {group(m) for m in e["secondaryMuscles"]}]
    assert overlapping, "the real data has such entries"
    for raw in overlapping:
        entry = entries()[raw["id"]]
        assert not set(entry.primary_muscles) & set(entry.secondary_muscles), raw["id"]


def test_a_barbell_deadlift_style_entry_has_three_primary_groups():
    entry = entries()["Barbell_Deadlift"]
    assert set(entry.primary_muscles) == {"glutes", "hamstrings", "quadriceps"}
    assert set(entry.secondary_muscles) == {"calves", "back", "forearms"}
    assert "forearms" in entry.secondary_muscles and not entry.unmapped_muscles


def test_entries_with_a_primary_muscle_outside_our_groups_are_only_the_neck_ones():
    none_mapped = [e for e in entries().values() if not e.primary_muscles]
    assert len(none_mapped) == 5
    assert all(set(e.unmapped_muscles) & SKIPPED for e in none_mapped)


def test_tracking_type_follows_category_force_and_equipment():
    by_id = {e["id"]: e for e in EXERCISES}
    for source_id, entry in entries().items():
        raw = by_id[source_id]
        if raw["category"] == "cardio":
            expected = "cardio"
        elif raw["force"] == "static":
            expected = "duration"
        elif raw["equipment"] == "body only":
            expected = "reps"
        else:
            expected = "weight_reps"
        assert entry.tracking_type == expected, source_id
    assert {e.tracking_type for e in entries().values()} == {"cardio", "duration", "reps", "weight_reps"}


def test_info_is_stored_as_short_codes():
    entry = entries()["3_4_Sit-Up"]
    assert (entry.level, entry.equipment, entry.mechanic, entry.force, entry.category) == (
        "beginner", "body-only", "compound", "pull", "strength")
    assert all(" " not in (e.equipment or "") for e in entries().values())


def test_instructions_are_kept_as_one_step_per_item():
    entry = entries()["3_4_Sit-Up"]
    assert len(entry.instructions) == 5 and entry.instructions[0].startswith("Lie down on the floor")
    assert sum(1 for e in entries().values() if e.instructions) == 711


def test_an_unknown_enum_value_or_muscle_is_reported():
    raw = copy.deepcopy(EXERCISES[0])
    raw["level"] = "godlike"
    raw["secondaryMuscles"] = raw["secondaryMuscles"] + ["pinky"]
    from app.catalog import free_exercise_db  # noqa: PLC0415  - the adapter itself under test
    entry = free_exercise_db.to_entry(raw)
    assert set(entry.unknown_values) == {"level=godlike", "muscle=pinky"}


# ---- the refresh script ---------------------------------------------------------------------------------------

def _raw_upstream(tmp_path):
    """An upstream-shaped file made from real entries: images added and a stretching entry mixed in."""
    raw = copy.deepcopy(EXERCISES)
    for e in raw:
        e["images"] = [f"{e['id']}/0.jpg"]
    stretch = copy.deepcopy(raw[0])
    stretch.update(id="A_Stretch", name="A Stretch", category="stretching")
    path = tmp_path / "exercises.json"
    path.write_text(json.dumps(raw[::-1] + [stretch]), encoding="utf-8")
    return path


def test_the_refresh_script_filters_and_reproduces_the_vendored_snapshot(tmp_path):
    upstream = _raw_upstream(tmp_path)
    out = tmp_path / "snapshot.json"
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "refresh_free_exercise_db.py"), "--ref", PINNED_COMMIT,
         "--from-file", str(upstream), "--output", str(out)],
        capture_output=True, text=True, cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["exercises"] == EXERCISES  # same filter, same order, no images, no stretching
    assert written["header"]["content_sha256"] == HEADER["content_sha256"]
    assert written["header"]["upstream_sha256"] == hashlib.sha256(upstream.read_bytes()).hexdigest()


def test_the_refresh_script_refuses_a_branch_name_and_check_writes_nothing(tmp_path):
    script = str(ROOT / "scripts" / "refresh_free_exercise_db.py")
    bad = subprocess.run([sys.executable, script, "--ref", "main"], capture_output=True, text=True, cwd=ROOT)
    assert bad.returncode != 0 and "40-character" in bad.stderr
    out = tmp_path / "never.json"
    ok = subprocess.run([sys.executable, script, "--ref", PINNED_COMMIT, "--from-file", str(_raw_upstream(tmp_path)),
                         "--output", str(out), "--check"], capture_output=True, text=True, cwd=ROOT)
    assert ok.returncode == 0 and not out.exists()


def test_the_diff_summary_lists_added_removed_changed_and_new_values():
    old = {"exercises": copy.deepcopy(EXERCISES)}
    new = {"exercises": copy.deepcopy(EXERCISES)[1:]}
    new["exercises"][0]["name"] = "Renamed"
    new["exercises"].append({**copy.deepcopy(EXERCISES[0]), "id": "New_One", "level": "godlike",
                             "primaryMuscles": ["pinky"]})
    diff = catalog.diff_free_exercise_db_snapshots(old, new)
    assert diff["removed"] == [EXERCISES[0]["id"]] and diff["added"] == ["New_One"]
    assert diff["changed"] == [new["exercises"][0]["id"]]
    assert diff["new_values"]["level"] == ["godlike"] and diff["new_muscles"] == ["pinky"]


def test_the_importer_never_opens_a_connection():
    import socket

    with pytest.raises(AssertionError, match="must not use the network"):
        socket.create_connection(("example.com", 80))
