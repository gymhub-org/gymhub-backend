import re
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from . import clock, catalog, i18n, models, set_notation
from .set_values import normalize_set_value_piece

# "Legs" is a group, not a catalog muscle: it expands to these four (by slug, in this order).
# The words naming it in each locale live in that locale's ``locale.json``.
_LEG_SLUGS = ("glutes", "hamstrings", "quadriceps", "calves")


# The first marker is the one written; the others are what older events carry.
_HEALTH_MARKERS = ("[Health]", "[Fitbit]", "[Fitbit Metrics]")
# First line of the events created for cardio activities; the Fitbit one is in past events.
_SYNCED_ACTIVITY_MARKERS = tuple(
    f"Actividad sincronizada automáticamente desde {name}" for name in ("Google Health", "Fitbit")
)


def _leg_group_words() -> frozenset:
    return frozenset(catalog.normalize(word) for word in i18n.leg_group_words())


def is_leg_group(text: str) -> bool:
    """Whether ``text`` is the name of the legs group in any supported language."""
    return catalog.normalize(text) in _leg_group_words()


def leg_muscles(db: Session) -> List[models.Muscle]:
    """The muscles the legs group expands to, in a fixed order."""
    found = {m.slug: m for m in db.query(models.Muscle).filter(models.Muscle.slug.in_(_LEG_SLUGS))}
    return [found[slug] for slug in _LEG_SLUGS if slug in found]


def resolve_muscles(db: Session, token: str) -> List[models.Muscle]:
    """Muscles a Calendar token stands for: the legs group, one catalog muscle, or none.

    A token that is unknown or ambiguous returns ``[]`` and its line is skipped.
    """
    if is_leg_group(token):
        return leg_muscles(db)
    resolution = catalog.resolve_muscle(db, token)
    return [resolution.match] if resolution.status == catalog.MATCHED else []


def ambiguous_muscles(db: Session, token: str) -> List[models.Muscle]:
    """The muscles a token could mean when the catalog cannot tell them apart, else ``[]``.

    Production data has such pairs (``gluteo`` and ``gluteos`` both answer to "gluteo"). A line
    with an ambiguous muscle must still be imported through its exercise, never dropped.
    """
    if is_leg_group(token):
        return []
    resolution = catalog.resolve_muscle(db, token)
    return list(resolution.candidates) if resolution.status == catalog.AMBIGUOUS else []


def muscles_from_title(db: Session, title: str) -> Optional[Set[str]]:
    """Return the stored names of the muscles referenced in *title*, or None if none found.

    None means no filtering should be applied (show all muscles in the event). Words are read in
    any language; the legs group expands to all leg muscles.
    """
    if not title:
        return None
    muscles: Set[str] = set()
    for word in catalog.normalize(title).split():
        muscles.update(m.name for m in resolve_muscles(db, word) + ambiguous_muscles(db, word))
    return muscles or None


def has_workout_format(db: Session, description: str) -> bool:
    """Whether an untagged event description looks like a workout: it has a `` - `` and names a muscle.

    Muscle words are read in any language (names and aliases of every locale, plus the legs
    group) anywhere in the text, and the stored muscle names still match as plain substrings, so
    nothing the previous Spanish-only filter accepted is rejected: hand-written events with the
    muscles in a title line and prose below keep being imported.
    """
    if " - " not in description:
        return False
    lowered = description.lower()
    if any(name.lower() in lowered for (name,) in db.query(models.Muscle.name)):
        return True
    known = catalog.muscle_vocabulary(db) | _leg_group_words()
    return any(word in known for word in catalog.normalize(description).split())


