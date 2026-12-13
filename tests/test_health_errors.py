"""Neutral provider error layer: mapping from legacy Fitbit failure codes."""
import pytest

from app.fitbit_utils import FitbitSyncFailure
from app.health.errors import (
    HealthProcessingError,
    HealthProviderError,
    HealthRateLimitedError,
    HealthReauthRequiredError,
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthUnavailableError,
    from_fitbit_failure,
)


@pytest.mark.parametrize(
    "code,expected",
    [
        ("FITBIT_REAUTH_REQUIRED", HealthReauthRequiredError),
        ("FITBIT_AUTH_TIMEOUT", HealthUnavailableError),
        ("FITBIT_AUTH_UNAVAILABLE", HealthUnavailableError),
        ("FITBIT_API_TIMEOUT", HealthUnavailableError),
        ("FITBIT_API_UNAVAILABLE", HealthUnavailableError),
        ("FITBIT_API_RATE_LIMITED", HealthRateLimitedError),
        ("FITBIT_API_REJECTED", HealthRequestRejectedError),
        ("FITBIT_RESPONSE_INVALID", HealthResponseInvalidError),
        ("FITBIT_ACTIVITY_PROCESSING_FAILED", HealthProcessingError),
        ("FITBIT_SOMETHING_NEW", HealthProviderError),
    ],
)
def test_from_fitbit_failure_maps_code_to_neutral_type(code, expected):
    failure = FitbitSyncFailure("fitbit_api", code, 503, True, 500, 3, 60)

    error = from_fitbit_failure(failure)

    assert type(error) is expected
    assert isinstance(error, HealthProviderError)


def test_from_fitbit_failure_preserves_diagnostic_fields():
    failure = FitbitSyncFailure("fitbit_api", "FITBIT_API_RATE_LIMITED", 503, True, 429, 0, 120)

    error = from_fitbit_failure(failure)

    assert error.stage == "fitbit_api"
    assert error.code == "FITBIT_API_RATE_LIMITED"
    assert error.status_code == 503
    assert error.retryable is True
    assert error.provider_status == 429
    assert error.rate_limit_remaining == 0
    assert error.rate_limit_reset_seconds == 120


def test_neutral_errors_are_raisable_exceptions():
    error = from_fitbit_failure(FitbitSyncFailure("fitbit_auth", "FITBIT_REAUTH_REQUIRED", 424, False))

    with pytest.raises(HealthProviderError) as caught:
        raise error

    assert caught.value.code == "FITBIT_REAUTH_REQUIRED"
