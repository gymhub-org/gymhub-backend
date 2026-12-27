"""Rewrite the Calendar events GymHub manages into the standard description.

Four operations over a Calendar ``service`` (the Google v3 resource, or a fake in tests):

* ``backup``  - save id, etag, updated, summary and description of every managed event. Read only.
* ``dry_run`` - build the standard text of each event from the database and verify it: parsing the
  new text through the sync parser must give exactly the stored sets of that workout. Read only.
* ``apply``   - refuses unless a dry run with no blockers exists and a backup newer than it. Writes
  the description of the changed events in batches, guarded by the etag taken in the backup, and
  re-reads and re-verifies every event it wrote; it stops at the first failure.
* ``restore`` - put back the exact old summary and description from a backup file.

Every operation writes a timestamped JSON file in the given directory (``backup`` and ``dry_run``
their artifact, ``apply`` its report). A managed event is one whose id is a stored workout's
``google_event_id`` or whose description carries the ``[GymHub]`` tag.
"""
import json
import logging
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session, joinedload

from .. import clock
from .. import calendar_utils, catalog, models, set_notation
from ..set_values import normalize_set_value_piece
from .google_calendar import CalendarWrite, build_workout_description, update_google_calendar_event

logger = logging.getLogger(__name__)

BACKUP_PREFIX, DRYRUN_PREFIX, APPLY_PREFIX = "calendar-backup-", "calendar-dryrun-", "calendar-apply-"
_ZERO = ("0", "0.0")


class RewriteRefused(Exception):
    """A safety gate said no; nothing was written."""


def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%S%f")