def _parse_line_weight(rest: str) -> Optional[Tuple[str, List[str], str]]:
    """
    Extract (exercise_name, values, unit) from the right side of a 'Muscle - <rest>' line.
    Returns None to signal the line must be dropped.
    """
    # 1. Remove approximate-weight marker
    rest = rest.replace("~", "")

    # 2. Strip PR annotation at end: " pr 75kg", " PR 80kg", …
    rest = re.sub(r"\s+pr\s+[\d\.\,\']+\s*[a-zA-Z]*\s*$", "", rest, flags=re.I).strip()

    # 3. Normalise "15kg-13kg" → "15-13kg"
    rest = re.sub(
        r"(\d[\d\.\,\']*)\s*kg\s*-\s*(\d[\d\.\,\']*)\s*kg",
        r"\1-\2kg", rest, flags=re.I,
    )

    # 4. Strip leading '+' from weights  ("+5kg" → "5kg")
    rest = re.sub(r"\+(\d)", r"\1", rest)

    # 5. Extract weight at end of string.
    #    Handles both space-separated ("pecho plano 50kg") and
    #    glued ("femoral30-25kg") variants.
    weight_match = re.search(
        r"(?:\s+|(?<=[a-zA-Z]))(\d[\d\-\.\,\']*)\s*([a-zA-Z]+)\s*$", rest
    )

    if weight_match:
        values_str = weight_match.group(1).rstrip("-")
        unit        = weight_match.group(2).strip() or "kg"
        exercise_name = rest[: weight_match.start()].strip().lower().rstrip("- ").strip()
    else:
        exercise_name = rest.strip().lower().rstrip("- ").strip()
        values_str    = "0"
        unit          = "kg"

    if not exercise_name:
        return None

    # 6. Drop set-count annotation lines (x4, x3, …) wherever they appear
    if re.search(r"\bx\d+\b", f"{exercise_name} {values_str}", re.I):
        return None

    # 7. Split range "50-55" and normalise Spanish decimal apostrophe  ' → .
    values = [
        normalize_set_value_piece(cleaned) or cleaned  # keep invalid text: the sync reports it
        for cleaned in (v.replace("'", ".").rstrip(".") for v in values_str.split("-") if v)
    ]
    if not values:
        values = ["0"]

    return exercise_name, values, unit


def _split_at_health_block(description: str) -> Tuple[str, Optional[str]]:
    """The text before the health block and the block itself (None without one)."""
    for marker in _HEALTH_MARKERS:
        if marker in description:
            parts = description.split(marker)
            return parts[0], parts[1]
    return description, None


def _parse_health_section(description: str) -> Optional[Dict]:
    """Parse the health block of a description string."""
    part = _split_at_health_block(description)[1]
    if part is None:
        return None
    try:
        data: Dict = {}

        for pattern, key, cast in [
            (r"Calorias:\s*(\d+)",      "calories",        int),
            (r"FC Media:\s*(\d+)",      "heart_rate_avg",  int),
            (r"Duracion:\s*(\d+)",      "duration_ms",     lambda x: int(x) * 60_000),
            (r"AZM Fat Burn:\s*(\d+)",  "azm_fat_burn",    int),
            (r"AZM Cardio:\s*(\d+)",    "azm_cardio",      int),
            (r"AZM Peak:\s*(\d+)",      "azm_peak",        int),
        ]:
            m = re.search(pattern, part, re.I)
            if m:
                data[key] = cast(m.group(1))

        act = re.search(r"Actividad:\s*([^\|\n]+)", part, re.I)
        if act:
            data["activity_name"] = act.group(1).strip()

        return data or None
    except Exception:  # deliberate: best-effort parse: anything unparsable counts as no data
        return None


# A weight ("50kg", and the mistyped "5o kg" or "50.) kg"), or a duration or distance ending the line.
_WEIGHT = re.compile(r"\d\S{0,3}\s*(?:kg|lbs?)\b", re.I)
_AMOUNT_AT_END = re.compile(r"\d[\d.,']*\s*(?:s|min|km)\s*$", re.I)


def _looks_like_a_set(rest: str) -> bool:
    """Whether a discarded line was meant as a set: free text ("Gym - bring towel") is not."""
    return bool(set_notation.tokenize(rest) or _WEIGHT.search(rest) or _AMOUNT_AT_END.search(rest))


# Completion marks of an exercise line, and the empty box of one still to do.
_DONE_MARKS = ("■", "✓", "✅")
PLANNED_MARK = "☐"


def _is_placeholder(s: "models.ExerciseSet") -> bool:
    """A set with nothing in it (0 kg, not done): what a reference line leaves behind when it is read."""
    return not (s.is_completed or s.reps or s.duration_s or s.distance_m) and s.value in _ZERO_VALUES


def real_sets(workout: "models.Workout") -> list:
    """The sets of the workout without the placeholders; all of them when there is nothing else."""
    return [s for s in workout.exercise_sets if not _is_placeholder(s)]


def is_upcoming_plan(workout: "models.Workout") -> bool:
    """Whether the workout has sets of its own and is for today or later (UTC)."""
    return bool(real_sets(workout)) and workout.start_time.date() >= clock.utcnow().date()


