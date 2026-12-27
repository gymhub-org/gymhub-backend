"""Analytics over the set model: legacy history must not change, new sets add metrics."""
from datetime import datetime, timedelta

import pytest

import analytics_fixture as fx
from app import models


def week_of(days_ago):
    return (datetime.utcnow() - timedelta(days=days_ago)).strftime("%G-W%V")


@pytest.fixture
def user(db, auth_headers):
    return db.query(models.User).filter(models.User.email == "user@test.com").first()


@pytest.fixture
def legacy(db, user):
    ex = fx.catalog(db)
    fx.legacy_sets(db, user, ex)
    return ex


@pytest.fixture
def mixed(db, user, legacy):
    fx.new_sets(db, user, legacy)
    return legacy


@pytest.mark.anyio
async def test_legacy_only_summary_is_unchanged(client, auth_headers, legacy):
    r = (await client.get("/analytics/summary?days=30", headers=auth_headers)).json()
    assert r["total_volume_kg"] == 820.0
    assert r["prev_total_volume_kg"] == 220.0
    assert r["workout_count"] == 3 and r["pr_count"] == 2
    assert r["total_sets"] == 5 and r["prev_total_sets"] == 1
    assert r["total_time_s"] == 0.0 and r["total_reps"] == 0


@pytest.mark.anyio
async def test_legacy_only_volume_trend_is_unchanged_and_marked_legacy(client, auth_headers, legacy):
    r = (await client.get("/analytics/volume-trend?days=90", headers=auth_headers)).json()
    assert [p["volume"] for p in r] == [220.0, 240.0, 580.0]
    assert {p["volume_kind"] for p in r} == {"legacy"}


@pytest.mark.anyio
async def test_legacy_only_muscle_balance_uses_the_same_estimate_as_the_totals(client, auth_headers, legacy):
    r = (await client.get("/analytics/muscle-balance?days=90", headers=auth_headers)).json()
    by_key = {(p["week"], p["muscle"]): p for p in r}
    assert sum(p["volume"] for p in r) == 220.0 + 240.0 + 580.0  # the volume trend of the same sets
    assert by_key[(week_of(3), "cuadriceps")]["volume"] == 400.0  # two sets averaging 100 kg, four series
    assert by_key[(week_of(3), "cuadriceps")]["sets"] == 2


@pytest.mark.anyio
async def test_mixed_summary_adds_load_time_reps_and_sets(client, auth_headers, mixed):
    r = (await client.get("/analytics/summary?days=30", headers=auth_headers)).json()
    assert r["total_volume_kg"] == 820.0 + 1170.0
    assert r["total_sets"] == 5 + 6
    assert r["total_time_s"] == 45.0 + 1800.0
    assert r["total_reps"] == 10


@pytest.mark.anyio
async def test_mixed_volume_trend_uses_load_for_new_sets(client, auth_headers, mixed):
    r = (await client.get("/analytics/volume-trend?days=90", headers=auth_headers)).json()
    newest = r[-1]
    assert newest["volume"] == 1170.0 and newest["volume_kind"] == "load"
    assert [p["volume_kind"] for p in r[:-1]] == ["legacy", "legacy", "legacy"]


@pytest.mark.anyio
async def test_cardio_never_enters_muscle_balance(client, auth_headers, mixed):
    r = (await client.get("/analytics/muscle-balance?days=90", headers=auth_headers)).json()
    assert "cardio-test" not in {p["muscle"] for p in r}
    chest = {p["week"]: p for p in r if p["muscle"] == "pecho"}[week_of(1)]
    assert chest["sets"] >= 6


@pytest.mark.anyio
async def test_muscle_balance_sets_total_matches_completed_strength_sets(client, auth_headers, mixed):
    r = (await client.get("/analytics/muscle-balance?days=90", headers=auth_headers)).json()
    # legacy completed: 3 bench + 2 squat + 1 bench (40d ago); new: 3 bench + pullup + 2 plank
    assert sum(p["sets"] for p in r) == 6 + 6


@pytest.mark.anyio
async def test_weight_progress_reports_metric_and_unit(client, auth_headers, mixed):
    ex = mixed
    r = (await client.get(f"/analytics/weight-progress?exercise_id={ex['bench'].id}&days=90", headers=auth_headers)).json()
    assert r[-1]["value"] == 60.0 and r[-1]["metric"] == "weight_kg" and r[-1]["unit"] == "kg"
    reps = (await client.get(f"/analytics/weight-progress?exercise_id={ex['pullup'].id}&days=90", headers=auth_headers)).json()
    assert reps == [{**reps[0], "value": 10.0, "metric": "reps", "unit": "reps"}]
    timed = (await client.get(f"/analytics/weight-progress?exercise_id={ex['plank'].id}&days=90", headers=auth_headers)).json()
    assert timed[0]["value"] == 25.0 and timed[0]["unit"] == "s"


@pytest.mark.anyio
async def test_max_lifts_follow_the_tracking_type(client, auth_headers, mixed):
    r = {x["exercise_name"]: x for x in (await client.get("/analytics/max-lifts", headers=auth_headers)).json()}
    assert (r["bench"]["max_value"], r["bench"]["measurement"]) == (60.0, "kg")
    assert (r["pullup"]["max_value"], r["pullup"]["measurement"]) == (10.0, "reps")
    assert (r["plank"]["max_value"], r["plank"]["measurement"]) == (25.0, "s")
    assert (r["run"]["max_value"], r["run"]["measurement"]) == (1800.0, "s")
    assert r["bench"]["metric"] == "weight_kg"


@pytest.mark.anyio
async def test_exercise_history_keeps_legacy_pair_and_adds_fields(client, auth_headers, mixed):
    r = (await client.get(f"/analytics/exercise-history/{mixed['run'].id}", headers=auth_headers)).json()
    assert r[0]["value"] == "30" and r[0]["measurement"] == "min"
    assert r[0]["duration_s"] == 1800.0 and r[0]["distance_m"] == 5000.0
    assert r[0]["metric"] == "duration_s" and r[0]["unit"] == "s"


@pytest.mark.anyio
async def test_analytics_require_authentication(client):
    for url in ["/analytics/summary", "/analytics/volume-trend", "/analytics/muscle-balance", "/analytics/max-lifts"]:
        assert (await client.get(url)).status_code == 401


@pytest.mark.anyio
async def test_other_users_sets_are_not_counted(client, auth_headers, user_b_headers, mixed):
    r = (await client.get("/analytics/summary?days=30", headers=user_b_headers)).json()
    assert r["total_sets"] == 0 and r["total_volume_kg"] == 0.0
