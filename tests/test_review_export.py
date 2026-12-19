"""Checks for the read-only per-job review summary export."""
import csv
import io
import json

from dopplergeist.group_merges import merged_id_for
from dopplergeist.review_export import (
    CSV_COLUMNS, GROUP_QUALITY_FIELDS, build_review_export, review_export_csv,
)

JOB_ID = "0123456789abcdef0123456789abcdef"


def write_job(tmp_path, *, with_media=True, with_reviews=True, source_hash="a" * 64):
    directory = tmp_path / "job"
    (directory / "discovery").mkdir(parents=True)
    events = [
        {
            "event_id": "event-1",
            "start_s": 0.0,
            "end_s": 10.0,
            "band_hz": [100.0, 200.0],
            "harmonic_group_id": "group-a",
            "ridge": [
                {"time_s": 0.0, "frequency_hz": 100.0},
                {"time_s": 1.0, "frequency_hz": 110.0},
                {"time_s": 2.0, "frequency_hz": 120.0},
                {"time_s": 5.0, "frequency_hz": 140.0},
                {"time_s": 6.0, "frequency_hz": 150.0},
                {"time_s": 7.0, "frequency_hz": 160.0},
                {"time_s": 8.0, "frequency_hz": 170.0},
                {"time_s": 9.0, "frequency_hz": 180.0},
                {"time_s": 10.0, "frequency_hz": 190.0},
            ],
            "quality": {"median_contrast": 3.2, "hop_s": 0.5},
        },
        {
            "event_id": "event-2",
            "start_s": 20.0,
            "end_s": 30.0,
            "band_hz": [300.0, 400.0],
            "harmonic_group_id": "group-b",
            "ridge": [
                {"time_s": 20.0, "frequency_hz": 300.0},
                {"time_s": 21.0, "frequency_hz": 310.0},
                {"time_s": 24.0, "frequency_hz": 340.0},
            ],
            "quality": {"median_contrast": 2.5},
        },
    ]
    result_value = {
        "schema_version": 1,
        "job_id": JOB_ID,
        "status": "inconclusive",
        "reason_code": "insufficient_evidence",
        "recording": {"source_sha256": source_hash, "duration_s": 60.0,
                      "sample_rate_hz": 4000, "channels": 1, "source_format": "wav"},
        "events": events,
    }
    (directory / "result.json").write_text(json.dumps(result_value))
    if with_reviews:
        (directory / "event-reviews.json").write_text(json.dumps({
            "schema_version": 1,
            "labels": {
                "event-1": {"label": "false_positive", "note": "steady wind, fan"},
                "event-2": {"label": "confirmed", "note": "clear pass"},
            },
        }))
    if with_media:
        (directory / "discovery/event-media.json").write_text(json.dumps({
            "schema_version": 1,
            "events": {
                "event-1": {
                    "image": "event-1.png",
                    "ridge_csv": "event-1.csv",
                    "audio": {"raw": "event-1-audio.wav", "band_limited": "event-1-band.wav"},
                },
                "event-2": {"image": "../outside.png", "ridge_csv": "/tmp/outside.csv"},
            },
            "groups": {
                "group-a": {
                    "quality": {
                        "shared_observation_fraction": 0.1,
                        "harmonic_support": 3,
                        "time_overlap_fraction": 0.5,
                        "frequency_span_ratio": 12.5,
                        "flagged_ridges": 2,
                        "plausibility_score": 0.8,
                    },
                    "grouping_basis": "shared observation times",
                    "physical_source_multiplicity": "unresolved",
                },
                "group-b": {"ridges": 1},
            },
        }))
    return directory


def test_export_joins_events_reviews_group_evidence_and_media(tmp_path):
    directory = write_job(tmp_path)
    before_result = (directory / "result.json").read_bytes()
    before_reviews = (directory / "event-reviews.json").read_bytes()

    value = build_review_export(directory)
    assert value["schema_version"] == 1
    assert value["job_id"] == JOB_ID
    assert value["source_sha256"] == "a" * 64
    assert len(value["events"]) == 2

    first = value["events"][0]
    assert first["event_id"] == "event-1"
    assert first["group_id"] == "group-a"
    assert first["band_hz"] == [100.0, 200.0]
    assert first["review"] == {"label": "false_positive", "note": "steady wind, fan"}
    assert first["quality"]["median_contrast"] == 3.2
    assert first["group_evidence"]["quality"] == {
        "shared_observation_fraction": 0.1,
        "harmonic_support": 3,
        "time_overlap_fraction": 0.5,
        "frequency_span_ratio": 12.5,
        "flagged_ridges": 2,
        "plausibility_score": 0.8,
    }
    assert first["group_evidence"]["grouping_basis"] == "shared observation times"
    assert first["group_evidence"]["physical_source_multiplicity"] == "unresolved"
    assert first["shape"]["warning"] == "gap"
    assert first["shape"]["gap_count"] == 1
    assert first["shape"]["max_gap_s"] == 3.0
    assert first["shape"]["gap_threshold_s"] == 1.0
    assert first["media"] == {
        "image": "discovery/event-1.png",
        "ridge_csv": "discovery/event-1.csv",
        "audio": {"raw": "discovery/event-1-audio.wav",
                  "band_limited": "discovery/event-1-band.wav"},
    }

    second = value["events"][1]
    assert second["group_evidence"] == {}
    assert second["media"]["image"] is None
    assert second["media"]["ridge_csv"] is None
    # A short ridge with a gap is still flagged; only reversal detection is skipped.
    assert second["shape"]["warning"] == "gap"
    assert second["shape"]["gap_count"] == 1
    assert second["shape"]["reversals"] == 0

    # Building the export neither rewrites the result nor the labels.
    assert (directory / "result.json").read_bytes() == before_result
    assert (directory / "event-reviews.json").read_bytes() == before_reviews


