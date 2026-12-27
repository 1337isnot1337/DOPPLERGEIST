"""Focused checks for persistent harmonic-group review labels.

These use no audio, network or flight data; they only exercise the annotation
contract and, when present, a real job's persisted event reviews.
"""
import json
from pathlib import Path
import shutil

import pytest

from dopplergeist.event_reviews import write_reviews
from dopplergeist.group_reviews import (
    GroupReviewError, apply_group_review, group_ids_for_curve, group_review_map,
    group_review_selection, read_group_reviews, target_group_ids,
    write_group_reviews,
)

REAL_JOB = Path("/tmp/opencode/dg-ui-jobs/9ef986070d754a8c9ff2269be239ecd3")
TARGET_GROUPS = ("anchored-6f95b5bff4480349", "anchored-c08268ead12a7b7c")


def _events():
    return [
        {"event_id": "good-1", "harmonic_group_id": "group-good"},
        {"event_id": "good-2", "harmonic_group_id": "group-good"},
        {"event_id": "bad-1", "harmonic_group_id": "group-bad"},
        {"event_id": "bad-2", "harmonic_group_id": "group-bad"},
        {"event_id": "mixed-1", "harmonic_group_id": "group-mixed"},
        {"event_id": "mixed-2", "harmonic_group_id": "group-mixed"},
        {"event_id": "none-1", "harmonic_group_id": "group-none"},
        {"event_id": "single-bad"},
    ]


def _write_event_labels(job_dir):
    write_reviews(job_dir, {
        "good-1": {"label": "confirmed"},
        "good-2": {"label": "confirmed"},
        "bad-1": {"label": "false_positive"},
        "bad-2": {"label": "false_positive"},
        "mixed-1": {"label": "confirmed"},
        "mixed-2": {"label": "false_positive"},
        "single-bad": {"label": "false_positive"},
    })


def test_seed_from_event_reviews_without_writing(tmp_path):
    _write_event_labels(tmp_path)
    events = _events()

    reviews = read_group_reviews(tmp_path, events)

    assert reviews["schema_version"] == 1
    assert set(reviews["groups"]) == {"group-good", "group-bad", "single-bad"}
    assert reviews["groups"]["group-good"] == {"real_curve": "good", "target": False}
    assert reviews["groups"]["group-bad"] == {"real_curve": "bad", "target": False}
    assert "group-mixed" not in reviews["groups"]
    assert "group-none" not in reviews["groups"]

    mapping = group_review_map(tmp_path, events)
    assert mapping["group-good"] == {"real_curve": "good", "target": False, "note": ""}
    assert mapping["group-bad"] == {"real_curve": "bad", "target": False, "note": ""}
    assert mapping["single-bad"] == {"real_curve": "bad", "target": False, "note": ""}
    assert "group-mixed" not in mapping

    assert group_ids_for_curve(tmp_path, "good", events) == ["group-good"]
    assert group_ids_for_curve(tmp_path, "bad", events) == ["group-bad", "single-bad"]
    assert target_group_ids(tmp_path, events) == []
    assert group_review_selection(tmp_path, events) == {
        "good": ["group-good"],
        "bad": ["group-bad", "single-bad"],
        "target": [],
    }
    assert not (tmp_path / "group-reviews.json").exists()


def test_existing_file_takes_precedence_over_event_seed(tmp_path):
    _write_event_labels(tmp_path)
    write_group_reviews(tmp_path, {
        "group-good": {"real_curve": "bad", "target": False},
    })

    reviews = read_group_reviews(tmp_path, _events())

    assert set(reviews["groups"]) == {"group-good"}
    assert reviews["groups"]["group-good"]["real_curve"] == "bad"


def test_apply_roundtrip_targets_and_unreviewed_removal(tmp_path):
    known = {"group-a", "group-b", "group-c"}

    applied = apply_group_review(
        tmp_path, known, "group-b", "bad", False, "steady tone")
    applied = apply_group_review(
        tmp_path, known, "group-a", "good", True, "clear Doppler curve")
    applied = apply_group_review(tmp_path, known, "group-c", "good", False)

    assert list(applied["groups"]) == ["group-a", "group-b", "group-c"]
    assert applied["groups"]["group-a"]["real_curve"] == "good"
    assert applied["groups"]["group-a"]["target"] is True
    assert applied["groups"]["group-a"]["note"] == "clear Doppler curve"
    assert applied["groups"]["group-b"]["real_curve"] == "bad"
    assert applied["groups"]["group-b"]["note"] == "steady tone"
    assert "note" not in applied["groups"]["group-c"]
    assert target_group_ids(tmp_path) == ["group-a"]
    assert group_ids_for_curve(tmp_path, "good") == ["group-a", "group-c"]
    assert group_ids_for_curve(tmp_path, "bad") == ["group-b"]

    cleared = apply_group_review(tmp_path, known, "group-a", "unreviewed", False)
    assert list(cleared["groups"]) == ["group-b", "group-c"]
    assert target_group_ids(tmp_path) == []
    on_disk = json.loads((tmp_path / "group-reviews.json").read_text())
    assert on_disk == cleared
    assert on_disk["schema_version"] == 1
    assert set(on_disk) == {"schema_version", "groups", "updated_utc"}


