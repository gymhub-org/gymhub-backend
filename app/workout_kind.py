"""What a stored workout is, as clients render it: ``planned``, ``strength`` or ``cardio``."""
from datetime import datetime, timezone
from typing import Iterable, Literal, Optional

from .clock import utcnow

WorkoutKind = Literal["planned", "strength", "cardio"]

# Activity-name fragments that do not make a session cardio. "Unknown" is what a weights
# workout is stored with; providers also send names such as "Strength Training".
_NOT_CARDIO_ACTIVITY = ("unknown", "weight", "strength", "walk")


def classify_workout(
    start_time: datetime, tracking_types: Iterable[Optional[str]], activity_name: Optional[str]
) -> WorkoutKind:
    """Classify from the start time, then the logged sets and, without sets, the activity name.

    ``tracking_types`` holds one entry per set. A naive ``start_time`` is UTC.
    """
    if start_time.tzinfo is not None:
        start_time = start_time.astimezone(timezone.utc).replace(tzinfo=None)
    if start_time > utcnow():
        return "planned"
    types = list(tracking_types)
    if types:
        return "cardio" if all(t == "cardio" for t in types) else "strength"
    name = (activity_name or "").lower()
    if name and not any(fragment in name for fragment in _NOT_CARDIO_ACTIVITY):
        return "cardio"
    return "strength"
