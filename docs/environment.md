# Environment — gymhub-backend

Copy `.env.example` to `.env`. All env access is centralized in `app/config.py`: import the shared
`settings` object instead of calling `os.getenv` directly.

| Variable | Description |
|---|---|
| `DATABASE_URL` | `sqlite:///./test.db` for dev, PostgreSQL URL for prod |
| `SECRET_KEY` | JWT signing key — no default fallback, app fails if missing. The AI server must use the same value. Access tokens carry `type: "access"`; `refresh` and `oauth_state` tokens are rejected by `get_current_user` |
| `REFRESH_SECRET_KEY` | Optional signing key for refresh tokens; falls back to `SECRET_KEY`. A distinct value is recommended |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OAuth + Calendar |
| `HEALTH_PROVIDER` | Optional. Health data backend; `google` is the default and the only registered provider. Read on every request by `app.health.get_health_provider`; an unknown value raises `UnknownHealthProviderError` |
| `GOOGLE_HEALTH_CLIENT_ID` / `GOOGLE_HEALTH_CLIENT_SECRET` | OAuth client "GymHub Health" (same Google Cloud project, separate from the login/Calendar client). Used by the `google` health provider. Redirect URI: `{BACKEND_URL}/auth/health/callback` |
| `HEALTH_TOKEN_ENCRYPTION_KEY` | Fernet key that encrypts health provider tokens at rest (`user_tokens.health_access_token` / `health_refresh_token`). Required once a health provider stores tokens; generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Losing it forces users to reconnect |
| `ENVIRONMENT` | `production` turns on `Secure` refresh cookies (`SameSite=None`) and **hides** `/docs`, `/redoc` and `/openapi.json` (they return 404). Any other value (default `development`) keeps them |
| `FRONTEND_URL` | CORS origin (default `http://localhost:5173`) |
| `BACKEND_URL` | Public URL of this backend, used to build the Google Health OAuth callback (default `http://localhost:8000`). `BACKEND_HOST` is **deprecated**: it is still read as a fallback when `BACKEND_URL` is unset |
| `APP_VERSION` / `GIT_COMMIT` | Build info reported by `GET /health` (`version`, `commit`). Set by the Docker build args of the same name in `release.yml`; default `dev` / `local` |
| `ROOT_EMAILS` | Comma-separated admin emails |
| `YOUTUBE_API_KEY` | YouTube Data API v3 — exercise library videos |
| `PEXELS_API_KEY` | Pexels image search — exercise library images |
| `CHAT_RATE_LIMIT_COUNT` | GymChat messages allowed per window for non-root users (default `5`) |
| `HEALTH_SYNC_MIN_INTERVAL_MINUTES` | `POST /health/sync` skips the provider when the last successful sync is younger than this (default `15`, `0` disables) |
| `WEB_CONCURRENCY` | Uvicorn worker processes (Docker image default `2`) |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | Connections kept open / extra under load, per worker (default `10` / `10`); `WEB_CONCURRENCY x (size + overflow)` must stay under the database's `max_connections` |
| `CHAT_RATE_LIMIT_MINUTES` | Length of the fixed rate-limit window in minutes (default `120`) |
| `CHAT_HISTORY_LIMIT` | Number of recent chat messages returned as history (default `10`) |

## Production (Dokploy)

Set the same variables in the backend service environment in Dokploy. The ones most commonly missing
after a new deploy: `YOUTUBE_API_KEY` and `PEXELS_API_KEY` (exercise media silently degrades without
them — no error, just a placeholder message in the UI).

Related variables of the other services are documented in their own repositories
(`gymhub-ai`, `gymhub-frontend`).
