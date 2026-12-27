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
is missing. Tested on PostgreSQL 17 from databases created by the code of v1.0.0 to v1.3.3. The end-to-end
tests also run the baseline on PostgreSQL 18. Which major version production runs is for the owner to confirm.

## The way back

- **Application:** deploy the previous image. It ignores `alembic_version` and tables it does not know.
- **A revision:** `alembic downgrade <revision>`, run with the image that contains the revision, before
  deploying the older one.
- **The baseline** cannot be downgraded (it holds all user data): restore the backup.

Take a database backup before every release that adds a revision.

## Check against production before the first release

The only step that touches production reads it (`SHOW` and `pg_dump`). Everything else runs on a
throwaway database. The dump holds personal data: keep it on one machine and delete it afterwards.

1. Note the version, and confirm the deployment runs the image's default command (an overridden command
   would skip `app.migrate`):

   ```bash
   psql "$PRODUCTION_URL" -Atc "SHOW server_version"
   ```

2. Dump production:

   ```bash
   pg_dump --format=custom --no-owner --file=production.dump "$PRODUCTION_URL"
   ```

3. In a throwaway PostgreSQL **of that major version**, create two empty databases, `upgraded` and `fresh`,
   and restore into the first. `$COPY` is the server URL without a database name.

   ```bash
   createdb --maintenance-db="$COPY/postgres" upgraded
   ```

   ```bash
   createdb --maintenance-db="$COPY/postgres" fresh
   ```

   ```bash
   pg_restore --no-owner --exit-on-error --dbname="$COPY/upgraded" production.dump
   ```

4. Migrate both from the checkout of the release. A newly generated key is enough: stored tokens it
   cannot read are reported and left unchanged.

   ```bash
   export HEALTH_TOKEN_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
   ```

   ```bash
   DATABASE_URL="$COPY/upgraded" python -m app.migrate
   ```

   ```bash
   DATABASE_URL="$COPY/fresh" python -m app.migrate
   ```

5. Compare the two schemas. Columns are listed by name, because an upgraded table keeps new columns last:

   ```bash
   for db in upgraded fresh; do psql "$COPY/$db" -At -f docs/schema-compare.sql > "$db.schema"; done
   ```

   ```bash
   diff upgraded.schema fresh.schema
   ```

   No output means the criterion of issue 109 is met. Keep any difference for the issue.

6. Delete the dump and the throwaway server:

   ```bash
   rm production.dump
   ```
