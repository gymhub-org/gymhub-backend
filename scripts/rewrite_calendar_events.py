"""Rewrite the Google Calendar events GymHub manages into the standard description.

Safe order (each step is a separate run; apply refuses to start without the first two):

    python scripts/rewrite_calendar_events.py --user EMAIL --dir DIR --dry-run     # default
    python scripts/rewrite_calendar_events.py --user EMAIL --dir DIR --backup
    python scripts/rewrite_calendar_events.py --user EMAIL --dir DIR --apply --batch 10
    python scripts/rewrite_calendar_events.py --user EMAIL --dir DIR --restore DIR/calendar-backup-<stamp>.json

``--backup`` and ``--dry-run`` change nothing. ``--apply`` needs a dry run with 0 blockers and a
backup taken after it; it writes at most ``--batch`` events per run (run it again for the rest),
skips events edited in Calendar since the backup, verifies each event after writing and stops at
the first failure. ``--restore`` puts back the exact old summary and description of a backup.
Reports and backups are timestamped JSON files in ``--dir``. It uses the user's selected calendar.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _service(db, user):
    from googleapiclient.discovery import build

    from app import models
    from app.services.google_calendar import get_google_credentials

    tokens = db.query(models.UserTokens).filter(models.UserTokens.user_id == user.id).first()
    if tokens is None or not tokens.selected_calendar_id:
        raise SystemExit("the user has no selected calendar")
    creds = get_google_credentials(tokens, db)
    if creds is None:
        raise SystemExit("the user has no usable Google credentials")
    return build("calendar", "v3", credentials=creds, cache_discovery=False), tokens.selected_calendar_id


def main(argv=None, session_factory=None, service_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--user", required=True, help="email of the user whose selected calendar is rewritten")
    parser.add_argument("--dir", type=Path, required=True, help="folder for backups and reports")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--backup", action="store_true", help="save every managed event; changes nothing")
    mode.add_argument("--dry-run", action="store_true", help="build and verify the new texts; changes nothing (default)")
    mode.add_argument("--apply", action="store_true", help="write the new texts (needs a dry run and a newer backup)")
    mode.add_argument("--restore", type=Path, metavar="BACKUP_FILE", help="put back the texts saved in a backup")
    parser.add_argument("--batch", type=int, default=10, help="events written per --apply run (default 10)")
    args = parser.parse_args(argv)

    from app import models
    from app.services import calendar_rewrite as rw

    if session_factory is None:
        from app.database import SessionLocal as session_factory
    db = session_factory()
    try:
        user = db.query(models.User).filter(models.User.email == args.user).first()
        if user is None:
            print(f"no user {args.user}", file=sys.stderr)
            return 2
        service, calendar_id = (service_factory or _service)(db, user)
        try:
            if args.backup:
                print(f"backup written: {rw.backup(db, service, user, calendar_id, args.dir)}")
                return 0
            if args.apply:
                report = rw.apply(db, service, user, calendar_id, args.dir, batch=args.batch)
                print(json.dumps({k: v for k, v in report.items() if k != "events"}, indent=2, ensure_ascii=False))
                return 1 if report["failed"] else 0
            if args.restore:
                report = rw.restore(service, calendar_id, args.restore)
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 1 if report["failed"] else 0
            report = rw.dry_run(db, service, user, calendar_id, args.dir)
            print(f"dry run: {report['total']} events, {report['changed']} would change, "
                  f"{report['blockers']} blocker(s). Report: {report['path']}")
            return 1 if report["blockers"] else 0
        except rw.RewriteRefused as err:
            print(f"REFUSED: {err}", file=sys.stderr)
            return 3
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
