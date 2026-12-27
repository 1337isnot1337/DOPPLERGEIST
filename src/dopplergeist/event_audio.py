"""Render per-event images and listening excerpts for an existing job on demand.

Whole-recording discovery can preserve the compact media index and the high-rate
auxiliary recording without writing every per-event image and WAV. This module
creates one event's spectrogram, or its raw and band-limited excerpts, when a
client requests them, then updates the existing media index atomically. It does
not read or change detection, search or scoring state.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace

import numpy as np

from .discovery import DiscoverySettings, _plot_event, _write_event_audio

_LOCK = threading.RLock()
# Drawing takes a second or more. It has its own lock, so audio excerpts need not wait for it.
_DRAW_LOCK = threading.Lock()
_RAW_SUFFIX = "-audio.wav"
_BAND_SUFFIX = "-band.wav"
_REQUIRED_AUDIO_FIELDS = ("start_s", "end_s", "truncated", "sample_rate_hz")


def _safe_event_id(event_id):
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a nonempty string")
    if event_id in {".", ".."} or "/" in event_id or "\\" in event_id or "\x00" in event_id:
        raise ValueError(f"Unsafe event_id: {event_id!r}")
    return event_id


def _read_json_object(path, label):
    try:
        value = json.loads(path.read_text())
    except OSError as exc:
        raise OSError(f"Could not read {label} {path}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label.capitalize()} is not valid JSON: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label.capitalize()} must be a JSON object: {path}")
    return value


def _find_event(job_dir, event_id):
    result_path = job_dir / "result.json"
    discovery_path = job_dir / "discovery" / "discovery.json"
    found_source = False
    for path, label in ((result_path, "job result"), (discovery_path, "discovery result")):
        if not path.is_file():
            continue
        found_source = True
        value = _read_json_object(path, label)
        events = value.get("events")
        if not isinstance(events, list):
            continue
        for event in events:
            if isinstance(event, dict) and event.get("event_id") == event_id:
                return event
    if not found_source:
        raise ValueError(
            f"Job result is missing: neither {result_path.name} nor discovery/discovery.json exists in {job_dir}")
    raise ValueError(f"Unknown event: {event_id}")


def _validated_event(job_dir, event_id):
    event = _find_event(job_dir, event_id)
    band = event.get("band_hz")
    try:
        start = float(event["start_s"])
        end = float(event["end_s"])
        low, high = float(band[0]), float(band[1])
    except (IndexError, KeyError, TypeError, ValueError):
        raise ValueError(f"Event {event_id} has invalid start_s, end_s or band_hz") from None
    if not all(math.isfinite(value) for value in (start, end, low, high)) or not 0 <= start < end or not 0 < low < high:
        raise ValueError(f"Event {event_id} has invalid start_s, end_s or band_hz")
    return event


def _read_media(path):
    if not path.exists():
        return {"schema_version": 1, "events": {}, "groups": {}}
    if not path.is_file():
        raise ValueError(f"Event media index is not a regular file: {path}")
    media = _read_json_object(path, "event media index")
    events = media.setdefault("events", {})
    if not isinstance(events, dict):
        raise ValueError(f"Event media index has an invalid events mapping: {path}")
    return media


def _is_media_name(value):
    return (isinstance(value, str) and bool(value) and value not in {".", ".."}
            and "/" not in value and "\\" not in value and "\x00" not in value)


def _existing_audio(media, event_id, discovery):
    entry = media["events"].get(event_id)
    if not isinstance(entry, dict):
        return None
    audio = entry.get("audio")
    if not isinstance(audio, dict):
        return None
    raw = audio.get("raw")
    if not _is_media_name(raw) or not (discovery / raw).is_file():
        return None
    if any(field not in audio for field in _REQUIRED_AUDIO_FIELDS):
        return None
    band = audio.get("band_limited")
    if band is not None and (not _is_media_name(band) or not (discovery / band).is_file()):
        return None
    return dict(audio)


def _load_high_rate(discovery):
    directory = discovery / "intake_high"
    metadata_path = directory / "recording.json"
    samples_path = directory / "recording.f32"
    if not metadata_path.is_file():
        raise ValueError(f"High-rate recording metadata is missing: {metadata_path}")
    if not samples_path.is_file():
        raise ValueError(f"High-rate recording samples are missing: {samples_path}")
    metadata = _read_json_object(metadata_path, "high-rate recording metadata")
    sample_rate_hz = metadata.get("sample_rate_hz")
    duration_s = metadata.get("duration_s")
    if type(sample_rate_hz) is not int or sample_rate_hz <= 0:
        raise ValueError(f"High-rate recording metadata has an invalid sample_rate_hz: {metadata_path}")
    if (isinstance(duration_s, bool) or not isinstance(duration_s, (int, float))
            or not math.isfinite(float(duration_s)) or float(duration_s) <= 0):
        raise ValueError(f"High-rate recording metadata has an invalid duration_s: {metadata_path}")
    try:
        size = samples_path.stat().st_size
    except OSError as exc:
        raise OSError(f"Could not inspect high-rate recording samples {samples_path}: {exc}") from exc
    if size == 0:
        raise ValueError(f"High-rate recording samples are empty: {samples_path}")
    if size % 4:
        raise ValueError(f"High-rate recording samples are not complete float32 values: {samples_path}")
    return SimpleNamespace(samples_path=samples_path, metadata=metadata)


def _render_temporary(recording, event, discovery, event_id, *, band_limited):
    kind = "band-limited" if band_limited else "raw"
    descriptor, name = tempfile.mkstemp(dir=discovery, prefix=f".{event_id}-{kind}-", suffix=".wav")
    os.close(descriptor)
    path = Path(name)
    try:
        info = _write_event_audio(recording, event, path, band_limited=band_limited)
    except (OSError, RuntimeError) as exc:
        path.unlink(missing_ok=True)
        raise OSError(f"Could not write {kind} audio for {event_id}: {exc}") from exc
    except ValueError as exc:
        path.unlink(missing_ok=True)
        raise ValueError(f"Could not generate {kind} audio for {event_id}: {exc}") from exc
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if info is None:
        path.unlink(missing_ok=True)
        return None, None
    return path, info


def _render_and_install(recording, event, discovery, event_id):
    raw_temporary = band_temporary = None
    try:
        raw_temporary, raw = _render_temporary(recording, event, discovery, event_id, band_limited=False)
        if raw_temporary is None:
            raise ValueError(f"Could not generate raw audio for {event_id}")
        band_temporary, _ = _render_temporary(recording, event, discovery, event_id, band_limited=True)
        raw_name = f"{event_id}{_RAW_SUFFIX}"
        try:
            os.replace(raw_temporary, discovery / raw_name)
        except OSError as exc:
            raise OSError(f"Could not install raw audio for {event_id}: {exc}") from exc
        raw_temporary = None
        audio = {"raw": raw_name, "start_s": raw["start_s"], "end_s": raw["end_s"],
                 "truncated": raw["truncated"],
                 "sample_rate_hz": int(recording.metadata["sample_rate_hz"])}
        if band_temporary is not None:
            band_name = f"{event_id}{_BAND_SUFFIX}"
            try:
                os.replace(band_temporary, discovery / band_name)
            except OSError as exc:
                raise OSError(f"Could not install band-limited audio for {event_id}: {exc}") from exc
            band_temporary = None
            audio["band_limited"] = band_name
        return audio
    finally:
        for path in (raw_temporary, band_temporary):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def _write_media_atomic(path, media):
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(json.dumps(media, indent=2, allow_nan=False) + "\n")
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise OSError(f"Could not update event media index {path}: {exc}") from exc
    except (TypeError, ValueError) as exc:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"Could not serialize event media index {path}: {exc}") from exc


def generate_event_audio(job_dir, event_id, *, overwrite=False, samples_dir=None):
    """Generate one event's raw/band-limited excerpts and update its media entry.

    ``job_dir`` is an existing analysis job or CLI result directory. The event is
    looked up in ``result.json`` first and ``discovery/discovery.json`` second.
    The high-rate recording must be preserved under ``discovery/intake_high``.
    A user-assisted reanalysis job can pass ``samples_dir`` to read that stream
    from its source job while keeping the generated WAV and media entry local.
    Repeating the call without ``overwrite`` returns the existing audio entry
    without touching its WAVs or the media index.
    """
    event_id = _safe_event_id(event_id)
    job_dir = Path(job_dir)
    if not job_dir.is_dir():
        raise ValueError(f"Job directory is missing: {job_dir}")
    event = _validated_event(job_dir, event_id)
    discovery = job_dir / "discovery"
    media_path = discovery / "event-media.json"
    samples_job = Path(samples_dir) if samples_dir is not None else job_dir
    with _LOCK:
        media = _read_media(media_path)
        entry = media["events"].get(event_id)
        if event_id in media["events"] and not isinstance(entry, dict):
            raise ValueError(f"Event media entry is not an object: {event_id}")
        existing = _existing_audio(media, event_id, discovery)
        if existing is not None and not overwrite:
            return existing
        recording = _load_high_rate(samples_job / "discovery")
        discovery.mkdir(parents=True, exist_ok=True)
        audio = _render_and_install(recording, event, discovery, event_id)
        if entry is None:
            entry = {}
            media["events"][event_id] = entry
        entry["audio"] = audio
        _write_media_atomic(media_path, media)
        return audio


def generate_event_image(job_dir, event_id, *, samples_dir=None):
    """Return the path of one event's spectrogram, drawing it on first use.

    The image is the one discovery writes with ``plot_event_details``. The
    arguments follow ``generate_event_audio``.
    """
    event_id = _safe_event_id(event_id)
    job_dir = Path(job_dir)
    if not job_dir.is_dir():
        raise ValueError(f"Job directory is missing: {job_dir}")
    discovery = job_dir / "discovery"
    image = discovery / f"{event_id}.png"
    media_path = discovery / "event-media.json"
    event = _validated_event(job_dir, event_id)
    if image.is_file():
        return image
    with _DRAW_LOCK:
        if image.is_file():
            return image
        points = np.array([[point["time_s"], point["frequency_hz"]] for point in event.get("ridge", [])])
        if not len(points):
            raise ValueError(f"Event {event_id} has no measured ridge")
        recording = _load_high_rate((Path(samples_dir) if samples_dir is not None else job_dir) / "discovery")
        discovery.mkdir(parents=True, exist_ok=True)
        temporary = discovery / f".{event_id}.png.tmp"
        try:
            plot = _plot_event(recording, [points], event, DiscoverySettings(), temporary)
            with _LOCK:
                media = _read_media(media_path)
                entry = media["events"].setdefault(event_id, {})
                if isinstance(entry, dict):
                    entry.update(image=image.name, plot=plot)
                    _write_media_atomic(media_path, media)
                os.replace(temporary, image)
        finally:
            temporary.unlink(missing_ok=True)
        return image


__all__ = ["generate_event_audio", "generate_event_image"]
