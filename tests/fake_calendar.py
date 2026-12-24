"""An in-memory stand-in for the Google Calendar v3 service: only what the rewrite tool calls.

Never touches the network. Events carry an ``etag`` that changes on every write, like the real
API; ``patch`` honours ``If-Match`` the way Google does (412 on a stale etag).
"""
import copy
from unittest.mock import Mock

from googleapiclient.errors import HttpError


def http_error(status):
    return HttpError(Mock(status=status, reason="fake"), b"{}")


class _Request:
    def __init__(self, action):
        self._action = action
        self.headers = {}

    def execute(self):
        return self._action(self.headers)


class _Events:
    def __init__(self, calendar):
        self.calendar = calendar

    def list(self, calendarId, pageToken=None, maxResults=250, **_):
        def run(_headers):
            ids = sorted(self.calendar.store)
            start = int(pageToken or 0)
            page = ids[start:start + maxResults]
            result = {"items": [copy.deepcopy(self.calendar.store[i]) for i in page]}
            if start + maxResults < len(ids):
                result["nextPageToken"] = str(start + maxResults)
            return result
        return _Request(run)

    def get(self, calendarId, eventId):
        def run(_headers):
            if eventId not in self.calendar.store:
                raise http_error(404)
            return copy.deepcopy(self.calendar.store[eventId])
        return _Request(run)

    def patch(self, calendarId, eventId, body):
        def run(headers):
            self.calendar.patch_calls.append((eventId, copy.deepcopy(body), dict(headers)))
            if eventId in self.calendar.fail_on:
                raise http_error(500)
            event = self.calendar.store.get(eventId)
            if event is None:
                raise http_error(404)
            if "If-Match" in headers and headers["If-Match"] != event["etag"]:
                raise http_error(412)
            event.update(body)
            self.calendar.version += 1
            event["etag"] = f'"v{self.calendar.version}"'
            event["updated"] = f"2026-12-24T10:00:{self.calendar.version:02d}Z"
            if eventId in self.calendar.corrupt_after_patch:
                event["description"] = event["description"] + "\nGARBAGE"
            return copy.deepcopy(event)
        return _Request(run)


class FakeCalendar:
    def __init__(self, events=()):
        self.store = {}
        self.version = 0
        self.patch_calls = []
        self.fail_on = set()
        self.corrupt_after_patch = set()
        for event in events:
            self.add(**event)

    def add(self, id, summary, description, **extra):
        self.version += 1
        self.store[id] = {
            "id": id, "etag": f'"v{self.version}"', "updated": f"2026-01-01T00:00:{self.version:02d}Z",
            "summary": summary, "description": description, "status": "confirmed",
            "start": {"dateTime": "2026-06-02T10:00:00Z"}, "end": {"dateTime": "2026-06-02T11:00:00Z"}, **extra,
        }

    def touch(self, event_id, **changes):
        """An edit made in Google Calendar by the user: new etag, as the real API."""
        self.version += 1
        self.store[event_id].update(changes)
        self.store[event_id]["etag"] = f'"v{self.version}"'

    def events(self):
        return _Events(self)
