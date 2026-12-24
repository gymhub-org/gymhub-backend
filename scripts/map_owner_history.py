"""Map the owner's legacy exercise history to English catalog names (catalog spec, phase 2b).

Dry run by default: everything is computed and rolled back, and the report says what would change.
``--apply`` writes. Take a ``pg_dump`` first and review the dry-run report with the owner.

    python scripts/map_owner_history.py --report /tmp/owner-map-dry-run.json
    python scripts/map_owner_history.py --apply --report /tmp/owner-map-applied.json
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main(argv=None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run, nothing is written)")
    parser.add_argument("--dry-run", action="store_true", help="explicit dry run (the default)")
    parser.add_argument("--mapping", type=Path, help="mapping file (default: app/catalog/data/owner-exercises.json)")
    parser.add_argument("--report", type=Path, required=True, help="where to write the JSON report")
    parser.add_argument("--create-missing", action="append", default=[], metavar="LEGACY_NAME",
                        help="re-create this legacy exercise of the mapping if it is gone (repeatable); the others stay in not_found")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")

    from app import catalog

    if session_factory is None:
        from app.database import SessionLocal as session_factory
    db = session_factory()
    try:
        report = catalog.map_owner_history(db, catalog.load_owner_mapping(args.mapping), apply=args.apply, create_missing=args.create_missing)
    finally:
        db.close()
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {k: len(v) for k, v in report.items() if isinstance(v, list)}
    print(("APPLIED" if args.apply else "DRY RUN (nothing written)"), counts, file=sys.stderr)
    return 1 if report["conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
