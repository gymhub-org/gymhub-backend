"""Turn raw Google Health captures into anonymized, committable test fixtures.

Run after ``health_capture.py``::

    cd backend
    python scripts/health_anonymize.py

Reads ``backend/.health-capture/raw/*.json`` and writes
``backend/tests/fixtures/google_health/*.json``. The repository is public, so
the script is strict: it builds every fixture in memory, runs a leak check
against everything it replaced, and writes nothing if any original id, email
or coordinate would survive.

What changes
------------
* user ids (``healthUserId``, ``legacyUserId``, ``users/<id>`` path segments),
  data-point ids, device/client ids, emails, free-text names and page tokens
  become stable fakes of the same shape (same length and character classes);
* every date and timestamp moves back or forward by one fixed whole number of
  days, so the earliest date of the main capture becomes ``2026-01-01``
  (time of day and UTC offsets are kept);
* GPS coordinates (JSON ``latitude``/``longitude`` and TCX trackpoints) are
  replaced with a synthetic loop of the same point count, and TCX altitude by
  a synthetic profile.

Field names, nesting, value types and array lengths are never touched.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BACKEND_DIR / ".health-capture" / "raw"
FIXTURES_DIR = BACKEND_DIR / "tests" / "fixtures" / "google_health"

ANCHOR_DATE = date(2026, 1, 1)
# Envelopes for the "history depth" probes reach years into the past; they must
# not decide where the main capture lands, so they are excluded from the anchor.
PROBE_PREFIX_RE = re.compile(r"^\d+_history_probe_")

# Synthetic GPS loop: ~110 m radius around a point in the Sahara.
SYNTH_CENTER_LAT = 20.0
SYNTH_CENTER_LON = 10.0
SYNTH_RADIUS_DEG = 0.001
SYNTH_ANGLE_STEP = 0.05
SYNTH_BASE_ALTITUDE_M = 300.0

FAKE_EMAIL_DOMAIN = "example.com"
# Exact public product strings that identify a device MODEL or brand, never a
# person. They are kept as they are, and only in the fields that carry them
# (``manufacturer``, ``device.displayName`` and the TCX ``<Creator><Name>``).
# Any other value in those fields, for example a name the user gave their
# watch, is still replaced and still triggers the leak check. Do not add
# anything user-chosen here.
PUBLIC_DEVICE_VALUES = frozenset({"Google", "Pixel Watch 4", "Google Pixel Watch 4"})
FAKE_HTTP_DATE = "Thu, 01 Jan 2026 00:00:00 GMT"

DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
USER_PATH_RE = re.compile(r"(?<=users/)(?!me(?:[/:?\"\s]|$))[^/:?\"\s]+")
DATA_POINT_PATH_RE = re.compile(r"(?<=dataPoints/)[^/:?\"\s]+")
PROJECT_PATH_RE = re.compile(r"(?<=projects/)\d{6,}")
CLIENT_ID_RE = re.compile(r"\d{6,}-[a-z0-9]+\.apps\.googleusercontent\.com")
TCX_LAT_RE = re.compile(r"(<LatitudeDegrees>)([^<]*)(</LatitudeDegrees>)")
TCX_LON_RE = re.compile(r"(<LongitudeDegrees>)([^<]*)(</LongitudeDegrees>)")
TCX_ALT_RE = re.compile(r"(<AltitudeMeters>)([^<]*)(</AltitudeMeters>)")
TCX_FAKE_TEXT_TAGS = ("UnitId", "ProductID", "Notes", "Name")
URL_PAGE_TOKEN_RE = re.compile(r"(pageToken=)([^&\s\"]+)")

USER_ID_KEYS = {"healthuserid", "legacyuserid", "userid", "googleuserid"}
PAGE_TOKEN_KEYS = {"pagetoken", "nextpagetoken"}
NAME_KEYS = {
    "displayname",
    "notes",
    "title",
    "firstname",
    "lastname",
    "fullname",
    "givenname",
    "familyname",
    "devicename",
    "nickname",
}
EMAIL_KEYS = {"email", "emailaddress"}
LAT_KEYS = {"latitude", "lat", "latitudedegrees"}
LON_KEYS = {"longitude", "lng", "lon", "longitudedegrees"}
# Keys ending in "id" that are not identifiers.
NOT_ID_KEYS = {"timezoneid"}
# Fewer decimals than this and a coordinate cannot be told apart from noise.
MIN_COORD_DECIMALS = 4
MIN_LEAK_LENGTH = 4


class LeakError(Exception):
    """Raised when an original sensitive value survives anonymization."""


def _shift_date_string(text: str, shift: timedelta) -> str:
    def repl(match: re.Match[str]) -> str:
        try:
            original = date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            return match[0]
        return (original + shift).isoformat()

    return DATE_RE.sub(repl, text)


def _shape_like(original: str, counter: int, digits_lead: str = "9") -> str:
    """Return a fake with the same length and character classes as ``original``.

    Digits-only ids become ``9`` plus the zero-padded counter; any other
    alphanumeric run is filled with ``X`` padding and the counter. Separators
    such as ``-`` or ``_`` stay where they are.
    """
    positions = [i for i, ch in enumerate(original) if ch.isalnum()]
    size = len(positions)
    if size == 0:
        return f"fake{counter}"
    if original.isdigit():
        filler = (digits_lead + str(counter).zfill(size - 1))[-size:]
        if size == 1:
            filler = str(counter % 10)
    else:
        filler = ("X" * size + str(counter))[-size:]
    chars = list(original)
    for slot, index in enumerate(positions):
        chars[index] = filler[slot]
    return "".join(chars)


class Anonymizer:
    """Stateful anonymizer: keeps stable fakes and records what it replaced."""

    def __init__(self, shift_days: int) -> None:
        self.shift = timedelta(days=shift_days)
        self._fakes: dict[tuple[str, str], str] = {}
        self._counters: dict[str, int] = {}
        # Originals that must not appear in any output (checked at the end).
        self.sensitive_values: set[str] = set()
        self.sensitive_coordinates: set[str] = set()
        self._lat_index = 0
        self._lon_index = 0
        self._alt_index = 0
        self.warnings: list[str] = []

    # -- fakes -----------------------------------------------------------

    def fake(self, category: str, original: str) -> str:
        """Return the stable fake for ``original`` within ``category``."""
        key = (category, original)
        if key in self._fakes:
            return self._fakes[key]
        counter = self._counters.get(category, 0)
        while True:
            counter += 1
            fake = self._make_fake(category, original, counter)
            if fake != original:
                break
        self._counters[category] = counter
        self._fakes[key] = fake
        if len(original) >= MIN_LEAK_LENGTH:
            self.sensitive_values.add(original)
        return fake

    @staticmethod
    def _make_fake(category: str, original: str, counter: int) -> str:
        if category == "email":
            return f"user{counter}@{FAKE_EMAIL_DOMAIN}"
        if category == "name":
            return f"Fake {category} {counter}"
        if category == "token":
            return f"FAKE_PAGE_TOKEN_{counter}"
        if category == "project":
            return _shape_like(original, counter, digits_lead="8")
        return _shape_like(original, counter)

    # -- synthetic geometry ---------------------------------------------

    def next_latitude(self) -> float:
        angle = self._lat_index * SYNTH_ANGLE_STEP
        self._lat_index += 1
        return round(SYNTH_CENTER_LAT + SYNTH_RADIUS_DEG * math.sin(angle), 7)

    def next_longitude(self) -> float:
        angle = self._lon_index * SYNTH_ANGLE_STEP
        self._lon_index += 1
        return round(SYNTH_CENTER_LON + SYNTH_RADIUS_DEG * math.cos(angle), 7)

    def next_altitude(self) -> float:
        angle = self._alt_index * SYNTH_ANGLE_STEP
        self._alt_index += 1
        return round(SYNTH_BASE_ALTITUDE_M + 5.0 * math.sin(angle), 1)

    def _note_coordinate(self, original: str) -> None:
        text = original.strip()
        decimals = text.split(".", 1)[1] if "." in text else ""
        if len(decimals.rstrip("0")) >= MIN_COORD_DECIMALS:
            self.sensitive_coordinates.add(text)

    # -- strings ---------------------------------------------------------

    def anonymize_text(self, text: str) -> str:
        """Apply the key-independent replacements to any string."""
        text = EMAIL_RE.sub(lambda m: self.fake("email", m[0]), text)
        text = USER_PATH_RE.sub(lambda m: self.fake("user", m[0]), text)
        text = DATA_POINT_PATH_RE.sub(lambda m: self.fake("datapoint", m[0]), text)
        text = PROJECT_PATH_RE.sub(lambda m: self.fake("project", m[0]), text)
        text = CLIENT_ID_RE.sub(lambda m: self.fake("id", m[0]), text)
        text = URL_PAGE_TOKEN_RE.sub(lambda m: m[1] + self.fake("token", m[2]), text)
        return _shift_date_string(text, self.shift)

    # -- JSON ------------------------------------------------------------

    def walk(self, value: Any, key: str = "", path: str = "$") -> Any:
        """Return an anonymized deep copy of a JSON value."""
        lowered = key.lower()
        if isinstance(value, dict):
            if set(value) == {"year", "month", "day"}:
                return self._shift_date_object(value)
            return {k: self.walk(v, k, f"{path}.{k}") for k, v in value.items()}
        if isinstance(value, list):
            return [self.walk(v, key, f"{path}[{i}]") for i, v in enumerate(value)]
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, (int, float)):
            return self._number(value, lowered)
        if isinstance(value, str):
            return self._string(value, key, lowered, path)
        return value

    def _shift_date_object(self, value: dict[str, Any]) -> dict[str, Any]:
        try:
            shifted = date(value["year"], value["month"], value["day"]) + self.shift
        except (TypeError, ValueError):
            return value
        return {"year": shifted.year, "month": shifted.month, "day": shifted.day}

    def _number(self, value: float, lowered: str) -> float:
        if lowered in LAT_KEYS:
            self._note_coordinate(repr(value))
            return self.next_latitude()
        if lowered in LON_KEYS:
            self._note_coordinate(repr(value))
            return self.next_longitude()
        return value

    @staticmethod
    def _is_public_device_value(value: str, lowered: str, path: str) -> bool:
        """True for allowlisted brand/model strings in device fields only."""
        if value not in PUBLIC_DEVICE_VALUES:
            return False
        if lowered == "manufacturer":
            return True
        return lowered == "displayname" and path.endswith(".device.displayName")

    def _string(self, value: str, key: str, lowered: str, path: str) -> str:
        if not value:
            return value
        if lowered in USER_ID_KEYS:
            return self.fake("user", value)
        if lowered in PAGE_TOKEN_KEYS:
            return self.fake("token", value)
        if lowered in EMAIL_KEYS:
            return self.fake("email", value)
        if self._is_public_device_value(value, lowered, path):
            return value
        if lowered in NAME_KEYS:
            return self.fake("name", value)
        if lowered in LAT_KEYS:
            self._note_coordinate(value)
            return str(self.next_latitude())
        if lowered in LON_KEYS:
            self._note_coordinate(value)
            return str(self.next_longitude())
        if lowered == "name" and "/" not in value:
            return self.fake("name", value)
        if lowered.endswith("id") and lowered not in NOT_ID_KEYS:
            category = "device" if "device" in lowered else "datapoint"
            return self.fake(category, value)
        anonymized = self.anonymize_text(value)
        if anonymized == value and re.search(r"\d{9,}", value):
            self.warnings.append(f"{path}: long digit run left untouched")
        return anonymized

    # -- TCX -------------------------------------------------------------

    def anonymize_tcx(self, text: str) -> str:
        """Anonymize a TCX document without changing its structure."""

        def lat(match: re.Match[str]) -> str:
            self._note_coordinate(match[2])
            return f"{match[1]}{self.next_latitude()}{match[3]}"

        def lon(match: re.Match[str]) -> str:
            self._note_coordinate(match[2])
            return f"{match[1]}{self.next_longitude()}{match[3]}"

        def alt(match: re.Match[str]) -> str:
            return f"{match[1]}{self.next_altitude()}{match[3]}"

        text = TCX_LAT_RE.sub(lat, text)
        text = TCX_LON_RE.sub(lon, text)
        text = TCX_ALT_RE.sub(alt, text)
        for tag in TCX_FAKE_TEXT_TAGS:
            pattern = re.compile(rf"(<{tag}>)([^<]+)(</{tag}>)")
            text = pattern.sub(self._tcx_text_replacer, text)
        return self.anonymize_text(text)

    def _tcx_text_replacer(self, match: re.Match[str]) -> str:
        value = match[2].strip()
        if match[1] == "<Name>" and value in PUBLIC_DEVICE_VALUES:
            return match[0]
        # Placeholder values such as ``<UnitId>0</UnitId>`` carry no identity.
        if value.isdigit() and len(value) < MIN_LEAK_LENGTH:
            return match[0]
        return f"{match[1]}{self.fake('name', value)}{match[3]}"

    def anonymize_envelope(self, envelope: dict[str, Any]) -> dict[str, Any]:
        """Anonymize one captured envelope (request, status, headers, body)."""
        result: dict[str, Any] = {}
        for key, value in envelope.items():
            if key == "body_text" and isinstance(value, str):
                if "<TrainingCenterDatabase" in value or value.lstrip().startswith(
                    "<?xml"
                ):
                    result[key] = self.anonymize_tcx(value)
                else:
                    result[key] = self.anonymize_text(value)
            elif key == "headers" and isinstance(value, dict):
                headers = self.walk(value, key, "$.headers")
                if "date" in headers:
                    headers["date"] = FAKE_HTTP_DATE
                result[key] = headers
            else:
                result[key] = self.walk(value, key, f"$.{key}")
        return result


# --------------------------------------------------------------------------
# Date anchoring
# --------------------------------------------------------------------------


def _dates_in(value: Any) -> list[date]:
    found: list[date] = []
    if isinstance(value, dict):
        if set(value) == {"year", "month", "day"}:
            try:
                found.append(date(value["year"], value["month"], value["day"]))
            except (TypeError, ValueError):
                pass
            return found
        for child in value.values():
            found.extend(_dates_in(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_dates_in(child))
    elif isinstance(value, str):
        for match in DATE_RE.finditer(value):
            try:
                found.append(date(int(match[1]), int(match[2]), int(match[3])))
            except ValueError:
                continue
    return found


def compute_shift_days(envelopes: dict[str, dict[str, Any]]) -> int:
    """Whole days to add so the earliest main-capture date is ``ANCHOR_DATE``."""
    dates: list[date] = []
    for name, envelope in envelopes.items():
        if PROBE_PREFIX_RE.match(name):
            continue
        dates.extend(_dates_in(envelope))
    if not dates:
        return 0
    return (ANCHOR_DATE - min(dates)).days


# --------------------------------------------------------------------------
# Leak check
# --------------------------------------------------------------------------


def find_leaks(outputs: dict[str, str], anonymizer: Anonymizer) -> list[str]:
    """Return a description of every original value still present in outputs."""
    problems: list[str] = []
    for name, text in outputs.items():
        for original in sorted(anonymizer.sensitive_values):
            if original in text:
                problems.append(f"{name}: original value survived ({_mask(original)})")
        for coordinate in sorted(anonymizer.sensitive_coordinates):
            if coordinate in text:
                problems.append(f"{name}: original coordinate survived ({coordinate})")
        for email in EMAIL_RE.findall(text):
            if not email.endswith(f"@{FAKE_EMAIL_DOMAIN}"):
                problems.append(f"{name}: non-fake email ({_mask(email)})")
    return problems


def _mask(value: str) -> str:
    return value[:2] + "***" + value[-2:] if len(value) > 6 else "***"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _decode_request_url(envelope: dict[str, Any]) -> dict[str, Any]:
    """Percent-decode the recorded URL so dates and tokens are matchable."""
    request = envelope.get("request")
    if isinstance(request, dict) and isinstance(request.get("url"), str):
        request["url"] = urllib.parse.unquote_plus(request["url"])
    return envelope


def load_envelopes(raw_dir: Path) -> dict[str, dict[str, Any]]:
    files = sorted(raw_dir.glob("*.json"))
    return {
        f.name: _decode_request_url(json.loads(f.read_text(encoding="utf-8")))
        for f in files
    }


def build_fixtures(
    envelopes: dict[str, dict[str, Any]],
) -> tuple[dict[str, str], Anonymizer]:
    """Anonymize every envelope; return ``{filename: json_text}`` and the state."""
    anonymizer = Anonymizer(compute_shift_days(envelopes))
    outputs = {
        name: json.dumps(
            anonymizer.anonymize_envelope(envelope), indent=2, ensure_ascii=False
        )
        + "\n"
        for name, envelope in sorted(envelopes.items())
    }
    return outputs, anonymizer


def run(raw_dir: Path, out_dir: Path) -> int:
    envelopes = load_envelopes(raw_dir)
    if not envelopes:
        print(f"No raw captures in {raw_dir}. Run health_capture.py first.")
        return 2
    outputs, anonymizer = build_fixtures(envelopes)
    problems = find_leaks(outputs, anonymizer)
    if problems:
        print("LEAK CHECK FAILED, nothing written:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (out_dir / name).write_text(text, encoding="utf-8")
    print(f"Wrote {len(outputs)} fixtures to {out_dir}")
    for warning in anonymizer.warnings:
        print(f"  review: {warning}")
    print("Review the diff by eye before committing: the repository is public.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--out-dir", type=Path, default=FIXTURES_DIR)
    args = parser.parse_args(argv)
    return run(args.raw_dir, args.out_dir)


if __name__ == "__main__":
    sys.exit(main())
