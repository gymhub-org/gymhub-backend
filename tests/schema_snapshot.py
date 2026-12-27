"""A comparable description of a database schema (used to check that two upgrade paths agree)."""
from sqlalchemy import inspect


def snapshot(engine) -> dict:
    """``{table: {columns, primary_key, foreign_keys, unique, indexes}}``, without constraint names or order."""
    inspector = inspect(engine)
    tables = {}
    for table in inspector.get_table_names():
        if table == "alembic_version":
            continue
        indexes = inspector.get_indexes(table)
        tables[table] = {
            "columns": {
                c["name"]: (str(c["type"]), c["nullable"], str(c["default"]))
                for c in inspector.get_columns(table)
            },
            "primary_key": sorted(inspector.get_pk_constraint(table)["constrained_columns"]),
            "foreign_keys": sorted(
                (
                    tuple(f["constrained_columns"]),
                    f["referred_table"],
                    f.get("options", {}).get("ondelete") or "",
                )
                for f in inspector.get_foreign_keys(table)
            ),
            "unique": sorted(tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)),
            "indexes": sorted({(tuple(i["column_names"]), bool(i["unique"])) for i in indexes}),
        }
    return tables


def differences(expected: dict, actual: dict) -> list[str]:
    """One line per difference between two snapshots."""
    found = [f"missing table {t}" for t in expected.keys() - actual.keys()]
    found += [f"extra table {t}" for t in actual.keys() - expected.keys()]
    for table in sorted(expected.keys() & actual.keys()):
        for part, value in expected[table].items():
            other = actual[table][part]
            if part == "columns":
                for column in sorted(value.keys() | other.keys()):
                    if value.get(column) != other.get(column):
                        found.append(f"{table}.{column}: expected {value.get(column)}, got {other.get(column)}")
            elif value != other:
                found.append(f"{table} {part}: expected {value}, got {other}")
    return found
