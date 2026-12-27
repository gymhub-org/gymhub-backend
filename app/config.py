"""Centralized backend configuration.

Single place where the backend reads its environment variables, so tunables are
discoverable and easy to override per environment. Import the shared ``settings``
instance instead of calling ``os.getenv`` directly.

The environment is loaded by ``app.main`` (via python-dotenv) before it imports
the routers that import this module, so values are available at import time.
"""

import os
from typing import Optional


def _env_int(name: str, default: int) -> int:
    """Read an int env var, falling back to *default* when unset or invalid."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_list(name: str) -> list[str]:
    """Read a comma-separated env var into a list of trimmed, non-empty items."""
    return [item.strip() for item in os.getenv(name, "").split(",") if item.strip()]


class Settings:
    """Typed view over the process environment."""

    def __init__(self) -> None:
        # --- Deployment ---
        # "production" enables secure cookies and hides the API docs
        # (Swagger UI, ReDoc and the OpenAPI schema).
        self.IS_PRODUCTION: bool = (
            os.getenv("ENVIRONMENT", "development").strip().lower() == "production"
        )

        # --- GymChat rate limiting (applies to non-root users) ---
        # Messages allowed per fixed window, and the window length in MINUTES.
        # The window resets this many minutes after its first message. Lower
        # these to exercise the limit/countdown without waiting (e.g. 2 and 3).
        self.CHAT_RATE_LIMIT_COUNT: int = _env_int("CHAT_RATE_LIMIT_COUNT", 5)
        self.CHAT_RATE_LIMIT_MINUTES: int = _env_int("CHAT_RATE_LIMIT_MINUTES", 2 * 60)
        # Number of recent messages returned as chat history.
        self.CHAT_HISTORY_LIMIT: int = _env_int("CHAT_HISTORY_LIMIT", 10)
        # POST /health/sync answers from the stored data when the last successful sync is newer than this
        # many minutes (0 turns the throttle off). ``?full=true`` always syncs.
        self.HEALTH_SYNC_MIN_INTERVAL_MINUTES: int = _env_int("HEALTH_SYNC_MIN_INTERVAL_MINUTES", 15)
        # Connections each worker process may hold: DB_POOL_SIZE kept open plus DB_MAX_OVERFLOW extra
        # under load. Total across workers = WEB_CONCURRENCY x (size + overflow); keep it under the
        # server's max_connections (PostgreSQL default 100).
        self.DB_POOL_SIZE: int = _env_int("DB_POOL_SIZE", 10)
        self.DB_MAX_OVERFLOW: int = _env_int("DB_MAX_OVERFLOW", 10)

        # --- Root / admin ---
        # Emails always treated as root (exempt from the chat rate limit).

    def chat_retention_days(self) -> Optional[int]:
        """``CHAT_RETENTION_DAYS``, or None (keep everything) when unset.

        Anything but a positive number raises: a typo must not delete data.
        """
        raw = os.getenv("CHAT_RETENTION_DAYS", "").strip()
        if not raw:
            return None
        days = int(raw)
        if days <= 0:
            raise ValueError("CHAT_RETENTION_DAYS must be a positive number of days")
        return days

    def health_config_problems(self) -> list[str]:
        """Return the env vars missing for the Google Health provider (empty when ready)."""
        if (os.getenv("HEALTH_PROVIDER") or "google").strip().lower() != "google":
            return []
        required = {
            "GOOGLE_HEALTH_CLIENT_ID": self.GOOGLE_HEALTH_CLIENT_ID,
            "GOOGLE_HEALTH_CLIENT_SECRET": self.GOOGLE_HEALTH_CLIENT_SECRET,
            "HEALTH_TOKEN_ENCRYPTION_KEY": self.HEALTH_TOKEN_ENCRYPTION_KEY,
        }
        return [name for name, value in required.items() if not value]

    # --- Public URLs and build info (read lazily so tests can override the env) ---
    @property
    def BACKEND_URL(self) -> str:
        """Public URL of this backend. ``BACKEND_HOST`` is a deprecated fallback."""
        for name in ("BACKEND_URL", "BACKEND_HOST"):
            value = os.getenv(name, "").strip()
            if value:
                return value
        return "http://localhost:8000"

    @property
    def HEALTH_TOKEN_ENCRYPTION_KEY(self) -> str:
        """Fernet key encrypting the Google Calendar and health tokens at rest (empty when unset)."""
        return os.getenv("HEALTH_TOKEN_ENCRYPTION_KEY", "").strip()

    @property
    def GOOGLE_HEALTH_CLIENT_ID(self) -> str:
        """OAuth client id of the "GymHub Health" client (separate from login/Calendar)."""
        return os.getenv("GOOGLE_HEALTH_CLIENT_ID", "").strip()

    @property
    def GOOGLE_HEALTH_CLIENT_SECRET(self) -> str:
        """OAuth client secret of the "GymHub Health" client."""
        return os.getenv("GOOGLE_HEALTH_CLIENT_SECRET", "").strip()

    # --- Secrets, credentials and URLs (read lazily; unset values stay ``None`` as ``os.getenv`` returned them) ---
    @property
    def SECRET_KEY(self) -> Optional[str]:
        return os.getenv("SECRET_KEY")

    @property
    def REFRESH_SECRET_KEY(self) -> Optional[str]:
        """Signs refresh tokens; falls back to ``SECRET_KEY``."""
        return os.getenv("REFRESH_SECRET_KEY") or self.SECRET_KEY

    @property
    def DATABASE_URL(self) -> str:
        return os.getenv("DATABASE_URL", "postgresql://localhost/gymhub")

    @property
    def FRONTEND_URL(self) -> str:
        return os.getenv("FRONTEND_URL", "http://localhost:5173")

    @property
    def GOOGLE_CLIENT_ID(self) -> Optional[str]:
        """OAuth client of the login / Calendar flow."""
        return os.getenv("GOOGLE_CLIENT_ID")

    @property
    def GOOGLE_CLIENT_SECRET(self) -> Optional[str]:
        return os.getenv("GOOGLE_CLIENT_SECRET")

    @property
    def YOUTUBE_API_KEY(self) -> Optional[str]:
        return os.getenv("YOUTUBE_API_KEY")

    @property
    def PEXELS_API_KEY(self) -> Optional[str]:
        return os.getenv("PEXELS_API_KEY")

    @property
    def HEALTH_PROVIDER(self) -> Optional[str]:
        """Selected health provider name, as set (``None`` when unset)."""
        return os.getenv("HEALTH_PROVIDER")

    @property
    def TESTING(self) -> bool:
        """True when the test suite runs (it switches the rate limits off)."""
        return os.getenv("TESTING") == "true"

    def is_root_email(self, email: str) -> bool:
        """Whether ``ROOT_EMAILS`` names ``email``, ignoring case. The only way that variable is read.

        Read on every call (tests change it).
        """
        return email.casefold() in {item.casefold() for item in _env_list("ROOT_EMAILS")}

    @property
    def APP_VERSION(self) -> str:
        """Deployed version, injected at image build time."""
        return os.getenv("APP_VERSION", "").strip() or "dev"

    @property
    def GIT_COMMIT(self) -> str:
        """Short SHA of the deployed commit, injected at image build time."""
        return (os.getenv("GIT_COMMIT", "").strip() or "local")[:7]


settings = Settings()
