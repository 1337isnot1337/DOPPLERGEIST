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
