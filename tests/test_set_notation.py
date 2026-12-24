"""Calendar set notation (catalog spec 2.5, phase 2c): tokenize first, interpret by tracking type."""
import pytest

from app import set_notation as n
from app.calendar_utils import parse_calendar_description

pytestmark = pytest.mark.filterwarnings("ignore")


def tok(a, b=None, au=None, bu=None):
    return {"a": a, "a_unit": au, "b": b, "b_unit": bu}


# ---- tokenizer: raw text only, no tracking type involved ----------------------------------------

TOKENIZE = [
    ("press banca 40x10, 45x10, 40x8", "press banca", [tok("40", "10"), tok("45", "10"), tok("40", "8")]),
    ("press banca 40x10; 45x10", "press banca", [tok("40", "10"), tok("45", "10")]),
    ("press banca 42,5x10, 45x8", "press banca", [tok("42.5", "10"), tok("45", "8")]),
    ("press banca 42'5x10", "press banca", [tok("42.5", "10")]),
    ("press banca 40kgx10", "press banca", [tok("40", "10", au="kg")]),
    ("press banca 40 kgx10", "press banca", [tok("40", "10", au="kg")]),
    ("plancha 3x20s", "plancha", [tok("3", "20", bu="s")]),
    ("dominadas 3x10", "dominadas", [tok("3", "10")]),
    ("dominadas 10, 8, 8", "dominadas", [tok("10"), tok("8"), tok("8")]),
    ("dominadas lastradas 10kgx8", "dominadas lastradas", [tok("10", "8", au="kg")]),
    ("farmer walk 20kgx30s", "farmer walk", [tok("20", "30", au="kg", bu="s")]),
    ("Press Banca 40X10", "press banca", [tok("40", "10")]),
    ("press banca 80x10 pr 90kg", "press banca", [tok("80", "10")]),
    ("cardio 30min 5.2km", "cardio", [tok("30", "5.2", au="min", bu="km")]),
    ("cardio 30 min 5,2 km", "cardio", [tok("30", "5.2", au="min", bu="km")]),
    ("cardio 12.5min 3'4km", "cardio", [tok("12.5", "3.4", au="min", bu="km")]),
    ("cardio 5.2km", "cardio", [tok("5.2", au="km")]),
    ("cardio 13min; 30min 5.2km", "cardio", [tok("13", au="min"), tok("30", "5.2", au="min", bu="km")]),
]


@pytest.mark.parametrize("text,name,tokens", TOKENIZE)
def test_tokenize_new_notation(text, name, tokens):
    assert n.tokenize(text) == (name, tokens)


LEGACY_TEXT = [
    "press banca 50kg", "press banca 50-55kg", "press banca 42.5kg", "remo agarre corto 50-55kg", "curl polea 20kg",
    "abdominales 12-25reps", "plancha 40s", "cardio 13min", "press banca x4", "sentadilla 80kg x4",
    "femoral30-25kg", "press banca", "sentadilla 80", "press banca 15kg-13kg",
    "cardio 13min", "cardio 13 min", "cardio 13-20min",
]


@pytest.mark.parametrize("text", LEGACY_TEXT)
def test_legacy_forms_are_not_new_notation(text):
    assert n.tokenize(text) is None


# ---- interpretation by tracking type -------------------------------------------------------------

def row(**fields):
    return {k: fields.get(k) for k in ("reps", "weight_kg", "duration_s", "distance_m")}


