"""Provider factory selected by the HEALTH_PROVIDER environment variable."""
from unittest.mock import MagicMock

import pytest

from app.health import (
    DEFAULT_PROVIDER,
    GoogleHealthProvider,
    HealthProvider,
    UnknownHealthProviderError,
    get_health_provider,
    registered_providers,
)


def test_default_provider_is_google(monkeypatch):
    monkeypatch.delenv("HEALTH_PROVIDER", raising=False)

    provider = get_health_provider(MagicMock(), MagicMock())

    assert DEFAULT_PROVIDER == "google"
    assert isinstance(provider, GoogleHealthProvider)
    assert isinstance(provider, HealthProvider)


def test_env_var_selects_provider(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "  GOOGLE ")

    assert isinstance(get_health_provider(MagicMock(), MagicMock()), GoogleHealthProvider)


def test_blank_env_var_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "")

    assert isinstance(get_health_provider(MagicMock(), MagicMock()), GoogleHealthProvider)


def test_explicit_name_overrides_env(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "garmin")

    provider = get_health_provider(MagicMock(), MagicMock(), name="google")

    assert isinstance(provider, GoogleHealthProvider)


def test_unknown_provider_raises_with_available_names(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "garmin")

    with pytest.raises(UnknownHealthProviderError) as caught:
        get_health_provider(MagicMock(), MagicMock())

    assert "garmin" in str(caught.value)
    assert "google" in str(caught.value)


def test_legacy_fitbit_provider_is_no_longer_registered():
    assert "fitbit_legacy" not in registered_providers()
    with pytest.raises(UnknownHealthProviderError):
        get_health_provider(MagicMock(), MagicMock(), name="fitbit_legacy")
