# Rewriting past Calendar events (issue 113)

For the owner. It rewrites the description of the events GymHub manages into the standard notation, for one
user's selected calendar per folder. Run it on the release that is deployed, with no deploy in between.

`$CONTAINER` is the backend container and `$OWNER_EMAIL` the account. The image has no `scripts/` folder:

```bash
docker cp scripts "$CONTAINER":/tmp/gymhub-scripts
```

The reports and backups hold personal data: keep them on one machine, and delete them when you are done.

## 1. Back up the database

The first sync after the rewrite removes the 0 kg placeholder sets from the database; restoring the
Calendar does not bring them back.

```bash
pg_dump --format=custom --no-owner --file=before-rewrite.dump "$PRODUCTION_URL"
```

## 2. Dry run (changes nothing)

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/rewrite_calendar_events.py --user "$OWNER_EMAIL" --dir /tmp/calendar-rewrite --dry-run
```

It ends with exit code 1 while there are blockers (events whose new text would not give back the stored
sets). Nothing can be applied until there are none.

## 3. Back up the events (changes nothing)

The backup must be newer than the dry run.

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/rewrite_calendar_events.py --user "$OWNER_EMAIL" --dir /tmp/calendar-rewrite --backup
```

Copy the folder out now: `/tmp` is lost when the container is replaced.

```bash
docker cp "$CONTAINER":/tmp/calendar-rewrite ./calendar-rewrite
```

## 4. Review

Open the `calendar-dryrun-*.json` in `./calendar-rewrite`: each event has its `old` and `new` text. Go on only
if the new texts are what you want in your calendar.

## 5. Apply in batches

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/rewrite_calendar_events.py --user "$OWNER_EMAIL" --dir /tmp/calendar-rewrite --apply --batch 10
```

Start with `--batch 1` and look at that event in Calendar. Repeat until `remaining` is empty. It writes only
descriptions, skips events edited since the backup (`etag_conflict`), reads each one back, and stops at the
first failure (exit code 1). Exit code 3 means it refused and wrote nothing. For skipped events, run steps 2
to 5 again.

## 6. Restore, if something is wrong

Use the backup of step 3. It puts back the exact old title and description, also over later edits.

```bash
docker exec -e PYTHONPATH=/app "$CONTAINER" python /tmp/gymhub-scripts/rewrite_calendar_events.py --user "$OWNER_EMAIL" --dir /tmp/calendar-rewrite --restore /tmp/calendar-rewrite/calendar-backup-<stamp>.json
```

If the container was replaced, copy `scripts` and `./calendar-rewrite` back into it first.

## After it is applied

Tell the developers: removing the old formats, the legacy write-back and the `value` / `measurement` columns
waits for this.
