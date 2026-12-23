"""Centralized backend configuration.

Single place where the backend reads its environment variables, so tunables are
discoverable and easy to override per environment. Import the shared ``settings``
instance instead of calling ``os.getenv`` directly.

The environment is loaded by ``app.main`` (via python-dotenv) before it imports
the routers that import this module, so values are available at import time.
"""

import os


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

        # --- Root / admin ---
        # Emails always treated as root (exempt from the chat rate limit).
        self.ROOT_EMAILS: list[str] = _env_list("ROOT_EMAILS")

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
        """Fernet key encrypting health provider tokens at rest (empty when unset)."""
        return os.getenv("HEALTH_TOKEN_ENCRYPTION_KEY", "").strip()

    @property
    def GOOGLE_HEALTH_CLIENT_ID(self) -> str:
        """OAuth client id of the "GymHub Health" client (separate from login/Calendar)."""
        return os.getenv("GOOGLE_HEALTH_CLIENT_ID", "").strip()

    @property
    def GOOGLE_HEALTH_CLIENT_SECRET(self) -> str:
        """OAuth client secret of the "GymHub Health" client."""
        return os.getenv("GOOGLE_HEALTH_CLIENT_SECRET", "").strip()

    @property
    def APP_VERSION(self) -> str:
        """Deployed version, injected at image build time."""
        return os.getenv("APP_VERSION", "").strip() or "dev"

    @property
    def GIT_COMMIT(self) -> str:
        """Short SHA of the deployed commit, injected at image build time."""
        return (os.getenv("GIT_COMMIT", "").strip() or "local")[:7]


settings = Settings()
