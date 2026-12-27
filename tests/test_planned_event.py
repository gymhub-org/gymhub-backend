"""The Calendar event of a planned workout: its own sets, each exercise with an empty box."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app import calendar_utils, models
from app.calendar_import.sets import resolve_set_rows
from app.services.google_calendar import build_workout_description

NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
LEGS = ["cuadriceps", "femoral", "gluteos", "gemelos", "aductores", "abductores"]


@pytest.fixture
def world(db):
    muscles = {n: models.Muscle(name=n) for n in [*LEGS, "espalda", "antebrazo", "cuello", "pecho", "triceps"]}
    db.add_all(muscles.values())
    user = models.User(email="owner@test.com", name="Owner")
    db.add(user)
    db.flush()
    exercises = {n: models.Exercise(name=f"ejercicio {n}", muscle_id=m.id, tracking_type="weight_reps")
                 for n, m in muscles.items()}
    db.add_all(exercises.values())
    db.commit()
    return type("World", (), {"db": db, "user": user, "muscles": muscles, "exercises": exercises})


def _workout(w, title, groups, days=1, completed=False):
    """Two sets per group, ``days`` from now."""
    start = NOW + timedelta(days=days)
    workout = models.Workout(user_id=w.user.id, title=title, start_time=start, end_time=start + timedelta(hours=1))
    w.db.add(workout)
    w.db.flush()
    for group in groups:
        for n, (reps, kg) in enumerate([(8, 80.0), (6, 85.0)], start=1):
            w.db.add(models.ExerciseSet(
                workout_id=workout.id, exercise_id=w.exercises[group].id, set_number=n, reps=reps, weight_kg=kg,
                value="80", measurement="kg", is_completed=completed))
    w.db.commit()
    return workout


def _read_back(w, description):
    """(muscle, exercise id, reps, kg, completed) of every set the text gives when it is read again."""
    parsed = calendar_utils.parse_calendar_description(description, w.db)
    muscle_map = {m.name.lower(): m for m in w.db.query(models.Muscle)}
    resolved = resolve_set_rows(w.db, parsed["sets"], "es", muscle_map)
    assert resolved.skipped == [] and parsed["unread"] == []
    group = {e.id: n for n, e in w.exercises.items()}
    return sorted((group[r["exercise_id"]], r.get("reps"), r.get("weight_kg"), r["is_completed"]) for r in resolved.rows)


def _expected(groups, completed=()):
    return sorted((g, reps, kg, g in completed) for g in groups for reps, kg in [(8, 80.0), (6, 85.0)])


@pytest.mark.parametrize("title,groups", [
    ("Pierna", LEGS), ("Legs", LEGS), ("Bacak", LEGS),
    ("Espalda y antebrazo", ["espalda", "antebrazo"]),
    ("Pecho", ["pecho", "triceps"]),
    ("Cuello", ["cuello"]),
])
def test_every_planned_exercise_is_printed_under_its_group_with_an_empty_box(world, title, groups):
    description = build_workout_description(world.db, _workout(world, title, groups))

    lines = [line for line in description.splitlines() if " - " in line]
    assert len(lines) == len(groups) and all(line.startswith("☐ ") for line in lines)
    assert _read_back(world, description) == _expected(groups)


def test_a_planned_workout_with_sets_leaves_the_history_out(world):
    _workout(world, "Pecho", ["pecho"], days=-7, completed=True)
    other = models.Exercise(name="aperturas", muscle_id=world.muscles["pecho"].id, tracking_type="weight_reps")
    world.db.add(other)
    world.db.commit()
    world.exercises["aperturas"] = other

    description = build_workout_description(world.db, _workout(world, "Pecho", ["aperturas"]))

    assert _read_back(world, description) == _expected(["aperturas"])


def test_a_planned_workout_without_sets_keeps_the_reference_list(world):
    _workout(world, "Pecho", ["pecho"], days=-7, completed=True)

    description = build_workout_description(world.db, _workout(world, "Pecho", []))

    assert "Chest - Ejercicio pecho 80kg" in description.splitlines()


def test_ticking_one_box_completes_only_that_exercise(world):
    description = build_workout_description(world.db, _workout(world, "Pierna", LEGS))

    ticked = description.replace("☐ Hamstrings", "✅ Hamstrings")

    assert _read_back(world, ticked) == _expected(LEGS, completed=["femoral"])


def test_a_plan_partly_done_keeps_only_its_own_exercises(world):
    _workout(world, "Pecho", ["pecho"], days=-7, completed=True)
    workout = _workout(world, "Pecho", ["triceps"], days=0)

    assert _read_back(world, build_workout_description(world.db, workout)) == _expected(["triceps"])


def test_a_past_workout_never_ticked_gets_no_box(world):
    description = build_workout_description(world.db, _workout(world, "Pecho", ["pecho"], days=-7))

    assert "☐" not in description
    assert _read_back(world, description) == _expected(["pecho"])


def test_a_zero_kg_placeholder_is_not_printed_as_a_proposal(world):
    workout = _workout(world, "Pecho", ["pecho"])
    world.db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=world.exercises["espalda"].id,
                                    value="0", measurement="kg", is_completed=False))
    world.db.commit()
    world.db.refresh(workout)

    assert _read_back(world, build_workout_description(world.db, workout)) == _expected(["pecho"])


def test_a_done_workout_keeps_the_sets_the_title_does_not_name(world):
    workout = _workout(world, "Pecho", ["pecho", "triceps"], days=-1, completed=True)

    description = build_workout_description(world.db, workout)

    assert "☐" not in description
    assert _read_back(world, description) == _expected(["pecho", "triceps"], completed=["pecho", "triceps"])


@pytest.mark.anyio
async def test_syncing_a_planned_week_adds_and_completes_nothing(client, auth_headers, db, world):
    owner = db.query(models.User).filter(models.User.email == "user@test.com").one()
    db.add(models.UserTokens(user_id=owner.id, google_access_token="g", google_refresh_token="r",
                             selected_calendar_id="cal"))
    db.commit()
    world.user = owner
    plan = [("Pierna", LEGS), ("Espalda y antebrazo", ["espalda", "antebrazo"]), ("Pecho", ["pecho", "triceps"])]
    workouts = [_workout(world, title, groups, days=i + 1) for i, (title, groups) in enumerate(plan)]
    for i, workout in enumerate(workouts):
        workout.google_event_id = f"ev{i}"
    db.commit()
    events = [{
        "id": f"ev{i}", "summary": w.title, "description": build_workout_description(db, w), "status": "confirmed",
        "start": {"dateTime": w.start_time.isoformat() + "Z"}, "end": {"dateTime": w.end_time.isoformat() + "Z"},
    } for i, w in enumerate(workouts)]
    service = MagicMock()
    service.events.return_value.list.return_value.execute.return_value = {"items": events, "nextSyncToken": "t"}

    with patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()), \
         patch("app.calendar_sync.service.build", return_value=service):
        response = await client.post("/workouts/sync-all", headers=auth_headers)

    assert response.status_code == 200, response.text
    db.expire_all()
    group = {e.id: n for n, e in world.exercises.items()}
    for workout, (_, groups) in zip(workouts, plan, strict=True):
        stored = db.get(models.Workout, workout.id).exercise_sets
        assert sorted((group[s.exercise_id], s.reps, s.weight_kg, s.is_completed) for s in stored) == _expected(groups)
