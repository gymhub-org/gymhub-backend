"""Calendar rewrite tool: backup, dry run with verify, apply with etags and batches, restore.

Every test runs against ``FakeCalendar``; nothing touches the network or a real calendar.
"""
import json
from datetime import datetime, timedelta

import pytest
from fake_calendar import FakeCalendar

from app import models
from app.services import calendar_rewrite as rw

CAL = "cal"
T0 = datetime(2026, 12, 24, 12, 0, 0)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def world(db, tmp_path):
    """One user, three stored workouts with hand-written (legacy) Calendar texts, one standard
    event, one foreign event, and a fake Calendar holding them."""
    user = models.User(email="o@t.com", name="Owner", locale="es")
    pecho, espalda = models.Muscle(name="pecho"), models.Muscle(name="espalda")
    db.add_all([user, pecho, espalda])
    db.flush()
    press = models.Exercise(name="press banca", muscle_id=pecho.id, tracking_type="weight_reps")
    remo = models.Exercise(name="remo", muscle_id=espalda.id, tracking_type="weight_reps")
    db.add_all([press, remo])
    db.add(models.UserTokens(user_id=user.id, google_access_token="x", selected_calendar_id=CAL))
    workouts = {}
    for n, (title, ex, rows) in enumerate([
        ("Pecho", press, [("40", None), ("45", None)]),
        ("Espalda", remo, [("50", None)]),
        ("Pecho 2", press, [("42.5", None)]),
    ], start=1):
        w = models.Workout(user_id=user.id, title=title, google_event_id=f"e{n}", start_time=datetime(2026, 6, n, 10), end_time=datetime(2026, 6, n, 11))
        db.add(w)
        db.flush()
        for value, _ in rows:
            db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex.id, value=value, measurement="kg", is_completed=True))
        workouts[f"e{n}"] = w
    db.commit()
    for w in workouts.values():
        db.refresh(w)
    calendar = FakeCalendar([
        {"id": "e1", "summary": "Pecho", "description": "Pecho\n\nPress banca 40-45kg"},
        {"id": "e2", "summary": "Espalda", "description": "Espalda\n\nRemo 50kg"},
        {"id": "e3", "summary": "Pecho 2", "description": "Pecho\nPress banca 42,5kg"},
        {"id": "other", "summary": "Dentist", "description": "Bring the X-rays"},
    ])
    return type("World", (), {"db": db, "user": user, "calendar": calendar, "dir": tmp_path, "workouts": workouts,
                              "press": press, "remo": remo})


def run_backup(w, minutes=2):
    return rw.backup(w.db, w.calendar, w.user, CAL, w.dir, now=at(minutes))


def run_dry(w, minutes=1):
    return rw.dry_run(w.db, w.calendar, w.user, CAL, w.dir, now=at(minutes))


def run_apply(w, batch=10, minutes=3):
    return rw.apply(w.db, w.calendar, w.user, CAL, w.dir, batch=batch, now=at(minutes))


def descriptions(w):
    return {i: e["description"] for i, e in w.calendar.store.items()}


# ---- backup ------------------------------------------------------------------------------------------

def test_backup_saves_every_managed_event_and_changes_nothing(world):
    before = json.dumps(world.calendar.store, sort_keys=True)
    path = run_backup(world)
    data = json.loads(path.read_text())
    assert path.name.startswith("calendar-backup-") and data["calendar_id"] == CAL and data["user_id"] == world.user.id
    assert sorted(e["id"] for e in data["events"]) == ["e1", "e2", "e3"]  # the dentist is not GymHub's
    e1 = next(e for e in data["events"] if e["id"] == "e1")
    assert set(e1) == {"id", "etag", "updated", "summary", "description"}
    assert e1["description"] == "Pecho\n\nPress banca 40-45kg" and e1["etag"] == world.calendar.store["e1"]["etag"]
    assert json.dumps(world.calendar.store, sort_keys=True) == before and world.calendar.patch_calls == []


def test_backup_also_keeps_a_tagged_event_that_has_no_workout(world):
    world.calendar.add("orphan", "Old", "[GymHub]\nPecho - Press banca 20kg")
    data = json.loads(run_backup(world).read_text())
    assert "orphan" in {e["id"] for e in data["events"]}


# ---- dry run -----------------------------------------------------------------------------------------

def test_dry_run_builds_the_standard_text_and_reports_the_diff_without_writing(world):
    report = run_dry(world)
    by_id = {e["id"]: e for e in report["events"]}
    assert report["blockers"] == 0 and by_id["e1"]["changed"] is True
    assert by_id["e1"]["old"] == "Pecho\n\nPress banca 40-45kg"
    assert by_id["e1"]["new"] == "[GymHub]\n✅ Pecho - Press banca 40-45kg"
    assert by_id["e3"]["new"] == "[GymHub]\n✅ Pecho - Press banca 42.5kg"
    assert set(by_id) == {"e1", "e2", "e3"}
    assert world.calendar.patch_calls == []
    assert any(p.name.startswith("calendar-dryrun-") for p in world.dir.iterdir())


