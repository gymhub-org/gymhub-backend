"""Pieces shared by the Calendar and health sync routes."""
import uuid
from typing import Optional


def canonical_correlation_id(value: Optional[str]) -> str:
    """The caller's ``X-Correlation-ID`` when it is a canonical UUID4, else a new one."""
    if value:
        try:
            parsed = uuid.UUID(value)
            if parsed.version == 4 and str(parsed) == value:
                return value
        except (ValueError, AttributeError):
            pass
    return str(uuid.uuid4())
