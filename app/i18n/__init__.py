"""The language registry: every language is a folder under ``locales/``.

``locales/<code>/`` holds ``locale.json`` (metadata), ``messages.json`` (API messages by code) and,
optionally, ``catalog.json`` (exercise names and steps). The set of supported locales is whatever
folders exist, so adding a language means adding a folder; no code changes. English is the default
and the fallback for anything a locale does not translate.
"""
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEFAULT_LOCALE = "en"
LOCALES_DIR = Path(__file__).resolve().parent / "locales"
METADATA_FILE = "locale.json"
MESSAGES_FILE = "messages.json"
CATALOG_FILE = "catalog.json"

_log = logging.getLogger(__name__)
_cache: dict = {}


@dataclass(frozen=True)
class Locale:
    code: str
    native_name: str
    tag: str
    leg_group_words: tuple[str, ...]
    directory: Path


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _scan(root: Path) -> dict[str, Locale]:
    found: dict[str, Locale] = {}
    if not root.is_dir():
        return found
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            meta = _read(folder / METADATA_FILE)
            found[folder.name.lower()] = Locale(
                code=folder.name.lower(),
                native_name=str(meta["native_name"]),
                tag=str(meta["tag"]),
                leg_group_words=tuple(str(w) for w in meta.get("leg_group_words", ())),
                directory=folder,
            )
        except (OSError, ValueError, KeyError):
            _log.exception("ignoring locale folder %s: missing or invalid %s", folder.name, METADATA_FILE)
    return found


def _registry() -> dict[str, Locale]:
    """The locales found under ``LOCALES_DIR`` (rescanned when that directory changes)."""
    if _cache.get("root") != LOCALES_DIR:
        _cache.clear()
        _cache.update(root=LOCALES_DIR, locales=_scan(LOCALES_DIR), messages={})
    return _cache["locales"]


def locales() -> list[Locale]:
    """Every supported locale, the default first, then by code."""
    found = _registry()
    return sorted(found.values(), key=lambda loc: (loc.code != DEFAULT_LOCALE, loc.code))


def supported_locales() -> tuple[str, ...]:
    return tuple(loc.code for loc in locales())


def get_locale(code: Optional[str]) -> Optional[Locale]:
    return _registry().get(code.strip().lower()) if code else None


def catalog_file(code: str) -> Path:
    """Where the catalog translation of ``code`` lives (the file may not exist)."""
    found = get_locale(code)
    return (found.directory if found else LOCALES_DIR / code) / CATALOG_FILE


def messages_for(code: str) -> dict[str, str]:
    """The message texts of one locale by message code (empty when it has no file)."""
    _registry()
    cache = _cache["messages"]
    if code not in cache:
        found = get_locale(code)
        try:
            cache[code] = _read(found.directory / MESSAGES_FILE) if found else {}
        except (OSError, ValueError):
            _log.exception("could not read the messages of locale %s", code)
            cache[code] = {}
    return cache[code]


def message_text(message_code: str, locale: Optional[str]) -> str:
    """The text of a message in ``locale``; English when that locale lacks it."""
    text = messages_for(locale).get(message_code) if locale else None
    return text or messages_for(DEFAULT_LOCALE)[message_code]


def leg_group_words() -> frozenset[str]:
    """The words naming the legs group, in every supported language (lowercase)."""
    return frozenset(w.lower() for loc in locales() for w in loc.leg_group_words)
