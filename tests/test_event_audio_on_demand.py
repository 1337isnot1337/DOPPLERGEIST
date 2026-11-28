"""On-demand per-event audio checks.

The short sine fixture is a software fixture only. It makes no benchmark,
detection or location-accuracy claim.
"""
import json
from pathlib import Path
import shutil

import numpy as np
import pytest
import soundfile as sf

from dopplergeist import event_audio
from dopplergeist.discovery import _event_clip_bounds
from dopplergeist.event_audio import generate_event_audio

SAMPLE_RATE_HZ = 8000
DURATION_S = 8.0


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def _event(event_id="event-0001"):
    return {
        "event_id": event_id,
        "start_s": 3.0,
        "end_s": 5.0,
        "band_hz": [400.0, 480.0],
        "harmonic_group_id": "harmonics-0001",
        "ridge": [
            {"time_s": 3.0, "frequency_hz": 400.0, "weight": 2.5},
            {"time_s": 4.0, "frequency_hz": 440.0, "weight": 3.0},
            {"time_s": 5.0, "frequency_hz": 480.0, "weight": 2.5},
        ],
        "quality": {"median_contrast": 3.0, "support_fraction": 0.9},
    }


def _job(tmp_path, *, event=None):
    event = event or _event()
    job = tmp_path / "job"
    discovery = job / "discovery"
    high_rate = discovery / "intake_high"
    high_rate.mkdir(parents=True)
    times = np.arange(int(DURATION_S * SAMPLE_RATE_HZ)) / SAMPLE_RATE_HZ
    samples = (0.2 * np.sin(2 * np.pi * 440.0 * times)).astype("<f4")
    samples.tofile(high_rate / "recording.f32")
    _write_json(high_rate / "recording.json", {
        "source_sha256": "0" * 64,
        "duration_s": DURATION_S,
        "sample_rate_hz": SAMPLE_RATE_HZ,
        "channels": 1,
        "source_format": "wav",
    })
    _write_json(job / "result.json", {
        "schema_version": 1,
        "job_id": "audio-test-job",
        "status": "succeeded",
        "events": [event],
    })
    media = {
        "schema_version": 1,
        "version": 6,
        "clip": {"padding_s": 1.5, "max_duration_s": 60.0},
        "scope": "software fixture; not detection or location evidence",
        "events": {
            event["event_id"]: {
                "image": f"{event['event_id']}.png",
                "ridge_csv": f"{event['event_id']}.csv",
                "plot": {"start_s": 1.0, "end_s": 7.0, "sample_rate_hz": SAMPLE_RATE_HZ},
            }
        },
        "groups": {"harmonics-0001": {"image": "group-0001.png", "ridges": 1}},
        "extra": {"keep": ["all", "fields"]},
    }
    _write_json(discovery / "event-media.json", media)
    return job, media


def test_generates_raw_and_band_audio_and_preserves_media(tmp_path):
    job, original = _job(tmp_path)
    event = _event()
    audio = generate_event_audio(job, "event-0001")

    discovery = job / "discovery"
    assert audio["raw"] == "event-0001-audio.wav"
    assert audio["band_limited"] == "event-0001-band.wav"
    assert audio["sample_rate_hz"] == SAMPLE_RATE_HZ
    start, end, truncated = _event_clip_bounds(event, DURATION_S)
    assert audio["start_s"] == pytest.approx(start)
    assert audio["end_s"] == pytest.approx(end)
    assert audio["truncated"] is truncated
    raw = sf.info(discovery / audio["raw"])
    band = sf.info(discovery / audio["band_limited"])
    assert raw.samplerate == band.samplerate == SAMPLE_RATE_HZ
    assert raw.frames == band.frames == round((end - start) * SAMPLE_RATE_HZ)
    assert raw.frames > 0

    media = json.loads((discovery / "event-media.json").read_text())
    assert media["version"] == 6
    assert media["schema_version"] == original["schema_version"]
    assert media["clip"] == original["clip"]
    assert media["scope"] == original["scope"]
    assert media["groups"] == original["groups"]
    assert media["extra"] == original["extra"]
    entry = media["events"]["event-0001"]
    assert entry["audio"] == audio
    assert entry["image"] == original["events"]["event-0001"]["image"]
    assert entry["ridge_csv"] == original["events"]["event-0001"]["ridge_csv"]
    assert entry["plot"] == original["events"]["event-0001"]["plot"]


