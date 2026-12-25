"""Calendar sync through the catalog resolvers (catalog spec 2.3, PR 2a)."""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app import calendar_utils, catalog, models
from app.catalog.models import ExerciseName

pytestmark = pytest.mark.anyio

MUSCLES = ["pecho", "hombro", "triceps", "biceps", "espalda", "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos"]
# (stored Spanish name, muscle, English name)
EXERCISES = [
    ("press banca", "pecho", "bench press"),
    ("sentadilla", "cuadriceps", "squat"),
    ("curl", "biceps", "curl"),
    ("dominadas", "espalda", "pull ups"),
]


@pytest.fixture
async def user(db, auth_headers):
    user = db.query(models.User).filter(models.User.email == "user@test.com").first()
    tokens = models.UserTokens(
        user_id=user.id, google_access_token="g", google_refresh_token="r", selected_calendar_id="cal"
    )
    db.add(tokens)
    db.commit()
    return user


@pytest.fixture
def seeded(db):
    muscles = {name: models.Muscle(name=name) for name in MUSCLES}
    db.add_all(muscles.values())
    db.flush()
    exercises = {}
    for es_name, muscle, en_name in EXERCISES:
        ex = models.Exercise(name=es_name, muscle_id=muscles[muscle].id)
        db.add(ex)
        db.flush()
        if en_name != es_name:
            db.add(ExerciseName(exercise_id=ex.id, locale="en", name=en_name, normalized=catalog.normalize(en_name), kind="name"))
        exercises[es_name] = ex
    db.commit()
    return exercises


def _event(event_id, description, summary="Pecho"):
    return {
        "id": event_id, "summary": summary, "description": description, "status": "confirmed",
        "start": {"dateTime": "2026-06-02T10:00:00Z"}, "end": {"dateTime": "2026-06-02T11:00:00Z"},
    }