def parse_calendar_description(
    description: str,
    db: Session,
    title: str = "",
) -> Dict:
    """Parse a Google Calendar event description into exercise sets + Fitbit data.

    Muscle tokens are resolved through the catalog (any language, legs group included); each
    set carries the stored ``muscle_name``. Exercise names stay raw text: the caller resolves
    them with ``catalog.resolve_exercise`` so it can narrow by muscle and report ambiguity.
    ``unread`` are the lines that look like a set (see ``_looks_like_a_set``) but could not be read.
    """
    if not description:
        return {"sets": [], "health": None, "unread": []}

    # Auto-synced activity: save its health metrics only, no exercise sets
    if any(marker in description for marker in _SYNCED_ACTIVITY_MARKERS):
        return {"sets": [], "health": _parse_health_section(description), "unread": []}

    health_data = _parse_health_section(description)

    exercise_block = _split_at_health_block(description)[0]

    exercise_sets: List[Dict] = []
    unread: List[str] = []

    for line in exercise_block.split("\n"):
        line = line.strip()
        if not line:
            continue

        original = line
        is_completed = any(sym in line for sym in _DONE_MARKS)

        # Strip GymHub tag, bullets and completion symbols
        line = re.sub(r"^\[GymHub\]", "", line).strip()
        line = re.sub(rf"^[{''.join(_DONE_MARKS)}{PLANNED_MARK}•\-\*\s]+", "", line).strip()

        # Lines without "Muscle - Exercise" structure are always skipped
        if not line or " - " not in line:
            continue

        muscle_raw, _, rest = line.partition(" - ")
        muscles = resolve_muscles(db, muscle_raw)
        candidates = [] if muscles else ambiguous_muscles(db, muscle_raw)
        if not muscles and not candidates:
            # Unrecognised token (e.g. "Sentadilla", "Swim") → skip
            if _looks_like_a_set(rest):
                unread.append(original)
            continue

        # New notation (``40x10, 45x10``) is only tokenized here; the caller interprets the tokens
        # once the exercise and its tracking type are known. Everything else is a legacy line.
        notation = set_notation.tokenize(rest)
        if notation is not None:
            exercise_name, tokens = notation
            values, unit = [None], None
        else:
            result = _parse_line_weight(rest)
            # A weight left inside the name was not read: importing it would invent an exercise.
            if result is None or _WEIGHT.search(result[0]):
                if _looks_like_a_set(rest):
                    unread.append(original)
                continue
            exercise_name, values, unit = result
            tokens = None

        # An ambiguous muscle yields one entry per value with no muscle: the exercise decides.
        for muscle in muscles or [None]:
            for val in values:
                exercise_sets.append({
                    "muscle_name":   muscle.name if muscle else None,
                    "muscle_candidates": [c.name for c in candidates],
                    "exercise_name": exercise_name,
                    "tokens":        tokens,
                    "value":         val,
                    "measurement":   unit,
                    "is_completed":  is_completed,
                    "line":          original,
                })

    return {"sets": exercise_sets, "health": health_data, "unread": unread}


def get_exercise_prs_as_of(
    db: "Session",  # type: ignore[name-defined]  # noqa: F821
    user_id: str,
    as_of_date: "datetime",  # type: ignore[name-defined]  # noqa: F821
    exercise_ids: List[str],
) -> Dict[str, Tuple[str, str]]:
    """Return {exercise_id: (value_str, measurement)} — the max for each exercise up to as_of_date.

    Returns the max from the last 60 days relative to as_of_date; if no records exist in that
    window, falls back to the all-time max up to as_of_date.
    Only numeric, non-zero values are considered. Exercises with no valid history are omitted.
    """
    if not exercise_ids:
        return {}

    sixty_days_before = as_of_date - timedelta(days=60)

    sets = (
        db.query(models.ExerciseSet)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time <= as_of_date,
            models.ExerciseSet.exercise_id.in_(exercise_ids),
            models.ExerciseSet.value.isnot(None),
            models.ExerciseSet.value.notin_(["0", "0.0", ""]),
        )
        .all()
    )

    # exercise_id → (best_numeric, value_str, measurement)
    best_recent: Dict[str, Tuple[float, str, str]] = {}
    best_all_time: Dict[str, Tuple[float, str, str]] = {}

    for s in sets:
        try:
            num = float(s.value.replace("'", ".").strip())
            if num <= 0:
                continue
        except (ValueError, AttributeError):
            continue

        # Track all-time max
        prev_all_time = best_all_time.get(s.exercise_id)
        if prev_all_time is None or num > prev_all_time[0]:
            best_all_time[s.exercise_id] = (num, s.value, s.measurement or "kg")

        # Track recent (last 60 days) max
        if s.workout.start_time >= sixty_days_before:
            prev_recent = best_recent.get(s.exercise_id)
            if prev_recent is None or num > prev_recent[0]:
                best_recent[s.exercise_id] = (num, s.value, s.measurement or "kg")

    # Prefer recent max; fallback to all-time if no recent records
    best = {**best_all_time, **best_recent}
    return {ex_id: (val, meas) for ex_id, (_, val, meas) in best.items()}


