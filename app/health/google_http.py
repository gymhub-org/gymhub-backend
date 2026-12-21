"""HTTP transport for the Google Health API with neutral error mapping.

Every failure is raised as a :class:`~app.health.errors.HealthProviderError`
subtype carrying only safe diagnostic fields (never tokens or response bodies).
"""
import logging
from typing import Any, Optional

import requests

from .errors import (
    HealthProviderError,
    HealthRateLimitedError,
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthUnavailableError,
    HealthReauthRequiredError,
)

logger = logging.getLogger(__name__)

HEALTH_API_ORIGIN = "https://health.googleapis.com"
HEALTH_API_BASE = f"{HEALTH_API_ORIGIN}/v4/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DEFAULT_TIMEOUT = 15

# Error stages are part of the public sync error contract (``ServerSyncStage``).
# The enum values predate the provider abstraction, so Google calls reuse them.
STAGE_AUTH = "fitbit_auth"
STAGE_API = "fitbit_api"

CODE_REAUTH = "GOOGLE_HEALTH_REAUTH_REQUIRED"
CODE_ACCOUNT_NOT_LINKED = "GOOGLE_HEALTH_ACCOUNT_NOT_LINKED"
CODE_SCOPE_MISSING = "GOOGLE_HEALTH_SCOPE_MISSING"
CODE_API_DISABLED = "GOOGLE_HEALTH_API_DISABLED"
CODE_RATE_LIMITED = "GOOGLE_HEALTH_RATE_LIMITED"
CODE_UNAVAILABLE = "GOOGLE_HEALTH_UNAVAILABLE"
CODE_REJECTED = "GOOGLE_HEALTH_REJECTED"
CODE_RESPONSE_INVALID = "GOOGLE_HEALTH_RESPONSE_INVALID"


# ``reason`` values of a 403 that mean the Cloud project of the OAuth client cannot
# call the API (disabled or never enabled), not that the user withheld a scope.
API_DISABLED_REASONS = frozenset({"SERVICE_DISABLED", "API_DISABLED", "accessNotConfigured"})
SCOPE_MISSING_REASONS = frozenset(
    {"ACCESS_TOKEN_SCOPE_INSUFFICIENT", "MISSING_OAUTH_SCOPE", "insufficientPermissions"}
)


def _error_reasons(response) -> set[str]:
    """Return the ``reason`` values of a Google error body (empty when unparsable).

    Reads both the ``google.rpc`` ``details`` list and the legacy ``errors`` list.
    """
    try:
        error = response.json().get("error", {})
        entries = list(error.get("details", [])) + list(error.get("errors", []))
        return {e["reason"] for e in entries if isinstance(e, dict) and isinstance(e.get("reason"), str)}
    except (ValueError, AttributeError, TypeError):
        return set()


def _forbidden_error(stage: str, reasons: set[str]) -> HealthProviderError:
    """Map a 403 by its reason; an unexplained 403 is read as a missing scope."""
    if reasons & API_DISABLED_REASONS:
        return HealthRequestRejectedError(stage, CODE_API_DISABLED, 502, False, 403)
    if "ACCOUNT_NOT_LINKED" in reasons:
        return HealthRequestRejectedError(stage, CODE_ACCOUNT_NOT_LINKED, 400, False, 403)
    if not reasons or reasons & SCOPE_MISSING_REASONS:
        return HealthRequestRejectedError(stage, CODE_SCOPE_MISSING, 403, False, 403)
    return HealthRequestRejectedError(stage, CODE_REJECTED, 502, False, 403)


def _oauth_error(response) -> Optional[str]:
    """Return the OAuth ``error`` string of a token-endpoint body, if any."""
    try:
        value = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def _int_header(response, name: str) -> Optional[int]:
    try:
        return int(response.headers.get(name))
    except (TypeError, ValueError):
        return None


def error_for_response(response, stage: str) -> HealthProviderError:
    """Map a non-2xx response to its neutral error."""
    status = response.status_code
    if status == 401 or (status == 400 and _oauth_error(response) == "invalid_grant"):
        return HealthReauthRequiredError(stage, CODE_REAUTH, 401, False, status)
    if status == 429:
        return HealthRateLimitedError(
            stage, CODE_RATE_LIMITED, 429, True, status,
            rate_limit_reset_seconds=_int_header(response, "Retry-After"),
        )
    if status >= 500:
        return HealthUnavailableError(stage, CODE_UNAVAILABLE, 502, True, status)
    if status == 403:
        return _forbidden_error(stage, _error_reasons(response))
    if status == 400 and "ACCOUNT_NOT_LINKED" in _error_reasons(response):
        return HealthRequestRejectedError(stage, CODE_ACCOUNT_NOT_LINKED, 400, False, status)
    return HealthRequestRejectedError(stage, CODE_REJECTED, 502, False, status)


def send(
    method: str,
    url: str,
    *,
    stage: str,
    token: Optional[str] = None,
    params: Optional[dict] = None,
    json: Optional[dict] = None,
    data: Optional[dict] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> Any:
    """Perform a request and return the raw response; raise neutral errors on failure."""
    kwargs: dict[str, Any] = {"timeout": timeout}
    if token:
        kwargs["headers"] = {"Authorization": f"Bearer {token}"}
    if params is not None:
        kwargs["params"] = params
    if json is not None:
        kwargs["json"] = json
    if data is not None:
        kwargs["data"] = data
    try:
        response = requests.request(method, url, **kwargs)
    except requests.Timeout:
        raise HealthUnavailableError(stage, CODE_UNAVAILABLE, 504, True) from None
    except requests.RequestException:
        raise HealthUnavailableError(stage, CODE_UNAVAILABLE, 502, True) from None
    if not 200 <= response.status_code < 300:
        # Reasons are Google enum values (never tokens or personal data): safe to log.
        logger.warning(
            "Google Health %s failed: HTTP %s, reasons=%s",
            stage,
            response.status_code,
            ",".join(sorted(_error_reasons(response))) or "-",
            extra={"provider_status": response.status_code},
        )
        raise error_for_response(response, stage)
    return response


def send_json(method: str, url: str, **kwargs) -> dict:
    """Like :func:`send` but return the decoded JSON object."""
    response = send(method, url, **kwargs)
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise HealthResponseInvalidError(kwargs["stage"], CODE_RESPONSE_INVALID, 502, False)
    return payload
