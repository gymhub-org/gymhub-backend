"""Match past workouts with health provider activities (the use case behind ``POST /workouts/sync-health-bulk``).

The router owns HTTP, the correlation id, structured logging of the request and the error mapping;
this module owns the work: find the activities, persist the matches, push the Calendar descriptions
and repair stale matches. It commits as the old route did and never talks HTTP.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy.orm import Session, joinedload

from .. import clock
from .. import models, schemas
from ..health import (
    HealthActivity,
    HealthProcessingError,
    HealthProvider,
    HealthProviderError,
    HealthRateLimitedError,
)
from ..health.storage import store_activity
from ..health.workouts import is_weights_workout

logger = logging.getLogger(__name__)

CalendarPush = Callable[[Session, models.UserTokens, models.Workout, models.HealthData], object]


class BulkSyncFailure(Exception):
    """The sync failed in a stage the route reports as an error; the session was rolled back."""

    def __init__(self, code: str, exception_type: str):
        super().__init__(code)
        self.code = code  # HEALTH_MATCHING_FAILED | HEALTH_PERSISTENCE_FAILED
        self.exception_type = exception_type


@dataclass
class BulkSyncResult:
    synced: int
    not_found: int
    total: int
    failed: int
    outcome: schemas.SyncOutcome
    issues: list[schemas.SyncIssue] = field(default_factory=list)
    message: str = ""


def resolve_has_gps(provider: HealthProvider, activity: HealthActivity) -> bool:
    """GPS flag of an activity, probing the provider when its listing cannot tell."""
    if activity.has_gps or provider.reports_gps_in_listing:
        return activity.has_gps
    return provider.has_gps(activity.external_id)


def _unsynced_workouts(db: Session, user_id: str, cutoff: datetime) -> list[models.Workout]:
    synced_with_logid = db.query(models.HealthData.workout_id).filter(
        models.HealthData.fitbit_log_id.isnot(None),
        models.HealthData.fitbit_log_id != "",
    )
    return (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.fitbit_data),
        )
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time < clock.utcnow(),
            models.Workout.start_time >= cutoff,
            ~models.Workout.id.in_(synced_with_logid),
        )
        .order_by(models.Workout.start_time.desc())
        .all()
    )


class _BulkRun:
    """State of one run: the provider, the lazily loaded activity listing and how the run was cut short."""

    def __init__(self, db, user_id, user_tokens, provider, cutoff, correlation_id, push_calendar):
        self.db = db
        self.user_id = user_id
        self.user_tokens = user_tokens
        self.provider = provider
        self.cutoff = cutoff
        self.correlation_id = correlation_id
        self.push_calendar = push_calendar
        self.not_found = 0
        self.failed = 0
        self.prepared: list[tuple] = []
        self.interrupted_by_rate_limit = False
        self.fatal_failure: Optional[HealthProviderError] = None
        self.rate_limit_code = "GOOGLE_HEALTH_RATE_LIMITED"
        self._activity_catalog: Optional[list] = None

    @property
    def stopped(self) -> bool:
        return bool(self.fatal_failure or self.interrupted_by_rate_limit)

    def activity_catalog(self) -> list:
        if self._activity_catalog is None:
            self._activity_catalog = self.provider.list_activities(
                strict=True, correlation_id=self.correlation_id, after=self.cutoff
            )
        return self._activity_catalog

    def find(self, workout: models.Workout) -> Optional[HealthActivity]:
        return self.provider.find_activity(
            workout.start_time,
            workout.end_time,
            required_activity_name="weights" if is_weights_workout(workout) else None,
            strict=True,
            correlation_id=self.correlation_id,
            activities=self.activity_catalog(),
        )

    # -- stage 1: match ---------------------------------------------------------------------------
    def match(self, workouts: list[models.Workout]) -> None:
        db = self.db
        existing_log_ids = {
            row[0]
            for row in db.query(models.HealthData.fitbit_log_id)
            .join(models.Workout, models.HealthData.workout_id == models.Workout.id)
            .filter(models.Workout.user_id == self.user_id)
            .all()
            if row[0]
        }
        for workout in workouts:
            if self.stopped:
                break
            try:
                activity = self.find(workout)
                if not activity:
                    self.not_found += 1
                    # Stale placeholder restored from calendar description — don't
                    # keep showing "Walk" for a weights workout when no Weights
                    # activity was found.
                    if (
                        workout.fitbit_data
                        and not workout.fitbit_data.fitbit_log_id
                        and workout.fitbit_data.activity_name
                        and workout.fitbit_data.activity_name.lower() == "walk"
                    ):
                        logger.info(
                            "Bulk sync: reset stale 'Walk' to 'Unknown' for workout %s (%s)",
                            workout.id,
                            workout.title,
                        )
                        workout.fitbit_data.activity_name = "Unknown"
                    continue

                log_id = activity.external_id or None
                if log_id and log_id in existing_log_ids:
                    self.not_found += 1
                    continue
                has_gps = resolve_has_gps(self.provider, activity)
                self.prepared.append((workout, activity, activity.zone_minutes, log_id, has_gps))
                if log_id:
                    existing_log_ids.add(log_id)
            except HealthProviderError as failure:
                if isinstance(failure, HealthProcessingError):
                    self.failed += 1
                    continue
                if isinstance(failure, HealthRateLimitedError):
                    self.interrupted_by_rate_limit = True
                    self.rate_limit_code = failure.code
                else:
                    self.fatal_failure = failure
                logger.warning(
                    "health provider error after %d prepared — stopping: stage=%s code=%s",
                    len(self.prepared),
                    failure.stage,
                    failure.code,
                )
                break
            except Exception as error:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
                db.rollback()
                raise BulkSyncFailure("HEALTH_MATCHING_FAILED", type(error).__name__) from None

    # -- stage 2: persist -------------------------------------------------------------------------
    def persist(self) -> None:
        db = self.db
        try:
            for workout, activity, _azm, log_id, has_gps in self.prepared:
                health_data = workout.fitbit_data
                if health_data is None:
                    health_data = models.HealthData(workout_id=workout.id)
                    db.add(health_data)
                    workout.fitbit_data = health_data
                store_activity(health_data, activity, self.provider.name, log_id)
                health_data.activity_name = activity.name or "Unknown"
                health_data.has_gps = has_gps
                logger.info(
                    "Bulk sync: matched workout %s (%s) → activity=%s log_id=%s",
                    workout.id,
                    workout.title,
                    health_data.activity_name,
                    log_id,
                )
            db.flush()
            db.commit()
        except Exception as error:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
            db.rollback()
            raise BulkSyncFailure("HEALTH_PERSISTENCE_FAILED", type(error).__name__) from None

    # -- stage 3: Calendar ------------------------------------------------------------------------
    def push_matched_to_calendar(self) -> int:
        """Push the updated description of every matched workout; returns how many succeeded."""
        updated = 0
        if self.prepared and self.user_tokens and self.user_tokens.selected_calendar_id:
            for workout, *_rest in self.prepared:
                try:
                    self.push_calendar(self.db, self.user_tokens, workout, workout.fitbit_data)
                    updated += 1
                except Exception as cal_err:  # deliberate: best effort: an external failure is logged and must not fail the request
                    logger.warning(
                        "Calendar update failed for workout %s (%s): %s",
                        workout.id,
                        workout.title,
                        cal_err,
                    )
            self.db.commit()
        return updated

    def retroactive_calendar_fix(self, exclude_ids: set) -> None:
        """One-time fix of stale ``Walk`` descriptions of Weights workouts matched in earlier runs."""
        db = self.db
        if not (self.user_tokens and self.user_tokens.selected_calendar_id):
            return
        query = (
            db.query(models.Workout)
            .options(joinedload(models.Workout.fitbit_data))
            .filter(
                models.Workout.user_id == self.user_id,
                models.Workout.google_event_id.isnot(None),
                models.HealthData.fitbit_log_id.isnot(None),
                models.HealthData.fitbit_log_id != "",
                # Only Weights workouts were affected by the "Walk" bug
                models.HealthData.activity_name == "Weights",
                models.HealthData.calendar_fix_applied.is_(False),  # one-time guard
            )
            .join(models.HealthData, models.HealthData.workout_id == models.Workout.id)
        )
        if exclude_ids:
            query = query.filter(models.Workout.id.notin_(exclude_ids))
        fixed = 0
        for rw in query.all():
            try:
                self.push_calendar(db, self.user_tokens, rw, rw.fitbit_data)
                rw.fitbit_data.calendar_fix_applied = True
                fixed += 1
            except Exception as cal_err:  # deliberate: best effort: an external failure is logged and must not fail the request
                logger.warning(
                    "Retroactive Calendar fix failed for workout %s (%s): %s",
                    rw.id,
                    rw.title,
                    cal_err,
                )
        if fixed:
            db.commit()
            logger.info("Retroactive Calendar fix: corrected %d workout(s)", fixed)

    # -- stage 4: re-match stale entries ----------------------------------------------------------
    def rematch_stale(self, exclude_ids: set) -> int:
        """Re-fetch the right activity for matches stored as ``Walk``/``Weights`` with ~no calories."""
        db = self.db
        query = (
            db.query(models.Workout)
            .options(joinedload(models.Workout.fitbit_data))
            .filter(
                models.Workout.user_id == self.user_id,
                models.HealthData.fitbit_log_id.isnot(None),
                models.HealthData.fitbit_log_id != "",
                models.HealthData.activity_name.in_(["Walk", "Weights"]),
                models.HealthData.calories < 10,  # skip already-correct entries
                models.Workout.start_time >= self.cutoff,
            )
            .join(models.HealthData, models.HealthData.workout_id == models.Workout.id)
            .order_by(models.Workout.start_time.desc())
        )
        if exclude_ids:
            query = query.filter(models.Workout.id.notin_(exclude_ids))

        repaired: list[models.Workout] = []
        rematch_interrupted = False
        for sc in query.all():
            if rematch_interrupted or self.stopped:
                break
            try:
                correct_activity = self.find(sc)
                if not correct_activity:
                    continue
                correct_log_id = correct_activity.external_id or None
                if not correct_log_id or correct_log_id == sc.fitbit_data.fitbit_log_id:
                    continue

                # Different log_id — this workout was matched to the wrong
                # activity (e.g. Walk). Update with correct health provider data.
                store_activity(sc.fitbit_data, correct_activity, self.provider.name, correct_log_id)
                sc.fitbit_data.activity_name = "Weights"
                logger.info(
                    "Bulk sync: re-matched workout %s (%s) → new log_id=%s",
                    sc.id,
                    sc.title,
                    correct_log_id,
                )
                repaired.append(sc)
            except HealthProviderError as failure:
                if isinstance(failure, HealthRateLimitedError):
                    rematch_interrupted = True
                    break
                logger.warning(
                    "Re-match error for workout %s (%s): stage=%s code=%s",
                    sc.id,
                    sc.title,
                    failure.stage,
                    failure.code,
                )
                continue
            except Exception as error:  # deliberate: a failed re-match is logged and the next workout is tried
                logger.warning("Re-match exception for workout %s (%s): %s", sc.id, sc.title, error)
                continue

        if repaired:
            db.flush()
            for rw in repaired:
                try:
                    self.push_calendar(db, self.user_tokens, rw, rw.fitbit_data)
                except Exception as cal_err:  # deliberate: best effort: an external failure is logged and must not fail the request
                    logger.warning("Calendar update after re-match failed for workout %s: %s", rw.id, cal_err)
            db.commit()
            logger.info(
                "Bulk sync: re-matched %d workout(s) to correct health provider activity", len(repaired)
            )
        # A rate limit during the re-match cuts the whole run short, as one during the match does.
        if rematch_interrupted and not self.interrupted_by_rate_limit:
            self.interrupted_by_rate_limit = True
        return len(repaired)


def _summarize(run: _BulkRun, total: int, cal_updated: int, repaired: int) -> BulkSyncResult:
    prepared, not_found, failed = len(run.prepared), run.not_found, run.failed
    processed_total = prepared + not_found + failed
    was_interrupted = run.interrupted_by_rate_limit or processed_total < total

    issues: list[schemas.SyncIssue] = []
    if was_interrupted:
        outcome = schemas.SyncOutcome.PARTIAL
        if run.interrupted_by_rate_limit:
            issues.append(
                schemas.SyncIssue(
                    stage=schemas.ServerSyncStage.HEALTH_API, code=run.rate_limit_code, retryable=True
                )
            )
        elif run.fatal_failure:
            issues.append(
                schemas.SyncIssue(
                    stage=schemas.ServerSyncStage.HEALTH_API,
                    code=run.fatal_failure.code,
                    retryable=run.fatal_failure.retryable,
                )
            )
    elif failed:
        outcome = schemas.SyncOutcome.PARTIAL
        issues.append(
            schemas.SyncIssue(
                stage=schemas.ServerSyncStage.PROCESSING,
                code="GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED",
                retryable=False,
                count=failed,
            )
        )
    elif prepared:
        outcome = schemas.SyncOutcome.SUCCESS
    else:
        outcome = schemas.SyncOutcome.NO_DATA

    remaining = max(0, total - processed_total)
    parts: list[str] = []
    if prepared > 0:
        parts.append(f"{prepared} emparejado(s)")
        if cal_updated > 0:
            parts.append(f"{cal_updated} actualizado(s) en Calendar")
    if repaired > 0:
        parts.append(f"{repaired} re-matcher(s) (nuevos datos)")
    if not_found > 0:
        parts.append(f"{not_found} sin match")
    if failed > 0:
        parts.append(f"{failed} con error")
    if remaining > 0:
        parts.append(f"{remaining} pendientes (rate limit)")
    message = (
        f"Sincronización de salud: {', '.join(parts)}." if parts else "Sincronización de salud completada."
    )
    return BulkSyncResult(
        synced=prepared, not_found=not_found, total=total, failed=failed, outcome=outcome, issues=issues, message=message
    )


def run_bulk_sync(
    db: Session,
    user_id: str,
    user_tokens: models.UserTokens,
    provider: HealthProvider,
    cutoff: datetime,
    correlation_id: str,
    push_calendar: CalendarPush,
) -> BulkSyncResult:
    """Run the bulk sync for ``user_id`` from ``cutoff`` on.

    Raises ``BulkSyncFailure`` (after a rollback) when matching or saving fails unexpectedly; provider
    failures and rate limits end the run early and show up as ``issues`` of a partial result.
    ``push_calendar(db, user_tokens, workout, health_data)`` rewrites the Calendar event description.
    """
    run = _BulkRun(db, user_id, user_tokens, provider, cutoff, correlation_id, push_calendar)
    workouts = _unsynced_workouts(db, user_id, cutoff)
    run.match(workouts)
    run.persist()
    # IDs processed in this run are excluded from the repair passes below.
    new_ids = {w.id for w, *_rest in run.prepared}
    cal_updated = run.push_matched_to_calendar()
    run.retroactive_calendar_fix(new_ids)
    repaired = run.rematch_stale(new_ids)
    return _summarize(run, len(workouts), cal_updated, repaired)
