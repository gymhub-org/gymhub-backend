"""Turn the set lines parsed from one Calendar event into set rows (catalog + notation rules)."""
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from .. import catalog, models, set_notation
from ..set_values import normalize_set_value_piece
from ..log_safety import describe_error

logger = logging.getLogger(__name__)


@dataclass
class ResolvedSets:
    """``rows`` ready for ``ExerciseSet(workout_id=..., **row)``; ``skipped`` are the lines that were not understood."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _skip(result: ResolvedSets, line: str) -> None:
    if line not in result.skipped:  # a line yields one entry per value
        result.skipped.append(line)


def resolve_set_rows(
    db: Session, parsed_sets: list[dict], locale: str, muscle_map: dict[str, models.Muscle]
) -> ResolvedSets:
    """Resolve every parsed line to an exercise and its set rows.

    A sync never creates a muscle, whoever runs it. An unknown exercise name goes to the shared pending
    exercise of that text. A line that cannot be resolved or interpreted is listed in ``skipped``.
    """
    result = ResolvedSets()
    for ps in parsed_sets:
        muscle_obj = muscle_map.get(ps["muscle_name"].lower() if ps.get("muscle_name") else "")
        candidate_ids = {
            muscle_map[n.lower()].id
            for n in ps.get("muscle_candidates") or []
            if n.lower() in muscle_map
        }
        if not muscle_obj and not candidate_ids:
            _skip(result, ps.get("line") or ps["exercise_name"])
            continue

        resolution = catalog.resolve_exercise(
            db, ps["exercise_name"], locale=locale, muscle_id=muscle_obj.id if muscle_obj else None
        )
        if resolution.status == catalog.AMBIGUOUS and candidate_ids:
            # The line's muscle is ambiguous in the catalog: its exercise may still be one.
            within = [e for e in resolution.candidates if e.muscle_id in candidate_ids]
            if len(within) == 1:
                resolution = catalog.Resolution(catalog.MATCHED, within[0], tuple(within))
        if resolution.status == catalog.UNKNOWN and muscle_obj is None:
            logger.warning(
                "Sync: unknown exercise and ambiguous muscle (%s), skipping the line",
                ", ".join(ps["muscle_candidates"]),
            )
            _skip(result, ps.get("line") or ps["exercise_name"])
            continue
        if resolution.status == catalog.AMBIGUOUS:
            logger.warning(
                "Sync: an exercise name matches %s exercises, skipping the line",
                len(resolution.candidates),
            )
            _skip(result, ps.get("line") or ps["exercise_name"])
            continue
        exercise_obj = resolution.match
        if not exercise_obj:
            # Unknown name: never an active exercise. The sets go to the shared pending
            # exercise of that text, so none is lost and root can approve or merge it.
            exercise_obj = catalog.get_or_create_pending(db, ps["exercise_name"], muscle_obj.id)
            logger.info("Sync: exercise %s is pending under muscle %s", exercise_obj.id, muscle_obj.id)

        if ps.get("tokens"):
            # New notation: the exercise is known now, so its tracking type gives the tokens
            # their meaning. A token that does not fit counts as an unrecognised line.
            try:
                interpreted = set_notation.interpret(ps["tokens"], exercise_obj.tracking_type)
            except ValueError as err:
                logger.warning(
                    "Calendar sync: a token does not fit exercise %s (%s), skipping the line: %s",
                    exercise_obj.id,
                    exercise_obj.tracking_type,
                    describe_error(err),
                )
                _skip(result, ps.get("line") or ps["exercise_name"])
                continue
            result.rows.extend(
                {
                    "exercise_id": exercise_obj.id,
                    "is_completed": ps.get("is_completed", False),
                    **row,
                }
                for row in interpreted
            )
            continue

        # Calendar import stays tolerant: a value that is not a valid number does not
        # fail the sync, it counts as an unrecognised line (stored sets are kept).
        single_value = normalize_set_value_piece(ps["value"])
        if single_value is None:
            logger.warning(
                "Calendar sync: ignoring non-numeric value for exercise %s",
                exercise_obj.id,
            )
            _skip(result, ps.get("line") or ps["exercise_name"])
            continue
        result.rows.append(
            {
                "exercise_id": exercise_obj.id,
                "value": single_value,
                "measurement": ps["measurement"],
                "is_completed": ps.get("is_completed", False),
            }
        )
    return result
