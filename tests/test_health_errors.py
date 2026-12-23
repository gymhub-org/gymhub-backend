"""Neutral provider error layer: diagnostic fields carried by every error type."""
import pytest

from app.health.errors import (
    HealthProviderError,
    HealthRateLimitedError,
    HealthReauthRequiredError,
)


def test_error_preserves_diagnostic_fields():
    error = HealthRateLimitedError("health_api", "GOOGLE_HEALTH_RATE_LIMITED", 503, True, 429, 0, 120)

    assert error.stage == "health_api"
    assert error.code == "GOOGLE_HEALTH_RATE_LIMITED"
    assert error.status_code == 503
    assert error.retryable is True
    assert error.provider_status == 429
    assert error.rate_limit_remaining == 0
    assert error.rate_limit_reset_seconds == 120


def test_neutral_errors_are_raisable_exceptions():
    error = HealthReauthRequiredError("health_auth", "GOOGLE_HEALTH_REAUTH_REQUIRED", 424, False)

    with pytest.raises(HealthProviderError) as caught:
        raise error

    assert caught.value.code == "GOOGLE_HEALTH_REAUTH_REQUIRED"
