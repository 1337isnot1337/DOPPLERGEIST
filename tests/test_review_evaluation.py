"""Software checks for saved review-label export and coverage counts.

The fixture contains only temporary metadata files. It has no audio, media
content or aircraft tracks and is not real-world detection or accuracy evidence.
"""
import csv
import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/evaluate_review_labels.py"
SPEC = importlib.util.spec_from_file_location("evaluate_review_labels", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def make_event(event_id, group_id, start_s, times, frequencies, *, hop_s=0.25,
               band_hz=(80.0, 220.0), quality=None):
    values = {"hop_s": hop_s, "support_fraction": 0.9}
    values.update(quality or {})
    return {
        "event_id": event_id,
        "harmonic_group_id": group_id,
        "start_s": start_s,
        "end_s": start_s + times[-1],
        "band_hz": list(band_hz),
        "ridge": [
            {"time_s": start_s + time_s, "frequency_hz": frequency_hz, "weight": 3.0}
            for time_s, frequency_hz in zip(times, frequencies)
        ],
        "quality": values,
    }


def fixture_events():
    return [
        make_event(
            "e-gap", "g1", 0.0,
            [0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13],
            [200, 190, 180, 170, 160, 150, 140, 130, 120, 110, 100, 90],
            hop_s=0.5, band_hz=(80.0, 210.0),
            quality={"median_contrast": 4.5},
        ),
        make_event(
            "e-clean", "g1", 20.0, list(range(10)),
            [210 - 10 * index for index in range(10)], hop_s=0.5,
            band_hz=(100.0, 220.0),
        ),
        make_event(
            "e-nonmono", "g2", 40.0, list(range(10)),
            [100, 110, 120, 130, 140, 130, 120, 110, 100, 90],
            hop_s=1.0, band_hz=(80.0, 160.0),
        ),
        make_event(
            "e-short", "g2", 60.0, list(range(5)),
            [300, 310, 320, 330, 340], hop_s=0.5, band_hz=(280.0, 360.0),
        ),
    ]


def write_job(root):
    job = root / "jobs" / "job-eval"
    discovery = job / "discovery"
    discovery.mkdir(parents=True)
    events = fixture_events()
    (job / "result.json").write_text(json.dumps({
        "schema_version": 1,
        "job_id": "job-eval",
        "status": "inconclusive",
        "coverage": {"search_complete": False, "data_status": "unavailable",
                     "limitations": ["fixture has no flight data"]},
        "events": events,
    }))
    (discovery / "discovery.json").write_text(json.dumps({
        "source_sha256": "0" * 64,
        "events": events,
        "proposals": [{
            "event_id": "g1",
            "start_s": 0.0,
            "end_s": 29.0,
            "band_hz": [80.0, 220.0],
            "raw_event_ids": ["e-gap", "e-clean"],
            "grouping_basis": "fixture measured trajectories",
            "source_identity": "unknown",
            "physical_source_multiplicity": "unresolved",
            "boundary_basis": "fixture measured support",
        }],
    }))
    (discovery / "event-media.json").write_text(json.dumps({
        "schema_version": 1,
        "events": {
            "e-gap": {
                "image": "e-gap.png",
                "ridge_csv": "e-gap.csv",
                "audio": {"raw": "e-gap-audio.wav", "band_limited": "e-gap-band.wav"},
            },
            "e-clean": {"image": "e-clean.png", "audio": {"raw": "e-clean-audio.wav"}},
            "e-nonmono": {"image": "e-nonmono.png"},
        },
        "groups": {
            "g1": {
                "ridges": 2,
                "image": "group-g1.png",
                "plot": {"start_s": 0.0, "end_s": 29.0, "frequency_hz": [80.0, 220.0],
                         "scale": "linear"},
                "quality": {"shared_observation_fraction": 0.5,
                            "harmonic_support": 1.0,
                            "time_overlap_fraction": 0.75,
                            "frequency_span_ratio": 2.75,
                            "flagged_ridges": 1,
                            "plausibility_score": 0.6},
            },
        },
    }))
    (job / "event-reviews.json").write_text(json.dumps({
        "schema_version": 1,
        "labels": {
            "e-gap": {"label": "confirmed", "note": "moving tone", "updated_utc": "2026-11-08T00:00:00Z"},
            "e-clean": {"label": "confirmed", "updated_utc": "2026-11-08T00:00:01Z"},
            "e-nonmono": {"label": "false_positive", "note": "reversing artifact",
                          "updated_utc": "2026-11-08T00:00:02Z"},
            "ghost": {"label": "false_positive", "updated_utc": "2026-11-08T00:00:03Z"},
        },
    }))
    return job


def test_export_event_table_summary_and_group_counts(tmp_path):
    job = write_job(tmp_path)
    output = tmp_path / "output"
    report = MODULE.export(job, output)

    assert report["schema_version"] == 1
    assert report["job_id"] == "job-eval"
    assert report["job_status"] == "inconclusive"
    assert report["job_result_coverage"]["data_status"] == "unavailable"
    assert "not independent ground truth" in report["scope_note"]
    summary = report["summary"]
    assert summary["total_events"] == 4
    assert summary["reviewed"] == 3
    assert summary["confirmed"] == 2
    assert summary["false_positive"] == 1
    assert summary["unreviewed"] == 1
    assert summary["flagged"] == 2
    agreement = summary["review_agreement"]
    assert agreement["reviewed_flagged"] == 2
    assert agreement["reviewed_flagged_fraction"] == pytest.approx(2 / 3)
    assert agreement["reviewed_unflagged"] == 1
    assert agreement["flagged"] == 2
    assert agreement["flagged_reviewed"] == 2
    assert agreement["flagged_reviewed_fraction"] == 1.0
    assert agreement["flagged_false_positive"] == 1
    assert agreement["flagged_false_positive_fraction"] == 0.5
    assert agreement["unflagged_false_positive"] == 0
    assert summary["groups"] == {
        "total": 2, "with_reviews": 2, "fully_reviewed": 1, "with_confirmed": 1,
        "with_false_positive": 1, "with_flags": 2, "with_group_proposal": 1,
        "with_group_media": 1,
    }

    groups = {row["harmonic_group_id"]: row for row in report["per_group"]}
    assert groups["g1"] == {
        "harmonic_group_id": "g1", "total_events": 2, "reviewed": 2,
        "confirmed": 2, "false_positive": 0, "unreviewed": 0, "flagged": 1,
        "gap_flagged": 1, "non_monotonic_flagged": 0, "review_fraction": 1.0,
        "flag_fraction": 0.5, "with_media_record": 2,
        "group_proposal_present": True, "group_media_present": True,
    }
    assert groups["g2"] == {
        "harmonic_group_id": "g2", "total_events": 2, "reviewed": 1,
        "confirmed": 0, "false_positive": 1, "unreviewed": 1, "flagged": 1,
        "gap_flagged": 0, "non_monotonic_flagged": 1, "review_fraction": 0.5,
        "flag_fraction": 0.5, "with_media_record": 1,
        "group_proposal_present": False, "group_media_present": False,
    }

    events = {event["event_id"]: event for event in report["events"]}
    assert events["e-gap"]["flags"]["gap"] is True
    assert events["e-gap"]["flags"]["gap_count"] == 1
    assert events["e-gap"]["flags"]["flagged"] is True
    assert events["e-gap"]["flags"]["reason"] == "gap"
    assert events["e-gap"]["review"] == {
        "label": "confirmed", "note": "moving tone",
        "updated_utc": "2026-11-08T00:00:00Z",
    }
    assert events["e-gap"]["media"]["image"] == "discovery/e-gap.png"
    assert events["e-gap"]["media"]["audio"] == "discovery/e-gap-audio.wav"
    assert events["e-gap"]["media"]["record_present"] is True
    assert events["e-nonmono"]["flags"]["non_monotonic"] is True
    assert events["e-nonmono"]["flags"]["reversal_count"] > 0
    assert events["e-nonmono"]["flags"]["reason"] == "non_monotonic"
    assert events["e-short"]["flags"]["flagged"] is False
    assert events["e-clean"]["flags"]["gap"] is False
    assert events["e-clean"]["flags"]["flagged"] is False
    group = events["e-clean"]["group_evidence"]
    assert group["proposal"]["raw_event_ids"] == ["e-gap", "e-clean"]
    assert group["proposal"]["grouping_basis"] == "fixture measured trajectories"
    assert group["media"]["image"] == "discovery/group-g1.png"
    assert events["e-nonmono"]["group_evidence"] is None

    coverage = report["coverage"]
    assert coverage["files"] == {
        "result_json": True, "event_reviews_json": True,
        "discovery_json": True, "event_media_json": True,
    }
    assert coverage["events"] == {
        "result_events": 4, "discovery_events": 4, "exported_events": 4,
        "reviewed": 3, "review_fraction": 0.75, "with_media_record": 3,
        "with_image": 3, "with_audio": 2, "with_band_audio": 1,
        "with_group_proposal": 2, "with_group_media": 2,
    }
    assert coverage["groups"] == {
        "total": 2, "with_reviews": 2, "fully_reviewed": 1,
        "with_group_proposal": 1, "with_group_media": 1,
    }
    assert coverage["media_files"] == {
        "indexed": 8, "available_on_disk": 0, "missing_on_disk": 8,
    }
    consistency = report["artifact_consistency"]
    assert consistency["event_id_sets_match"] is True
    assert consistency["review_labels_without_exported_event"] == ["ghost"]
    assert any("ghost" in warning or "review label" in warning for warning in report["warnings"])
    assert any("media file" in warning for warning in report["warnings"])


def test_csv_shape_and_flat_values(tmp_path):
    job = write_job(tmp_path)
    output = tmp_path / "output"
    MODULE.export(job, output)

    with (output / "review-events.csv").open(newline="") as stream:
        reader = csv.DictReader(stream)
        rows = {row["event_id"]: row for row in reader}
        fields = reader.fieldnames

    assert len(rows) == 4
    for name in ("event_id", "harmonic_group_id", "start_s", "end_s", "band_low_hz",
                 "band_high_hz", "quality_hop_s", "gap_flag", "shape_flag",
                 "flagged", "review_label", "image_path", "group_raw_event_ids",
                 "group_shared_observation_fraction", "group_plausibility_score"):
        assert name in fields
    gap = rows["e-gap"]
    assert gap["gap_flag"] == "true"
    assert gap["shape_flag"] == "false"
    assert gap["flagged"] == "true"
    assert gap["flag_reason"] == "gap"
    assert gap["review_label"] == "confirmed"
    assert gap["review_note"] == "moving tone"
    assert gap["quality_median_contrast"] == "4.5"
    assert gap["image_path"] == "discovery/e-gap.png"
    assert gap["image_exists"] == "false"
    assert gap["group_proposal_present"] == "true"
    assert gap["group_raw_event_ids"] == "e-gap;e-clean"
    assert gap["group_shared_observation_fraction"] == "0.5"
    assert gap["group_harmonic_support"] == "1.0"
    assert gap["group_time_overlap_fraction"] == "0.75"
    assert gap["group_frequency_span_ratio"] == "2.75"
    assert gap["group_flagged_ridges"] == "1"
    assert gap["group_plausibility_score"] == "0.6"
    assert rows["e-nonmono"]["shape_flag"] == "true"
    assert rows["e-nonmono"]["review_label"] == "false_positive"
    assert rows["e-short"]["review_label"] == "unreviewed"
    assert rows["e-clean"]["group_plot_scale"] == "linear"


def test_missing_optional_artifacts_use_explicit_unreviewed_and_empty_coverage(tmp_path):
    job = tmp_path / "jobs" / "minimal"
    job.mkdir(parents=True)
    (job / "result.json").write_text(json.dumps({
        "schema_version": 1,
        "job_id": "minimal",
        "status": "conclusive",
        "events": [make_event("only", "group-only", 0.0, [0, 1, 2], [100, 110, 120],
                              hop_s=1.0)],
    }))
    output = tmp_path / "output"
    report = MODULE.export(job, output)

    assert report["summary"]["total_events"] == 1
    assert report["summary"]["reviewed"] == 0
    assert report["summary"]["unreviewed"] == 1
    assert report["summary"]["review_agreement"]["reviewed_flagged_fraction"] is None
    assert report["summary"]["review_agreement"]["flagged_reviewed_fraction"] is None
    assert report["events"][0]["present_in_discovery"] is None
    assert report["events"][0]["review"]["label"] == "unreviewed"
    assert report["events"][0]["media"]["record_present"] is False
    assert report["events"][0]["group_evidence"] is None
    assert report["coverage"]["files"] == {
        "result_json": True, "event_reviews_json": False,
        "discovery_json": False, "event_media_json": False,
    }
    assert report["coverage"]["media_files"] == {
        "indexed": 0, "available_on_disk": 0, "missing_on_disk": 0,
    }
    assert any("Discovery index is absent" in warning for warning in report["warnings"])
    assert any("Event media index is absent" in warning for warning in report["warnings"])
    assert any("No review-label file" in warning for warning in report["warnings"])

    with (output / "review-events.csv").open(newline="") as stream:
        row = next(csv.DictReader(stream))
    assert row["review_label"] == "unreviewed"
    assert row["image_path"] == ""
    assert row["group_proposal_present"] == "false"


def test_missing_corrupt_and_existing_inputs_fail_clearly(tmp_path):
    jobs = tmp_path / "jobs"
    (jobs / "empty").mkdir(parents=True)
    with pytest.raises(MODULE.EvaluationError, match="Missing result.json"):
        MODULE.export(jobs / "empty", tmp_path / "out-missing")

    (jobs / "empty" / "result.json").write_text("{")
    with pytest.raises(MODULE.EvaluationError, match="Unreadable result.json"):
        MODULE.export(jobs / "empty", tmp_path / "out-corrupt")

    job = write_job(tmp_path)
    (job / "event-reviews.json").write_text("{")
    with pytest.raises(MODULE.EvaluationError, match="Invalid review labels"):
        MODULE.export(job, tmp_path / "out-review")

    (job / "event-reviews.json").unlink()
    (job / "discovery" / "discovery.json").write_text("[")
    with pytest.raises(MODULE.EvaluationError, match="Unreadable discovery/discovery.json"):
        MODULE.export(job, tmp_path / "out-discovery")

    job = write_job(tmp_path / "third")
    (job / "discovery" / "event-media.json").write_text("[")
    with pytest.raises(MODULE.EvaluationError, match="Unreadable discovery/event-media.json"):
        MODULE.export(job, tmp_path / "out-media")

    job = write_job(tmp_path / "second")
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(MODULE.EvaluationError, match="already exists"):
        MODULE.export(job, existing)


def test_format_can_select_only_json_or_only_csv(tmp_path):
    job = write_job(tmp_path)
    json_output = tmp_path / "json-only"
    MODULE.export(job, json_output, ("json",))
    assert (json_output / "review-evaluation.json").is_file()
    assert not (json_output / "review-events.csv").exists()

    csv_output = tmp_path / "csv-only"
    MODULE.export(job, csv_output, ("csv",))
    assert (csv_output / "review-events.csv").is_file()
    assert not (csv_output / "review-evaluation.json").exists()


def test_main_reports_a_missing_job_without_creating_output(tmp_path, capsys):
    output = tmp_path / "output"
    code = MODULE.main([
        "--jobs", str(tmp_path / "jobs"), "--job", "absent", "--output", str(output),
    ])
    assert code == 2
    assert "Job directory is absent" in capsys.readouterr().err
    assert not output.exists()
