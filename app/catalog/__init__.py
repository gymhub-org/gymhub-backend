"""The exercise catalog: names, aliases, translations and the vocabulary resolvers.

Public interface of the package; nothing outside it imports its submodules (the same rule as
``app/health``). Callers resolve free text through ``resolve_exercise`` / ``resolve_muscle`` and
show names through ``display_name``.
"""
from . import identity as _identity  # noqa: F401  registers the slug and name hooks on insert
from .merge import MergeReport, merge
from .migrations import apply_catalog_migrations, ensure_catalog_schema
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
    "MergeReport",
    "Resolution",
    "apply_catalog_migrations",
    "display_name",
    "display_names",
    "locale_from_tag",
    "merge",
    "muscle_vocabulary",
    "ensure_catalog_schema",
    "normalize",
    "resolve_exercise",
    "resolve_locale",
    "resolve_muscle",
]
