"""Real discovery/measurement boundary, without generated audio or trajectories."""
import json
from pathlib import Path

import pytest

from dopplergeist.automatic import UnreconciledDiscovery, _search, analyze
from dopplergeist.contracts import validate_event
from dopplergeist.matching import InsufficientRidgeSamples, prepare_events


FIXTURES = Path(__file__).parent / "fixtures"


def recorded(name):
    return json.loads((FIXTURES / name).read_text())["events"]


def test_valid_seven_sample_discovery_is_unsupported_before_acquisition(tmp_path):
    events = recorded("real_livermore_short_ridge.json")
    assert len(events) == 1 and len(events[0]["ridge"]) == 7
    for event in events:
        validate_event(event)
    # Preparation precedes clock/data use. Reaching those stages would fail
    # this control; no invented recording, clock, flights or terrain are supplied.
    with pytest.raises(UnreconciledDiscovery, match="samples"):
        _search({}, None, events, tmp_path, {}, None)
    assert list(tmp_path.iterdir()) == []


def test_supported_recorded_group_keeps_its_measurements():
    events = recorded("real_livermore_supported_ridge.json")
    for event in events:
        validate_event(event)
    settings, measured = prepare_events(events)
    assert len(settings) == len(measured) == 1
    assert settings[0]["event_ids"] == [event["event_id"] for event in events]
    assert len(measured[0][0].time) == sum(len(event["ridge"]) for event in events)


def test_below_contract_minimum_stays_an_invalid_input(tmp_path):
    events = recorded("real_livermore_short_ridge.json")
    events[0]["ridge"] = events[0]["ridge"][:2]  # Two actual observations, not generated points.
    with pytest.raises(ValueError, match="at least three points") as error:
        _search({}, None, events, tmp_path, {}, None)
    assert not isinstance(error.value, (UnreconciledDiscovery, InsufficientRidgeSamples))


@pytest.mark.parametrize("count", [9, 10])
def test_sample_minimum_is_preserved_on_recorded_observations(count):
    events = recorded("real_livermore_supported_ridge.json")
    assert len(events) == 1
    events[0]["ridge"] = events[0]["ridge"][:count]
    validate_event(events[0])
    if count == 9:
        with pytest.raises(InsufficientRidgeSamples, match="9 ridge samples"):
            prepare_events(events)
    else:
        settings, measured = prepare_events(events)
        assert len(settings) == len(measured) == 1
        assert len(measured[0][0].time) == 10


def test_failed_reviewed_measurement_survives_completed_search(tmp_path, monkeypatch):
    # The full window and band follow docs/LIVERMORE_DEMO.md. A second window
    # on the same audio is too short for a single spectral frame.
    audio = Path(__file__).resolve().parents[1] / "docs/site-media/livermore-r04.mp3"
    request = {
        "schema_version": 1, "audio_path": str(audio),
        "review_source_job_id": "a" * 32,
        "reviewed_groups": [
            {"group_id": "full-pass", "start_s": 0, "end_s": 85, "band_hz": [99, 164]},
            {"group_id": "short-window", "start_s": 1, "end_s": 1.1, "band_hz": [99, 164]},
        ],
        "time_window": {"start_utc": "2026-05-14T17:41:27Z", "end_utc": "2026-05-14T17:41:38Z",
                        "source": "user", "source_detail": "Published Livermore demo window."},
    }

    # Stub only the flight search. Its completed tile count must not hide
    # the earlier acoustic failure. No flight observations are generated.
    def completed_search(request, recording, events, *args):
        assert [event["harmonic_group_id"] for event in events] == ["full-pass"]
        return {"tiles_total": 1, "tiles_completed": 1, "data_scope_complete": True}, [], [], [], None

    monkeypatch.setattr("dopplergeist.automatic._search", completed_search)
    result = analyze(request, tmp_path)
    assert result["status"] == "inconclusive"
    assert result["reason_code"] == "search_incomplete"
    assert result["coverage"]["search_complete"] is False
    assert any("short-window" in message for message in result["coverage"]["limitations"])
    assert json.loads((tmp_path / "provenance.json").read_text())["coverage"] == result["coverage"]


def test_marking_a_recorded_ridge_manual_prevents_location_support():
    from dopplergeist.confidence import decide_location

    events = recorded("real_livermore_supported_ridge.json")
    assert decide_location(events, [], None)["reason_code"] == "coverage_unknown"
    events[0]["manual_line"] = True
    decision = decide_location(events, [], None)
    assert decision["status"] == "inconclusive"
    assert decision["reason_code"] == "manual_line_evidence"
    assert decision["diagnostics"]["manual_event_ids"] == [events[0]["event_id"]]


