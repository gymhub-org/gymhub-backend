# Database migrations

The schema is versioned with Alembic (`app/db_migrations`). `python -m app.migrate` brings the database to
the current version; the container runs it once before starting the workers, and does not start if it fails.
Run it locally too before `uvicorn`.

## Changing the schema

1. Change the models.
2. `alembic revision --autogenerate -m "describe the change"` against a migrated database, and review the file.
3. `python -m pytest -q tests/test_migrations.py` fails if models and revisions disagree.

Keep revisions additive, so the previous release still runs on the new schema.
`app/migrate.py` still holds the older startup steps (legacy columns, catalog backfills, seeds): add nothing there.

## Existing databases

A database without `alembic_version` gets its missing columns first; the baseline then creates only what
is missing. Tested on PostgreSQL 17 from databases created by the code of v1.0.0 to v1.3.3.

## The way back

- **Application:** deploy the previous image. It ignores `alembic_version` and tables it does not know.
- **A revision:** `alembic downgrade <revision>`, run with the image that contains the revision, before
  deploying the older one.
- **The baseline** cannot be downgraded (it holds all user data): restore the backup.

Take a database backup before every release that adds a revision.

## Check against production before the first release

- PostgreSQL major version (CI and these tests use 17).
- Compare `pg_dump --schema-only` of production, upgraded on a restored copy, with that of a new database.
- The deployment runs the image's default command (an overridden command would skip `app.migrate`).
