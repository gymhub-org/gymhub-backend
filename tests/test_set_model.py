"""Dual-write of the legacy ``value`` / ``measurement`` pair (spec 2.5, PR 1d)."""
import pytest

from app.set_model import TRACKING_TYPES, format_number, legacy_pair


def test_the_tracking_types_are_the_five_of_the_spec():
    assert TRACKING_TYPES == ("weight_reps", "reps", "duration", "weight_duration", "cardio")


@pytest.mark.parametrize(
    ("number", "text"),
    [(45.0, "45"), (42.5, "42.5"), (0, "0"), (0.0, "0"), (1200, "1200"), (0.1 + 0.2, "0.3"), (12, "12")],
)
def test_format_number_has_no_trailing_zero_or_float_noise(number, text):
    assert format_number(number) == text


@pytest.mark.parametrize(
    ("tracking_type", "fields", "expected"),
    [
        ("weight_reps", {"reps": 10, "weight_kg": 40.0}, ("40", "kg")),
        ("weight_reps", {"reps": 8, "weight_kg": 42.5}, ("42.5", "kg")),
        ("weight_reps", {"reps": 8, "weight_kg": 0.0}, ("0", "kg")),
        ("reps", {"reps": 10}, ("10", "reps")),
        ("reps", {"reps": 8, "weight_kg": 10.0}, ("8", "reps")),  # the count stays the legacy value
        ("duration", {"duration_s": 20.0}, ("20", "s")),
        ("weight_duration", {"weight_kg": 10.0, "duration_s": 30.0}, ("10", "kg")),
        ("cardio", {"duration_s": 1800.0}, ("30", "min")),
        ("cardio", {"duration_s": 90.0, "distance_m": 5000.0}, ("1.5", "min")),
        ("cardio", {"distance_m": 5000.0}, ("5000", "m")),
    ],
)
def test_legacy_pair_per_tracking_type(tracking_type, fields, expected):
    assert legacy_pair(tracking_type, **fields) == expected


@pytest.mark.parametrize(
    ("tracking_type", "fields"),
    [("weight_reps", {"reps": 10}), ("reps", {}), ("duration", {"reps": 3}), ("cardio", {}), ("nope", {"reps": 1})],
)
def test_legacy_pair_rejects_fields_that_do_not_fit_the_type(tracking_type, fields):
    with pytest.raises(ValueError):
        legacy_pair(tracking_type, **fields)