def _write(directory: Path, prefix: str, now: datetime, payload: dict) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{prefix}{_stamp(now)}.json"
    path.write_text(json.dumps({"created_at": now.isoformat(), **payload}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _latest(directory: Path, prefix: str) -> Optional[dict]:
    found = []
    for path in Path(directory).glob(f"{prefix}*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        found.append((data["created_at"], path, data))
    if not found:
        return None
    _, path, data = max(found, key=lambda item: item[0])
    data["_path"] = str(path)
    return data


# ---- reading the calendar and the database ----------------------------------------------------------

def _list_events(service, calendar_id: str) -> List[dict]:
    events, token = [], None
    while True:
        page = service.events().list(calendarId=calendar_id, pageToken=token, maxResults=250).execute()
        events += [e for e in page.get("items", []) if e.get("status") != "cancelled"]
        token = page.get("nextPageToken")
        if not token:
            return events


def _workouts_by_event(db: Session, user: models.User) -> Dict[str, models.Workout]:
    rows = db.query(models.Workout).filter(models.Workout.user_id == user.id, models.Workout.google_event_id.isnot(None))
    return {w.google_event_id: w for w in rows}


def _managed(events: List[dict], workouts: Dict[str, models.Workout]) -> List[dict]:
    return [e for e in events if e["id"] in workouts or "[gymhub]" in (e.get("description") or "").lower()]


def _locale(user: models.User) -> str:
    return catalog.resolve_locale(user_locale=user.locale)


def _canon(value: Any) -> Any:
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


def _key(exercise_id, value, unit, reps, weight_kg, distance_m) -> tuple:
    """What a set is, as far as a Calendar line can say it. ``reps`` and ``distance`` count only
    where the legacy value/unit pair cannot carry them (weighted reps, a cardio distance)."""
    return (
        exercise_id, _canon(value), (unit or "").lower(),
        reps if (weight_kg is not None and reps is not None) else None,
        distance_m,
    )


def _stored_keys(workout: models.Workout) -> Tuple[Counter, int]:
    keys, placeholders = Counter(), 0
    for s in workout.exercise_sets:
        if str(s.value) in _ZERO and not s.distance_m:
            placeholders += 1  # a 0 kg set prints no value: the Calendar cannot hold it
            continue
        keys[_key(s.exercise_id, s.value, s.measurement, s.reps, s.weight_kg, s.distance_m)] += 1
    return keys, placeholders


def read_back(db: Session, description: str, title: str, locale: str) -> Tuple[Counter, List[str]]:
    """Parse ``description`` the way ``POST /workouts/sync-all`` does (without creating anything).

    Returns the multiset of set keys and the lines the sync would skip.
    """
    read = calendar_utils.parse_calendar_description(description, db, title=title)
    parsed = read["sets"]
    muscle_map = {m.name.lower(): m for m in db.query(models.Muscle)}
    keys, problems = Counter(), [f"unread line {line!r}" for line in read["unread"]]
    for ps in parsed:
        muscle = muscle_map.get((ps.get("muscle_name") or "").lower())
        candidates = {muscle_map[n.lower()].id for n in ps.get("muscle_candidates") or [] if n.lower() in muscle_map}
        if muscle is None and not candidates:
            problems.append(f"unknown muscle for {ps['exercise_name']!r}")
            continue
        resolution = catalog.resolve_exercise(db, ps["exercise_name"], locale=locale, muscle_id=muscle.id if muscle else None)
        if resolution.status == catalog.AMBIGUOUS and candidates:
            within = [e for e in resolution.candidates if e.muscle_id in candidates]
            if len(within) == 1:
                resolution = catalog.Resolution(catalog.MATCHED, within[0], tuple(within))
        if resolution.status != catalog.MATCHED:
            problems.append(f"{resolution.status} exercise {ps['exercise_name']!r}")
            continue
        exercise = resolution.match
        if ps.get("tokens"):
            try:
                rows = set_notation.interpret(ps["tokens"], exercise.tracking_type)
            except ValueError as err:
                problems.append(f"{ps['exercise_name']!r}: {err}")
                continue
            for row in rows:
                keys[_key(exercise.id, row["value"], row["measurement"], row.get("reps"), row.get("weight_kg"), row.get("distance_m"))] += 1
            continue
        value = normalize_set_value_piece(ps["value"])
        if value is None:
            problems.append(f"non-numeric value {ps['value']!r} for {ps['exercise_name']!r}")
            continue
        keys[_key(exercise.id, value, ps["measurement"], None, None, None)] += 1
    return keys, problems


def _verify(db: Session, workout: models.Workout, description: str, locale: str) -> Tuple[List[dict], int]:
    """Blockers (empty = the text gives back exactly the stored sets) and the placeholder count."""
    stored, placeholders = _stored_keys(workout)
    got, problems = read_back(db, description, workout.title or "", locale)
    blockers = [{"kind": "unreadable_line", "detail": p} for p in problems]
    if got != stored:
        blockers.append({
            "kind": "sets_differ",
            "missing_after_parse": [list(map(str, k)) for k in (stored - got).elements()],
            "extra_after_parse": [list(map(str, k)) for k in (got - stored).elements()],
        })
    return blockers, placeholders


def _plan(db: Session, user: models.User, events: List[dict]) -> List[dict]:
    """One record per managed event: old text, standard text, changed flag and the verify result."""
    workouts = _workouts_by_event(db, user)
    locale = _locale(user)
    plan = []
    for event in _managed(events, workouts):
        old = event.get("description") or ""
        record: Dict[str, Any] = {"id": event["id"], "summary": event.get("summary"), "old": old, "new": None,
                                  "changed": False, "status": "no_workout", "blockers": [], "placeholder_sets": 0}
        workout = workouts.get(event["id"])
        if workout is not None:
            new = build_workout_description(db, workout, workout.health_data)
            blockers, placeholders = _verify(db, workout, new, locale)
            record.update(new=new, changed=new != old, blockers=blockers, placeholder_sets=placeholders,
                          status="blocker" if blockers else "ok")
        plan.append(record)
    return plan


# ---- operations ---------------------------------------------------------------------------------------

def backup(db: Session, service, user: models.User, calendar_id: str, directory, now: Optional[datetime] = None) -> Path:
    now = now or clock.utcnow()
    events = _managed(_list_events(service, calendar_id), _workouts_by_event(db, user))
    saved = [{k: e.get(k) for k in ("id", "etag", "updated", "summary", "description")} for e in events]
    return _write(directory, BACKUP_PREFIX, now, {"calendar_id": calendar_id, "user_id": user.id, "events": saved})


def dry_run(db: Session, service, user: models.User, calendar_id: str, directory, now: Optional[datetime] = None) -> dict:
    now = now or clock.utcnow()
    plan = _plan(db, user, _list_events(service, calendar_id))
    report = {
        "calendar_id": calendar_id, "user_id": user.id, "events": plan,
        "total": len(plan), "changed": sum(r["changed"] for r in plan),
        "blockers": sum(r["status"] == "blocker" for r in plan),
    }
    report["path"] = str(_write(directory, DRYRUN_PREFIX, now, report))
    return report


def _is_http(err: Exception, status: int) -> bool:
    return isinstance(err, HttpError) and getattr(err.resp, "status", None) == status


def apply(db: Session, service, user: models.User, calendar_id: str, directory, *, batch: int,
          now: Optional[datetime] = None) -> dict:
    """Write the standard description of up to ``batch`` changed events. See the module docstring."""
    now = now or clock.utcnow()
    dry = _latest(directory, DRYRUN_PREFIX)
    if dry is None:
        raise RewriteRefused("no dry run found: run --dry-run first")
    if dry["blockers"]:
        raise RewriteRefused(f"the dry run has {dry['blockers']} blocker(s): fix them and dry-run again")
    saved = _latest(directory, BACKUP_PREFIX)
    if saved is None:
        raise RewriteRefused("no backup found: run --backup first")
    if saved["created_at"] <= dry["created_at"]:
        raise RewriteRefused("the newest backup must be newer than the dry run: take a backup after the dry run")
    if batch < 1:
        raise RewriteRefused("--batch must be at least 1")

    # The database may have changed since the dry run: rebuild and re-verify before writing anything.
    backed_up = {e["id"]: e for e in saved["events"]}
    fresh = {r["id"]: r for r in _plan(db, user, [{"id": i, "description": e["description"], "summary": e["summary"]} for i, e in backed_up.items()])}
    stale = [i for i, r in fresh.items() if r["status"] == "blocker"]
    if stale:
        raise RewriteRefused(f"{len(stale)} event(s) no longer verify against the database: {', '.join(stale)}")

    workouts = _workouts_by_event(db, user)
    locale = _locale(user)
    report: Dict[str, Any] = {"calendar_id": calendar_id, "written": [], "skipped": [], "already_done": [],
                              "unchanged": [], "remaining": [], "failed": None}
    for event_id, record in fresh.items():
        if record["status"] != "ok":
            continue
        if not record["changed"]:
            report["unchanged"].append(event_id)
            continue
        if len(report["written"]) >= batch:
            report["remaining"].append(event_id)
            continue
        new = record["new"]
        try:
            current = service.events().get(calendarId=calendar_id, eventId=event_id).execute()
        except Exception as err:  # noqa: BLE001 - a read failure stops the run, whatever it is
            if _is_http(err, 404):
                report["skipped"].append({"id": event_id, "reason": "missing_in_calendar"})
                continue
            report["failed"] = {"id": event_id, "reason": f"read failed: {err}"}
            break
        if (current.get("description") or "") == new:
            report["already_done"].append(event_id)
            continue
        if current.get("etag") != backed_up[event_id]["etag"]:
            report["skipped"].append({"id": event_id, "reason": "etag_conflict"})
            continue
        try:
            request = service.events().patch(calendarId=calendar_id, eventId=event_id, body={"description": new})
            request.headers["If-Match"] = backed_up[event_id]["etag"]
            request.execute()
        except Exception as err:  # noqa: BLE001
            if _is_http(err, 412):
                report["skipped"].append({"id": event_id, "reason": "etag_conflict"})
                continue
            report["failed"] = {"id": event_id, "reason": f"write failed: {err}"}
            break
        try:
            after = service.events().get(calendarId=calendar_id, eventId=event_id).execute()
            blockers, _ = _verify(db, workouts[event_id], after.get("description") or "", locale)
        except Exception as err:  # noqa: BLE001
            report["failed"] = {"id": event_id, "reason": f"verify failed: re-read error {err}"}
            break
        if (after.get("description") or "") != new or blockers:
            report["failed"] = {"id": event_id, "reason": "verify failed: the event does not hold the expected text", "blockers": blockers}
            break
        report["written"].append(event_id)
    if report["failed"]:
        report["remaining"] += [i for i, r in fresh.items() if r["changed"] and i not in report["written"] and i != report["failed"]["id"] and i not in report["remaining"]]
    report["path"] = str(_write(directory, APPLY_PREFIX, now, report))
    return report


def restore(service, calendar_id: str, backup_file) -> dict:
    """Put back the exact old summary and description of every event in ``backup_file``."""
    data = json.loads(Path(backup_file).read_text(encoding="utf-8"))
    report: Dict[str, Any] = {"restored": [], "already_done": [], "skipped": [], "failed": None}
    for saved in data["events"]:
        event_id = saved["id"]
        try:
            current = service.events().get(calendarId=calendar_id, eventId=event_id).execute()
        except Exception as err:  # noqa: BLE001
            if _is_http(err, 404):
                report["skipped"].append({"id": event_id, "reason": "missing_in_calendar"})
                continue
            report["failed"] = {"id": event_id, "reason": f"read failed: {err}"}
            break
        if (current.get("summary"), current.get("description") or "") == (saved["summary"], saved["description"] or ""):
            report["already_done"].append(event_id)
            continue
        try:
            service.events().patch(
                calendarId=calendar_id, eventId=event_id,
                body={"summary": saved["summary"], "description": saved["description"] or ""},
            ).execute()
        except Exception as err:  # noqa: BLE001
            report["failed"] = {"id": event_id, "reason": f"write failed: {err}"}
            break
        report["restored"].append(event_id)
    return report


def reformat_events(
    db: Session, user_tokens: models.UserTokens, user_id: str, limit: Optional[int] = None
) -> Tuple[List[str], List[str]]:
    """Rewrite the events of the user's latest workouts; never commits.

    Returns the labels of the updated and of the failed workouts.
    """
    query = (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.health_data),
        )
        .filter(models.Workout.user_id == user_id)
        .filter(models.Workout.google_event_id.isnot(None))
        .order_by(models.Workout.start_time.desc())
    )
    if limit is not None:
        query = query.limit(limit)

    updated, failed = [], []
    for workout in query.all():
        written = update_google_calendar_event(db, user_tokens, workout, workout.health_data)
        label = workout.title or str(workout.start_time.date())
        (updated if written == CalendarWrite.WRITTEN else failed).append(label)
    return updated, failed
