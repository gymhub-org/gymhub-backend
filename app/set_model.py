"""The set model: tracking types and the legacy ``value`` / ``measurement`` pair (catalog spec 2.5).

One ``exercise_sets`` row is one set with separate ``reps``, ``weight_kg``, ``duration_s`` and
``distance_m`` fields. During the transition every new row also writes the old text pair, so that
reverting to the previous code keeps working; ``legacy_pair`` is the single place that decides it.
"""
import math
from typing import Optional, Tuple

from sqlalchemy import event, text
from sqlalchemy.orm import object_session

from . import models
from .set_values import expand_set_value

TRACKING_TYPES = ("weight_reps", "reps", "duration", "weight_duration", "cardio")

FIELDS = ("reps", "weight_kg", "duration_s", "distance_m")

# Per tracking type: the fields that must be present, and those that may be present besides.
_REQUIRED = {
    "weight_reps": ("reps", "weight_kg"),
    "reps": ("reps",),
    "duration": ("duration_s",),
    "weight_duration": ("weight_kg", "duration_s"),
    "cardio": (),  # at least one of duration_s / distance_m, checked in validate_fields
}
_OPTIONAL = {"reps": ("weight_kg",), "cardio": ("duration_s", "distance_m")}

# Largest value of each field (proposal of spec 2.5); numbers are also finite and >= 0.
LIMITS = {"reps": 1000, "weight_kg": 1000, "duration_s": 86400, "distance_m": 1_000_000}

# Legacy measurement spellings -> canonical unit; anything else is not a recognised unit.
_UNIT_ALIASES = {
    "kg": "kg", "kgs": "kg",
    "reps": "reps", "rep": "reps",
    "s": "s", "sec": "s", "secs": "s", "seg": "s", "segs": "s",
    "min": "min", "mins": "min",
}


def format_number(number: float) -> str:
    """``45.0`` -> ``"45"``, ``42.5`` -> ``"42.5"``: the text form stored in ``value``."""
    text = f"{round(float(number), 6):.6f}".rstrip("0").rstrip(".")
    return text or "0"


def legacy_pair(
    tracking_type: str,
    *,
    reps: Optional[int] = None,
    weight_kg: Optional[float] = None,
    duration_s: Optional[float] = None,
    distance_m: Optional[float] = None,
) -> Tuple[str, str]:
    """The ``(value, measurement)`` that old code expects for a row of ``tracking_type``.

    Weighted types keep meaning "the weight" (``kg``), ``reps`` keeps the count, ``duration`` is in
    seconds, and ``cardio`` is minutes like the legacy cardio rows (distance in metres when there
    is no duration). Raises ``ValueError`` when the field that carries the legacy value is missing.
    """
    if tracking_type not in TRACKING_TYPES:
        raise ValueError(f"unknown tracking type: {tracking_type!r}")
    if tracking_type in ("weight_reps", "weight_duration"):
        if weight_kg is None:
            raise ValueError(f"{tracking_type} needs weight_kg")
        return format_number(weight_kg), "kg"
    if tracking_type == "reps":
        if reps is None:
            raise ValueError("reps needs reps")
        return format_number(reps), "reps"
    if tracking_type == "duration":
        if duration_s is None:
            raise ValueError("duration needs duration_s")
        return format_number(duration_s), "s"
    if duration_s is not None:
        return format_number(duration_s / 60), "min"
    if distance_m is not None:
        return format_number(distance_m), "m"
    raise ValueError("cardio needs duration_s or distance_m")


def canonical_unit(measurement: Optional[str]) -> Optional[str]:
    """``kg``, ``reps``, ``s`` or ``min`` for a legacy measurement (aliases accepted), else ``None``."""
    return _UNIT_ALIASES.get((measurement or "").strip().lower())


