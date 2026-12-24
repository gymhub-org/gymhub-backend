"""The exercise catalog: names, aliases, translations and the vocabulary resolvers.

Public interface of the package; nothing outside it imports its submodules (the same rule as
``app/health``). Callers resolve free text through ``resolve_exercise`` / ``resolve_muscle`` and
show names through ``display_name``.
"""
from . import identity as _identity  # noqa: F401  registers the slug and name hooks on insert
from .detail import ExerciseDetail, MuscleRole, get_exercise_detail
from .free_exercise_db import SNAPSHOT_FILE as FREE_EXERCISE_DB_SNAPSHOT
from .free_exercise_db import FreeExerciseDbSource
from .free_exercise_db import build_snapshot as build_free_exercise_db_snapshot
from .free_exercise_db import diff_snapshots as diff_free_exercise_db_snapshots
from .free_exercise_db import dump_snapshot as dump_free_exercise_db_snapshot
from .free_exercise_db import load_snapshot as load_free_exercise_db_snapshot
from .importer import ImportReport
from .importer import run as import_catalog
from .library import CatalogEntry, CatalogSource
from .merge import MergeReport, merge
from .muscle_backfill import BackfillReport
from .muscle_backfill import run as backfill_muscle_groups
from .muscles import VALID_MUSCLES, migrate_abdomen, seed_muscles
from .migrations import apply_catalog_migrations, ensure_catalog_schema
from .pending import approve as approve_pending
from .search import SearchHit, SearchPage, search_exercises
from . import translations  # noqa: F401
from .translations import TranslationReport, load_translation_file, translation_file
from .translations import load as load_translations
from .translations import load_all as load_all_translations
from .pending import get_or_create_pending, not_pending
from .owner_mapping import load_owner_mapping, map_owner_history
from .names import (
    AMBIGUOUS,
    DEFAULT_LOCALE,
    MATCHED,
    SUPPORTED_LOCALES,
    UNKNOWN,
    Resolution,
    annotate_display_names,
    annotate_workouts,
    display_name,
    display_names,
    display_names_by_id,
    locale_from_tag,
    muscle_vocabulary,
    normalize,
    resolve_exercise,
    resolve_locale,
    resolve_muscle,
)

__all__ = [
    "VALID_MUSCLES",
    "BackfillReport",
    "backfill_muscle_groups",
    "load_all_translations",
    "migrate_abdomen",
    "seed_muscles",
    "annotate_display_names",
    "annotate_workouts",
    "display_names_by_id",
    "AMBIGUOUS",
    "CatalogEntry",
    "CatalogSource",
    "FREE_EXERCISE_DB_SNAPSHOT",
    "FreeExerciseDbSource",
    "ImportReport",
    "SearchHit",
    "SearchPage",
    "search_exercises",
    "TranslationReport",
    "load_translations",
    "load_translation_file",
    "translation_file",
    "DEFAULT_LOCALE",
    "MATCHED",
    "SUPPORTED_LOCALES",
    "UNKNOWN",
    "ExerciseDetail",
    "MergeReport",
    "MuscleRole",
    "Resolution",
    "apply_catalog_migrations",
    "approve_pending",
    "build_free_exercise_db_snapshot",
    "diff_free_exercise_db_snapshots",
    "dump_free_exercise_db_snapshot",
    "import_catalog",
    "load_free_exercise_db_snapshot",
    "display_name",
    "get_exercise_detail",
    "display_names",
    "load_owner_mapping",
    "get_or_create_pending",
    "locale_from_tag",
    "map_owner_history",
    "merge",
    "muscle_vocabulary",
    "ensure_catalog_schema",
    "normalize",
    "not_pending",
    "resolve_exercise",
    "resolve_locale",
    "resolve_muscle",
]
