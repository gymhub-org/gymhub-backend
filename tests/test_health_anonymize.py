"""Tests for scripts/health_anonymize.py using synthetic input (no network)."""

import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "health_anonymize.py"
spec = importlib.util.spec_from_file_location("health_anonymize", SCRIPT)
anon = importlib.util.module_from_spec(spec)
sys.modules["health_anonymize"] = anon
spec.loader.exec_module(anon)

REAL_USER = "112233445566778899"
REAL_LEGACY = "ABC123"
REAL_POINT = "2026443605080188808"
REAL_EMAIL = "jane.doe@gmail.com"
REAL_LAT = "40.4168123"
REAL_LON = "-3.7038456"

IDENTITY = {
    "label": "identity",
    "request": {
        "method": "GET",
        "url": "https://health.googleapis.com/v4/users/me/identity",
        "body": None,
    },
    "status": 200,
    "headers": {
        "content-type": "application/json",
        "date": "Sat, 12 Dec 2026 10:00:00 GMT",
    },
    "body": {
        "name": "users/me/identity",
        "legacyUserId": REAL_LEGACY,
        "healthUserId": REAL_USER,
    },
}

EXERCISES = {
    "label": "exercise_list_page1",
    "request": {
        "method": "GET",
        "url": (
            "https://health.googleapis.com/v4/users/me/dataTypes/exercise/dataPoints"
            '?pageSize=25&filter=exercise.interval.civil_start_time >= "2026-11-13"'
        ),
        "body": None,
    },
    "status": 200,
    "headers": {},
    "body": {
        "dataPoints": [
            {
                "name": f"users/{REAL_USER}/dataTypes/exercise/dataPoints/{REAL_POINT}",
                "dataSource": {
                    "recordingMethod": "ACTIVELY_MEASURED",
                    "device": {"displayName": "Jane's Watch", "manufacturer": "Google"},
                },
                "exercise": {
                    "interval": {
                        "startTime": "2026-11-20T08:15:00Z",
                        "startUtcOffset": "3600s",
                        "endTime": "2026-11-20T09:00:00Z",
                        "endUtcOffset": "3600s",
                        "civilStartTime": {
                            "date": {"year": 2026, "month": 11, "day": 20},
                            "time": {"hours": 9, "minutes": 15},
                        },
                    },
                    "displayName": "Morning run with Jane",
                    "metricsSummary": {"caloriesKcal": 410.5, "steps": "5200"},
                },
            }
        ],
        "nextPageToken": "CAESBwjnoZ7XBhgB",
    },
}

TCX = f"""<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase>
  <Activities>
    <Activity Sport="Running">
      <Id>2026-11-20T08:15:00.000Z</Id>
      <Lap StartTime="2026-11-20T08:15:00.000Z">
        <Track>
          <Trackpoint>
            <Time>2026-11-20T08:15:01.000Z</Time>
            <Position>
              <LatitudeDegrees>{REAL_LAT}</LatitudeDegrees>
              <LongitudeDegrees>{REAL_LON}</LongitudeDegrees>
            </Position>
            <AltitudeMeters>655.4</AltitudeMeters>
            <HeartRateBpm><Value>120</Value></HeartRateBpm>
          </Trackpoint>
          <Trackpoint>
            <Time>2026-11-20T08:15:02.000Z</Time>
            <Position>
              <LatitudeDegrees>40.4168999</LatitudeDegrees>
              <LongitudeDegrees>-3.7038999</LongitudeDegrees>
            </Position>
            <AltitudeMeters>655.9</AltitudeMeters>
          </Trackpoint>
        </Track>
      </Lap>
      <Creator><Name>Jane's Pixel Watch</Name><UnitId>4455667788</UnitId></Creator>
    </Activity>
  </Activities>
</TrainingCenterDatabase>
"""

TCX_ENVELOPE = {
    "label": "exercise_tcx_attempt1",
    "request": {
        "method": "GET",
        "url": (
            "https://health.googleapis.com/v4/users/me/dataTypes/exercise/"
            f"dataPoints/{REAL_POINT}:exportExerciseTcx?alt=media"
        ),
        "body": None,
    },
    "status": 200,
    "headers": {"content-type": "application/vnd.garmin.tcx+xml"},
    "body_text": TCX,
}

