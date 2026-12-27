# AGENTS.md

Behavioral guidance for Codex. Reference docs live in `docs/`.

**Start here:** read the roadmap in
[`gymhub-org/.github/docs/roadmap.md`](https://github.com/gymhub-org/.github/blob/main/docs/roadmap.md)
before picking up work. It holds the current status, the ordered phases and the decisions already
taken; update it when a PR is merged.

---

## Project

**gymhub-backend** — FastAPI backend of GymHub, a personal fitness platform (workouts, routines, analytics; Google Calendar and Fitbit integrations). Sibling repos: `gymhub-frontend`, `gymhub-ai`.

---

## Commands

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m app.migrate        # create or upgrade the database (docs/migrations.md)
uvicorn app.main:app --reload
ruff check .
ruff check --fix .
python -m pytest -q
```

Python 3.14 (see `.python-version`).

---

## Mandatory Post-Edit Verification

**Never finish a turn without running these:**

| File type | Command |
|---|---|
| `.py` | `ruff check .` — fix all issues before concluding |
| Behavior changes | `python -m pytest -q` (known failure: `tests/test_weight.py::test_log_weight_upserts_same_date`) |

If a check fails, investigate and fix autonomously — do not leave a failing state.

---

## Git Workflow

Trunk-based development on `main`.

- Every change — regardless of type or size — goes through a PR into `main`. No direct commits.
- Short-lived branches, prefix follows the commit type: `feat/`, `fix/`, `refactor/`, `chore/`, `docs/`, `perf/`, `style/`.
- Merges use `--no-ff` to preserve branch history. Never squash or rebase.
- Branches are deleted after merge.
- `main` is the only long-lived branch. Versions are **semver tags** (`vX.Y.Z`) on `main`, nothing else.
- CI (`.github/workflows/ci.yml`) runs only on PRs to `main` via the org reusable workflows: commit lint, ruff, pytest, Trivy fs, and docker build + Trivy image scan (no push) only when the Dockerfile or dependencies change, aggregated by `ci-ok`. Documentation-only PRs skip the checks. Nothing runs on pushes to `main`: `main` has a branch rule: pull request required, required check `ci-ok`, and branches must be up to date before merging.
- Releasing: `git tag vX.Y.Z && git push origin vX.Y.Z` → `release.yml` (no tests re-run) builds each platform natively, scans each image (blocking Trivy) and publishes `ghcr.io/gymhub-org/gymhub-backend:X.Y.Z` and `:latest`. The release then calls the Dokploy deploy webhook (`DOKPLOY_WEBHOOK_URL` repository secret) after publishing, so Dokploy pulls the new `:latest`. Images are multi-arch (linux/amd64 + linux/arm64; the VPS is ARM).

---

## Versioning

Semantic Versioning (`MAJOR.MINOR.PATCH`), tagged on `main`:

| Change | Version bump |
|---|---|
| New feature, bug fix, chore, docs | patch |
| Significant refactor (restructures a core area) | minor (patch resets to 0) |
| Breaking change | major |

---

## Commit Style

**Conventional Commits:** `<type>(<scope>): <short description>`

| Type | When to use |
|---|---|
| `feat` | New feature |
| `fix` | Bug fix |
| `docs` | Documentation only |
| `style` | Formatting, no logic change |
| `refactor` | Restructure without behavior change |
| `test` | Adding or fixing tests |
| `chore` | Deps, config, tooling, CI |
| `perf` | Performance improvement |
| `revert` | Reverts a previous commit |

---

## Pull Request Structure

Every PR description must include:

```markdown
## Summary
- Bullet list of what changed and why.

## Test plan
- [ ] Specific thing to verify
```

Additional sections when relevant: **Screenshots** (UI changes), **Related Issues** (`Closes #123`).
Keep PRs small and focused.

---

## Key Conventions

- All docstrings and comments must be in **English**.
- SOLID principles and Clean Code are mandatory.
- Never hardcode secrets — read them from `.env` through `app/config.py` (`settings`), never `os.getenv` directly.
- Use parameterized queries (SQLAlchemy ORM) — never raw string SQL.
- Never log personal data: no emails, names, workout titles, exercise names, health values or calendar text. Log internal ids, and describe exceptions with `app.log_safety.describe_error` instead of their message (it can repeat request data or SQL parameters).
- Validate input at system boundaries (user input, external APIs). Trust internal code and framework guarantees.
- Scopes for commits: `auth`, `workouts`, `exercises`, `analytics`, `calendar`, `health`, `database`, `ci`.

---

## End-of-Session Checklist

- Update `docs/architecture.md` to reflect any new files, routes, components or modules added during the session.

---

## Reference Docs

| Doc | Purpose |
|---|---|
| `docs/architecture.md` | Backend modules and routers |
| `docs/environment.md` | Environment variables |
| [Roadmap](https://github.com/gymhub-org/.github/blob/main/docs/roadmap.md) | Status, phases, decisions log (org-wide) |
| [TODO](https://github.com/gymhub-org/.github/blob/main/docs/TODO.md) | Pending work by area (org-wide) |

