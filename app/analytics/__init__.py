"""Analytics domain: the computations behind the analytics routes (refactor pass 1).

Public interface: ``build_summary`` (KPI summary), ``parse_exercise_value`` and ``iso_weeks_in_range``.
The router keeps HTTP, query parameters and the remaining chart endpoints.
"""
from .periods import iso_weeks_in_range
from .summary import build_summary, parse_exercise_value

__all__ = ["build_summary", "iso_weeks_in_range", "parse_exercise_value"]
