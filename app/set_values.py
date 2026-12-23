"""Parsing and validation of exercise set values.

A set value is free text typed by users or written in Calendar descriptions. It may hold
several weights separated by ``-`` or ``/`` (``"45-50"``), which become one set row each.
Every piece must be a finite number >= 0. The REST API and the Calendar import share this
module so the two never diverge on what a valid piece looks like.
"""
import math
import re
from typing import List, Optional

_SEPARATORS = re.compile(r"[-/]")
_NUMBER = re.compile(r"\d+(\.\d+)?")


def normalize_set_value_piece(raw: str) -> Optional[str]:
    """Return the canonical form of one weight, or ``None`` if it is not valid.

    The Spanish decimal apostrophe (``42'5``) and the decimal comma (``42,5``) become a
    dot. Anything that is not a plain non-negative decimal (letters, exponents, signs,
    ``inf``/``nan``, values that overflow a float) is rejected.
    """
    piece = raw.strip().replace("'", ".").replace(",", ".")
    if not _NUMBER.fullmatch(piece):
        return None
    if not math.isfinite(float(piece)):
        return None
    return piece


def expand_set_value(value: str) -> List[str]:
    """Split ``value`` into one normalized weight per set row.

    Raises ``ValueError`` when any piece is empty (leading/trailing/double separator, or
    an empty value) or not a valid number.
    """
    pieces = []
    for raw in _SEPARATORS.split(value):
        piece = normalize_set_value_piece(raw)
        if piece is None:
            raise ValueError(f"invalid set value: {value!r}")
        pieces.append(piece)
    return pieces
