"""Manual-event research replay support for the local web interface.

This module is deliberately separate from the automatic product workflow. It
runs the existing research pipeline with operator-supplied event windows and
local flight data, then maps the research report into the persisted job result.
It never weakens the automatic non-jet aircraft policy.
"""
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import threading

from .contracts import _interval, _number, _record, _text, _utc

EVENT_KEYS = ("max_slope_hz_s", "max_up_slope_hz_s", "speed_range_mps",
              "slant_range_m", "f0_range_hz")
TRACK_SUFFIXES = {".parquet", ".csv", ".json", ".gz", ".kml"}
RASTER_SUFFIXES = {".tif", ".tiff"}


def validate_research_request(value):
    """Validate a manual-event research request before any job is created."""
    request = _record(value, ("schema_version", "events", "tracks", "grid"),
                      ("type_database", "terrain", "recording_start_utc", "filters",
                       "scoring", "max_track_gap_s"))
    if type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValueError("Unsupported schema_version")

    events = request["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= 8:
        raise ValueError("events must contain 1..8 manual event settings")
    normalized_events = []
    for index, event in enumerate(events, 1):
        event = _record(event, ("start_s", "end_s", "band_hz"), EVENT_KEYS)
        _number(event["start_s"], f"event {index} start_s", 0)
        _number(event["end_s"], f"event {index} end_s", 0)
        if event["end_s"] <= event["start_s"]:
            raise ValueError(f"event {index} end_s must be after start_s")
        _interval(event["band_hz"], f"event {index} band_hz", low=1e-12)
        for name in ("max_slope_hz_s", "max_up_slope_hz_s"):
            if name in event:
                _number(event[name], f"event {index} {name}", 0)
        for name in ("speed_range_mps", "slant_range_m", "f0_range_hz"):
            if name in event:
                _interval(event[name], f"event {index} {name}", low=1e-12)
        normalized_events.append(event)
    if any(normalized_events[i]["start_s"] >= normalized_events[i + 1]["start_s"]
           for i in range(len(normalized_events) - 1)):
        raise ValueError("Manual events must be in chronological order")
    request["events"] = normalized_events

    tracks = request["tracks"]
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("tracks must be a nonempty list")
    for path in tracks:
        _text(path, "track path")
    if "type_database" in request:
        _text(request["type_database"], "type_database")
    if "terrain" in request:
        terrain = _record(request["terrain"], (), ("rasters", "geoid_raster", "constant_m"))
        rasters = terrain.get("rasters", [])
        if not isinstance(rasters, list):
            raise ValueError("terrain.rasters must be a list")
        for path in rasters:
            _text(path, "terrain raster")
        if "geoid_raster" in terrain:
            _text(terrain["geoid_raster"], "geoid_raster")
        if "constant_m" in terrain:
            _number(terrain["constant_m"], "constant_m")
        request["terrain"] = terrain
    if "max_track_gap_s" in request:
        _number(request["max_track_gap_s"], "max_track_gap_s", 1e-9)

    grid = _record(request["grid"], ("bounds",),
                   ("spacing_m", "scoring_spacing_m", "refine_spacing_m",
                    "refine_pairs", "crs"))
    bounds = grid["bounds"]
    if not isinstance(bounds, list) or len(bounds) != 4:
        raise ValueError("grid.bounds must contain west, south, east and north")
    for index, number in enumerate(bounds):
        low, high = (-180, 180) if index % 2 == 0 else (-90, 90)
        _number(number, "grid.bounds", low, high)
    if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        raise ValueError("grid.bounds must be increasing; antimeridian crossing is unsupported")
    for name in ("spacing_m", "scoring_spacing_m", "refine_spacing_m"):
        if name in grid:
            _number(grid[name], name, 1e-9)
    if "refine_pairs" in grid and (type(grid["refine_pairs"]) is not int or grid["refine_pairs"] < 1):
        raise ValueError("refine_pairs must be a positive integer")
    if "crs" in grid:
        _text(grid["crs"], "crs")
    request["grid"] = grid

    if "recording_start_utc" in request:
        request["recording_start_utc"] = _utc(request["recording_start_utc"])
    for name in ("filters", "scoring"):
        if name in request and not isinstance(request[name], dict):
            raise ValueError(f"{name} must be a JSON object")
    return request


def check_research_paths(request, root):
    """Keep every server-side research path inside the configured root."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("research_root must be an existing directory")

    def inside(value, label, suffixes):
        path = Path(value).resolve()
        if path != root and root not in path.parents:
            raise ValueError(f"{label} is outside the configured research_root: {value}")
        if not path.is_file():
            raise ValueError(f"{label} is unavailable: {value}")
        if path.suffix.lower() not in suffixes:
            raise ValueError(f"{label} must be one of {sorted(suffixes)}: {value}")
        return str(path)

    request["tracks"] = [inside(path, "track", TRACK_SUFFIXES) for path in request["tracks"]]
    if request.get("type_database"):
        request["type_database"] = inside(request["type_database"], "type database", {".csv"})
    terrain = request.get("terrain") or {}
    if terrain.get("rasters"):
        terrain["rasters"] = [inside(path, "terrain raster", RASTER_SUFFIXES)
                              for path in terrain["rasters"]]
    if terrain.get("geoid_raster"):
        terrain["geoid_raster"] = inside(terrain["geoid_raster"], "geoid raster", RASTER_SUFFIXES)
    return request


def pipeline_config(request, audio_path):
    """Build the unchanged ``pipeline.run`` config from a research request."""
    config = {
        "audio": str(audio_path),
        "tracks": list(request["tracks"]),
        "max_track_gap_s": request.get("max_track_gap_s", 30),
        "terrain": request.get("terrain", {}),
        "grid": request["grid"],
        "events": request["events"],
        "filters": request.get("filters", {"known_time_tolerance_s": 10}),
        "scoring": request.get("scoring", {"mode": "ridge", "time_sweep_s": 5,
                                           "time_step_s": 0.5}),
    }
    if request.get("type_database"):
        config["type_database"] = request["type_database"]
    if request.get("recording_start_utc"):
        config["recording_start_utc"] = request["recording_start_utc"]
    return config


class _ProgressWriter:
    """Forward pipeline output while translating its named stages to job progress."""

    def __init__(self, stream, progress):
        self.stream = stream
        self.progress = progress
        self.buffer = ""
        self.lock = threading.Lock()

    def write(self, text):
        with self.lock:
            self.stream.write(text)
            self.buffer += text
            while "\n" in self.buffer:
                line, self.buffer = self.buffer.split("\n", 1)
                self._line(line.strip())
        return len(text)

    def flush(self):
        with self.lock:
            self.stream.flush()

    def _line(self, line):
        try:
            if line.startswith("Event "):
                self.progress("research", 0.10, message=f"Measured {line.split('{')[0].strip()}.")
            elif line.startswith("Grid:"):
                self.progress("research", 0.35, message="Search grid prepared.")
            elif line.startswith("coarse-cpa"):
                self.progress("research", 0.45, message="Coarse candidate search.")
            elif line.startswith("scoring-cpa"):
                self.progress("research", 0.60, message="Scoring candidates.")
            elif line.startswith("refinement-cpa"):
                self.progress("research", 0.75, message="Refining finalists.")
            elif line.startswith("Best:"):
                self.progress("research", 0.90, message="Mapping research report.")
        except InterruptedError:
            raise
        except Exception:
            # Status writes are best-effort. The pipeline result is the deliverable.
            pass


def run_research(directory, request, progress):
    """Run the research pipeline and return the mapped job result fields."""
    from .pipeline import run as run_pipeline

    directory = Path(directory)
    config_path = directory / "research-config.json"
    config_path.write_text(json.dumps(pipeline_config(request, request["audio_path"]),
                                      indent=2, allow_nan=False) + "\n")
    progress("research", 0.05, message="Measuring manual event windows.")
    original = sys.stdout
    sys.stdout = _ProgressWriter(original, progress)
    try:
        run_pipeline(config_path, directory)
    finally:
        sys.stdout = original
    report = json.loads((directory / "report.json").read_text())
    progress("research", 0.95, message="Mapping research report.")
    return report_to_result(directory, report, request)


def _event(directory, index, measured):
    with (directory / f"event-{index}.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    ridge = [{"time_s": float(row["time_s"]),
              "frequency_hz": float(row["frequency_hz"]),
              "weight": float(row.get("weight", 1.0))}
             for row in rows]
    if len(ridge) < 3:
        raise ValueError(f"event-{index}.csv contains fewer than three measured ridge points")
    measurement = json.loads((directory / f"event-{index}.json").read_text())
    quality = {}
    for key in ("f0_hz", "speed_mps", "slant_m", "cpa_receive_s", "rmse_hz",
                "frequency_drop_hz", "ridge_contrast"):
        value = measurement.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            quality[key] = float(value)
    quality["detected"] = 1.0 if measurement.get("detected") else 0.0
    quality["optimizer_success"] = 1.0 if measurement.get("optimizer_success") else 0.0
    event = {
        "event_id": f"event-{index}",
        "start_s": float(measured["start_s"]),
        "end_s": float(measured["end_s"]),
        "band_hz": [float(measured["band_hz"][0]), float(measured["band_hz"][1])],
        "ridge": ridge,
        "harmonic_group_id": f"research-event-{index}",
        "quality": quality,
    }
    for key in ("cpa_receive_s", "f0_range_hz", "speed_range_mps", "slant_range_m"):
        if key in measured:
            event[key] = measured[key]
    return event


def report_to_result(directory, report, request):
    """Map a ``pipeline.run`` report into the persisted job-result contract."""
    directory = Path(directory)
    measured_events = report.get("measured_events") or []
    events = [_event(directory, index, measured)
              for index, measured in enumerate(measured_events, 1)]
    research = {
        "accepted_location": bool(report.get("accepted_location")),
        "result_scope": str(report.get("result_scope") or "configured_research_ranking"),
        "model_support_complete": bool(report.get("model_support_complete")),
        "model_assessment_complete": bool(report.get("model_assessment_complete")),
        "limitations": [str(item) for item in report.get("limitations", [])],
        "report_path": "report.json",
        "config_path": "research-config.json",
    }
    bounds = (report.get("config", {}).get("grid", {}).get("bounds")
              or request.get("grid", {}).get("bounds"))
    coverage = {
        "search_complete": research["model_support_complete"],
        "data_status": "available" if research["model_support_complete"] else "partial",
        "limitations": research["limitations"] + [
            "Manual event windows and bands were supplied by the operator; this is not an automatic result.",
        ],
        "requested_area": {"coverage": "conus", "bounds_wsen": [float(value) for value in bounds]},
    }
    artifacts = {"report": "report.json", "research_config": "research-config.json"}
    for index in range(1, len(events) + 1):
        artifacts[f"event-{index}"] = f"event-{index}.png"
    best = report.get("best")
    if not isinstance(best, dict):
        return {
            "kind": "research_replay",
            "status": "inconclusive",
            "progress": 1,
            "stage": "complete",
            "reason_code": "research_replay_no_candidate",
            "message": "Manual research replay completed without a finite candidate.",
            "coverage": coverage,
            "events": events,
            "candidates": [],
            "research": research,
            "artifacts": artifacts,
        }
    event_ids = [event["event_id"] for event in events]
    flight_ids = list(best.get("flight_ids") or [])
    if len(flight_ids) != len(event_ids):
        raise ValueError("Research report must map exactly one flight to each measured event")
    start = best.get("recording_start_time_s")
    if not isinstance(start, (int, float)) or isinstance(start, bool) or not math.isfinite(start):
        raise ValueError("Research report lacks a finite solved recording start")
    candidate = {
        "lat": float(best["lat"]),
        "lon": float(best["lon"]),
        "score": float(best["score"]),
        "score_kind": "research_configured_ranking",
        "event_ids": event_ids,
        "flight_ids": flight_ids,
        "recording_start_utc": datetime.fromtimestamp(
            float(start), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    accepted = research["accepted_location"]
    return {
        "kind": "research_replay",
        "status": "succeeded" if accepted else "inconclusive",
        "progress": 1,
        "stage": "complete",
        "reason_code": "research_replay_accepted" if accepted else "research_replay_incomplete",
        "message": (
            "Manual research replay completed. "
            f"Accepted location: {str(accepted).lower()}; "
            f"model support complete: {str(research['model_support_complete']).lower()}. "
            "Event windows and bands were supplied by the operator; this is not an automatic result."
        ),
        "coverage": coverage,
        "events": events,
        "candidates": [candidate],
        "research": research,
        "artifacts": artifacts,
    }
