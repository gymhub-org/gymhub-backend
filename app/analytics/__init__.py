"""Analytics domain: the computations behind the analytics routes (refactor passes 1-2).

Public interface: ``build_summary`` (KPI summary), ``charts`` (one function per chart endpoint),
``parse_exercise_value`` and ``iso_weeks_in_range``. The router keeps HTTP and query parameters.
"""
from . import charts
from .periods import iso_weeks_in_range
from .summary import build_summary, parse_exercise_value

__all__ = ["charts", "build_summary", "iso_weeks_in_range", "parse_exercise_value"]
