"""Adapter for free-exercise-db (https://github.com/yuhonas/free-exercise-db, Unlicense).

It reads the vendored, filtered and pinned snapshot ``data/free-exercise-db.json``; nothing here
opens a connection. ``build_snapshot`` is the filter ``scripts/refresh_free_exercise_db.py`` applies
to the upstream ``dist/exercises.json``. The muscle and tracking-type mapping lives in this file.
"""
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Optional

from .library import CatalogEntry, CatalogSource

SOURCE_NAME = "free-exercise-db"
UPSTREAM = "https://github.com/yuhonas/free-exercise-db"
SNAPSHOT_FILE = Path(__file__).parent / "data" / "free-exercise-db.json"

# Categories kept in the snapshot (the others, stretching and plyometrics, are not strength work).
KEPT_CATEGORIES = ("strength", "powerlifting", "olympic weightlifting", "strongman", "cardio")
# Fields kept per entry. Images and their paths are dropped on purpose (catalog spec 2.9).
KEPT_FIELDS = (
    "id", "name", "category", "level", "mechanic", "force", "equipment",
    "primaryMuscles", "secondaryMuscles", "instructions",
)

# The library's muscle strings -> the GymHub muscle groups (spec 2.8).
MUSCLE_GROUPS = {
    "chest": "chest",
    "shoulders": "shoulders",
    "triceps": "triceps",
    "biceps": "biceps",
    "lats": "back",
    "middle back": "back",
    "lower back": "back",
    "traps": "back",
    "abdominals": "abs",
    "glutes": "glutes",
    "hamstrings": "hamstrings",
    "quadriceps": "quadriceps",
    "calves": "calves",
    "forearms": "forearms",
    "adductors": "adductors",
    "abductors": "abductors",
    "neck": "neck",
}
# Muscles the library has and GymHub has no group for: skipped and reported, never stored.
UNMAPPED_MUSCLES: tuple[str, ...] = ()
CARDIO_MUSCLE = "cardio"

# The values the adapter knows; anything else is reported and fails the schema test.
LEVELS = ("beginner", "intermediate", "expert")
MECHANICS = ("compound", "isolation")
FORCES = ("push", "pull", "static")
EQUIPMENT = (
    "body only", "barbell", "other", "dumbbell", "cable", "machine", "kettlebells", "bands",
    "medicine ball", "exercise ball", "foam roll", "e-z curl bar",
)
CATEGORIES = KEPT_CATEGORIES + ("stretching", "plyometrics")

# Reviewed exceptions to the tracking-type rule, by library id (none needed so far).
TRACKING_OVERRIDES: dict[str, str] = {}


def code(value: Optional[str]) -> Optional[str]:
    """A library enum string as a short code (``"body only"`` -> ``"body-only"``)."""
    return value.strip().lower().replace(" ", "-") if value else None


def tracking_type(raw: dict[str, Any]) -> str:
    """Category ``cardio`` -> cardio; force ``static`` -> duration; body only -> reps; else weight_reps."""
    if raw["id"] in TRACKING_OVERRIDES:
        return TRACKING_OVERRIDES[raw["id"]]
    if raw.get("category") == "cardio":
        return "cardio"
    if raw.get("force") == "static":
        return "duration"
    if raw.get("equipment") == "body only":
        return "reps"
    return "weight_reps"