def test_write_drops_unreviewed_and_sorts_group_keys(tmp_path):
    value = write_group_reviews(tmp_path, {
        "group-z": {"real_curve": "bad", "target": False},
        "group-a": {"real_curve": "unreviewed", "target": False},
        "group-m": {"real_curve": "good", "target": False},
    })

    assert list(value["groups"]) == ["group-m", "group-z"]
    on_disk = json.loads((tmp_path / "group-reviews.json").read_text())
    assert "group-a" not in on_disk["groups"]
    assert list(on_disk["groups"]) == ["group-m", "group-z"]
    assert on_disk["updated_utc"].endswith("Z")


@pytest.mark.parametrize(("real_curve", "target"), [
    ("bad", True),
    ("unreviewed", True),
    ("good", 1),
    ("good", "yes"),
    ("good", None),
    ("maybe", False),
])
def test_invalid_labels_are_rejected(tmp_path, real_curve, target):
    with pytest.raises(GroupReviewError):
        apply_group_review(tmp_path, {"group-a"}, "group-a", real_curve, target)


def test_unknown_group_is_rejected(tmp_path):
    with pytest.raises(GroupReviewError, match="Unknown group"):
        apply_group_review(tmp_path, {"group-a"}, "group-missing", "good", False)


def test_note_length_and_type_are_bounded(tmp_path):
    accepted = apply_group_review(
        tmp_path, {"group-a"}, "group-a", "good", False, "x" * 2000)
    assert len(accepted["groups"]["group-a"]["note"]) == 2000

    with pytest.raises(GroupReviewError, match="2000"):
        apply_group_review(
            tmp_path, {"group-a"}, "group-a", "good", False, "x" * 2001)
    with pytest.raises(GroupReviewError, match="text"):
        apply_group_review(
            tmp_path, {"group-a"}, "group-a", "good", False, 123)


def test_corrupt_or_unknown_group_review_file_fails_closed(tmp_path):
    path = tmp_path / "group-reviews.json"

    path.write_text("{")
    with pytest.raises(GroupReviewError, match="unreadable"):
        read_group_reviews(tmp_path)

    path.write_text(json.dumps({"schema_version": 1, "groups": []}))
    with pytest.raises(GroupReviewError, match="shape"):
        read_group_reviews(tmp_path)

    path.write_text(json.dumps({
        "schema_version": 1, "groups": {}, "unexpected": True,
    }))
    with pytest.raises(GroupReviewError, match="shape"):
        read_group_reviews(tmp_path)

    path.write_text(json.dumps({
        "schema_version": 2, "groups": {},
    }))
    with pytest.raises(GroupReviewError, match="shape"):
        read_group_reviews(tmp_path)

    path.write_text(json.dumps({
        "schema_version": 1,
        "groups": {"group-a": {"real_curve": "good", "target": False, "extra": 1}},
    }))
    with pytest.raises(GroupReviewError, match="Invalid review entry"):
        read_group_reviews(tmp_path)

    path.write_text(json.dumps({
        "schema_version": 1,
        "groups": {"group-a": {"real_curve": "bad", "target": True}},
    }))
    with pytest.raises(GroupReviewError, match="target requires"):
        read_group_reviews(tmp_path)


def test_real_job_seed_map_when_available(tmp_path):
    result_path = REAL_JOB / "result.json"
    reviews_path = REAL_JOB / "event-reviews.json"
    if not result_path.is_file() or not reviews_path.is_file():
        pytest.skip(f"real job fixtures are not available under {REAL_JOB}")

    shutil.copyfile(result_path, tmp_path / "result.json")
    shutil.copyfile(reviews_path, tmp_path / "event-reviews.json")
    events = json.loads((tmp_path / "result.json").read_text())["events"]

    mapping = group_review_map(tmp_path, events)

    for group_id in TARGET_GROUPS:
        assert group_id in mapping, f"target group was not seeded: {group_id}"
        assert mapping[group_id] == {
            "real_curve": "good",
            "target": False,
            "note": "",
        }
    assert not (tmp_path / "group-reviews.json").exists()
