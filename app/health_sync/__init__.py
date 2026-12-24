"""Use cases of the health sync, extracted from ``routers/workout_health_sync.py``.

Public interface: ``run_bulk_sync`` and its result/failure types. Routers keep HTTP, correlation ids
and request logging; this package decides how workouts and health activities are matched.
"""
from .bulk import BulkSyncFailure, BulkSyncResult, resolve_has_gps, run_bulk_sync

__all__ = ["BulkSyncFailure", "BulkSyncResult", "resolve_has_gps", "run_bulk_sync"]