ROLLUP = {
    "label": "rollup_steps",
    "request": {
        "method": "POST",
        "url": "https://health.googleapis.com/v4/users/me/dataTypes/steps/dataPoints:dailyRollUp",
        "body": {
            "range": {
                "start": {"date": {"year": 2026, "month": 12, "day": 6}},
                "end": {"date": {"year": 2026, "month": 12, "day": 13}},
            },
            "windowSizeDays": 1,
        },
    },
    "status": 200,
    "headers": {},
    "body": {
        "rollupDataPoints": [
            {
                "civilStartTime": {"date": {"year": 2026, "month": 12, "day": 6}},
                "civilEndTime": {"date": {"year": 2026, "month": 12, "day": 7}},
                "steps": {"countSum": "8123"},
            }
        ]
    },
}

PROBE = {
    "label": "history_probe_5y",
    "request": {
        "method": "POST",
        "url": "https://health.googleapis.com/v4/users/me/dataTypes/steps/dataPoints:dailyRollUp",
        "body": {
            "range": {
                "start": {"date": {"year": 2021, "month": 12, "day": 13}},
                "end": {"date": {"year": 2021, "month": 12, "day": 20}},
            },
            "windowSizeDays": 1,
        },
    },
    "status": 200,
    "headers": {},
    "body": {},
}


def all_envelopes():
    return copy.deepcopy(
        {
            "01_identity.json": IDENTITY,
            "02_exercise_list_page1.json": EXERCISES,
            "03_exercise_tcx_attempt1.json": TCX_ENVELOPE,
            "04_rollup_steps.json": ROLLUP,
            "05_history_probe_5y.json": PROBE,
        }
    )


def leaks_for(envelopes):
    outputs, anonymizer = anon.build_fixtures(envelopes)
    return outputs, anonymizer, anon.find_leaks(outputs, anonymizer)


def test_ids_emails_and_names_are_replaced():
    envelopes = all_envelopes()
    envelopes["01_identity.json"]["body"]["contactEmail"] = REAL_EMAIL
    envelopes["01_identity.json"]["body"]["email"] = REAL_EMAIL
    outputs, _, problems = leaks_for(envelopes)
    joined = "\n".join(outputs.values())
    assert problems == []
    for original in (REAL_USER, REAL_LEGACY, REAL_POINT, REAL_EMAIL, "Jane"):
        assert original not in joined
    assert "CAESBwjnoZ7XBhgB" not in joined


def test_fakes_keep_shape_and_are_consistent():
    outputs, _, _ = leaks_for(all_envelopes())
    identity = json.loads(outputs["01_identity.json"])["body"]
    assert len(identity["healthUserId"]) == len(REAL_USER)
    assert identity["healthUserId"].isdigit()
    assert len(identity["legacyUserId"]) == len(REAL_LEGACY)
    assert identity["name"] == "users/me/identity"
    point = json.loads(outputs["02_exercise_list_page1.json"])["body"]["dataPoints"][0]
    # The same user id is replaced by the same fake in resource names.
    assert point["name"].startswith(f"users/{identity['healthUserId']}/")
    fake_point = point["name"].rsplit("/", 1)[-1]
    assert len(fake_point) == len(REAL_POINT) and fake_point != REAL_POINT
    # And the TCX request URL reuses the data-point fake.
    tcx_url = json.loads(outputs["03_exercise_tcx_attempt1.json"])["request"]["url"]
    assert f"dataPoints/{fake_point}:exportExerciseTcx" in tcx_url


def test_structure_and_types_are_preserved():
    envelopes = all_envelopes()
    outputs, _, _ = leaks_for(envelopes)

    def shape(value):
        if isinstance(value, dict):
            return {k: shape(v) for k, v in value.items()}
        if isinstance(value, list):
            return [shape(v) for v in value]
        return type(value).__name__

    for name, envelope in envelopes.items():
        assert shape(json.loads(outputs[name])) == shape(envelope)


