"""Exercise media (YouTube videos, Pexels image) behind ``GET /exercises/{id}/media``.

Public interface: ``ensure_media`` and ``MEDIA_RETRY_WINDOW``; the router only decides who may ask.
"""
from .service import MEDIA_RETRY_WINDOW, ensure_media

__all__ = ["MEDIA_RETRY_WINDOW", "ensure_media"]
