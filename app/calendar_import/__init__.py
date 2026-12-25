"""Import Google Calendar events into workouts (the use case behind ``POST /workouts/sync-all``).

Public interface of the package, built like ``app/health`` and ``app/catalog``: ``app/calendar_sync`` owns the
Google credentials; this package reads the events (``fetch_events``), decides what an event means
(``import_event``) and prunes what Google confirms is gone (``prune_missing``). Nothing outside imports its
submodules. Behavior-preserving extraction of the old route body: the legacy Calendar formats are
unchanged and still parsed by ``calendar_utils``.
"""
from .event import EventOutcome, import_event
from .fetch import CalendarFetchError, FetchedEvents, fetch_events
from .prune import prune_missing

__all__ = ["CalendarFetchError", "EventOutcome", "FetchedEvents", "fetch_events", "import_event", "prune_missing"]
