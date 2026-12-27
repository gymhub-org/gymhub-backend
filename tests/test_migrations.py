"""``app.migrate`` and the Alembic revisions.

Every test runs on SQLite. With ``MIGRATION_TEST_DATABASE_URL`` set to an empty PostgreSQL database whose
user may drop the ``public`` schema (CI does this), they also run there.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app import account, models
from app.database import Base
from app.db_migrations import __file__ as migrations_package
from app.migrate import migrate, upgrade_schema
from tests.schema_snapshot import differences, snapshot
from tests.test_account_deletion import _rows_per_table, _seed

POSTGRES_URL = os.getenv("MIGRATION_TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parent.parent
QUERY_INDEXES = {
    "ix_workouts_user_start",
    "ix_exercise_sets_workout",
    "ix_exercise_sets_exercise",
    "ix_sleep_logs_user_date",
    "ix_daily_health_user_date",
}


def _wipe_postgres() -> None:
    engine = create_engine(POSTGRES_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def new_database(request, tmp_path):
    """A factory of engines on an empty database (one at a time on PostgreSQL)."""
    engines = []

    def make(name="db"):
        if request.param == "sqlite":
            engine = create_engine(f"sqlite:///{tmp_path}/{name}.db")
        else:
            if not POSTGRES_URL:
                pytest.skip("MIGRATION_TEST_DATABASE_URL is not set")
            _wipe_postgres()
            engine = create_engine(POSTGRES_URL)
        engines.append(engine)
        return engine

    yield make
    for engine in engines:
        engine.dispose()


def _head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(Path(migrations_package).parent))
    return ScriptDirectory.from_config(config).get_current_head()


def _version(engine) -> str:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_a_new_database_gets_the_schema_of_the_models(new_database):
    engine = new_database()

    migrate(engine)

    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"include_object": lambda obj, name, type_, *_: type_ != "index"}
        )
        assert compare_metadata(context, Base.metadata) == [], "a model change needs a revision"
    names = {i["name"] for t in inspect(engine).get_table_names() for i in inspect(engine).get_indexes(t)}
    assert QUERY_INDEXES | {"ix_muscles_slug", "ix_exercises_slug"} <= names
    assert _version(engine) == _head()


def test_deleting_an_account_leaves_no_row_of_it(new_database):
    """On PostgreSQL the foreign keys are enforced, so the order of the deletes matters."""
    engine = new_database()
    migrate(engine)
    with Session(engine) as db:
        db.add_all([models.User(email="a@test.com"), models.User(email="b@test.com")])
        db.commit()
        mine, other = _seed(db, "a@test.com"), _seed(db, "b@test.com")
        others = _rows_per_table(db, other)

        account.delete_rows(db, mine)

        assert not any(_rows_per_table(db, mine).values())
        assert _rows_per_table(db, other) == others


def test_running_it_again_changes_nothing(new_database):
    engine = new_database()
    migrate(engine)
    before = snapshot(engine)

    migrate(engine)

    assert differences(before, snapshot(engine)) == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM muscles WHERE name = 'cardio'")).scalar() == 1


def test_a_database_without_a_version_is_adopted_and_keeps_its_rows(new_database):
    engine = new_database()
    migrate(engine)
    expected = snapshot(engine)
    engine = new_database("legacy")
    with engine.connect() as conn:
        upgrade_schema(conn, "0001")  # what the startup code of v1.3.x had created
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("DROP TABLE weight_logs"))
        conn.execute(text("ALTER TABLE users DROP COLUMN height_cm"))
        conn.execute(text("DROP INDEX ix_workouts_user_start"))
        conn.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u1', 'old@test.com', 0)"))

    migrate(engine)

    actual = snapshot(engine)
    assert actual.keys() == expected.keys()
    assert actual["users"]["columns"].keys() == expected["users"]["columns"].keys()
    assert actual["workouts"]["indexes"] == expected["workouts"]["indexes"]
    assert _version(engine) == _head()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT email FROM users")).scalar() == "old@test.com"


@pytest.mark.skipif(not POSTGRES_URL, reason="needs MIGRATION_TEST_DATABASE_URL (PostgreSQL)")
def test_a_v1_0_0_database_ends_with_the_schema_of_a_new_one():
    _wipe_postgres()
    engine = create_engine(POSTGRES_URL)
    migrate(engine)
    expected = snapshot(engine)
    engine.dispose()

    _wipe_postgres()
    old = create_engine(POSTGRES_URL)
    fixture = (ROOT / "tests" / "fixtures" / "schema_v1_0_0.sql").read_text()
    with old.begin() as conn:
        conn.exec_driver_sql(fixture)
    migrate(old)

    # v1.0.0 had password logins: its nullable column is left in place.
    assert differences(expected, snapshot(old)) == [
        "users.hashed_password: expected None, got ('VARCHAR', True, 'None')"
    ]
    old.dispose()


def test_the_baseline_refuses_to_downgrade(new_database):
    from alembic import command
    from alembic.config import Config

    engine = new_database()
    migrate(engine)
    config = Config()
    config.set_main_option("script_location", str(Path(migrations_package).parent))
    with engine.connect() as conn:
        config.attributes["connection"] = conn
        with pytest.raises(NotImplementedError):
            command.downgrade(config, "base")
    assert "users" in inspect(engine).get_table_names()


def test_importing_the_application_leaves_the_database_alone(tmp_path):
    """Migrations run once, in ``app.migrate``, never in each worker."""
    database = tmp_path / "untouched.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{database}"}

    subprocess.run([sys.executable, "-c", "import app.main"], cwd=ROOT, env=env, check=True)

    assert not database.exists() or inspect(create_engine(f"sqlite:///{database}")).get_table_names() == []


def test_python_m_app_migrate_prepares_the_configured_database(tmp_path):
    database = tmp_path / "cli.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{database}"}

    subprocess.run([sys.executable, "-m", "app.migrate"], cwd=ROOT, env=env, check=True)

    engine = create_engine(f"sqlite:///{database}")
    assert _version(engine) == _head()