INTERPRET = [
    ("weight_reps", [tok("40", "10"), tok("45", "10"), tok("40", "8")],
     [row(reps=10, weight_kg=40.0), row(reps=10, weight_kg=45.0), row(reps=8, weight_kg=40.0)]),
    ("weight_reps", [tok("42.5", "8", au="kg")], [row(reps=8, weight_kg=42.5)]),
    ("reps", [tok("3", "10")], [row(reps=10)] * 3),
    ("reps", [tok("10"), tok("8"), tok("8")], [row(reps=10), row(reps=8), row(reps=8)]),
    ("reps", [tok("10", "8", au="kg")], [row(reps=8, weight_kg=10.0)]),
    ("duration", [tok("3", "20", bu="s")], [row(duration_s=20.0)] * 3),
    ("duration", [tok("20", bu=None), tok("25")], [row(duration_s=20.0), row(duration_s=25.0)]),
    ("weight_duration", [tok("20", "30", au="kg", bu="s")], [row(weight_kg=20.0, duration_s=30.0)]),
    ("weight_duration", [tok("20", "30")], [row(weight_kg=20.0, duration_s=30.0)]),
    (None, [tok("40", "10")], [row(reps=10, weight_kg=40.0)]),  # no tracking type counts as weight_reps
    ("cardio", [tok("30", "5.2", au="min", bu="km")], [row(duration_s=1800.0, distance_m=5200.0)]),
    ("cardio", [tok("5.2", au="km")], [row(distance_m=5200.0)]),
    ("cardio", [tok("13", au="min"), tok("20", "3", au="min", bu="km")], [row(duration_s=780.0), row(duration_s=1200.0, distance_m=3000.0)]),
]


@pytest.mark.parametrize("tracking,tokens,expected", INTERPRET)
def test_interpret_by_tracking_type(tracking, tokens, expected):
    got = n.interpret(tokens, tracking)
    assert [{k: r[k] for k in ("reps", "weight_kg", "duration_s", "distance_m")} for r in got] == expected


INVALID = [
    ("weight_reps", [tok("10")]),  # a weighted set needs weight and reps
    ("weight_reps", [tok("3", "20", bu="s")]),  # seconds are not reps
    ("reps", [tok("10", "8", au="s")]),
    ("reps", [tok("2.5", "10")]),  # 2.5 sets
    ("duration", [tok("3", "20", au="kg")]),
    ("duration", [tok("3", "20", bu="kg")]),
    ("weight_duration", [tok("20")]),
    ("cardio", [tok("3", "10")]),
    ("weight_reps", [tok("30", "5.2", au="min", bu="km")]),  # minutes and kilometres belong to cardio only
    ("duration", [tok("30", "5.2", au="min", bu="km")]),
    ("reps", [tok("5.2", au="km")]),
    ("cardio", [tok("30", "5.2", au="min", bu="kg")]),
    ("reps", [tok("0", "10")]),
    ("reps", [tok("101", "10")]),
    ("weight_reps", [tok("40", "1001")]),  # over the reps limit
    ("weight_reps", [tok("40", "10.5")]),  # reps are whole
]


@pytest.mark.parametrize("tracking,tokens", INVALID)
def test_tokens_that_do_not_fit_the_tracking_type_are_rejected(tracking, tokens):
    with pytest.raises(ValueError):
        n.interpret(tokens, tracking)


def test_cardio_rows_dual_write_minutes_or_metres():
    (r,) = n.interpret([tok("30", "5.2", au="min", bu="km")], "cardio")
    assert (r["value"], r["measurement"]) == ("30", "min")
    (r,) = n.interpret([tok("5.2", au="km")], "cardio")
    assert (r["value"], r["measurement"]) == ("5200", "m")


def test_interpreted_rows_carry_the_legacy_pair_for_the_dual_write():
    (r,) = n.interpret([tok("40", "10")], "weight_reps")
    assert (r["value"], r["measurement"]) == ("40", "kg")
    (r,) = n.interpret([tok("10", "8", au="kg")], "reps")
    assert (r["value"], r["measurement"]) == ("8", "reps")
    (r, _, _) = n.interpret([tok("3", "20", bu="s")], "duration")
    assert (r["value"], r["measurement"]) == ("20", "s")


# ---- write-back text -----------------------------------------------------------------------------

class S:
    def __init__(self, **kw):
        self.set_number = kw.pop("set_number", 1)
        self.reps = kw.get("reps")
        self.weight_kg = kw.get("weight_kg")
        self.duration_s = kw.get("duration_s")
        self.distance_m = kw.get("distance_m")