def test_an_event_already_in_the_standard_form_is_reported_unchanged(world):
    world.calendar.store["e2"]["description"] = "[GymHub]\n✅ Espalda - Remo 50kg"
    by_id = {e["id"]: e for e in run_dry(world)["events"]}
    assert by_id["e2"]["changed"] is False and by_id["e1"]["changed"] is True


def test_the_verify_step_makes_a_set_that_would_not_survive_a_blocker(world):
    # a stored value the parser cannot read back: it would silently vanish on the next sync
    world.db.add(models.ExerciseSet(workout_id=world.workouts["e2"].id, exercise_id=world.remo.id, value="abc", measurement="kg", is_completed=True))
    world.db.commit()
    report = run_dry(world)
    bad = next(e for e in report["events"] if e["id"] == "e2")
    assert report["blockers"] == 1 and bad["status"] == "blocker" and bad["blockers"]
    assert "abc" in json.dumps(bad["blockers"])
    assert next(e for e in report["events"] if e["id"] == "e1")["status"] == "ok"


def test_zero_kg_placeholder_sets_are_not_blockers_but_are_counted(world):
    world.db.add(models.ExerciseSet(workout_id=world.workouts["e1"].id, exercise_id=world.remo.id, value="0", measurement="kg", is_completed=False))
    world.db.commit()
    report = run_dry(world)
    e1 = next(e for e in report["events"] if e["id"] == "e1")
    assert report["blockers"] == 0 and e1["placeholder_sets"] == 1


# ---- apply: the gates ---------------------------------------------------------------------------------

def test_apply_refuses_without_a_dry_run(world):
    run_backup(world)
    with pytest.raises(rw.RewriteRefused, match="dry run"):
        run_apply(world)
    assert world.calendar.patch_calls == []


def test_apply_refuses_without_a_backup(world):
    run_dry(world)
    with pytest.raises(rw.RewriteRefused, match="backup"):
        run_apply(world)


def test_apply_refuses_a_backup_older_than_the_dry_run(world):
    run_backup(world, minutes=1)
    run_dry(world, minutes=2)
    with pytest.raises(rw.RewriteRefused, match="newer"):
        run_apply(world)
    assert world.calendar.patch_calls == []


def test_apply_refuses_when_the_dry_run_had_blockers(world):
    world.db.add(models.ExerciseSet(workout_id=world.workouts["e2"].id, exercise_id=world.remo.id, value="abc", measurement="kg", is_completed=True))
    world.db.commit()
    run_dry(world, minutes=1)
    run_backup(world, minutes=2)
    with pytest.raises(rw.RewriteRefused, match="blocker"):
        run_apply(world)
    assert world.calendar.patch_calls == []


# ---- apply: writing ----------------------------------------------------------------------------------

def ready(world):
    run_dry(world, minutes=1)
    run_backup(world, minutes=2)


def test_apply_rewrites_the_changed_events_with_their_etag_and_verifies_each_one(world):
    ready(world)
    stored = {i: [(s.exercise_id, s.value) for s in w.exercise_sets] for i, w in world.workouts.items()}
    report = run_apply(world)
    assert report["written"] == ["e1", "e2", "e3"] and report["failed"] is None
    assert descriptions(world)["e1"] == "[GymHub]\n✅ Pecho - Press banca 40-45kg"
    assert descriptions(world)["other"] == "Bring the X-rays"
    # only the description is patched, guarded by the etag taken in the backup
    for event_id, body, headers in world.calendar.patch_calls:
        assert set(body) == {"description"} and headers["If-Match"].startswith('"v')
    world.db.expire_all()
    assert {i: [(s.exercise_id, s.value) for s in w.exercise_sets] for i, w in world.workouts.items()} == stored


def test_apply_writes_at_most_one_batch_per_run(world):
    ready(world)
    report = run_apply(world, batch=2)
    assert report["written"] == ["e1", "e2"] and report["remaining"] == ["e3"]
    assert descriptions(world)["e3"] == "Pecho\nPress banca 42,5kg"
    report = run_apply(world, batch=2)
    assert report["written"] == ["e3"] and report["remaining"] == []


def test_an_event_edited_in_calendar_since_the_backup_is_skipped_and_reported(world):
    ready(world)
    world.calendar.touch("e2", description="Espalda\n\nRemo 55kg (editado a mano)")
    report = run_apply(world)
    assert report["written"] == ["e1", "e3"]
    assert [s["id"] for s in report["skipped"]] == ["e2"] and report["skipped"][0]["reason"] == "etag_conflict"
    assert descriptions(world)["e2"] == "Espalda\n\nRemo 55kg (editado a mano)"


