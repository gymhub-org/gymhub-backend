# gymhub-backend

FastAPI backend of **GymHub**, a personal fitness platform for tracking workouts, planning routines
and visualizing analytics. It also integrates with Google Calendar and Fitbit (a Google Health API
migration is in progress).

- Stack: Python 3.14, FastAPI, SQLAlchemy (SQLite in dev, PostgreSQL in prod).
- Other services live in sibling repositories of the [`gymhub-org`](https://github.com/gymhub-org)
  organization: `gymhub-frontend` (React/Vite) and `gymhub-ai` (AI server + MCP server).
- **Roadmap, status and project-wide docs:** <https://github.com/gymhub-org/.github>
  (`docs/roadmap.md`).

## Run locally

```bash
cp .env.example .env            # fill in credentials, see docs/environment.md
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# API docs: http://localhost:8000/docs (disabled when ENVIRONMENT=production)
```

## Test and lint

```bash
pip install -r requirements-dev.txt
ruff check .
python -m pytest -q
```

Known failure on `main`: `tests/test_weight.py::test_log_weight_upserts_same_date`.

## Docs

| File | Contents |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | Backend modules and routers |
| [`docs/environment.md`](docs/environment.md) | Environment variables |
| [`CLAUDE.md`](CLAUDE.md) | Working rules for coding agents |

## Docker

```bash
docker build -t gymhub-backend:local .
docker run --rm -p 8000:8000 --env-file .env gymhub-backend:local
# Health check: curl http://localhost:8000/health
```

The image runs as a non-root user (uid 10001) and listens on port 8000. Configuration comes only
from environment variables (see `docs/environment.md`); no secrets are baked into the image.

## CI/CD

- **CI** (`.github/workflows/ci.yml`) runs on every pull request to `main` and on pushes to `main`:
  commit-message lint, `ruff`, `pytest`, a Trivy filesystem scan (report only) and a `docker build`
  without push.
- **Release** (`.github/workflows/release.yml`) runs when a semver tag is pushed. It re-runs the
  tests, builds the image, blocks on CRITICAL/HIGH vulnerabilities that have a fix, and publishes
  `ghcr.io/gymhub-org/gymhub-backend:<X.Y.Z>` and `:latest`, then creates a GitHub Release.
- **Deploy:** the release calls the Dokploy deploy webhook (`DOKPLOY_WEBHOOK_URL` repository secret) after publishing, so Dokploy pulls the new `:latest`. It sends a GitHub-style payload so the Dokploy deployment is titled `Release vX.Y.Z (image:X.Y.Z)` instead of `NEW CHANGES`. Images are multi-arch (linux/amd64 + linux/arm64; the VPS is ARM).

### How to release

From an up-to-date `main` (the tag must point to a commit on `main`):

```bash
git tag vX.Y.Z && git push origin vX.Y.Z
```

## Branching

Trunk-based on `main`: short branches → pull request → `main`. Versions are semver tags on `main`
only.

## License

MIT
