"""Focused checks for report-only detector quality and group evidence.

These are deterministic software fixtures, not benchmark or accuracy data.
"""
import json
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from dopplergeist import advanced_discovery, discovery
from dopplergeist.discovery import (
    DiscoverySettings,
    _discover_baseline_events,
    _event_quality_evidence,
    _group_quality_evidence,
    _write_event_media,
    discover_events,
)

QUALITY_FIELDS = (
    "max_gap_s", "fragment_count", "max_frequency_jump_hz", "direction_reversals",
    "plateau_fraction", "continuity_score", "shape_score",
)


def measured_event(event_id="event-0001", start_s=0.0, duration_s=20.0,
                   base_hz=420.0, slope_hz_s=-2.0, group_id="harmonics-0001",
                   quality=None):
    times = start_s + np.arange(0.0, duration_s + 1e-9, 0.5)
    frequencies = base_hz + slope_hz_s * (times - start_s)
    return {
        "event_id": event_id, "start_s": float(times[0]), "end_s": float(times[-1]),
        "band_hz": [float(frequencies.min() - 2.0), float(frequencies.max() + 2.0)],
        "harmonic_group_id": group_id,
        "ridge": [{"time_s": float(t), "frequency_hz": float(f), "weight": 3.0}
                  for t, f in zip(times, frequencies)],
        "quality": dict(quality or {}),
    }


def simple_recording(tmp_path, duration_s=3.0, sample_rate_hz=24000):
    samples = np.zeros(int(duration_s * sample_rate_hz), dtype="<f4")
    path = tmp_path / "recording.f32"
    samples.tofile(path)
    return SimpleNamespace(
        samples_path=path,
        metadata={"sample_rate_hz": sample_rate_hz, "duration_s": duration_s,
                  "source_sha256": "0" * 64},
    )


def test_event_quality_fields_are_bounded_deterministic_and_preserve_existing_keys():
    settings = DiscoverySettings()
    event = measured_event(quality={"median_contrast": 3.2, "fragment_count": 9.0})

    quality = _event_quality_evidence(event, settings)

    assert all(name in quality for name in QUALITY_FIELDS)
    assert quality["median_contrast"] == 3.2
    assert quality["fragment_count"] == 9.0
    assert quality["max_gap_s"] == 0.5
    assert quality["direction_reversals"] == 0
    assert 0.0 <= quality["plateau_fraction"] <= 1.0
    assert quality["plateau_fraction"] == 0.0
    for name in ("continuity_score", "shape_score"):
        assert 0.0 <= quality[name] <= 1.0
    assert quality["continuity_score"] >= 0.99
    assert quality["shape_score"] >= 0.9
    assert _event_quality_evidence(event, settings) == quality


def test_event_quality_reports_gaps_reversals_plateaus_and_jumps():
    settings = DiscoverySettings()
    times = np.concatenate((np.arange(0.0, 5.5, 0.5), np.arange(10.0, 15.5, 0.5)))
    frequencies = np.concatenate((420.0 - 2.0 * np.arange(0.0, 5.5, 0.5),
                                  390.0 + 2.0 * np.arange(0.0, 5.5, 0.5)))
    gapped = measured_event()
    gapped["ridge"] = [{"time_s": float(t), "frequency_hz": float(f), "weight": 1.0}
                       for t, f in zip(times, frequencies)]

    quality = _event_quality_evidence(gapped, settings)

    assert quality["max_gap_s"] == 5.0
    assert quality["fragment_count"] == 2
    assert quality["max_frequency_jump_hz"] == 20.0
    assert quality["direction_reversals"] >= 1
    assert quality["continuity_score"] < 0.5

    plateau = measured_event()
    plateau_times = np.arange(0.0, 21.5, 0.5)
    plateau_frequencies = np.concatenate((np.full(11, 400.0),
                                          400.0 - 2.0 * np.arange(0.0, 16.0, 0.5)))
    plateau["ridge"] = [{"time_s": float(t), "frequency_hz": float(f), "weight": 1.0}
                        for t, f in zip(plateau_times, plateau_frequencies)]
    plateau_quality = _event_quality_evidence(plateau, settings)
    clean_shape = _event_quality_evidence(measured_event(), settings)["shape_score"]
    assert plateau_quality["plateau_fraction"] > 0.25
    assert plateau_quality["shape_score"] < clean_shape

    jumped = measured_event()
    jumped_ridge = [dict(point) for point in jumped["ridge"]]
    jumped_ridge[10]["frequency_hz"] += 50.0
    jumped["ridge"] = jumped_ridge
    assert _event_quality_evidence(jumped, settings)["max_frequency_jump_hz"] >= 50.0


def test_group_quality_uses_measured_overlap_and_rational_support():
    settings = DiscoverySettings()
    base = measured_event()
    harmonic = measured_event(event_id="event-0001-harmonic-2", base_hz=840.0, slope_hz_s=-4.0)

    group = _group_quality_evidence([base, harmonic], settings)

    assert group["ridge_count"] == 2
    assert group["shared_observation_fraction"] == 1.0
    assert group["harmonic_support"] == 1.0
    assert group["time_overlap_fraction"] == 1.0
    assert group["frequency_span_ratio"] == 2.0
    assert group["flagged_ridges"] == []
    assert 0.0 <= group["plausibility_score"] <= 1.0


