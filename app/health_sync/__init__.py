"""Use cases of the health sync, extracted from ``routers/workout_health_sync.py``.

Public interface: ``run_bulk_sync`` and its result/failure types. Routers keep HTTP, correlation ids
and request logging; this package decides how workouts and health activities are matched.
"""
from .bulk import BulkSyncFailure, BulkSyncResult, resolve_has_gps, run_bulk_sync
from .create_missing import CreateMissingFailure, create_missing_workouts
from .pending import (
    activity_matches_any_workout,
    collect_pending_health_activities,
    is_gym_activity,
    resolve_activity_name,
    should_skip_activity,
)

__all__ = [
    "BulkSyncFailure",
    "BulkSyncResult",
    "CreateMissingFailure",
    "activity_matches_any_workout",
    "collect_pending_health_activities",
    "create_missing_workouts",
    "is_gym_activity",
    "resolve_activity_name",
    "resolve_has_gps",
    "run_bulk_sync",
    "should_skip_activity",
]
