"""Provider factory selected by the HEALTH_PROVIDER environment variable."""
from unittest.mock import MagicMock

import pytest

from app.health import (
    DEFAULT_PROVIDER,
    HealthProvider,
    LegacyFitbitProvider,
    UnknownHealthProviderError,
    get_health_provider,
    registered_providers,
)


def test_default_provider_is_fitbit_legacy(monkeypatch):
    monkeypatch.delenv("HEALTH_PROVIDER", raising=False)

    provider = get_health_provider(MagicMock(), MagicMock())

    assert DEFAULT_PROVIDER == "fitbit_legacy"
    assert isinstance(provider, LegacyFitbitProvider)
    assert isinstance(provider, HealthProvider)


def test_env_var_selects_provider(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "  FITBIT_LEGACY ")

    assert isinstance(get_health_provider(MagicMock(), MagicMock()), LegacyFitbitProvider)


def test_blank_env_var_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "")

    assert isinstance(get_health_provider(MagicMock(), MagicMock()), LegacyFitbitProvider)


def test_explicit_name_overrides_env(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "google")

    provider = get_health_provider(MagicMock(), MagicMock(), name="fitbit_legacy")

    assert isinstance(provider, LegacyFitbitProvider)


def test_unknown_provider_raises_with_available_names(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "google")

    with pytest.raises(UnknownHealthProviderError) as caught:
        get_health_provider(MagicMock(), MagicMock())

    assert "google" in str(caught.value)
    assert "fitbit_legacy" in str(caught.value)


def test_registered_providers_lists_legacy():
    assert "fitbit_legacy" in registered_providers()
