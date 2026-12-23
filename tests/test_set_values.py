"""Set value normalization shared by the REST API and the Calendar import (audit H3)."""
import pytest

from app.set_values import expand_set_value, normalize_set_value_piece


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10", "10"),
        ("0", "0"),  # boundary: lowest valid
        ("0.5", "0.5"),
        ("42.5", "42.5"),
        ("42'5", "42.5"),  # Spanish decimal apostrophe, as in Calendar descriptions
        ("42,5", "42.5"),  # decimal comma
        (" 45 ", "45"),
    ],
)
def test_normalize_accepts_finite_non_negative_numbers(raw, expected):
    assert normalize_set_value_piece(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", " ", "-5", "+5", "abc", "1e999", "1e5", "inf", "nan", "4 5", "1.2.3", "42.", ".5", "9" * 400],
)
def test_normalize_rejects_everything_else(raw):
    assert normalize_set_value_piece(raw) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10", ["10"]),
        ("45-50", ["45", "50"]),
        ("45/40", ["45", "40"]),
        ("42'5", ["42.5"]),
        ("42'5-45'5", ["42.5", "45.5"]),
        ("0", ["0"]),
        (" 45 - 50 ", ["45", "50"]),
    ],
)
def test_expand_splits_on_dash_or_slash_and_normalizes_each_piece(value, expected):
    assert expand_set_value(value) == expected


@pytest.mark.parametrize(
    "value",
    ["", "--", "-", "-5", "45-", "-45-50", "abc", "45-abc", "1e999", "inf", "nan", "45--50"],
)
def test_expand_rejects_malformed_values(value):
    with pytest.raises(ValueError):
        expand_set_value(value)