def legacy_fields(value: Optional[str], measurement: Optional[str]) -> dict:
    """The set-model fields a legacy ``(value, measurement)`` row maps to; ``{}`` if none apply.

    ``kg`` -> ``weight_kg``, ``s`` -> ``duration_s``, ``min`` -> ``duration_s`` x 60 and ``reps`` ->
    ``reps`` (integer values only). ``reps`` is never inferred for weighted rows: the real count
    was never stored.
    """
    unit = canonical_unit(measurement)
    try:
        number = float((value or "").strip().replace(",", "."))
    except ValueError:
        return {}
    if unit is None or not math.isfinite(number) or number < 0:
        return {}
    if unit == "kg":
        return {"weight_kg": number}
    if unit == "s":
        return {"duration_s": number}
    if unit == "min":
        return {"duration_s": number * 60}
    return {"reps": int(number)} if number.is_integer() else {}


def validate_fields(tracking_type: str, fields: dict) -> None:
    """Check that ``fields`` (``None`` = absent) are the ones ``tracking_type`` asks for.

    Required fields must be present, only the allowed extras may be present, and every number is
    finite, >= 0 and within ``LIMITS`` (``reps`` an integer). Raises ``ValueError``.
    """
    if tracking_type not in TRACKING_TYPES:
        raise ValueError(f"unknown tracking type: {tracking_type!r}")
    given = {k for k in FIELDS if fields.get(k) is not None}
    required = set(_REQUIRED[tracking_type])
    missing = required - given
    if missing:
        raise ValueError(f"{tracking_type} needs {', '.join(sorted(missing))}")
    extra = given - required - set(_OPTIONAL.get(tracking_type, ()))
    if extra:
        raise ValueError(f"{tracking_type} does not allow {', '.join(sorted(extra))}")
    if tracking_type == "cardio" and not given:
        raise ValueError("cardio needs duration_s or distance_m")
    for name in given:
        number = fields[name]
        if not math.isfinite(number) or number < 0 or number > LIMITS[name]:
            raise ValueError(f"{name} must be between 0 and {LIMITS[name]}")
        if name == "reps" and int(number) != number:
            raise ValueError("reps must be a whole number")


def _next_set_number(connection, target) -> int:
    """One more than the highest number of that exercise in that workout, stored or pending."""
    stored = connection.execute(
        text("SELECT MAX(set_number) FROM exercise_sets WHERE workout_id = :w AND exercise_id = :e"),
        {"w": target.workout_id, "e": target.exercise_id},
    ).scalar() or 0
    session = object_session(target)
    pending = [
        o.set_number
        for o in (session.new if session is not None else ())
        if isinstance(o, models.ExerciseSet) and o is not target and o.set_number is not None
        and (o.workout_id, o.exercise_id) == (target.workout_id, target.exercise_id)
    ]
    return max([stored, *pending]) + 1


@event.listens_for(models.ExerciseSet, "before_insert")
def _complete_new_set(mapper, connection, target):
    """Safety net for every write path that still sets only the legacy pair (Calendar import,
    health sync): give the row its ``set_number`` and the fields its legacy pair maps to, so no
    row waits for the next startup backfill. A row that already has a ``set_number`` is left as is."""
    if target.set_number is not None:
        return
    for name, number in legacy_fields(target.value, target.measurement).items():
        if getattr(target, name) is None:
            setattr(target, name, number)
    target.set_number = _next_set_number(connection, target)


def set_rows(payload, tracking_type: Optional[str]) -> list[dict]:
    """Rows to store for one set of a request, without ``workout_id`` and ``set_number``.

    A legacy ``value`` + ``measurement`` payload keeps its old meaning (a range like ``"45-50"``
    is one row per piece, the unit is normalised when recognised and not checked against the
    tracking type, so existing clients keep working). A payload with the set-model fields is
    validated against ``tracking_type`` (``None`` counts as ``weight_reps``) and its legacy pair
    is written too. Raises ``ValueError`` when the payload is not valid for the exercise.
    """
    base = {"exercise_id": payload.exercise_id, "is_completed": payload.is_completed}
    if payload.value is not None:
        unit = canonical_unit(payload.measurement) or payload.measurement
        return [
            {**base, "value": piece, "measurement": unit, **{k: None for k in FIELDS}, **legacy_fields(piece, unit)}
            for piece in expand_set_value(payload.value)
        ]
    kind = tracking_type or "weight_reps"
    fields = {name: getattr(payload, name) for name in FIELDS}
    validate_fields(kind, fields)
    value, measurement = legacy_pair(kind, **fields)
    return [{**base, "value": value, "measurement": measurement, **fields}]
