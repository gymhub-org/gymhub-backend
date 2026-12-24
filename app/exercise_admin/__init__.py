"""Catalog administration use cases (refactor pass 2), extracted from ``routers/exercises.py``.

Public interface: ``list_unique_exercises``, ``list_pending``, ``delete_unused_exercises``, ``reset_all``
and ``standardize``. The router keeps HTTP, root checks and the Calendar re-sync of merged workouts.
"""
from .service import delete_unused_exercises, list_pending, list_unique_exercises, reset_all, standardize

__all__ = ["delete_unused_exercises", "list_pending", "list_unique_exercises", "reset_all", "standardize"]
