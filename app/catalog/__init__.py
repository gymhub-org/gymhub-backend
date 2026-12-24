"""The exercise catalog: names, aliases, translations and the vocabulary resolvers.

Public interface of the package; nothing outside it imports its submodules (the same rule as
``app/health``). Callers resolve free text through ``resolve_exercise`` / ``resolve_muscle`` and
show names through ``display_name``.
"""
from . import identity as _identity  # noqa: F401  registers the slug and name hooks on insert
from .detail import ExerciseDetail, MuscleRole, get_exercise_detail
from .merge import MergeReport, merge
from .migrations import apply_catalog_migrations, ensure_catalog_schema
from .pending import approve as approve_pending
from .pending import get_or_create_pending, not_pending
from .owner_mapping import load_owner_mapping, map_owner_history
from .names import (
    AMBIGUOUS,
    DEFAULT_LOCALE,
    MATCHED,
    SUPPORTED_LOCALES,
    UNKNOWN,
    Resolution,
    display_name,
    display_names,
    locale_from_tag,
    muscle_vocabulary,
    normalize,
    resolve_exercise,
    resolve_locale,
    resolve_muscle,
)

__all__ = [
    "AMBIGUOUS",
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