async def _sync(client, headers, events):
    svc = MagicMock()
    svc.events.return_value.list.return_value.execute.return_value = {"items": events, "nextSyncToken": "t"}
    with patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()), \
         patch("app.calendar_sync.service.build", return_value=svc):
        resp = await client.post("/workouts/sync-all", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _stored(db, event_id):
    db.expire_all()
    w = db.query(models.Workout).filter(models.Workout.google_event_id == event_id).one()
    return sorted((s.exercise_id, s.value, s.measurement, s.is_completed) for s in w.exercise_sets)


async def test_spanish_event_with_locale_en_and_english_event_with_locale_es_import_the_same_sets(
    client, auth_headers, db, user, seeded
):
    user.locale = "en"
    db.commit()
    await _sync(client, auth_headers, [_event("es-evt", "[GymHub]\n✅ Pecho - Press banca 80kg")])
    user.locale = "es"
    db.commit()
    await _sync(client, auth_headers, [_event("en-evt", "[GymHub]\n✅ Chest - Bench press 80kg")])
    expected = [(seeded["press banca"].id, "80", "kg", True)]
    assert _stored(db, "es-evt") == expected
    assert _stored(db, "en-evt") == expected


async def test_a_text_in_both_languages_resolves_to_the_users_locale(client, auth_headers, db, user, seeded):
    other = models.Exercise(name="fondos", muscle_id=seeded["press banca"].muscle_id)
    db.add(other)
    db.flush()
    db.add(ExerciseName(exercise_id=other.id, locale="en", name="press", normalized="press", kind="name"))
    spanish_press = models.Exercise(name="press", muscle_id=seeded["press banca"].muscle_id)
    db.add(spanish_press)
    db.commit()
    event = _event("both", "[GymHub]\nPecho - Press 50kg")
    user.locale = "es"
    db.commit()
    await _sync(client, auth_headers, [event])
    assert _stored(db, "both") == [(spanish_press.id, "50", "kg", False)]
    user.locale = "en"
    db.commit()
    await _sync(client, auth_headers, [event])
    assert _stored(db, "both") == [(other.id, "50", "kg", False)]


async def test_a_text_for_two_exercises_is_narrowed_by_the_lines_muscle(client, auth_headers, db, user, seeded):
    for ex in (seeded["curl"], seeded["dominadas"]):
        db.add(ExerciseName(exercise_id=ex.id, locale="es", name="jalon", normalized="jalon", kind="alias"))
    db.commit()
    await _sync(client, auth_headers, [_event("narrow", "[GymHub]\nBiceps - Jalon 30kg", "Biceps")])
    assert _stored(db, "narrow") == [(seeded["curl"].id, "30", "kg", False)]


async def test_an_ambiguous_line_is_reported_and_existing_sets_are_kept(client, auth_headers, db, user, seeded):
    for ex in (seeded["curl"], seeded["dominadas"]):
        db.add(ExerciseName(exercise_id=ex.id, locale="es", name="jalon", normalized="jalon", kind="alias"))
    db.commit()
    await _sync(client, auth_headers, [_event("amb", "[GymHub]\nPecho - Press banca 80kg")])
    before = _stored(db, "amb")
    body = await _sync(client, auth_headers, [_event("amb", "[GymHub]\nPecho - Press banca 90kg\nHombro - Jalon 30kg")])
    assert _stored(db, "amb") == before
    assert "kept unchanged" in body["message"]


async def test_changing_the_locale_then_syncing_creates_no_duplicates_and_loses_no_set(
    client, auth_headers, db, user, seeded
):
    event = _event("loc", "[GymHub]\n✅ Pecho - Press banca 80kg\nQuadriceps - Squat 100kg\nBiceps - Curl 20kg", "Pecho")
    user.locale = "es"
    db.commit()
    await _sync(client, auth_headers, [event])
    first = _stored(db, "loc")
    user.locale = "en"
    db.commit()
    await _sync(client, auth_headers, [event])
    assert _stored(db, "loc") == first
    assert len(first) == 3
    assert db.query(models.Workout).filter(models.Workout.google_event_id == "loc").count() == 1


async def test_the_event_filter_recognises_a_muscle_in_any_language(client, auth_headers, db, user, seeded):
    await _sync(client, auth_headers, [_event("notag", "Chest - Bench press 80kg")])
    assert _stored(db, "notag") == [(seeded["press banca"].id, "80", "kg", False)]


def _names(db, locale):
    items = list(db.query(models.Exercise)) + list(db.query(models.Muscle))
    names = catalog.display_names(db, items, locale)
    return lambda item: names[item.id]


@pytest.mark.parametrize("locale", ["es", "en"])
async def test_write_back_then_parse_round_trips_every_seeded_exercise(db, user, seeded, locale):
    workout = models.Workout(user_id=user.id, title="Mixed", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    db.add(workout)
    db.flush()
    for ex in seeded.values():
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=ex.id, value="42.5", measurement="kg", is_completed=True))
    db.commit()
    db.refresh(workout)
    by_muscle = {}
    for ex in db.query(models.Exercise):
        by_muscle.setdefault(ex.muscle.name, []).append(ex)
    text = calendar_utils.generate_calendar_description(workout, None, by_muscle, {}, display=_names(db, locale))
    parsed = calendar_utils.parse_calendar_description(text, db)["sets"]
    resolved = []
    for p in parsed:
        muscle = db.query(models.Muscle).filter(models.Muscle.name == p["muscle_name"]).one()
        res = catalog.resolve_exercise(db, p["exercise_name"], locale=locale, muscle_id=muscle.id)
        assert res.status == catalog.MATCHED, (text, p)
        resolved.append((res.match.id, p["value"], p["measurement"], p["is_completed"]))
    assert sorted(resolved) == sorted((ex.id, "42.5", "kg", True) for ex in seeded.values())


