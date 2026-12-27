"""Everything a user owns as one versioned JSON document, produced section by section.

Each table lists what is exported and what is left out, so a new column has to be classified (a test
checks it).
"""
import json
from datetime import date, datetime
from typing import Iterator

from sqlalchemy.orm import Session, selectinload

from . import clock, models

FORMAT_VERSION = 1

_ROW = ("id", "user_id")
_HEALTH = ("calories", "heart_rate_avg", "duration_ms", "distance_km", "elevation_gain_m", "activity_name",
           "azm_fat_burn", "azm_cardio", "azm_peak", "has_gps", "provider")
_SLEEP = ("date", "start_time", "end_time", "duration_ms", "efficiency", "minutes_asleep", "minutes_awake",
          "minutes_to_fall_asleep", "time_in_bed", "minutes_deep", "minutes_light", "minutes_rem",
          "minutes_wake", "is_main_sleep", "log_type", "provider")

# table -> (exported columns, columns left out: internal ids and bookkeeping)
EXPORTED = {
    "users": (("email", "name", "picture_url", "height_cm", "locale", "calendar_health_metrics"), ("id", "is_root", "google_sub", "session_version")),
    "workouts": (("title", "notes", "start_time", "end_time"), _ROW + ("google_event_id", "google_event_created")),
    "exercise_sets": (("value", "measurement", "set_number", "reps", "weight_kg", "duration_s", "distance_m",
                       "is_completed"),
                      ("id", "workout_id", "exercise_id")),
    "fitbit_data": (_HEALTH, ("id", "workout_id", "fitbit_log_id", "external_id", "calendar_fix_applied")),
    "sleep_logs": (_SLEEP, _ROW + ("fitbit_log_id", "external_id")),
    "daily_health": (("date", "steps", "floors", "resting_heart_rate", "calories_out", "minutes_sedentary",
                      "minutes_lightly_active", "minutes_fairly_active", "minutes_very_active", "distance_km",
                      "provider"), _ROW),
    "weight_logs": (("date", "weight_kg", "body_fat_pct", "created_at"), _ROW),
    "chat_messages": (("role", "content", "cards", "created_at"), _ROW),
    "chat_memories": (("key", "value", "created_at", "updated_at"), _ROW),
    "exercise_requests": (("type", "exercise_name", "muscle_name", "status", "rejection_reason", "created_at",
                           "reviewed_at"),
                          ("id", "muscle_id", "exercise_id", "requested_by_id", "reviewed_by_id")),
    "user_feedback": (("message", "rating", "created_at"), _ROW),
    "user_consents": (("purpose", "version", "granted_at", "withdrawn_at"), _ROW),
}

EXCLUDED = {
    "user_tokens": "Credentials and connection state of third-party services",
    "plan_applications": "Idempotency record of applied chat plans; the workouts themselves are exported",
    "chat_usage": "Rate-limit bookkeeping of the assistant; the messages themselves are exported",
}


def _record(row) -> dict:
    exported = EXPORTED[row.__tablename__][0]
    return {name: getattr(row, name) for name in exported}


def _dump(value) -> str:
    def encode(item):
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        raise TypeError(type(item).__name__)

    return json.dumps(value, default=encode, ensure_ascii=False)


def _set(item: models.ExerciseSet) -> dict:
    exercise = item.exercise
    return {"exercise": exercise.name, "muscle": exercise.muscle.name, **_record(item)}


def _workout(workout: models.Workout) -> dict:
    health = workout.health_data
    return {
        **_record(workout),
        "sets": [_set(item) for item in workout.exercise_sets],
        "health_data": _record(health) if health else None,
    }


def _sections(db: Session, user_id: str):
    def owned(model, column="user_id"):
        return db.query(model).filter(getattr(model, column) == user_id).order_by(model.id).yield_per(200)

    workouts = owned(models.Workout).options(
        selectinload(models.Workout.exercise_sets)
        .selectinload(models.ExerciseSet.exercise)
        .selectinload(models.Exercise.muscle),
        selectinload(models.Workout.health_data),
    )
    yield "workouts", (_workout(w) for w in workouts)
    for name, model in (
        ("sleep_logs", models.SleepLog), ("daily_health", models.DailyHealth),
        ("weight_logs", models.WeightLog), ("chat_messages", models.ChatMessage),
        ("chat_memories", models.ChatMemory), ("feedback", models.UserFeedback),
        ("consents", models.UserConsent),
    ):
        yield name, (_record(row) for row in owned(model))
    yield "exercise_requests", (_record(r) for r in owned(models.ExerciseRequest, "requested_by_id"))


def export_stream(db: Session, user: models.User) -> Iterator[str]:
    """The document in pieces, so a long history is never held whole in memory."""
    head = {"format_version": FORMAT_VERSION, "exported_at": clock.utcnow(), "profile": _record(user)}
    yield _dump(head)[:-1]
    for name, records in _sections(db, user.id):
        yield f', "{name}": ['
        for index, record in enumerate(records):
            yield ("," if index else "") + _dump(record)
        yield "]"
    yield "}"
