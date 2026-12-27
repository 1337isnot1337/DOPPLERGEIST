"""One searchable ridge per harmonic from a complete recorded piston aircraft.

The recording and its license are described in
tests/fixtures/real_lowrate_piston.LICENSE.txt. This checks how measured ridges
are combined. It says nothing about detection or location accuracy.
"""
from collections import defaultdict
import gzip
import itertools
import json
from pathlib import Path

import numpy as np

from dopplergeist import advanced_discovery
from dopplergeist.discovery import discover_events
from dopplergeist.intake import intake_recording
from dopplergeist.matching import prepare_events

RECORDING = Path(__file__).parent / "fixtures/real_lowrate_piston_1000hz.wav.gz"


def samples(event):
    return {(p["time_s"], p["frequency_hz"], p["weight"]) for p in event["ridge"]}


def test_recorded_fragments_become_one_searchable_ridge_per_harmonic(tmp_path, monkeypatch):
    audio = tmp_path / "piston.wav"
    audio.write_bytes(gzip.decompress(RECORDING.read_bytes()))
    found = {}
    discover = advanced_discovery.discover
    monkeypatch.setattr(advanced_discovery, "discover",
                        lambda *args, **kwargs: found.setdefault("result", discover(*args, **kwargs)))
    events = discover_events(intake_recording(audio, tmp_path / "intake"),
                             output_dir=tmp_path / "discovery", plot_summary=False)

    # The search accepts the group. It used to stop with UnreconciledHarmonicGroup.
    prepared, measurements = prepare_events(events)
    groups = defaultdict(list)
    for event in events:
        groups[event["harmonic_group_id"]].append(event)
    assert len(prepared) == len(groups) == len(found["result"]["events"])

    tracks = {track["event_id"]: track for key in ("raw_events", "verified_tracks") for track in found["result"][key]}
    for proposal in found["result"]["events"]:
        members = groups[proposal["event_id"]]
        assert 1 < len(members) < len(proposal["raw_event_ids"])
        scales = [event["quality"]["episode_frequency_scale"] for event in members]
        assert min(scales) == 1
        assert all(abs(np.log(a / b)) > 0.008 for a, b in itertools.combinations(scales, 2))
        # Samples of the group's ridges are kept as measured. Every other sample is
        # a frame where at least two harmonics agree on one frequency.
        measured = set().union(*(samples(tracks[name]) for name in proposal["raw_event_ids"]))
        followed = defaultdict(list)
        for event, scale in zip(members, scales):
            for time, frequency, _ in samples(event) - measured:
                followed[time].append(frequency / scale)
        assert len(followed) == proposal["shared_curve"]["followed_frames"]
        assert all(len(values) >= 2 and max(values) / min(values) < 1.012 for values in followed.values())
        first = min(track["ridge"][0]["time_s"] for track in map(tracks.get, proposal["raw_event_ids"]))
        assert first > 20 and min(followed) < 2
        for event in members:
            times = [point["time_s"] for point in event["ridge"]]
            assert event["quality"]["max_observed_gap_s"] == max(np.diff(times))
            assert event["quality"]["independent_visible_windows"] == len(times)
        report = proposal["shared_curve"]
        assert report["kept_samples"] >= report["group_samples"] / 2
        used = {name for names in report["combined_ridges"].values() for name in names}
        assert used | set(report["unused_ridges"]) == set(proposal["raw_event_ids"])
    saved = json.loads((tmp_path / "discovery/discovery.json").read_text())
    assert [event["event_id"] for event in saved["events"]] == [event["event_id"] for event in events]


def test_measured_pause_does_not_remove_one_side_of_a_ridge():
    # The fundamental of this group pauses from 2122 to 2126 s in the reference recording.
    data = Path(__file__).parent / "data/real-search-workloads.json"
    group = [event for event in json.loads(data.read_text())["events"]
             if event["harmonic_group_id"] == "harmonics-0011"]
    ridges, _ = advanced_discovery.reconcile_group(group)
    fundamental = next(event for event in ridges if event["event_id"] == "event-0011")
    assert fundamental["ridge"][-1]["time_s"] > 2126
    assert fundamental["ridge"][0]["time_s"] < 2122
