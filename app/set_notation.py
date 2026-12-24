"""Calendar notation for sets (catalog spec 2.5): ``Press banca 40x10, 45x10, 40x8``, ``Plancha 3x20s``.

Reading is two steps. ``tokenize`` looks only at the text: it splits the end of a line into raw
tokens and says nothing about their meaning. ``interpret`` gives the tokens meaning once the
exercise, and so its tracking type, is known: ``3x10`` is 3 sets of 10 reps for ``reps`` but
3 kg x 10 reps for ``weight_reps``. Old lines (``45-50kg``, ``40s``,
``13min``, a ``x4`` suffix) are not tokenized here and keep their legacy parsing.
"""
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .set_model import FIELDS, format_number, legacy_pair, validate_fields

MAX_SETS = 100  # "100x10" is a typo, not a hundred rows

_NUM = r"\d+(?:[.,']\d+)?"
_UNIT = r"(?:\s?(?:kg|s))?"
_TOKEN = rf"{_NUM}{_UNIT}(?:x{_NUM}{_UNIT})?"
_LINE = re.compile(rf"^(?P<name>.+?)\s+(?P<tail>{_TOKEN}(?:\s*[;,]\s*{_TOKEN})*)$", re.I)
_PIECE = re.compile(
    rf"^(?P<a>{_NUM})(?:\s?(?P<au>kg|s))?(?:x(?P<b>{_NUM})(?:\s?(?P<bu>kg|s))?)?$", re.I
)
# Cardio: minutes with an optional distance (``30min 5.2km``) or a lone distance (``5.2km``). A lone
# ``13min`` is the legacy form and is not tokenized.
_CARDIO_TOKEN = rf"(?:{_NUM}\s?min(?:\s+{_NUM}\s?km)?|{_NUM}\s?km)"
_CARDIO_LINE = re.compile(
    rf"^(?P<name>.+?)\s+(?P<tail>{_CARDIO_TOKEN}(?:\s*[;,]\s*{_CARDIO_TOKEN})*)$", re.I
)
_CARDIO_PIECE = re.compile(
    rf"^(?:(?P<min>{_NUM})\s?min(?:\s+(?P<km>{_NUM})\s?km)?|(?P<only>{_NUM})\s?km)$", re.I
)
_PR = re.compile(r"\s+pr\s+[\d\.\,\']+\s*[a-zA-Z]*\s*$", re.I)


def _plain(number: str) -> str:
    return number.replace(",", ".").replace("'", ".")


def _split(tail: str) -> List[str]:
    """Split on ``;`` and on a comma that is not a decimal comma (digit on both sides)."""
    pieces, current = [], ""
    for i, ch in enumerate(tail):
        decimal = ch == "," and i > 0 and tail[i - 1].isdigit() and tail[i + 1 : i + 2].isdigit()
        if ch == ";" or (ch == "," and not decimal):
            pieces.append(current.strip())
            current = ""
        else:
            current += ch
    pieces.append(current.strip())
    return pieces


def _tokenize_cardio(rest: str) -> Optional[Tuple[str, List[Dict[str, Optional[str]]]]]:
    found = _CARDIO_LINE.match(rest)
    if not found:
        return None
    tokens = []
    for piece in _split(found.group("tail")):
        parts = _CARDIO_PIECE.match(piece)
        if not parts:
            return None
        if parts.group("only"):
            tokens.append({"a": _plain(parts.group("only")), "a_unit": "km", "b": None, "b_unit": None})
        else:
            km = parts.group("km")
            tokens.append(
                {
                    "a": _plain(parts.group("min")),
                    "a_unit": "min",
                    "b": _plain(km) if km else None,
                    "b_unit": "km" if km else None,
                }
            )
    if len(tokens) < 2 and tokens[0]["a_unit"] == "min" and tokens[0]["b"] is None:
        return None  # a lone "13min" is the legacy form
    name = found.group("name").strip().lower().rstrip("- ").strip()
    return (name, tokens) if name else None


def tokenize(rest: str) -> Optional[Tuple[str, List[Dict[str, Optional[str]]]]]:
    """Split the text after ``Muscle - `` into ``(exercise name, raw tokens)``, or ``None``.

    ``None`` means the line is not new notation and the legacy parser reads it. New notation
    needs a token with ``AxB`` or at least two comma/semicolon separated tokens, so a lone
    ``50kg`` or ``40s`` stays a legacy line.
    """
    rest = _PR.sub("", rest.replace("~", "")).strip()
    cardio = _tokenize_cardio(rest)
    if cardio is not None:
        return cardio
    found = _LINE.match(rest)
    if not found:
        return None
    tokens = []
    for piece in _split(found.group("tail")):
        parts = _PIECE.match(piece)
        if not parts:
            return None
        tokens.append(
            {
                "a": _plain(parts.group("a")),
                "a_unit": (parts.group("au") or "").lower() or None,
                "b": _plain(parts.group("b")) if parts.group("b") else None,
                "b_unit": (parts.group("bu") or "").lower() or None,
            }
        )
    if len(tokens) < 2 and tokens[0]["b"] is None:
        return None
    name = found.group("name").strip().lower().rstrip("- ").strip()
    return (name, tokens) if name else None