def test_dates_shift_by_one_fixed_offset_anchored_to_2026_01_01():
    outputs, anonymizer, _ = leaks_for(all_envelopes())
    # Earliest main-capture date (2026-11-13, the filter start) -> 2026-01-01.
    assert anonymizer.shift.days == (anon.ANCHOR_DATE - anon.date(2026, 11, 13)).days
    point = json.loads(outputs["02_exercise_list_page1.json"])["body"]["dataPoints"][0]
    interval = point["exercise"]["interval"]
    assert interval["startTime"] == "2026-01-08T08:15:00Z"  # +7 days, same time
    assert interval["startUtcOffset"] == "3600s"
    assert interval["civilStartTime"]["date"] == {"year": 2026, "month": 1, "day": 8}
    assert interval["civilStartTime"]["time"] == {"hours": 9, "minutes": 15}
    request = json.loads(outputs["02_exercise_list_page1.json"])["request"]
    assert '>= "2026-01-01"' in request["url"]


def test_history_probes_do_not_move_the_anchor():
    envelopes = all_envelopes()
    shift_with_probe = anon.compute_shift_days(envelopes)
    del envelopes["05_history_probe_5y.json"]
    assert anon.compute_shift_days(envelopes) == shift_with_probe


def test_percent_encoded_request_urls_are_decoded_on_load(tmp_path):
    envelope = copy.deepcopy(EXERCISES)
    envelope["request"]["url"] = (
        "https://health.googleapis.com/v4/users/me/dataTypes/exercise/dataPoints"
        "?filter=exercise.interval.civil_start_time+%3E%3D+%222026-11-13%22"
    )
    (tmp_path / "01_exercise.json").write_text(json.dumps(envelope))
    loaded = anon.load_envelopes(tmp_path)["01_exercise.json"]
    assert '>= "2026-11-13"' in loaded["request"]["url"]
    outputs, _ = anon.build_fixtures({"01_exercise.json": loaded})
    assert "2026-11-13" not in outputs["01_exercise.json"]


def test_response_date_header_is_neutralized():
    outputs, _, _ = leaks_for(all_envelopes())
    headers = json.loads(outputs["01_identity.json"])["headers"]
    assert headers["date"] == anon.FAKE_HTTP_DATE
    assert headers["content-type"] == "application/json"


def test_tcx_coordinates_become_a_synthetic_track_with_same_structure():
    outputs, _, problems = leaks_for(all_envelopes())
    tcx = json.loads(outputs["03_exercise_tcx_attempt1.json"])["body_text"]
    assert problems == []
    assert REAL_LAT not in tcx and REAL_LON not in tcx
    assert "40.4168" not in tcx and "-3.7038" not in tcx
    assert tcx.count("<Trackpoint>") == TCX.count("<Trackpoint>")
    lats = [float(v) for v in re.findall(r"<LatitudeDegrees>([^<]+)<", tcx)]
    lons = [float(v) for v in re.findall(r"<LongitudeDegrees>([^<]+)<", tcx)]
    assert len(lats) == len(lons) == 2
    assert all(abs(v - anon.SYNTH_CENTER_LAT) < 0.01 for v in lats)
    assert all(abs(v - anon.SYNTH_CENTER_LON) < 0.01 for v in lons)
    assert "<HeartRateBpm><Value>120</Value></HeartRateBpm>" in tcx
    assert "<Id>2026-01-08T08:15:00.000Z</Id>" in tcx
    assert "4455667788" not in tcx and "Jane" not in tcx


def test_json_coordinates_are_replaced():
    envelope = {
        "label": "route",
        "request": {"method": "GET", "url": "https://x/users/me/route", "body": None},
        "status": 200,
        "headers": {},
        "body": {"points": [{"latitude": 40.4168123, "longitude": -3.7038456}] * 3},
    }
    outputs, _, problems = leaks_for({"01_route.json": envelope})
    body = json.loads(outputs["01_route.json"])["body"]
    assert problems == []
    assert len(body["points"]) == 3
    assert "40.4168123" not in outputs["01_route.json"]
    assert body["points"][0]["latitude"] != body["points"][1]["latitude"]


def test_output_is_deterministic():
    first, _ = anon.build_fixtures(all_envelopes())
    second, _ = anon.build_fixtures(all_envelopes())
    assert first == second