# A planned workout lists only the exercises its owner has already done for the title muscles,
# most recently used first, at most this many per muscle.
MAX_HISTORY_EXERCISES_PER_MUSCLE = 8

# Google Calendar rejects event descriptions past roughly 8k characters; stay a little under.
CALENDAR_DESCRIPTION_MAX_CHARS = 8000


def get_done_exercises_by_muscle(
    db: "Session",  # type: ignore[name-defined]  # noqa: F821
    user_id: str,
    muscle_ids: List[str],
    before: "datetime",  # type: ignore[name-defined]  # noqa: F821
    limit_per_muscle: int = MAX_HISTORY_EXERCISES_PER_MUSCLE,
) -> Dict[str, List["models.Exercise"]]:
    """Return {muscle name (lower case): exercises} the user completed before ``before``.

    Only exercises with at least one completed set in an earlier workout of ``user_id`` are
    returned, most recently used first (name breaks ties), at most ``limit_per_muscle`` per muscle.
    A muscle with no history is absent from the result.
    """
    if not muscle_ids or limit_per_muscle <= 0:
        return {}
    last_used = func.max(models.Workout.start_time)
    used = (
        db.query(models.Exercise.id, last_used)
        .join(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time < before,
            models.ExerciseSet.is_completed.is_(True),
            models.Exercise.muscle_id.in_(muscle_ids),
            catalog.not_pending(),
        )
        .group_by(models.Exercise.id)
        .all()
    )
    if not used:
        return {}
    last_by_id = {exercise_id: when for exercise_id, when in used}
    exercises = (
        db.query(models.Exercise)
        .options(joinedload(models.Exercise.muscle))
        .filter(models.Exercise.id.in_(list(last_by_id)))
        .all()
    )
    exercises.sort(key=lambda ex: (-last_by_id[ex.id].timestamp(), ex.name))
    by_muscle: Dict[str, List["models.Exercise"]] = {}
    for ex in exercises:
        picked = by_muscle.setdefault(ex.muscle.name.lower(), [])
        if len(picked) < limit_per_muscle:
            picked.append(ex)
    return by_muscle


_ZERO_VALUES = ("0", "0.0", "")


def _legacy_values(sets: List) -> str:
    """Legacy text of the sets of one exercise, one value per set (``80-80-75kg``).

    Zero values are printed too when the exercise has several sets, because dropping them would
    lose the set count when the text is parsed back. A lone zero prints nothing: a line without a
    weight already means one set of 0.
    """
    by_measure: Dict[str, List[str]] = {}
    for s in sets:
        by_measure.setdefault(s.measurement, []).append(s.value)
    parts = []
    for meas, vals in by_measure.items():
        if len(vals) == 1 and vals[0] in _ZERO_VALUES:
            continue
        parts.append(f"{'-'.join(v or '0' for v in vals)}{meas}")
    return " ".join(parts)


def _shown(show, objects: Dict, stored_name: str) -> str:
    """Capitalized printed name of the muscle or exercise stored as ``stored_name``."""
    obj = objects.get(stored_name)
    return (show(obj) if obj is not None else stored_name).capitalize()


