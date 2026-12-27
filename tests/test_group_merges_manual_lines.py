"""Contract checks for merged groups and user-assisted manual lines.

These are software checks over local JSON documents; they use no audio, flight
data or synthetic field recordings.
"""
import json

import pytest

from dopplergeist.contracts import validate_event, validate_request, validate_result
from dopplergeist.group_merges import (
    GroupMergeError, create_group_merge, expand_group_id, logical_group_ids,
    merge_map, merged_id_for, read_group_merges, remove_group_merge,
)
from dopplergeist.manual_lines import (
    ManualLineError, manual_line_map, read_manual_lines, remove_manual_line,
    set_manual_line, validate_bounds, validate_parameters,
)

JOB_ID = "0123456789abcdef0123456789abcdef"


def test_deterministic_merge_roundtrip_and_unmerge(tmp_path):
    known = {"group-a", "group-b", "group-c"}
    merged_id = merged_id_for(["group-b", "group-a"])
    document = create_group_merge(tmp_path, ["group-b", "group-a"], known)

    assert merged_id == merged_id_for(["group-a", "group-b"])
    assert document["schema_version"] == 1
    assert document["merges"] == [{
        "merged_id": merged_id,
        "member_ids": ["group-a", "group-b"],
        "created_utc": document["merges"][0]["created_utc"],
    }]
    assert read_group_merges(tmp_path) == document
    assert merge_map(document["merges"]) == {"group-a": merged_id, "group-b": merged_id}
    assert logical_group_ids(known, document["merges"]) == ["group-c", merged_id]
    assert expand_group_id(merged_id, document["merges"]) == ["group-a", "group-b"]

    with pytest.raises(GroupMergeError, match="already merged"):
        create_group_merge(tmp_path, ["group-a", "group-c"], known)
    with pytest.raises(GroupMergeError, match="Unknown"):
        create_group_merge(tmp_path, ["group-a", "missing"], known)

    assert remove_group_merge(tmp_path, merged_id)["merges"] == []
    assert read_group_merges(tmp_path)["merges"] == []


def test_merge_document_is_validated(tmp_path):
    path = tmp_path / "group-merges.json"
    path.write_text("{")
    with pytest.raises(GroupMergeError, match="unreadable"):
        read_group_merges(tmp_path)

    merged_id = merged_id_for(["group-a", "group-b"])
    path.write_text(json.dumps({"schema_version": 1, "merges": [{
        "merged_id": "merged-wrong", "member_ids": ["group-a", "group-b"],
        "created_utc": "2026-01-01T00:00:00Z",
    }]}))
    with pytest.raises(GroupMergeError, match="does not match"):
        read_group_merges(tmp_path)

    path.write_text(json.dumps({"schema_version": 1, "merges": [
        {"merged_id": merged_id, "member_ids": ["group-a", "group-b"],
         "created_utc": "2026-01-01T00:00:00Z"},
        {"merged_id": merged_id_for(["group-b", "group-c"]),
         "member_ids": ["group-b", "group-c"], "created_utc": "2026-01-02T00:00:00Z"},
    ]}))
    with pytest.raises(GroupMergeError, match="two merges"):
        read_group_merges(tmp_path)


def test_manual_line_roundtrip_bounds_and_rejection(tmp_path):
    group_id = "merged-abc"
    line = {"f0_hz": 120.0, "speed_mps": 120.0, "slant_range_m": 4000.0,
            "cpa_receive_s": 2500.0}
    document = set_manual_line(tmp_path, group_id, line)

    assert document["lines"][group_id]["user_assisted"] is True
    assert manual_line_map(tmp_path)[group_id] == line
    assert read_manual_lines(tmp_path)["lines"][group_id]["updated_utc"].endswith("Z")

    assert validate_bounds(line, group_start=2062.0, group_end=3146.5,
                           band_hz=[75.0, 196.0]) == line
    with pytest.raises(ManualLineError, match="group band"):
        validate_bounds(dict(line, f0_hz=250.0), group_start=2062.0, group_end=3146.5,
                        band_hz=[75.0, 196.0])
    with pytest.raises(ManualLineError, match="group time"):
        validate_bounds(dict(line, cpa_receive_s=100.0), group_start=2062.0, group_end=3146.5,
                        band_hz=[75.0, 196.0])
    with pytest.raises(ManualLineError, match="speed_mps"):
        validate_parameters(dict(line, speed_mps=343.0))

    assert remove_manual_line(tmp_path, group_id)["lines"] == {}
    with pytest.raises(ManualLineError, match="Unknown"):
        remove_manual_line(tmp_path, group_id)


def test_request_and_result_contracts_accept_merged_manual_group():
    line = {"f0_hz": 120.0, "speed_mps": 120.0, "slant_range_m": 4000.0,
            "cpa_receive_s": 2500.0}
    request = validate_request({
        "schema_version": 1, "audio_path": "input.mp3",
        "review_source_job_id": JOB_ID,
        "reviewed_groups": [{
            "group_id": "merged-abc", "start_s": 2032.0, "end_s": 3176.5,
            "band_hz": [67.7, 215.5], "target": True, "manual_line": line,
            "merged": True, "member_group_ids": ["group-a", "group-b"],
            "merged_band_hz": [75.0, 196.0],
        }],
    })
    reviewed = request["reviewed_groups"][0]
    assert reviewed["manual_line"] == line
    assert reviewed["merged"] is True

    event = validate_event({
        "event_id": "review-group-1", "start_s": 2032.0, "end_s": 3176.5,
        "band_hz": [67.7, 215.5], "manual_line": True,
        "ridge": [
            {"time_s": 2032.0, "frequency_hz": 120.0},
            {"time_s": 2500.0, "frequency_hz": 110.0},
            {"time_s": 3000.0, "frequency_hz": 100.0},
        ],
        "quality": {"manual_line": 1.0, "f0_hz": 120.0},
    })
    result = validate_result({
        "schema_version": 1, "job_id": JOB_ID, "status": "inconclusive",
        "reason_code": "insufficient_evidence", "message": "No location.",
        "events": [event],
        "group_review": {
            "source_job_id": JOB_ID,
            "groups": [{
                "group_id": "merged-abc", "event_id": "review-group-1",
                "real_curve": "good", "target": True, "start_s": 2032.0,
                "end_s": 3176.5, "band_hz": [67.7, 215.5],
                "manual_line": line, "merged": True,
                "member_group_ids": ["group-a", "group-b"],
                "merged_band_hz": [75.0, 196.0],
            }],
            "target_event_ids": ["review-group-1"],
            "target_group_ids": ["merged-abc"],
        },
    })
    assert result["group_review"]["groups"][0]["manual_line"] == line

    with pytest.raises(ValueError, match="manual_line must be true"):
        validate_event({**event, "manual_line": False})
    with pytest.raises(ValueError, match="speed_mps"):
        validate_request({
            "schema_version": 1, "audio_path": "input.mp3",
            "review_source_job_id": JOB_ID,
            "reviewed_groups": [{
                "group_id": "merged-abc", "start_s": 1.0, "end_s": 2.0,
                "band_hz": [100.0, 200.0],
                "manual_line": dict(line, speed_mps=400.0),
            }],
        })
