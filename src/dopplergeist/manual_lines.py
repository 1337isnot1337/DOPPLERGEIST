"""Persistent user-assisted straight-pass Doppler lines.

A manual line is an explicit annotation: the user supplies the fundamental
frequency, aircraft speed, slant range and CPA receive time for one review
group (including a merged group). Reanalysis builds that group's event ridge
from :func:`dopplergeist.geometry.straight_doppler` instead of measuring the
recording, and the resulting event is marked ``manual_line``.
"""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import threading

MANUAL_LINE_FILE = "manual-lines.json"
SCHEMA_VERSION = 1
PARAMETERS = ("f0_hz", "speed_mps", "slant_range_m", "cpa_receive_s")
_ENTRY_FIELDS = frozenset(PARAMETERS) | {"user_assisted", "updated_utc"}
_MANUAL_LINE_LOCK = threading.RLock()
SPEED_OF_SOUND_MPS = 343.0


class ManualLineError(ValueError):
    """Invalid or unreadable manual line data."""


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ManualLineError(f"{name} must be nonempty text")
    return value


def _number(value, name, low=-math.inf, high=math.inf):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ManualLineError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ManualLineError(f"{name} must be finite and between {low} and {high}")
    return number


def validate_parameters(value):
    """Validate and normalize the four straight-pass parameters."""
    if not isinstance(value, dict) or set(value) != set(PARAMETERS):
        raise ManualLineError(
            "A manual line requires exactly f0_hz, speed_mps, slant_range_m and cpa_receive_s")
    line = {
        "f0_hz": _number(value["f0_hz"], "f0_hz", 20.0),
        "speed_mps": _number(value["speed_mps"], "speed_mps", 10.0, SPEED_OF_SOUND_MPS - 1e-9),
        "slant_range_m": _number(value["slant_range_m"], "slant_range_m", 50.0),
        "cpa_receive_s": _number(value["cpa_receive_s"], "cpa_receive_s", 0),
    }
    # The straight-pass model is monotonic for positive subsonic speed. Check
    # an explicit sample so a non-monotonic curve can never be persisted.
    from .geometry import straight_doppler
    import numpy as np
    centre = line["cpa_receive_s"]
    times = centre + np.linspace(-600.0, 600.0, 401)
    frequencies = straight_doppler(times, line["f0_hz"], line["speed_mps"],
                                   line["slant_range_m"], centre)
    if np.any(np.diff(frequencies) > 1e-9):
        raise ManualLineError("A manual line must be a monotonic straight-pass Doppler curve")
    return line


def validate_bounds(line, *, group_start, group_end, band_hz, duration_s=None):
    """Check the line against the selected group's time and frequency band."""
    low, high = float(band_hz[0]), float(band_hz[1])
    if not low < high:
        raise ManualLineError("The group band is invalid")
    if not low <= line["f0_hz"] <= high:
        raise ManualLineError(
            f"f0_hz must stay inside the group band {low:g}..{high:g} Hz")
    end = float(group_end)
    if duration_s is not None:
        end = min(end, float(duration_s))
    if not float(group_start) <= line["cpa_receive_s"] <= end:
        raise ManualLineError(
            f"cpa_receive_s must stay inside the group time {float(group_start):g}..{end:g} s")
    return line


def _normalized_entry(group_id, entry, updated_utc):
    _text(group_id, "group ID")
    if not isinstance(entry, dict) or set(entry) - _ENTRY_FIELDS:
        raise ManualLineError(f"Invalid manual line entry for {group_id}")
    if entry.get("user_assisted") is not True:
        raise ManualLineError(f"Manual line for {group_id} must state user_assisted=true")
    parameters = validate_parameters({name: entry.get(name) for name in PARAMETERS})
    parameters["user_assisted"] = True
    parameters["updated_utc"] = entry.get("updated_utc") or updated_utc
    _text(parameters["updated_utc"], "updated_utc")
    return parameters


def read_manual_lines(job_dir):
    """Read a job's manual lines; an absent file means no manual lines."""
    path = Path(job_dir) / MANUAL_LINE_FILE
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "lines": {}}
    try:
        value = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManualLineError(f"Saved manual lines are unreadable: {exc}") from exc
    if (not isinstance(value, dict)
            or set(value) != {"schema_version", "lines"}
            or value.get("schema_version") != SCHEMA_VERSION
            or not isinstance(value.get("lines"), dict)):
        raise ManualLineError("Saved manual lines have an unsupported shape")
    lines = {}
    for group_id, entry in value["lines"].items():
        lines[group_id] = _normalized_entry(group_id, entry, _now())
    return {"schema_version": SCHEMA_VERSION, "lines": lines}


def write_manual_lines(job_dir, lines):
    """Write normalized manual lines atomically."""
    if not isinstance(lines, dict):
        raise ManualLineError("Manual lines must be a mapping")
    with _MANUAL_LINE_LOCK:
        updated = _now()
        normalized = {}
        for group_id in sorted(lines):
            normalized[group_id] = _normalized_entry(group_id, lines[group_id], updated)
        value = {"schema_version": SCHEMA_VERSION, "lines": normalized}
        _atomic_write(Path(job_dir) / MANUAL_LINE_FILE, value)
        return value


def set_manual_line(job_dir, group_id, parameters):
    """Persist one group's manual line and return the updated document."""
    line = validate_parameters(parameters)
    with _MANUAL_LINE_LOCK:
        document = read_manual_lines(job_dir)
        lines = dict(document["lines"])
        line["user_assisted"] = True
        line["updated_utc"] = _now()
        lines[_text(group_id, "group ID")] = line
        return write_manual_lines(job_dir, lines)


def remove_manual_line(job_dir, group_id):
    """Remove one manual line and return the updated document."""
    group_id = _text(group_id, "group ID")
    with _MANUAL_LINE_LOCK:
        document = read_manual_lines(job_dir)
        lines = dict(document["lines"])
        if lines.pop(group_id, None) is None:
            raise ManualLineError(f"Unknown manual line group ID: {group_id}")
        return write_manual_lines(job_dir, lines)


def manual_line_map(job_dir):
    """Map group IDs to their persisted manual parameters."""
    return {group_id: {name: entry[name] for name in PARAMETERS}
            for group_id, entry in read_manual_lines(job_dir)["lines"].items()}
