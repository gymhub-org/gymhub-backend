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
# API docs: http://localhost:8000/docs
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

## Branching and deploys

Trunk-based on `main`: short branches → pull request → `main`. Production deploys only on a semver
tag (CI/CD is pending).

## License

MIT
