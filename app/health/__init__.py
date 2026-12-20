"""Provider-agnostic health data layer."""
from .dto import (
    DailyMetrics,
    HealthActivity,
    HealthTokens,
    RoutePoint,
    SleepSession,
    ZoneMinutes,
)
from .errors import (
    HealthProcessingError,
    HealthProviderError,
    HealthRateLimitedError,
    HealthReauthRequiredError,
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthUnavailableError,
)
from .factory import (
    DEFAULT_PROVIDER,
    UnknownHealthProviderError,
    get_health_provider,
    registered_providers,
)
from .google_health import GoogleHealthProvider
from .legacy_fitbit import LegacyFitbitProvider
from .provider import HealthProvider

__all__ = [
    "DEFAULT_PROVIDER",
    "GoogleHealthProvider",
    "LegacyFitbitProvider",
    "UnknownHealthProviderError",
    "get_health_provider",
    "registered_providers",
    "DailyMetrics",
    "HealthActivity",
    "HealthProcessingError",
    "HealthProvider",
    "HealthProviderError",
    "HealthRateLimitedError",
    "HealthReauthRequiredError",
    "HealthRequestRejectedError",
    "HealthResponseInvalidError",
    "HealthTokens",
    "HealthUnavailableError",
    "RoutePoint",
    "SleepSession",
    "ZoneMinutes",
]