async def test_names_follow_the_locale_but_the_fixed_words_do_not(db, user, seeded):
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    db.add(workout)
    db.flush()
    db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=seeded["press banca"].id, value="80", measurement="kg", is_completed=True))
    db.commit()
    db.refresh(workout)
    fitbit = models.HealthData(workout_id=workout.id, calories=300, heart_rate_avg=120, duration_ms=3_600_000, activity_name="Weights", provider_log_id="1")
    by_muscle = {"pecho": [seeded["press banca"]]}
    es = calendar_utils.generate_calendar_description(workout, fitbit, by_muscle, {}, display=_names(db, "es"))
    en = calendar_utils.generate_calendar_description(workout, fitbit, by_muscle, {}, display=_names(db, "en"))
    assert "✅ Pecho - Press banca 80kg" in es
    assert "✅ Chest - Bench press 80kg" in en
    def fixed(text):
        return [line for line in text.splitlines() if line.startswith(("[", "Calorias", "FC Media", "Duracion", "Actividad"))]

    assert fixed(es) == fixed(en) and fixed(es)[0] == "[GymHub]"


async def test_muscles_from_the_title_resolve_in_any_language(db, seeded):
    assert calendar_utils.muscles_from_title(db, "Chest and Triceps") == {"pecho", "triceps"}
    assert calendar_utils.muscles_from_title(db, "Pecho y hombros") == {"pecho", "hombro"}
    assert calendar_utils.muscles_from_title(db, "Legs") == {"gluteos", "femoral", "cuadriceps", "gemelos"}
    assert calendar_utils.muscles_from_title(db, "Pierna") == {"gluteos", "femoral", "cuadriceps", "gemelos"}
    assert calendar_utils.muscles_from_title(db, "Swim") is None


# Production has both muscles: ``gluteo`` (with the exercises) and ``gluteos`` (empty); the catalog
# gives "gluteo" to both. Merging them belongs to phase 2b; until then no set may be dropped.
@pytest.fixture
def gluteo_pair(db, seeded):
    gluteo = models.Muscle(name="gluteo")
    db.add(gluteo)
    db.flush()
    thrust = models.Exercise(name="hip thrust", muscle_id=gluteo.id)
    db.add(thrust)
    db.commit()
    return thrust


def test_the_catalog_really_finds_gluteo_ambiguous(db, gluteo_pair):
    assert catalog.resolve_muscle(db, "gluteo").status == catalog.AMBIGUOUS


@pytest.mark.parametrize("token", ["Gluteo", "Gluteos"])
async def test_lines_of_the_gluteo_pair_import_through_their_exercise(client, auth_headers, db, user, gluteo_pair, token):
    await _sync(client, auth_headers, [_event("glu", f"[GymHub]\n✅ {token} - Hip thrust 100kg", "Gluteos")])
    assert _stored(db, "glu") == [(gluteo_pair.id, "100", "kg", True)]


async def test_resyncing_an_event_with_the_gluteo_pair_loses_and_moves_no_set(
    client, auth_headers, db, user, seeded, gluteo_pair
):
    event = _event("mix", "[GymHub]\nPecho - Press banca 80kg\nGluteo - Hip thrust 100kg", "Pecho")
    await _sync(client, auth_headers, [event])
    first = _stored(db, "mix")
    assert len(first) == 2
    await _sync(client, auth_headers, [event])
    assert _stored(db, "mix") == first
    moved = db.query(models.Exercise).filter(models.Exercise.id == gluteo_pair.id).one()
    assert moved.muscle.name == "gluteo"


async def test_an_untagged_event_with_a_gluteo_line_is_still_recognised(client, auth_headers, db, user, gluteo_pair):
    await _sync(client, auth_headers, [_event("untagged", "Gluteo - Hip thrust 100kg", "Entreno")])
    assert _stored(db, "untagged") == [(gluteo_pair.id, "100", "kg", False)]