def test_format_prints_the_new_notation_only_for_sets_legacy_text_cannot_hold():
    assert n.format_sets([S(set_number=1, reps=10, weight_kg=40.0), S(set_number=2, reps=8, weight_kg=42.5)], "weight_reps") == "40x10, 42.5x8"
    assert n.format_sets([S(set_number=2, reps=8, weight_kg=40.0), S(set_number=1, reps=10, weight_kg=40.0)], None) == "40x10, 40x8"
    assert n.format_sets([S(reps=8, weight_kg=10.0)], "reps") == "10kgx8"
    assert n.format_sets([S(weight_kg=20.0, duration_s=30.0)], "weight_duration") == "20kgx30s"
    # legacy-shaped rows (no reps) and plain reps / seconds keep the legacy text
    assert n.format_sets([S(weight_kg=80.0)], "weight_reps") is None
    assert n.format_sets([S(reps=12)], "reps") is None
    assert n.format_sets([S(duration_s=40.0)], "duration") is None
    assert n.format_sets([S(reps=10, weight_kg=40.0), S(weight_kg=80.0)], "weight_reps") is None  # mixed: all legacy


def test_format_cardio_prints_minutes_and_kilometres_only_when_there_is_a_distance():
    assert n.format_sets([S(duration_s=1800.0, distance_m=5200.0)], "cardio") == "30min 5.2km"
    assert n.format_sets([S(duration_s=1860.0, distance_m=10250.0)], "cardio") == "31min 10.25km"
    assert n.format_sets([S(duration_s=780.0)], "cardio") is None  # stays the legacy "13min"
    assert n.format_sets([S(distance_m=5200.0)], "cardio") == "5.2km"
    both = [S(set_number=1, duration_s=780.0), S(set_number=2, duration_s=1200.0, distance_m=3000.0)]
    assert n.format_sets(both, "cardio") == "13min, 20min 3km"


# ---- the parser keeps the old behaviour for old lines -------------------------------------------

def _sets(db, text):
    return [
        {k: s.get(k) for k in ("muscle_name", "exercise_name", "value", "measurement", "is_completed", "tokens")}
        for s in parse_calendar_description(f"[GymHub]\n{text}", db)["sets"]
    ]


@pytest.fixture
def muscles(db):
    from app import models

    db.add_all(models.Muscle(name=m) for m in ("pecho", "espalda", "abdomen"))
    db.add(models.Muscle(name="cardio", kind="cardio"))
    db.commit()
    return db


@pytest.mark.parametrize(
    "line,expected",
    [
        ("Pecho - Press banca 45kg", [("press banca", "45", "kg")]),
        ("Pecho - Press banca 42.5kg", [("press banca", "42.5", "kg")]),
        ("Espalda - Remo agarre corto 50-55kg", [("remo agarre corto", "50", "kg"), ("remo agarre corto", "55", "kg")]),
        ("Abdomen - Abdominales 12-25reps", [("abdominales", "12", "reps"), ("abdominales", "25", "reps")]),
        ("Abdomen - Plancha 40s", [("plancha", "40", "s")]),
        ("Cardio - Cardio 13min", [("cardio", "13", "min")]),
    ],
)
def test_production_forms_parse_exactly_as_before(muscles, line, expected):
    got = _sets(muscles, line)
    assert [(s["exercise_name"], s["value"], s["measurement"]) for s in got] == expected
    assert all(s["tokens"] is None for s in got)


@pytest.mark.parametrize("line", ["Pecho - Press banca x4", "Pecho - Press banca 50kg x4", "Pecho - Sentadilla 80-85kg x3", "Pecho - Press banca X4"])
def test_the_x4_set_count_suffix_is_still_dropped(muscles, line):
    assert _sets(muscles, line) == []


def test_a_number_before_x_is_notation_not_a_dropped_suffix(muscles):
    (s,) = _sets(muscles, "Pecho - Press banca 40x10")
    assert s["exercise_name"] == "press banca" and s["tokens"] == [tok("40", "10")]
    assert s["value"] is None


def test_new_notation_entries_carry_raw_tokens_for_every_expanded_muscle(muscles):
    got = parse_calendar_description("[GymHub]\n✅ Pecho - Dominadas 3x10", muscles)["sets"]
    assert got[0]["is_completed"] is True and got[0]["tokens"] == [tok("3", "10")]