def test_group_quality_guards_empty_single_and_disjoint_ridges():
    settings = DiscoverySettings()
    assert _group_quality_evidence([], settings) == {
        "ridge_count": 0, "shared_observation_fraction": 0.0,
        "harmonic_support": 0.0, "time_overlap_fraction": 0.0,
        "frequency_span_ratio": 1.0, "flagged_ridges": [],
        "plausibility_score": 0.0, "doppler_shape_valid": 1.0,
        "doppler_shape_reason": "empty",
        "doppler_shape_invalid_ridges": [],
        "doppler_shape_invalid_sample_fraction": 0.0,
    }

    single = _group_quality_evidence([measured_event()], settings)
    assert single["ridge_count"] == 1
    assert single["shared_observation_fraction"] == 0.0
    assert single["harmonic_support"] == 0.0
    assert single["frequency_span_ratio"] == 1.0
    assert 0.0 <= single["plausibility_score"] <= 1.0

    base = measured_event()
    disjoint = measured_event(event_id="event-0002", start_s=20.0, base_hz=800.0)
    separate = _group_quality_evidence([base, disjoint], settings)
    assert separate["ridge_count"] == 2
    assert separate["shared_observation_fraction"] < 0.1
    assert separate["harmonic_support"] == 0.0
    assert 0.0 <= separate["plausibility_score"] <= 1.0


def test_event_media_version_and_group_quality_with_proposal_metadata(tmp_path):
    source = simple_recording(tmp_path)
    output = tmp_path / "discovery"
    output.mkdir()
    events = [measured_event(), measured_event(event_id="event-0001-harmonic-2",
                                               base_hz=840.0, slope_hz_s=-4.0)]
    metadata = {"harmonics-0001": {
        "event_id": "harmonics-0001",
        "grouping_basis": "Fixture shared evolution",
        "physical_source_multiplicity": "unresolved",
    }}

    media = _write_event_media(source, events, output, DiscoverySettings(),
                               plot_event_details=False, event_audio=False,
                               group_metadata=metadata)

    assert media["version"] == 7
    entry = media["groups"]["harmonics-0001"]
    assert entry["ridges"] == 2
    assert entry["grouping_basis"] == "Fixture shared evolution"
    assert entry["physical_source_multiplicity"] == "unresolved"
    assert entry["quality"]["ridge_count"] == 2
    assert entry["quality"]["harmonic_support"] == 1.0
    assert entry["quality"]["shared_observation_fraction"] == 1.0
    assert 0.0 <= entry["quality"]["plausibility_score"] <= 1.0
    assert json.loads((output / "event-media.json").read_text()) == media

    without_metadata = _write_event_media(source, events, output, DiscoverySettings(),
                                          plot_event_details=False, event_audio=False)
    assert "grouping_basis" not in without_metadata["groups"]["harmonics-0001"]
    assert "physical_source_multiplicity" not in without_metadata["groups"]["harmonics-0001"]


def test_baseline_discovery_adds_quality_fields_to_exported_events():
    class ConstantRateRecording:
        metadata = {"sample_rate_hz": 4000, "duration_s": 40.0,
                    "source_sha256": "0" * 64}

        def iter_chunks(self, chunk_s, overlap_s):
            sample_rate = self.metadata["sample_rate_hz"]
            times = np.arange(int(self.metadata["duration_s"] * sample_rate)) / sample_rate
            wave = 0.3 * np.sin(2 * np.pi * np.cumsum(460.0 - 2.0 * times) / sample_rate)
            yield 0.0, wave.astype("<f4")

    events = _discover_baseline_events(ConstantRateRecording())

    assert events
    for event in events:
        assert all(name in event["quality"] for name in QUALITY_FIELDS)
        for name in ("continuity_score", "shape_score"):
            assert 0.0 <= event["quality"][name] <= 1.0


def test_discover_events_enriches_advanced_events_and_passes_proposal_metadata(tmp_path, monkeypatch):
    from dopplergeist.intake import intake_recording

    sample_rate = 8000
    times = np.arange(sample_rate) / sample_rate
    source = tmp_path / "control.wav"
    sf.write(source, 0.2 * np.sin(2 * np.pi * 300 * times), sample_rate)
    recording = intake_recording(source, tmp_path / "intake")
    output = tmp_path / "discovery"

    raw = measured_event(event_id="dp-test", start_s=0.0, duration_s=1.0,
                         base_hz=310.0, slope_hz_s=-5.0,
                         quality={"support_fraction": 0.8,
                                  "median_verified_snr_db": 12.0})
    raw["band_hz"] = [300.0, 311.0]
    proposal = {
        "event_id": "anchored-test", "start_s": raw["start_s"], "end_s": raw["end_s"],
        "band_hz": raw["band_hz"], "raw_event_ids": ["dp-test"],
        "grouping_basis": "Fixture advanced grouping basis",
        "physical_source_multiplicity": "unresolved",
    }

    def fake_discover(recording, output, variant, aux_recording=None):
        (output / "baseline-tracks").mkdir(parents=True)
        (output / "baseline-tracks" / "discovery.json").write_text(
            json.dumps({"chunks": [], "fragment_links": []}))
        return {"events": [proposal], "raw_events": [raw], "verified_tracks": [],
                "sequence_settings": {}, "grouping_decisions": []}

    monkeypatch.setattr(advanced_discovery, "discover", fake_discover)

    events = discover_events(recording, output_dir=output, plot_summary=False,
                             plot_event_details=False, event_audio=False)

    assert len(events) == 1
    quality = events[0]["quality"]
    assert all(name in quality for name in QUALITY_FIELDS)
    assert quality["support_fraction"] == 0.8
    assert quality["median_verified_snr_db"] == 12.0

    media = json.loads((output / "event-media.json").read_text())
    assert media["version"] == 7
    entry = media["groups"]["anchored-test"]
    assert entry["quality"]["ridge_count"] == 1
    assert entry["grouping_basis"] == "Fixture advanced grouping basis"
    assert entry["physical_source_multiplicity"] == "unresolved"