def generate_calendar_description(
    workout: "models.Workout",
    health_data: Optional["models.HealthData"] = None,
    all_exercises_by_muscle: Optional[Dict[str, List["models.Exercise"]]] = None,
    prs: Optional[Dict[str, Tuple[str, str]]] = None,
    display: Optional[Callable[[Union["models.Exercise", "models.Muscle"]], str]] = None,
    title_muscles: Optional[Set[str]] = None,
) -> str:
    """Generate a Google Calendar description from a DB workout record.

    ``display`` gives the name printed for an exercise or muscle (the user's language, see
    ``catalog.display_names``); it defaults to the stored name. ``title_muscles`` are the stored
    names of the muscles the workout title references (see ``muscles_from_title``). The fixed
    words (``[GymHub]``, `` - ``, the marks, units, the health block keys) are never
    localized because the parser depends on them.

    Every exercise of the workout's own sets is printed: ``✅`` when done, and ``☐`` when it is still
    to do in a workout of today or later. The title only adds the muscles whose history
    (``all_exercises_by_muscle``) is listed as reference.
    """
    show = display or (lambda item: item.name)
    description = "[GymHub]\n"

    session_sets_by_muscle: Dict[str, Dict[str, List]] = {}
    muscle_objects: Dict[str, "models.Muscle"] = {}
    exercise_objects: Dict[str, "models.Exercise"] = {}
    planned = is_upcoming_plan(workout)
    for es in real_sets(workout) or workout.exercise_sets:
        if not es.exercise or not es.exercise.muscle:
            continue
        m_name = es.exercise.muscle.name
        e_name = es.exercise.name
        muscle_objects[m_name] = es.exercise.muscle
        exercise_objects[e_name] = es.exercise
        session_sets_by_muscle.setdefault(m_name, {}).setdefault(e_name, []).append(es)
    for m_name, exercises in (all_exercises_by_muscle or {}).items():
        for ex in exercises:
            exercise_objects.setdefault(ex.name, ex)
            if ex.muscle:
                muscle_objects.setdefault(ex.muscle.name, ex.muscle)

    muscles_to_render = sorted((title_muscles or set()) | set(session_sets_by_muscle))

    first_muscle = True
    for m_name in muscles_to_render:
        catalog_exs = sorted(
            (all_exercises_by_muscle or {}).get(m_name, []),
            key=lambda e: e.name,
        )
        # name → exercise_id mapping for PR lookups
        name_to_id: Dict[str, str] = {e.name: e.id for e in catalog_exs}
        for e_name, s_list in session_sets_by_muscle.get(m_name, {}).items():
            if e_name not in name_to_id and s_list and s_list[0].exercise_id:
                name_to_id[e_name] = s_list[0].exercise_id

        all_ex_names = sorted(set(name_to_id) | set(session_sets_by_muscle.get(m_name, {}).keys()))

        if not all_ex_names:
            continue

        if not first_muscle:
            description += "\n"
        first_muscle = False

        for e_name in all_ex_names:
            sets = session_sets_by_muscle.get(m_name, {}).get(e_name, [])
            is_completed = bool(sets) and any(s.is_completed for s in sets)

            ex_id = name_to_id.get(e_name)
            pr = (prs or {}).get(ex_id) if ex_id else None
            prefix = f"{_shown(show, muscle_objects, m_name)} - {_shown(show, exercise_objects, e_name)}"
            if sets:
                # The workout's own sets (done or planned): print every one, so parsing the text
                # back gives the same number of sets.
                mark = _DONE_MARKS[-1] if is_completed else PLANNED_MARK if planned else ""
                line_text = f"{mark} {prefix}".lstrip()
                # Sets that legacy text cannot hold (reps with a weight) print in the new notation;
                # legacy rows, which have no reps, keep their legacy text.
                exercise = exercise_objects.get(e_name)
                notation = set_notation.format_sets(sets, exercise.tracking_type if exercise else None)
                legacy = _legacy_values(sets)
                if notation:
                    line_text += f" {notation}"
                elif legacy:
                    line_text += f" {legacy}"
                elif pr and pr[0] not in _ZERO_VALUES and not is_completed:
                    line_text += f" {pr[0]}{pr[1]}"
            else:
                # Not in this workout: the historical PR is the reference weight
                line_text = prefix
                if pr and pr[0] not in ("0", "0.0", ""):
                    line_text += f" {pr[0]}{pr[1]}"

            description += f"{line_text}\n"

    if health_data:
        description += f"\n{_HEALTH_MARKERS[0]}\n"
        description += f"Calorias: {health_data.calories} kcal\n"
        description += f"FC Media: {health_data.heart_rate_avg} bpm\n"
        description += f"Duracion: {health_data.duration_ms // 60_000} min\n"
        # Only persist the activity_name when we have a real logId; placeholders
        # restored from a stale description would reintroduce "Walk" on every sync.
        stored_activity = (
            health_data.activity_name
            if health_data.provider_log_id
            else "Weights"
        )
        description += f"Actividad: {stored_activity or 'Weights'}\n"
        if health_data.azm_fat_burn or health_data.azm_cardio or health_data.azm_peak:
            description += f"AZM Fat Burn: {health_data.azm_fat_burn}\n"
            description += f"AZM Cardio: {health_data.azm_cardio}\n"
            description += f"AZM Peak: {health_data.azm_peak}\n"

    return description.strip()