async def test_an_unknown_exercise_under_the_ambiguous_muscle_is_reported_and_sets_are_kept(
    client, auth_headers, db, user, seeded, gluteo_pair
):
    await _sync(client, auth_headers, [_event("keep", "[GymHub]\nPecho - Press banca 80kg", "Pecho")])
    before = _stored(db, "keep")
    body = await _sync(client, auth_headers, [_event("keep", "[GymHub]\nPecho - Press banca 90kg\nGluteo - Patada 20kg", "Pecho")])
    assert _stored(db, "keep") == before
    assert "kept unchanged" in body["message"]


async def test_an_exercise_name_shared_by_both_gluteo_muscles_is_reported_not_guessed(
    client, auth_headers, db, user, seeded, gluteo_pair
):
    empty = db.query(models.Muscle).filter(models.Muscle.name == "gluteos").one()
    other = models.Exercise(name="puente", muscle_id=empty.id)
    db.add(other)
    db.flush()
    for ex in (gluteo_pair, other):
        db.add(ExerciseName(exercise_id=ex.id, locale="es", name="puente de gluteo", normalized="puente de gluteo", kind="alias"))
    db.commit()
    await _sync(client, auth_headers, [_event("shared", "[GymHub]\nPecho - Press banca 80kg", "Pecho")])
    before = _stored(db, "shared")
    body = await _sync(client, auth_headers, [_event("shared", "[GymHub]\nPecho - Press banca 90kg\nGluteo - Puente de gluteo 20kg", "Pecho")])
    assert _stored(db, "shared") == before
    assert "kept unchanged" in body["message"]


# The owner's oldest events were written by hand: muscle words in the title, prose lines.
OWNER_PROSE = "Espalda y biceps\n\nRemo agarre corto 50-55kg\nCurl polea 20kg"
OLD_FILTER_ONLY = "Espalda y biceps - martes\nRemo agarre corto 50-55kg\nCurl polea 20kg"


def _workout_with_sets(db, user, event_id):
    workout = models.Workout(
        user_id=user.id, google_event_id=event_id, title="Espalda y biceps",
        start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11),
    )
    db.add(workout)
    db.flush()
    exercise = models.Exercise(name="remo agarre corto", muscle_id=db.query(models.Muscle).filter_by(name="espalda").one().id)
    db.add(exercise)
    db.flush()
    for value in ("50", "55"):
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=exercise.id, value=value, measurement="kg", is_completed=True))
    db.commit()
    return _stored(db, event_id)


@pytest.mark.parametrize("description", [OWNER_PROSE, OLD_FILTER_ONLY])
async def test_a_hand_written_event_keeps_its_workout_and_sets_through_a_full_sync(
    client, auth_headers, db, user, seeded, description
):
    before = _workout_with_sets(db, user, "hand")
    await _sync(client, auth_headers, [_event("hand", description, "Espalda y biceps")])
    assert _stored(db, "hand") == before  # the event is listed, so it is never pruned nor emptied
    assert len(before) == 2


@pytest.mark.parametrize("description", [OWNER_PROSE, OLD_FILTER_ONLY])
async def test_the_import_filter_never_rejects_what_it_accepted_before(client, auth_headers, db, user, seeded, description):
    """Old filter: a " - " anywhere and a muscle name anywhere. OWNER_PROSE has no " - ": rejected both ways."""
    await _sync(client, auth_headers, [_event("new-hand", description, "Espalda y biceps")])
    created = db.query(models.Workout).filter(models.Workout.google_event_id == "new-hand").count()
    assert created == (1 if description == OLD_FILTER_ONLY else 0)


def test_has_workout_format_accepts_whatever_the_old_filter_accepted(db, seeded):
    for description in (OLD_FILTER_ONLY, "pecho - hoy\nPress", "Entreno - Hombro 30kg", "Gluteos - algo"):
        old = " - " in description and any(m in description.lower() for m in {m.name for m in db.query(models.Muscle)})
        assert not old or calendar_utils.has_workout_format(db, description), description
