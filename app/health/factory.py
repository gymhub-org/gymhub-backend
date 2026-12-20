"""Provider factory selected by the ``HEALTH_PROVIDER`` environment variable."""
import os
from typing import Callable, Optional

from sqlalchemy.orm import Session

from .. import models
from .google_health import GoogleHealthProvider
from .legacy_fitbit import LegacyFitbitProvider
from .provider import HealthProvider

DEFAULT_PROVIDER = "fitbit_legacy"

ProviderBuilder = Callable[[Session, models.UserTokens], HealthProvider]

_REGISTRY: dict[str, ProviderBuilder] = {
    LegacyFitbitProvider.name: LegacyFitbitProvider,
    GoogleHealthProvider.name: GoogleHealthProvider,
}


class UnknownHealthProviderError(ValueError):
    """``HEALTH_PROVIDER`` names a provider that is not registered."""


def registered_providers() -> list[str]:
    """Return the names accepted by ``HEALTH_PROVIDER``."""
    return sorted(_REGISTRY)


def get_health_provider(
    db: Session,
    user_tokens: models.UserTokens,
    name: Optional[str] = None,
) -> HealthProvider:
    """Build the provider bound to ``user_tokens``.

    ``name`` wins over the ``HEALTH_PROVIDER`` environment variable, which in
    turn defaults to :data:`DEFAULT_PROVIDER`. The variable is read on every
    call so deployments and tests can switch providers without a reload.
    """
    selected = (name or os.getenv("HEALTH_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    try:
        builder = _REGISTRY[selected]
    except KeyError:
        raise UnknownHealthProviderError(
            f"Unknown HEALTH_PROVIDER {selected!r}; available: {', '.join(registered_providers())}"
        ) from None
    return builder(db, user_tokens)
