"""Training metrics computed from set rows.

Units are never mixed: weighted volume is kilograms, time is seconds and bodyweight
work is a repetition count. Sets of a muscle are the one metric common to all of
them: every completed row is one set.
"""
from dataclasses import dataclass
from typing import Hashable, Iterable, Optional, Tuple

_LEGACY_SETS_PER_EXERCISE = 4

# Tracking type -> (SetRow column, unit) charted for the exercise.
_METRICS = {
    "weight_reps": ("weight_kg", "kg"),
    "weight_duration": ("weight_kg", "kg"),
    "reps": ("reps", "reps"),
    "duration": ("duration_s", "s"),
    "cardio": ("duration_s", "s"),
}


@dataclass(frozen=True)
class SetRow:
    """The fields of one stored set that the metrics read."""

    group: Hashable
    is_completed: bool
    reps: Optional[int]
    weight_kg: Optional[float]
    duration_s: Optional[float]
    cardio_muscle: bool = False


@dataclass(frozen=True)
class Totals:
    """Metrics of a group of sets, one figure per unit."""

    legacy_kg: float
    load_kg: float
    time_s: float
    reps: int
    sets: int

    @property
    def volume_kg(self) -> float:
        return self.legacy_kg + self.load_kg


def classify(row: SetRow) -> Optional[str]:
    """Return which metric a row feeds: load, legacy, time, reps, or None."""
    if row.reps is not None and row.weight_kg is not None:
        return "load"
    if row.duration_s is not None:
        return "time"
    if row.reps is not None:
        return "reps"
    if row.weight_kg is not None:
        return "legacy"
    return None


def legacy_volume(groups: Iterable[list]) -> float:
    """Volume of legacy sets (a weight but no repetitions), the only place that estimates it.

    For each (workout, exercise) group of weights: its mean times four series, the historical figure.
    """
    return sum(sum(weights) / len(weights) * _LEGACY_SETS_PER_EXERCISE for weights in groups)


def totals(rows: Iterable[SetRow]) -> Totals:
    """Aggregate rows into per-unit figures."""
    legacy_groups: dict = {}
    load = time_s = 0.0
    reps = sets = 0
    for row in rows:
        kind = classify(row)
        if kind == "legacy" and row.weight_kg > 0:
            legacy_groups.setdefault(row.group, []).append(row.weight_kg)
        if row.is_completed:
            if kind == "load":
                load += row.reps * row.weight_kg
            elif kind == "time":
                time_s += row.duration_s
            elif kind == "reps":
                reps += row.reps
            if not row.cardio_muscle:
                sets += 1
    legacy = legacy_volume(legacy_groups.values())
    return Totals(legacy_kg=legacy, load_kg=load, time_s=time_s, reps=reps, sets=sets)


def metric_for(tracking_type: Optional[str]) -> Tuple[str, str]:
    """Return the (column, unit) an exercise's value series is charted in."""
    return _METRICS.get(tracking_type or "", _METRICS["weight_reps"])
