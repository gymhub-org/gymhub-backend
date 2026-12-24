"""The SQL search returns exactly what the in-Python search did, on the real library and the owner's exercises."""
import pytest

from app import catalog, models
from app.catalog.models import ExerciseName
from reference_search import _rank
from reference_search import search_exercises as reference
from test_catalog_import import owner, run  # noqa: F401  (fixture and helper)
from test_catalog_translations import spanish  # noqa: F401
from test_owner_mapping import owner_db  # noqa: F401  (fixture)

pytestmark = pytest.mark.anyio


@pytest.fixture
def full_catalog(owner):  # noqa: F811
    """Owner exercises + the imported library + the Spanish names, as production will have them."""
    catalog.seed_muscles(owner)
    run(owner)
    catalog.load_translations(owner, "es")
    owner.commit()
    return owner


QUERIES = ["", "press", "banca", "press banca", "PRESS  de   bánca", "sentadilla", "curl", "remo con", "ab",
           "abdominales", "pecho", "dumbbell", "mancuerna", "zzzz", "-", "3/4", "x", "polea"]


def comparable(page):
    return page.total, [(h.exercise.id, h.display_name) for h in page.items]


def same_matched_names(db, text, locale, new, old):
    """The matched name may differ only between aliases of the same rank (the old search picked one of them
    by chance, the new one by name): both must be a best row of that exercise."""
    from app.catalog.names import normalize  # noqa: PLC0415

    words = normalize(text).split()
    for a, b in zip(new.items, old.items):
        if a.matched_name == b.matched_name:
            continue
        ranks = []
        for name in (a.matched_name, b.matched_name):
            row = db.query(ExerciseName).filter_by(exercise_id=a.exercise.id, name=name).first()
            ranks.append(_rank(row, normalize(text), words, locale))
        assert ranks[0] == ranks[1], (text, a.matched_name, b.matched_name)


@pytest.mark.parametrize("locale", ["en", "es"])
def test_every_query_gives_the_same_pages_as_the_python_search(full_catalog, locale):
    db = full_catalog
    checked = 0
    for text in QUERIES:
        for kwargs in ({}, {"include_pending": True}, {"equipment": "barbell"}):
            for limit, offset in ((20, 0), (7, 5), (5, 1000)):
                new = catalog.search_exercises(db, text, locale, limit=limit, offset=offset, **kwargs)
                old = reference(db, text, locale, limit=limit, offset=offset, **kwargs)
                assert comparable(new) == comparable(old), (text, kwargs, limit, offset)
                if text:
                    same_matched_names(db, text, locale, new, old)
                checked += 1
    assert checked == len(QUERIES) * 3 * 3


def test_filtering_by_muscle_matches_too(full_catalog):
    db = full_catalog
    for muscle in db.query(models.Muscle).all():
        new = catalog.search_exercises(db, "press", "en", muscle_id=muscle.id, limit=100)
        old = reference(db, "press", "en", muscle_id=muscle.id, limit=100)
        assert comparable(new) == comparable(old), muscle.name
        same_matched_names(db, "press", "en", new, old)


def test_the_request_locale_ranks_its_own_names_first(full_catalog):
    db = full_catalog
    first = catalog.search_exercises(db, "banca", "es", limit=3).items
    assert first and "banca" in catalog.names.normalize(first[0].matched_name or first[0].display_name)


def test_a_page_loads_only_its_exercises(full_catalog):
    from sqlalchemy import event  # noqa: PLC0415

    db = full_catalog
    loaded = []

    def count(_conn, _cursor, statement, *_a):
        loaded.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", count)
    try:
        page = catalog.search_exercises(db, "press", "en", limit=5)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", count)
    assert len(page.items) == 5 and page.total > 5
    # the whole catalog is never selected: the exercise rows come from one query limited to the page
    assert not [s for s in loaded if s.lstrip().startswith("SELECT exercises.id, exercises.name") and "LIMIT" not in s
                and " IN (" not in s]
    assert db.query(ExerciseName).count() > 700
