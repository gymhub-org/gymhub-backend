"""Import Google Calendar events into workouts (the use case behind ``GET /workouts/sync-all``).

Public interface of the package, built like ``app/health`` and ``app/catalog``: the router fetches the
events and owns HTTP and Google; this package decides what an event means. Nothing outside imports its
submodules. Behavior-preserving extraction of the old route body: the legacy Calendar formats are
unchanged and still parsed by ``calendar_utils``.
"""
from .event import EventOutcome, import_event

__all__ = ["EventOutcome", "import_event"]
