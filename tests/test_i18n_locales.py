"""The language list is the folders of ``app/i18n/locales``: a new folder is a new language."""
import json
import shutil

import pytest

from app import calendar_utils, catalog, i18n, messages, schemas

pytestmark = pytest.mark.anyio


@pytest.fixture
def locales_dir(tmp_path, monkeypatch):
    """A copy of the shipped locales that a test can add folders to."""
    target = tmp_path / "locales"
    shutil.copytree(i18n.LOCALES_DIR, target)
    monkeypatch.setattr(i18n, "LOCALES_DIR", target)
    return target


def add_locale(root, code, messages_json=None, *, leg_words=(), native="Xish", tag="xx-XX"):
    folder = root / code
    folder.mkdir()
    (folder / "locale.json").write_text(
        json.dumps({"native_name": native, "tag": tag, "leg_group_words": list(leg_words)}), encoding="utf-8"
    )
    if messages_json is not None:
        (folder / "messages.json").write_text(json.dumps(messages_json), encoding="utf-8")
    return folder


async def test_get_locales_lists_the_shipped_languages(client):
    resp = await client.get("/locales")
    assert resp.status_code == 200
    by_code = {row["code"]: row for row in resp.json()}
    assert by_code["en"] == {"code": "en", "native_name": "English", "tag": "en-US"}
    assert by_code["es"] == {"code": "es", "native_name": "Español", "tag": "es-ES"}
    assert resp.json()[0]["code"] == i18n.DEFAULT_LOCALE


async def test_a_new_folder_is_a_new_language_everywhere(client, locales_dir):
    add_locale(locales_dir, "xx", {"AUTH_NOT_AUTHENTICATED": "Xish: not authenticated"}, leg_words=["xleg"])
    assert "xx" in i18n.supported_locales()
    assert "xx" in {row["code"] for row in (await client.get("/locales")).json()}
    assert catalog.resolve_locale(None, "xx", None) == "xx"
    assert catalog.resolve_locale(None, None, "xx-XX,en;q=0.5") == "xx"
    assert schemas.UserLocaleUpdate(locale=" XX ").locale == "xx"
    resp = await client.get("/exercises/muscles", headers={"Accept-Language": "xx"})
    assert resp.json()["detail"] == "Xish: not authenticated"
    assert calendar_utils.is_leg_group("XLeg")


async def test_without_the_folder_the_language_is_unknown(client):
    assert "xx" not in i18n.supported_locales()
    assert catalog.resolve_locale(None, "xx", None) == "en"
    with pytest.raises(ValueError):
        schemas.UserLocaleUpdate(locale="xx")


def test_a_folder_without_valid_metadata_is_ignored(locales_dir):
    shipped = i18n.supported_locales()
    (locales_dir / "broken").mkdir()
    (locales_dir / "broken" / "locale.json").write_text("{not json", encoding="utf-8")
    (locales_dir / "empty").mkdir()
    assert i18n.supported_locales() == shipped
    assert "broken" not in shipped and "empty" not in shipped


def test_a_missing_message_key_falls_back_to_english(locales_dir):
    add_locale(locales_dir, "xx", {"AUTH_NOT_AUTHENTICATED": "Xish"})
    assert messages.render("AUTH_NOT_AUTHENTICATED", "xx") == "Xish"
    assert messages.render("AUTH_FORBIDDEN", "xx") == messages.render("AUTH_FORBIDDEN", "en")
    assert messages.render("EXERCISES_MERGED", "xx", merged=2, standard_name="P", workouts=1) == (
        "Successfully merged 2 exercises into 'P'. Updated 1 workouts."
    )


def test_a_locale_without_a_messages_file_serves_english(locales_dir):
    add_locale(locales_dir, "xx")
    assert messages.render("AUTH_FORBIDDEN", "xx") == messages.render("AUTH_FORBIDDEN", "en")


def test_an_unknown_locale_renders_english():
    assert messages.render("AUTH_FORBIDDEN", "zz") == messages.render("AUTH_FORBIDDEN", "en")


def test_a_locale_without_a_catalog_file_is_skipped_by_the_loader(locales_dir):
    add_locale(locales_dir, "xx")
    assert not catalog.translation_file("xx").exists()
    with_catalog = [loc.code for loc in i18n.locales() if loc.code != "en" and catalog.translation_file(loc.code).exists()]
    opened = []

    def factory():
        opened.append(1)
        raise AssertionError("no session should be opened for a locale without a catalog")

    # only the locales that ship a catalog open a session; xx never does
    reports = catalog.load_all_translations(factory)
    assert "xx" not in reports
    assert len(opened) == len(with_catalog)


def test_the_shipped_locales_have_the_same_message_codes():
    english = set(i18n.messages_for("en"))
    assert english
    assert set(i18n.messages_for("es")) == english
