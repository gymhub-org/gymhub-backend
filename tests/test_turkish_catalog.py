"""The shipped Turkish locale (machine translated): complete, consistent and loadable."""
import pytest

from app import catalog, i18n, messages

pytestmark = pytest.mark.anyio


def turkish():
    return catalog.load_translation_file("tr")


def test_the_turkish_locale_is_registered():
    found = i18n.get_locale("tr")
    assert (found.native_name, found.tag) == ("Türkçe", "tr-TR")
    assert "tr" in i18n.supported_locales()


def test_every_snapshot_entry_has_a_turkish_name_and_the_same_steps():
    entries = turkish()["entries"]
    snapshot = catalog.load_free_exercise_db_snapshot()["exercises"]
    assert set(entries) == {e["id"] for e in snapshot}
    for e in snapshot:
        translated = entries[e["id"]]
        assert translated["name"].strip()
        assert len(translated["instructions"]) == len(e["instructions"]), e["id"]
        assert [bool(x.strip()) for x in translated["instructions"]] == [bool(x.strip()) for x in e["instructions"]], e["id"]


def test_no_turkish_name_or_alias_is_shared_by_two_exercises():
    seen = {}
    for source_id, entry in turkish()["entries"].items():
        for text in [entry["name"], *entry.get("aliases", [])]:
            key = catalog.normalize(text)
            assert seen.setdefault(key, source_id) == source_id, (text, source_id, seen[key])


def test_turkish_messages_cover_every_code_with_the_same_placeholders():
    import re

    english = i18n.messages_for("en")
    texts = i18n.messages_for("tr")
    assert set(texts) == set(english)
    for code, text in texts.items():
        assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", english[code])), code
    assert messages.render("AUTH_USER_NOT_FOUND", "tr") == "Kullanıcı bulunamadı"


def test_accept_language_picks_turkish():
    assert catalog.resolve_locale(None, None, "tr-TR,tr;q=0.9,en;q=0.5") == "tr"
