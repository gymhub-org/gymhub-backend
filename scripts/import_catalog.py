"""Import the vendored exercise library into the catalog (catalog spec, phase 4a).

Dry run by default: everything is computed and rolled back, and the report says what would change.
``--apply`` writes. Take a ``pg_dump`` first and review the dry-run report with the owner; the
rollback is the dump plus this report. Reads only the vendored snapshot, never the network.
``--apply`` also loads the shipped translations (Spanish names and steps) for what it imported.

    python scripts/import_catalog.py --report /tmp/catalog-import-dry-run.json
    python scripts/import_catalog.py --apply --report /tmp/catalog-import-applied.json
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
    parser.add_argument("--snapshot", type=Path, help="snapshot file (default: app/catalog/data/free-exercise-db.json)")
    parser.add_argument("--report", type=Path, required=True, help="where to write the JSON report")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")

    from app import catalog

    if session_factory is None:
        from app.database import SessionLocal as session_factory
    db = session_factory()
    try:
        report = catalog.import_catalog(db, catalog.FreeExerciseDbSource(args.snapshot), dry_run=not args.apply).to_dict()
    finally:
        db.close()
    if args.apply:
        # The translations are loaded by the application at start, which an import does not trigger: load
        # them now so the exercises just imported have their Spanish names and steps right away (idempotent).
        report["translations"] = {
            locale: {k: v for k, v in r.to_dict().items() if k != "missing"} | {"missing": len(r.missing)}
            for locale, r in catalog.load_all_translations(session_factory).items()
        }
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in report.items()
              if isinstance(v, (list, dict, int)) and not isinstance(v, bool)}
    print(("APPLIED" if args.apply else "DRY RUN (nothing written)"), counts, file=sys.stderr)
    if report["low_link_rate"]:
        print(f"WARNING: only {report['link_rate']:.0%} of the existing exercises were linked", file=sys.stderr)
    return 1 if (report["conflicts"] or report["missing_muscles"] or report["unknown_values"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