def _whole(number: float, what: str) -> int:
    if not number.is_integer():
        raise ValueError(f"{what} must be a whole number")
    return int(number)


def _count(number: float) -> int:
    count = _whole(number, "set count")
    if not 1 <= count <= MAX_SETS:
        raise ValueError(f"set count must be between 1 and {MAX_SETS}")
    return count


def _expand(token: Dict[str, Optional[str]], kind: str) -> List[Dict[str, Optional[float]]]:
    """Field dicts (one per set) one token stands for under tracking type ``kind``."""
    a = float(token["a"])
    b = float(token["b"]) if token["b"] is not None else None
    au, bu = token["a_unit"], token["b_unit"]
    none = {name: None for name in FIELDS}
    if kind == "weight_reps":
        if b is None or au not in (None, "kg") or bu is not None:
            raise ValueError("weight_reps reads weight x reps")
        return [{**none, "weight_kg": a, "reps": _whole(b, "reps")}]
    if kind == "reps":
        if b is None:
            if au is not None:
                raise ValueError("reps reads a repetition count")
            return [{**none, "reps": _whole(a, "reps")}]
        if au == "kg" and bu is None:
            return [{**none, "weight_kg": a, "reps": _whole(b, "reps")}]
        if au is None and bu is None:
            return [{**none, "reps": _whole(b, "reps")} for _ in range(_count(a))]
        raise ValueError("reps reads sets x reps or kg x reps")
    if kind == "duration":
        if b is None:
            if au not in (None, "s"):
                raise ValueError("duration reads seconds")
            return [{**none, "duration_s": a}]
        if au is None and bu in (None, "s"):
            return [{**none, "duration_s": b} for _ in range(_count(a))]
        raise ValueError("duration reads sets x seconds")
    if kind == "weight_duration":
        if b is None or au not in (None, "kg") or bu not in (None, "s"):
            raise ValueError("weight_duration reads weight x seconds")
        return [{**none, "weight_kg": a, "duration_s": b}]
    if kind == "cardio":
        if au == "km" and b is None:
            return [{**none, "distance_m": a * 1000}]
        if au == "min" and bu in (None, "km") and (b is None) == (bu is None):
            return [{**none, "duration_s": a * 60, "distance_m": b * 1000 if b is not None else None}]
        raise ValueError("cardio reads minutes, kilometres or minutes and kilometres")
    raise ValueError(f"{kind} has no Calendar set notation")


def interpret(tokens: Sequence[Dict[str, Optional[str]]], tracking_type: Optional[str]) -> List[dict]:
    """Rows (fields plus the legacy ``value`` / ``measurement`` pair) for ``tokens``.

    ``tracking_type`` ``None`` counts as ``weight_reps``. Raises ``ValueError`` when the tokens
    do not fit the tracking type: the caller treats that line as unrecognised.
    """
    kind = tracking_type or "weight_reps"
    rows = []
    for token in tokens:
        for fields in _expand(token, kind):
            validate_fields(kind, fields)
            value, measurement = legacy_pair(kind, **fields)
            rows.append({**fields, "value": value, "measurement": measurement})
    return rows


def _new_shape(row) -> bool:
    """Whether legacy text cannot hold the row: it has reps and weight, or weight and seconds."""
    if row.weight_kg is None:
        return False
    return row.reps is not None or row.duration_s is not None


def format_sets(sets: Sequence, tracking_type: Optional[str]) -> Optional[str]:
    """Calendar text for the sets of one exercise, or ``None`` to print the legacy text.

    Only when every set needs the new notation (see ``_new_shape``) is it used, so a group that
    mixes old and new rows keeps one parseable legacy line. ``weight_reps`` prints ``40x10``;
    other types print the explicit units (``10kgx8``, ``20kgx30s``) that every type can read.
    """
    ordered = sorted(sets, key=lambda s: s.set_number or 0)
    if tracking_type == "cardio":
        return _format_cardio(ordered)
    if not ordered or not all(_new_shape(s) for s in ordered):
        return None
    pieces = []
    for s in ordered:
        weight = format_number(s.weight_kg)
        if s.duration_s is not None:
            pieces.append(f"{weight}kgx{format_number(s.duration_s)}s")
        elif (tracking_type or "weight_reps") == "weight_reps":
            pieces.append(f"{weight}x{s.reps}")
        else:
            pieces.append(f"{weight}kgx{s.reps}")
    return ", ".join(pieces)


def _format_cardio(ordered: Sequence) -> Optional[str]:
    """``30min 5.2km`` per set; ``None`` (legacy ``13min``) when no set has a distance."""
    if not any(s.distance_m is not None for s in ordered):
        return None
    pieces = []
    for s in ordered:
        parts = []
        if s.duration_s is not None:
            parts.append(f"{format_number(s.duration_s / 60)}min")
        if s.distance_m is not None:
            parts.append(f"{format_number(s.distance_m / 1000)}km")
        if not parts:
            return None
        pieces.append(" ".join(parts))
    return ", ".join(pieces)