def test_reviewed_job_can_render_from_source_high_rate(tmp_path):
    job, _ = _job(tmp_path)
    source = tmp_path / "source"
    source_discovery = source / "discovery"
    source_discovery.mkdir(parents=True)
    shutil.move(str(job / "discovery" / "intake_high"), source_discovery / "intake_high")

    audio = generate_event_audio(job, "event-0001", samples_dir=source)

    assert (job / "discovery" / audio["raw"]).is_file()
    assert (job / "discovery" / audio["band_limited"]).is_file()
    assert not (job / "discovery" / "intake_high").exists()


def test_second_call_is_idempotent_and_overwrite_regenerates(tmp_path, monkeypatch):
    job, _ = _job(tmp_path)
    first = generate_event_audio(job, "event-0001")
    media_path = job / "discovery" / "event-media.json"
    raw_path = job / "discovery" / first["raw"]
    media_before = media_path.read_bytes()
    raw_before = raw_path.read_bytes()

    calls = []
    original = event_audio._write_event_audio

    def spy(*args, **kwargs):
        calls.append(bool(kwargs.get("band_limited")))
        return original(*args, **kwargs)

    monkeypatch.setattr(event_audio, "_write_event_audio", spy)
    second = generate_event_audio(job, "event-0001")
    assert second == first
    assert calls == []
    assert media_path.read_bytes() == media_before
    assert raw_path.read_bytes() == raw_before

    replaced = generate_event_audio(job, "event-0001", overwrite=True)
    assert replaced == first
    assert calls == [False, True]


def test_band_limited_is_omitted_when_the_filter_cannot_be_applied(tmp_path):
    event = _event()
    event["band_hz"] = [50.0, 55.0]
    event["ridge"] = [
        {"time_s": 3.0, "frequency_hz": 50.0},
        {"time_s": 4.0, "frequency_hz": 52.5},
        {"time_s": 5.0, "frequency_hz": 55.0},
    ]
    job, _ = _job(tmp_path, event=event)

    audio = generate_event_audio(job, "event-0001")

    assert audio["raw"] == "event-0001-audio.wav"
    assert "band_limited" not in audio
    assert not (job / "discovery" / "event-0001-band.wav").exists()


def test_unknown_event_fails_clearly_without_changing_media(tmp_path):
    job, _ = _job(tmp_path)
    media_path = job / "discovery" / "event-media.json"
    before = media_path.read_bytes()

    with pytest.raises(ValueError, match="Unknown event: event-9999"):
        generate_event_audio(job, "event-9999")

    assert media_path.read_bytes() == before
    assert not (job / "discovery" / "event-9999-audio.wav").exists()


def test_missing_high_rate_recording_fails_clearly(tmp_path):
    job, _ = _job(tmp_path)
    (job / "discovery" / "intake_high" / "recording.f32").unlink()
    media_path = job / "discovery" / "event-media.json"
    before = media_path.read_bytes()

    with pytest.raises(ValueError, match="High-rate recording samples are missing"):
        generate_event_audio(job, "event-0001")

    assert media_path.read_bytes() == before
    assert not (job / "discovery" / "event-0001-audio.wav").exists()


def test_missing_result_uses_discovery_fallback(tmp_path):
    job, _ = _job(tmp_path)
    (job / "result.json").unlink()
    _write_json(job / "discovery" / "discovery.json", {
        "source_sha256": "0" * 64,
        "events": [_event()],
    })

    audio = generate_event_audio(job, "event-0001")
    assert audio["raw"] == "event-0001-audio.wav"
    assert (job / "discovery" / audio["raw"]).is_file()


def test_missing_result_and_discovery_fails_clearly(tmp_path):
    job, _ = _job(tmp_path)
    (job / "result.json").unlink()
    media_path = job / "discovery" / "event-media.json"
    before = media_path.read_bytes()

    with pytest.raises(ValueError, match="Job result is missing"):
        generate_event_audio(job, "event-0001")

    assert media_path.read_bytes() == before


def test_write_failure_leaves_media_index_and_audio_unchanged(tmp_path, monkeypatch):
    job, _ = _job(tmp_path)
    media_path = job / "discovery" / "event-media.json"
    before = media_path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(event_audio, "_write_event_audio", fail)
    with pytest.raises(OSError, match="Could not write raw audio for event-0001"):
        generate_event_audio(job, "event-0001")

    assert media_path.read_bytes() == before
    assert not (job / "discovery" / "event-0001-audio.wav").exists()
    assert not list((job / "discovery").glob(".event-0001-*.wav"))
