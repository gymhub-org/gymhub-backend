"""Load a translation file (catalog spec, phase 4b) into the catalog.

Dry run by default; ``--apply`` writes. Reads only ``app/catalog/data/translations/<locale>.json``.

    python scripts/load_translations.py --locale es
    python scripts/load_translations.py --locale es --apply
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main(argv=None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--locale", required=True)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = parser.parse_args(argv)

    from app import catalog

    if session_factory is None:
        from app.database import SessionLocal as session_factory
    db = session_factory()
    try:
        report = catalog.load_translations(db, args.locale, dry_run=not args.apply).to_dict()
    finally:
        db.close()
    report["missing"] = len(report["missing"])
    print(json.dumps(report, indent=2), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