def test_reviewed_merge_round_trip_preserves_only_selected_groups(tmp_path, monkeypatch):
    import csv
    import io
    from types import SimpleNamespace
    from dopplergeist.automatic import _compare_retained_spectra
    from dopplergeist.discovery import _discover_baseline_events
    from dopplergeist.event_audio import generate_event_audio
    from dopplergeist.review_export import build_review_export, review_export_csv
    from dopplergeist.group_merges import create_group_merge, logical_group_ids, read_group_merges
    from dopplergeist.group_reviews import read_group_reviews, write_group_reviews
    from dopplergeist.intake import intake_recording
    from dopplergeist.jobs import JobManager, read_json, result, write_json
    from dopplergeist.manual_lines import read_manual_lines, set_manual_line
    from dopplergeist.service import _crop_sample_source, _group_bounds, _high_rate_job

    # Exercise the queue and all persisted inputs, stopping before flight acquisition.
    monkeypatch.setattr(JobManager, "_run", lambda self, directory: None)
    audio = FIXTURES.parents[1] / "docs/site-media/livermore-r04.mp3"
    manager = JobManager(tmp_path)
    try:
        with audio.open("rb") as source:
            parent = manager._enqueue({"schema_version": 1}, source, audio.stat().st_size)
        directory = manager.directory(parent["job_id"])
        recording = intake_recording(audio, directory / "discovery/intake_high", sample_rate_hz=24000)
        # Use the two halves of a measured ridge as the operator's merge selection.
        measured = _discover_baseline_events(intake_recording(audio, directory / "intake"),
                                             plot_summary=False)
        ridge = max(measured, key=lambda e: len(e["ridge"]))
        mid = len(ridge["ridge"]) // 2
        members = ["first", "second"]
        events = []
        for group, points in zip(members, [ridge["ridge"][:mid], ridge["ridge"][mid:]]):
            events.append(dict(ridge, event_id=group, harmonic_group_id=group, ridge=points,
                               start_s=points[0]["time_s"], end_s=points[-1]["time_s"]))

        def save(job, events):
            result(job, "inconclusive", reason_code="insufficient_evidence",
                   message="Review", events=events, recording=recording.metadata)

        save(directory, events)
        merged = create_group_merge(directory, members, members)["merges"][0]["merged_id"]
        write_group_reviews(directory, {merged: {"real_curve": "good", "target": True},
                                        "other": {"real_curve": "bad", "target": False}})
        set_manual_line(directory, "other", {"f0_hz": 130, "speed_mps": 50,
                                             "slant_range_m": 500, "cpa_receive_s": 40})
        child = manager.directory(manager.reanalyze_groups(directory.name)["job_id"])
        child_events = [dict(ridge, harmonic_group_id=merged)]
        save(child, child_events)
        merges = read_group_merges(child)["merges"]
        assert logical_group_ids([merged], merges) == [merged]
        assert logical_group_ids([], merges) == []
        assert set(read_group_reviews(child)["groups"]) == {merged}
        assert not read_manual_lines(child)["lines"]
        assert _group_bounds(child_events, merges, merged)["band_hz"] == ridge["band_hz"]
        with pytest.raises(KeyError):
            _group_bounds(child_events, merges, "absent")
        grandchild = manager.directory(manager.reanalyze_groups(child.name)["job_id"])
        group, = read_json(grandchild / "request.json")["reviewed_groups"]
        assert group["merged"] and group["member_group_ids"] == members
        assert _high_rate_job(grandchild, manager) == directory
        assert _crop_sample_source(grandchild, manager)[0] == recording.samples_path
        # A child without local discovery files should still render a listening clip.
        assert not (child / "discovery").exists()
        audio_files = generate_event_audio(child, ridge["event_id"],
                                           samples_dir=_high_rate_job(child, manager))
        assert (child / "discovery" / audio_files["raw"]).is_file()
        flags = [ridge["event_id"]]
        media = read_json(child / "discovery/event-media.json")
        media["groups"] = {merged: {"quality": {"flagged_ridges": flags}}}
        write_json(child / "discovery/event-media.json", media)
        exported, = build_review_export(child)["events"]
        assert exported["group_evidence"]["quality"]["flagged_ridges"] == flags
        row, = csv.DictReader(io.StringIO(review_export_csv(child)))
        assert json.loads(row["flagged_ridges"]) == flags
        spectra = _compare_retained_spectra(SimpleNamespace(metadata=recording.metadata),
                                            [], [], [], {"spectral_comparison": {}}, None)
        assert spectra["status"] == "inconclusive"
        assert "unavailable" in spectra["reason"]
        original = read_json(child / "input.json")
        for digest in ["0" * 64, None]:
            write_json(child / "input.json", dict(original, sha256=digest))
            assert _high_rate_job(grandchild, manager) is None
            assert _crop_sample_source(grandchild, manager) is None
    finally:
        manager.close()
