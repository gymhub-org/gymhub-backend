# gymhub-backend

FastAPI backend of **GymHub**, a personal fitness platform for tracking workouts, planning routines
and visualizing analytics. It also integrates with Google Calendar and Google Health (Fitbit data through the Google Health API).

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
python -m app.migrate        # create or upgrade the database (docs/migrations.md)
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

- **CI** (`.github/workflows/ci.yml`) runs only on pull requests to `main`; nothing runs on pushes to `main`.
  `main` has a branch rule: pull request required, required check `ci-ok`, and branches must be up to date before merging, so every merged commit already passed CI on top of the latest `main`.
  A `changes` job skips the checks for documentation-only pull requests and runs the Docker job only when the
  Dockerfile or the dependencies change. The jobs are calls to the org reusable workflows in `gymhub-org/.github` (pinned to a commit):
  commit-message lint, `ruff` + `pytest` (installed with `uv`), a Trivy filesystem scan (report only) and a
  `docker build` with a Trivy image scan (report only, no push). The final `ci-ok` job aggregates them and is the
  only check that should be required in branch protection.
- **Release** (`.github/workflows/release.yml`) runs when a semver tag is pushed and calls the reusable release
  workflow. It does not repeat the tests (the branch rule already guarantees them). Each platform
  is built on a native runner (amd64 and arm64, no QEMU), blocked on CRITICAL/HIGH vulnerabilities that have a fix,
  pushed by digest, and merged into a multi-arch `ghcr.io/gymhub-org/gymhub-backend:<X.Y.Z>` and `:latest`,
  then a GitHub Release is created.
- **Deploy:** the release calls the Dokploy deploy webhook (`DOKPLOY_WEBHOOK_URL` repository secret) after publishing, so Dokploy pulls the new `:latest`. The deployment is titled `vX.Y.Z`. Images are multi-arch (linux/amd64 + linux/arm64; the VPS is ARM).
- **Dependabot** (`.github/dependabot.yml`) updates GitHub Actions weekly, including the pinned reusable-workflow SHA.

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