def test_a_stale_etag_at_write_time_is_a_skip_not_a_failure(world):
    """The event changes after our read and before our write: the If-Match guard answers 412."""
    ready(world)
    patch = type(world.calendar.events()).patch

    def racing_patch(self, calendarId, eventId, body):
        if eventId == "e1":
            self.calendar.touch("e1", summary="moved by someone")  # bumps the etag after our read
        return patch(self, calendarId, eventId, body)

    type(world.calendar.events()).patch = racing_patch
    try:
        report = run_apply(world)
    finally:
        type(world.calendar.events()).patch = patch
    assert [s["id"] for s in report["skipped"]] == ["e1"] and report["failed"] is None
    assert report["written"] == ["e2", "e3"]


def test_apply_stops_at_the_first_failure(world):
    ready(world)
    world.calendar.fail_on.add("e2")
    report = run_apply(world)
    assert report["written"] == ["e1"] and report["failed"]["id"] == "e2"
    assert descriptions(world)["e3"] == "Pecho\nPress banca 42,5kg"  # never reached


def test_apply_stops_when_the_re_read_does_not_verify(world):
    ready(world)
    world.calendar.corrupt_after_patch.add("e1")
    report = run_apply(world)
    assert report["failed"]["id"] == "e1" and "verify" in report["failed"]["reason"]
    assert report["written"] == [] and descriptions(world)["e2"] == "Espalda\n\nRemo 50kg"


def test_a_second_apply_changes_nothing(world):
    ready(world)
    run_apply(world)
    snapshot = json.dumps(world.calendar.store, sort_keys=True)
    calls = len(world.calendar.patch_calls)
    report = run_apply(world)
    assert report["written"] == [] and sorted(report["already_done"]) == ["e1", "e2", "e3"]
    assert json.dumps(world.calendar.store, sort_keys=True) == snapshot and len(world.calendar.patch_calls) == calls


# ---- restore ------------------------------------------------------------------------------------------

def test_restore_puts_back_the_exact_old_summary_and_description(world):
    original = {i: (e["summary"], e["description"]) for i, e in world.calendar.store.items()}
    ready(world)
    backup_file = max(world.dir.glob("calendar-backup-*.json"))
    run_apply(world)
    world.calendar.touch("e3", summary="Renamed after the rewrite")
    report = rw.restore(world.calendar, CAL, backup_file)
    assert sorted(report["restored"]) == ["e1", "e2", "e3"] and report["failed"] is None
    assert {i: (e["summary"], e["description"]) for i, e in world.calendar.store.items()} == original


def test_restore_leaves_events_that_already_match_alone(world):
    run_backup(world)
    backup_file = max(world.dir.glob("calendar-backup-*.json"))
    report = rw.restore(world.calendar, CAL, backup_file)
    assert report["restored"] == [] and sorted(report["already_done"]) == ["e1", "e2", "e3"]
    assert world.calendar.patch_calls == []


# ---- the command line ----------------------------------------------------------------------------------

def _cli(world, *argv):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts" / "rewrite_calendar_events.py"
    spec = importlib.util.spec_from_file_location("rewrite_calendar_events", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main(
        ["--user", "o@t.com", "--dir", str(world.dir), *argv] if "--user" not in argv else ["--dir", str(world.dir), *argv],
        session_factory=lambda: world.db, service_factory=lambda db, user: (world.calendar, CAL),
    )


def test_the_command_defaults_to_a_dry_run_and_apply_is_gated(world, capsys):
    assert _cli(world) == 0 and world.calendar.patch_calls == []
    assert _cli(world, "--apply") == 3  # REFUSED: no backup yet
    assert _cli(world, "--backup") == 0
    assert _cli(world, "--apply", "--batch", "2") == 0
    assert len(world.calendar.patch_calls) == 2
    assert _cli(world, "--user", "nobody@t.com") == 2


def test_the_runbook_order_rewrites_in_batches_and_restores_everything(world, capsys):
    """The steps of docs/calendar-rewrite.md, through the command, with the real clock."""
    before = {i: (e["summary"], e["description"]) for i, e in world.calendar.store.items()}

    assert _cli(world, "--dry-run") == 0 and world.calendar.patch_calls == []
    assert _cli(world, "--backup") == 0
    backup = next(world.dir.glob("calendar-backup-*.json"))
    for _ in range(3):  # one event per run, until nothing remains
        assert _cli(world, "--apply", "--batch", "1") == 0
    assert len(world.calendar.patch_calls) == 3
    assert descriptions(world)["other"] == before["other"][1]
    assert all("[GymHub]" in descriptions(world)[i] for i in ("e1", "e2", "e3"))

    assert _cli(world, "--restore", str(backup)) == 0
    assert {i: (e["summary"], e["description"]) for i, e in world.calendar.store.items()} == before