def test_leak_check_flags_surviving_originals():
    outputs, anonymizer, _ = leaks_for(all_envelopes())
    tampered = dict(outputs)
    tampered["01_identity.json"] += f"\n{REAL_USER}"
    assert any("original value" in p for p in anon.find_leaks(tampered, anonymizer))

    tampered = dict(outputs)
    tampered["03_exercise_tcx_attempt1.json"] += f"\n{REAL_LAT}"
    assert any("coordinate" in p for p in anon.find_leaks(tampered, anonymizer))

    tampered = dict(outputs)
    tampered["01_identity.json"] += "\nsomeone@gmail.com"
    assert any("email" in p for p in anon.find_leaks(tampered, anonymizer))


def test_run_writes_nothing_when_leak_check_fails(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "01_identity.json").write_text(json.dumps(IDENTITY))
    out = tmp_path / "out"
    monkeypatch.setattr(anon, "find_leaks", lambda *_: ["forced failure"])
    assert anon.run(raw, out) == 1
    assert not out.exists()


def test_run_end_to_end(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    for name, envelope in all_envelopes().items():
        (raw / name).write_text(json.dumps(envelope))
    out = tmp_path / "out"
    assert anon.run(raw, out) == 0
    written = sorted(p.name for p in out.glob("*.json"))
    assert written == sorted(all_envelopes())
    assert REAL_USER not in "".join(p.read_text() for p in out.glob("*.json"))


def test_run_without_captures_returns_error(tmp_path):
    assert anon.run(tmp_path / "missing", tmp_path / "out") == 2


@pytest.mark.parametrize(
    ("original", "digits_only"),
    [("123456", True), ("AB-12_cd", False), ("x7", False)],
)
def test_shape_like_keeps_length_and_separators(original, digits_only):
    fake = anon._shape_like(original, 7)
    assert len(fake) == len(original)
    assert fake.isdigit() == digits_only
    for i, ch in enumerate(original):
        if not ch.isalnum():
            assert fake[i] == ch


def test_tcx_placeholder_ids_keep_their_shape():
    text = "<Creator><UnitId>0</UnitId><ProductID>0</ProductID></Creator>"
    result = anon.Anonymizer(0).anonymize_tcx(text)
    assert result == text


def _device_envelope(display_name, manufacturer):
    return {
        "label": "exercise_list_page1",
        "request": {"method": "GET", "url": "https://x/users/me/e", "body": None},
        "status": 200,
        "headers": {},
        "body": {
            "dataPoints": [
                {
                    "dataSource": {
                        "device": {
                            "displayName": display_name,
                            "manufacturer": manufacturer,
                        }
                    }
                }
            ]
        },
    }


def test_public_device_brand_is_kept_and_does_not_trigger_leak_check():
    envelope = _device_envelope("Pixel Watch 4", "Google")
    outputs, anonymizer = anon.build_fixtures({"01_a.json": envelope})
    device = json.loads(outputs["01_a.json"])["body"]["dataPoints"][0]["dataSource"][
        "device"
    ]
    assert device == {"displayName": "Pixel Watch 4", "manufacturer": "Google"}
    assert anon.find_leaks(outputs, anonymizer) == []


def test_user_chosen_device_name_is_replaced_and_still_checked():
    envelope = _device_envelope("Jane's Watch", "Google")
    outputs, anonymizer = anon.build_fixtures({"01_a.json": envelope})
    assert "Jane" not in outputs["01_a.json"]
    assert "Jane's Watch" in anonymizer.sensitive_values
    tampered = {"01_a.json": outputs["01_a.json"] + "Jane's Watch"}
    assert any("original value" in p for p in anon.find_leaks(tampered, anonymizer))


def test_allowlisted_value_outside_device_fields_is_not_exempt():
    envelope = _device_envelope("Pixel Watch 4", "Google")
    envelope["body"]["dataPoints"][0]["exercise"] = {"displayName": "Google"}
    outputs, _ = anon.build_fixtures({"01_a.json": envelope})
    point = json.loads(outputs["01_a.json"])["body"]["dataPoints"][0]
    assert point["exercise"]["displayName"] != "Google"


def test_tcx_creator_name_allowlist_is_exact():
    anonymizer = anon.Anonymizer(0)
    kept = "<Creator><Name>Google Pixel Watch 4</Name></Creator>"
    assert anonymizer.anonymize_tcx(kept) == kept
    replaced = anonymizer.anonymize_tcx("<Creator><Name>Jane Watch</Name></Creator>")
    assert "Jane" not in replaced
