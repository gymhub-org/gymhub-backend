"""Provider-neutral error types for health data providers.

Routers and services should depend on these types instead of provider-specific
failures. Each error carries the same safe diagnostic fields the Fitbit sync
introduced (stage, code, HTTP status to surface, retryability, provider status
and rate-limit hints) so a sync run can be traced without leaking tokens or
response bodies.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class HealthProviderError(Exception):
    """Safe, provider-neutral diagnostic raised by a health provider."""

    stage: str
    code: str
    status_code: int
    retryable: bool
    provider_status: Optional[int] = None
    rate_limit_remaining: Optional[int] = None
    rate_limit_reset_seconds: Optional[int] = None


class HealthReauthRequiredError(HealthProviderError):
    """Credentials are missing or permanently invalid; the user must reconnect."""


class HealthUnavailableError(HealthProviderError):
    """The provider timed out, is unreachable or answered with a 5xx."""


class HealthRateLimitedError(HealthProviderError):
    """The provider throttled the request (HTTP 429)."""


class HealthRequestRejectedError(HealthProviderError):
    """The provider rejected the request with a non-retryable status."""


class HealthResponseInvalidError(HealthProviderError):
    """The provider answered with a payload that does not have the expected shape."""


class HealthProcessingError(HealthProviderError):
    """A record returned by the provider could not be processed."""


_FITBIT_CODE_TO_ERROR: dict[str, type[HealthProviderError]] = {
    "FITBIT_REAUTH_REQUIRED": HealthReauthRequiredError,
    "FITBIT_AUTH_TIMEOUT": HealthUnavailableError,
    "FITBIT_AUTH_UNAVAILABLE": HealthUnavailableError,
    "FITBIT_API_TIMEOUT": HealthUnavailableError,
    "FITBIT_API_UNAVAILABLE": HealthUnavailableError,
    "FITBIT_API_RATE_LIMITED": HealthRateLimitedError,
    "FITBIT_API_REJECTED": HealthRequestRejectedError,
    "FITBIT_AUTH_REJECTED": HealthRequestRejectedError,
    "FITBIT_RESPONSE_INVALID": HealthResponseInvalidError,
    "FITBIT_ACTIVITY_PROCESSING_FAILED": HealthProcessingError,
}


def from_fitbit_failure(failure) -> HealthProviderError:
    """Map a legacy ``FitbitSyncFailure`` to its neutral error type.

    The original ``code`` string is kept untouched so existing client-facing
    error codes do not change. Unknown codes degrade to the base error type.
    """
    error_type = _FITBIT_CODE_TO_ERROR.get(failure.code, HealthProviderError)
    return error_type(
        failure.stage,
        failure.code,
        failure.status_code,
        failure.retryable,
        failure.provider_status,
        failure.rate_limit_remaining,
        failure.rate_limit_reset_seconds,
    )
