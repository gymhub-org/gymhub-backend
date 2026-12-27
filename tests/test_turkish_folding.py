"""Turkish dotted and dotless i fold to the same letter, so names are found however they are typed."""
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import catalog, models
from app.catalog.names import normalize
from app.migrate import upgrade_schema
from tests.test_migrations import new_database  # noqa: F401 - fixture


@pytest.mark.parametrize("spelling", ["sırt çekişi", "SIRT ÇEKİŞİ", "Sirt Cekisi", "sirt çekişi"])
def test_every_casing_of_a_turkish_name_folds_to_the_same_text(spelling):
    assert normalize(spelling) == "sirt cekisi"


@pytest.mark.anyio
@pytest.mark.parametrize("query", ["sırt", "SIRT", "Sirt", "ÇEKİŞİ"])
async def test_search_finds_a_turkish_name_regardless_of_case(client, auth_headers, db, sample_muscle, query):
    db.add(models.Exercise(name="Sırt çekişi", muscle_id=sample_muscle.id))
    db.commit()

    found = await client.get("/exercises/search", params={"q": query}, headers=auth_headers)

    assert [item["name"] for item in found.json()["items"]] == ["Sırt çekişi"]


def test_names_stored_before_the_fold_are_recomputed(new_database):  # noqa: F811
    engine = new_database()
    with engine.connect() as conn:
        upgrade_schema(conn, "0010")
    with Session(engine) as db:
        muscle = models.Muscle(name="sirt grubu")
        db.add(muscle)
        db.flush()
        db.add(models.Exercise(name="Sırt çekişi", muscle_id=muscle.id))
        db.commit()
    with engine.begin() as conn:
        conn.execute(text("UPDATE exercise_names SET normalized = 's rt cekisi'"))

    with engine.connect() as conn:
        upgrade_schema(conn)

    with Session(engine) as db:
        assert catalog.resolve_exercise(db, "SIRT ÇEKİŞİ", locale="es").status == "matched"
