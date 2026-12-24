"""Refresh the vendored free-exercise-db snapshot (catalog spec 2.10).

Downloads ``dist/exercises.json`` of ``yuhonas/free-exercise-db`` at the given commit, keeps the
strength-like categories without images, and writes ``app/catalog/data/free-exercise-db.json``
with a header that pins the upstream commit and the SHA-256 of the raw and the filtered content.
Prints what changed against the current snapshot. Refreshing is a deliberate PR a person reviews.

    python scripts/refresh_free_exercise_db.py --ref a304abf2afcf2d2e89db658431f2a1ae52b5ebf1
    python scripts/refresh_free_exercise_db.py --ref <sha> --from-file exercises.json   # no download
    python scripts/refresh_free_exercise_db.py --ref <sha> --check                      # do not write

``--ref`` must be a full 40-character commit SHA, never a branch.
"""
import argparse
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RAW_URL = "https://raw.githubusercontent.com/yuhonas/free-exercise-db/{ref}/dist/exercises.json"


def download(ref: str) -> bytes:
    with urllib.request.urlopen(RAW_URL.format(ref=ref), timeout=60) as response:  # nosec - fixed https host
        return response.read()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ref", required=True, help="upstream commit SHA (40 hex characters)")
    parser.add_argument("--from-file", type=Path, help="read this copy of dist/exercises.json instead of downloading")
    parser.add_argument("--output", type=Path, help="default: app/catalog/data/free-exercise-db.json")
    parser.add_argument("--check", action="store_true", help="print the summary and write nothing")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.ref):
        parser.error("--ref must be a full 40-character commit SHA")

    from app import catalog

    output = args.output or catalog.FREE_EXERCISE_DB_SNAPSHOT
    raw_bytes = args.from_file.read_bytes() if args.from_file else download(args.ref)
    snapshot = catalog.build_free_exercise_db_snapshot(
        json.loads(raw_bytes), commit=args.ref, raw_sha256=hashlib.sha256(raw_bytes).hexdigest()
    )
    previous = catalog.load_free_exercise_db_snapshot(output) if Path(output).exists() else None
    summary = catalog.diff_free_exercise_db_snapshots(previous, snapshot)
    print(json.dumps({"header": snapshot["header"], "diff": {
        k: (len(v) if isinstance(v, list) else v) for k, v in summary.items()}}, indent=2))
    if not args.check:
        Path(output).write_text(catalog.dump_free_exercise_db_snapshot(snapshot), encoding="utf-8")
        print(f"written: {output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
