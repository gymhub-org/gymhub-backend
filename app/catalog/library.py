"""What the importer reads from an exercise library, independent of any one library.

A ``CatalogSource`` turns a library into ``CatalogEntry`` objects that already speak GymHub:
muscles are GymHub muscle slugs and the tracking type is decided by the adapter. The importer
never sees a library's own vocabulary, so a second adapter needs no change in it.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterable, Optional


@dataclass(frozen=True)
class CatalogEntry:
    source_id: str
    name: str  # English
    tracking_type: str
    category: Optional[str] = None
    level: Optional[str] = None
    equipment: Optional[str] = None
    mechanic: Optional[str] = None
    force: Optional[str] = None
    primary_muscles: tuple[str, ...] = ()  # GymHub muscle slugs, deduplicated, in the library's order
    secondary_muscles: tuple[str, ...] = ()  # GymHub slugs; never one that is also primary
    instructions: tuple[str, ...] = ()  # English, one step per item
    unmapped_muscles: tuple[str, ...] = ()  # the library's own muscle strings that have no GymHub group
    unknown_values: tuple[str, ...] = field(default=())  # "field=value" outside the known sets


class CatalogSource(ABC):
    """A library of exercises the importer can read. Reading never opens a network connection."""

    #: stored in ``exercises.source`` for what it creates or links
    name: str

    @abstractmethod
    def entries(self) -> Iterable[CatalogEntry]:
        """Every entry of the library, in a stable order."""
