"""The set model: tracking types and the legacy ``value`` / ``measurement`` pair (catalog spec 2.5).

One ``exercise_sets`` row is one set with separate ``reps``, ``weight_kg``, ``duration_s`` and
``distance_m`` fields. During the transition every new row also writes the old text pair, so that
reverting to the previous code keeps working; ``legacy_pair`` is the single place that decides it.
"""
from typing import Optional, Tuple

TRACKING_TYPES = ("weight_reps", "reps", "duration", "weight_duration", "cardio")

# What each tracking type needs, so a row can be rendered as the legacy pair.
_LEGACY_SOURCE = {
    "weight_reps": ("weight_kg",),
    "reps": ("reps",),
    "duration": ("duration_s",),
    "weight_duration": ("weight_kg",),
    "cardio": ("duration_s", "distance_m"),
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
    sources = _LEGACY_SOURCE.get(tracking_type)
    if sources is None:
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
