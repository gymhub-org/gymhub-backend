"""Pure metric functions of the set model: no database involved."""
import pytest

from app import set_metrics as m


def row(reps=None, weight_kg=None, duration_s=None, completed=True, key=("w", "e"), cardio=False):
    return m.SetRow(
        group=key, is_completed=completed, reps=reps, weight_kg=weight_kg,
        duration_s=duration_s, cardio_muscle=cardio,
    )


@pytest.mark.parametrize(
    "fields,kind",
    [
        (dict(reps=10, weight_kg=40.0), "load"),
        (dict(weight_kg=40.0), "legacy"),
        (dict(duration_s=30.0), "time"),
        (dict(weight_kg=20.0, duration_s=30.0), "time"),
        (dict(reps=10), "reps"),
        (dict(), None),
    ],
)
def test_classify(fields, kind):
    assert m.classify(row(**fields)) == kind


def test_load_is_reps_times_weight_for_completed_sets_only():
    rows = [row(reps=10, weight_kg=40.0), row(reps=8, weight_kg=50.0), row(reps=5, weight_kg=99.0, completed=False)]
    assert m.totals(rows).load_kg == 10 * 40 + 8 * 50


def test_legacy_volume_keeps_the_mean_times_four_formula():
    rows = [row(weight_kg=40.0), row(weight_kg=50.0), row(weight_kg=100.0, key=("w", "other"), completed=False)]
    assert m.totals(rows).legacy_kg == 45.0 * 4 + 100.0 * 4


def test_seconds_never_reach_the_kg_volume():
    t = m.totals([row(duration_s=60.0), row(reps=10, weight_kg=20.0)])
    assert t.time_s == 60.0
    assert t.volume_kg == 200.0


def test_reps_metric_only_counts_bodyweight_sets():
    t = m.totals([row(reps=12), row(reps=10, weight_kg=10.0)])
    assert t.reps == 12


def test_sets_count_completed_rows_and_skip_cardio_muscles():
    rows = [row(reps=5, weight_kg=10.0), row(reps=5, weight_kg=10.0, completed=False), row(duration_s=900.0, cardio=True)]
    t = m.totals(rows)
    assert t.sets == 1
    assert t.time_s == 900.0


def test_rows_without_any_field_contribute_nothing():
    t = m.totals([row()])
    assert (t.volume_kg, t.time_s, t.reps, t.sets) == (0.0, 0.0, 0, 1)


def test_metric_per_tracking_type():
    assert m.metric_for("weight_reps") == ("weight_kg", "kg")
    assert m.metric_for("weight_duration") == ("weight_kg", "kg")
    assert m.metric_for("reps") == ("reps", "reps")
    assert m.metric_for("duration") == ("duration_s", "s")
    assert m.metric_for("cardio") == ("duration_s", "s")
    assert m.metric_for(None) == ("weight_kg", "kg")
