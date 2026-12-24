"""The one clock of the application.

Everything stored or compared is a naive UTC ``datetime`` (the convention of the models and the DTOs).
``datetime.utcnow()`` is deprecated and naive by accident; this keeps the convention in one place and
gives tests one seam to patch.
"""
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Naive UTC now."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
