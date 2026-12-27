"""The settings added in refactor pass 2 read the environment lazily and keep what os.getenv returned."""
from app.config import settings


def test_unset_values_stay_none(monkeypatch):
    for name in ("YOUTUBE_API_KEY", "PEXELS_API_KEY", "HEALTH_PROVIDER", "GOOGLE_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    assert settings.YOUTUBE_API_KEY is None and settings.PEXELS_API_KEY is None
    assert settings.HEALTH_PROVIDER is None and settings.GOOGLE_CLIENT_ID is None


def test_values_are_read_on_every_access(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "k1")
    assert settings.YOUTUBE_API_KEY == "k1"
    monkeypatch.setenv("YOUTUBE_API_KEY", "k2")
    assert settings.YOUTUBE_API_KEY == "k2"


def test_refresh_key_falls_back_to_the_secret_key(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "s")
    monkeypatch.delenv("REFRESH_SECRET_KEY", raising=False)
    assert settings.REFRESH_SECRET_KEY == "s"
    monkeypatch.setenv("REFRESH_SECRET_KEY", "r")
    assert settings.REFRESH_SECRET_KEY == "r"


def test_root_emails_ignore_spaces_empty_entries_and_case(monkeypatch):
    monkeypatch.setenv("ROOT_EMAILS", " a@x.com, B@X.com ,, ")
    assert all(settings.is_root_email(email) for email in ("a@x.com", "A@x.COM", "b@x.com"))
    assert not any(settings.is_root_email(email) for email in ("c@x.com", "", " "))
    monkeypatch.delenv("ROOT_EMAILS")
    assert not settings.is_root_email("a@x.com") and not settings.is_root_email("")


def test_testing_flag_and_defaults(monkeypatch):
    monkeypatch.setenv("TESTING", "true")
    assert settings.TESTING is True
    monkeypatch.setenv("TESTING", "1")
    assert settings.TESTING is False
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    assert settings.FRONTEND_URL == "http://localhost:5173"
