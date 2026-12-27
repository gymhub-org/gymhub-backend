# Release checklist (issues 104, 107, 109, 113, 114)

For the owner. Run it in order. `$PRODUCTION_URL` is the production database URL and `$CONTAINER` the
backend container; no values are written here. Variables are set in the Dokploy service environment.

## Before deploying

1. **Back up the database.** Protects against a bad migration: the baseline cannot be downgraded.

   ```bash
   pg_dump --format=custom --no-owner --file=before-release.dump "$PRODUCTION_URL"
   ```

2. **Rehearse the upgrade on a copy (109).** Follow "Check against production before the first release" in
   [`migrations.md`](migrations.md). Protects against a schema that differs from a new database, or a
   migration that fails at start and leaves the service down.

3. **Check the variables.** `HEALTH_TOKEN_ENCRYPTION_KEY` must be set (the container does not start without
   it). If `HEALTH_PROVIDER` is set, it must be `google`.

4. **Remove the Fitbit variables (114)** from the Dokploy environment and local `.env` files:
   `FITBIT_CLIENT_ID`, `FITBIT_CLIENT_SECRET`, `FITBIT_REDIRECT_URI`. In a checkout of the backend, then
   commit the change through a pull request:

   ```bash
   sed -i '/FITBIT_/d' .env.example
   ```

   Protects against keeping a secret nobody uses and misleading whoever sets up the service.

## Deploy

Tag the release as usual. The container migrates the database before it serves. Revision `0007` clears the
stored Fitbit tokens (107) and they cannot be restored.

## After deploying

5. **Check the tokens are gone (107).** Protects against old credentials staying in the database. Expect `0`:

   ```bash
   psql "$PRODUCTION_URL" -Atc "SELECT COUNT(*) FROM user_tokens WHERE fitbit_access_token IS NOT NULL OR fitbit_refresh_token IS NOT NULL"
   ```

   The reconnection notice still works (it reads `fitbit_id`). The unused Fitbit columns are **not** dropped
   now: only a later release does it, so that this one can be rolled back.

6. **Turn on chat retention (104).** First check the privacy policy states the same periods. Deleted messages
   come back only from a backup. Set `CHAT_RETENTION_DAYS=365`, redeploy, run it once:

   ```bash
   docker exec "$CONTAINER" python -m app.retention
   ```

   Then schedule that command daily, in one place only (a Dokploy schedule or the host's cron). Protects
   against keeping personal data longer than declared. Inactive accounts and logs are not covered by it
   ([`environment.md`](environment.md)).

7. **Rewrite past Calendar events (113).** Follow [`calendar-rewrite.md`](calendar-rewrite.md). It protects
   the events with a backup, a dry run and checks on every write.

The neck exercises of the library (issue 116) also need a run of `scripts/import_catalog.py` after
deploying: dry run first, review, then `--apply`. The image has no `scripts/` folder, so copy it in:

```bash
docker cp scripts "$CONTAINER":/tmp/gymhub-scripts
```

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/import_catalog.py --report /tmp/import-dry-run.json
```

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/import_catalog.py --apply --report /tmp/import-applied.json
```