def test_export_csv_has_stable_columns_and_review_fields(tmp_path):
    directory = write_job(tmp_path)
    rows = list(csv.DictReader(io.StringIO(review_export_csv(directory))))
    assert len(rows) == 2
    assert rows[0].keys() == set(CSV_COLUMNS)
    assert rows[0]["event_id"] == "event-1"
    assert rows[0]["group_id"] == "group-a"
    assert rows[0]["review_label"] == "false_positive"
    assert rows[0]["review_note"] == "steady wind, fan"
    assert rows[0]["source_sha256"] == "a" * 64
    for name in GROUP_QUALITY_FIELDS:
        assert rows[0][name] == str(({
            "shared_observation_fraction": 0.1,
            "harmonic_support": 3,
            "time_overlap_fraction": 0.5,
            "frequency_span_ratio": 12.5,
            "flagged_ridges": 2,
            "plausibility_score": 0.8,
        })[name])
    assert rows[0]["grouping_basis"] == "shared observation times"
    assert rows[0]["physical_source_multiplicity"] == "unresolved"
    assert rows[0]["shape_warning"] == "gap"
    assert rows[0]["gap_count"] == "1"
    assert rows[0]["image_path"] == "discovery/event-1.png"
    assert rows[0]["ridge_csv_path"] == "discovery/event-1.csv"
    assert rows[0]["raw_audio_path"] == "discovery/event-1-audio.wav"
    assert rows[0]["band_limited_audio_path"] == "discovery/event-1-band.wav"
    assert rows[1]["review_label"] == "confirmed"
    assert rows[1]["shape_warning"] == "gap"


def test_export_handles_missing_reviews_media_and_recording_hash(tmp_path):
    directory = write_job(tmp_path, with_media=False, with_reviews=False)
    result_value = json.loads((directory / "result.json").read_text())
    result_value.pop("recording")
    (directory / "result.json").write_text(json.dumps(result_value))
    (directory / "input.json").write_text(json.dumps({"sha256": "b" * 64}))

    value = build_review_export(directory)
    assert value["source_sha256"] == "b" * 64
    first = value["events"][0]
    assert first["review"] == {"label": "unreviewed", "note": ""}
    assert first["group_evidence"] == {}
    assert first["media"] == {}
    assert first["shape"]["warning"] == "gap"
    rows = list(csv.DictReader(io.StringIO(review_export_csv(directory))))
    assert rows[0]["review_label"] == "unreviewed"
    assert rows[0]["image_path"] == ""


def test_export_rejects_media_paths_outside_the_job(tmp_path):
    directory = write_job(tmp_path)
    first = build_review_export(directory)["events"][1]
    assert first["media"] == {"image": None, "ridge_csv": None}


def test_export_uses_merged_group_id_and_manual_line(tmp_path):
    directory = write_job(tmp_path)
    merged_id = merged_id_for(["group-a", "group-b"])
    (directory / "group-merges.json").write_text(json.dumps({
        "schema_version": 1,
        "merges": [{"merged_id": merged_id,
                    "member_ids": ["group-a", "group-b"],
                    "created_utc": "2026-01-01T00:00:00Z"}],
    }))
    (directory / "manual-lines.json").write_text(json.dumps({
        "schema_version": 1,
        "lines": {merged_id: {
            "f0_hz": 120.0, "speed_mps": 120.0, "slant_range_m": 4000.0,
            "cpa_receive_s": 2500.0, "user_assisted": True,
            "updated_utc": "2026-01-01T00:00:00Z",
        }},
    }))
    value = build_review_export(directory)

    assert value["group_merges"][0]["merged_id"] == merged_id
    assert value["manual_lines"][merged_id]["f0_hz"] == 120.0
    for event in value["events"]:
        assert event["group_id"] in {"group-a", "group-b"}
        assert event["merged_group_id"] == merged_id
        assert event["manual_line"]["cpa_receive_s"] == 2500.0

    rows = list(csv.DictReader(io.StringIO(review_export_csv(directory))))
    assert rows[0]["merged_group_id"] == merged_id
    assert rows[0]["manual_line"] == "yes"
    assert rows[0]["manual_f0_hz"] == "120.0"