def content_sha256(exercises: list[dict]) -> str:
    """SHA-256 of the exercises in a canonical form, so formatting never changes it."""
    canonical = json.dumps(exercises, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def filter_raw(raw: Iterable[dict]) -> list[dict]:
    """The upstream entries in the kept categories with the kept fields only, sorted by id."""
    kept = [
        {field: entry[field] for field in KEPT_FIELDS if field in entry}
        for entry in raw
        if entry.get("category") in KEPT_CATEGORIES
    ]
    return sorted(kept, key=lambda e: e["id"])


def build_snapshot(raw: Iterable[dict], *, commit: str, raw_sha256: str, retrieved: Optional[str] = None) -> dict:
    """The snapshot document: a header that pins the origin, then the filtered exercises."""
    exercises = filter_raw(raw)
    return {
        "header": {
            "upstream": UPSTREAM,
            "licence": "Unlicense",
            "commit": commit,
            "file": "dist/exercises.json",
            "retrieved": retrieved or date.today().isoformat(),
            "upstream_sha256": raw_sha256,
            "filter": {
                "categories": list(KEPT_CATEGORIES),
                "fields": list(KEPT_FIELDS),
                "dropped": ["images"],
            },
            "count": len(exercises),
            "content_sha256": content_sha256(exercises),
        },
        "exercises": exercises,
    }


def dump_snapshot(snapshot: dict) -> str:
    return json.dumps(snapshot, indent=1, ensure_ascii=False) + "\n"


def load_snapshot(path: Optional[Path] = None) -> dict:
    return json.loads(Path(path or SNAPSHOT_FILE).read_text(encoding="utf-8"))


def _groups(muscles: list[str]) -> tuple[list[str], list[str]]:
    """``(GymHub slugs without repeats, unmapped library strings)`` of a muscle list."""
    slugs: list[str] = []
    unmapped: list[str] = []
    for muscle in muscles:
        slug = MUSCLE_GROUPS.get(muscle)
        if slug is None:
            if muscle not in unmapped:
                unmapped.append(muscle)
        elif slug not in slugs:
            slugs.append(slug)
    return slugs, unmapped


def _unknown(raw: dict[str, Any]) -> tuple[str, ...]:
    known = {
        "category": CATEGORIES, "level": LEVELS, "mechanic": MECHANICS, "force": FORCES, "equipment": EQUIPMENT,
    }
    found = [f"{name}={raw[name]}" for name, values in known.items() if raw.get(name) not in (None, *values)]
    found += [f"muscle={m}" for m in raw["primaryMuscles"] + raw["secondaryMuscles"]
              if m not in MUSCLE_GROUPS and m not in UNMAPPED_MUSCLES]
    return tuple(dict.fromkeys(found))


def to_entry(raw: dict[str, Any]) -> CatalogEntry:
    """One snapshot entry in GymHub terms. A muscle that is primary is never also secondary."""
    primary, unmapped_primary = _groups(raw["primaryMuscles"])
    secondary, unmapped_secondary = _groups(raw["secondaryMuscles"])
    unmapped = list(dict.fromkeys(unmapped_primary + unmapped_secondary))
    return CatalogEntry(
        source_id=raw["id"],
        name=raw["name"].strip(),
        tracking_type=tracking_type(raw),
        category=code(raw.get("category")),
        level=code(raw.get("level")),
        equipment=code(raw.get("equipment")),
        mechanic=code(raw.get("mechanic")),
        force=code(raw.get("force")),
        primary_muscles=tuple(primary),
        secondary_muscles=tuple(m for m in secondary if m not in primary),
        instructions=tuple(step.strip() for step in raw.get("instructions", []) if step.strip()),
        unmapped_muscles=tuple(unmapped),
        unknown_values=_unknown(raw),
    )


class FreeExerciseDbSource(CatalogSource):
    """Reads the vendored snapshot (or another file of the same shape)."""

    name = SOURCE_NAME

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else SNAPSHOT_FILE

    def entries(self) -> list[CatalogEntry]:
        return [to_entry(raw) for raw in load_snapshot(self.path)["exercises"]]


def diff_snapshots(old: Optional[dict], new: dict) -> dict[str, Any]:
    """What a refresh changes: added, removed and changed ids, new enum values and new muscles."""
    old_by_id = {e["id"]: e for e in (old or {}).get("exercises", [])}
    new_by_id = {e["id"]: e for e in new["exercises"]}

    def values(by_id: dict, field: str) -> set:
        return {e[field] for e in by_id.values() if e.get(field)}

    def muscles(by_id: dict) -> set:
        return {m for e in by_id.values() for m in e["primaryMuscles"] + e["secondaryMuscles"]}

    return {
        "added": sorted(new_by_id.keys() - old_by_id.keys()),
        "removed": sorted(old_by_id.keys() - new_by_id.keys()),
        "changed": sorted(i for i in new_by_id.keys() & old_by_id.keys() if new_by_id[i] != old_by_id[i]),
        "new_values": {
            field: sorted(values(new_by_id, field) - values(old_by_id, field))
            for field in ("category", "level", "mechanic", "force", "equipment")
            if values(new_by_id, field) - values(old_by_id, field)
        },
        "new_muscles": sorted(muscles(new_by_id) - muscles(old_by_id) - set(MUSCLE_GROUPS) - set(UNMAPPED_MUSCLES)),
    }
