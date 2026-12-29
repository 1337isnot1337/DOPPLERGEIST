"""Short descriptions of saved jobs for the job list and the terminal."""
from datetime import datetime, timezone
from pathlib import Path
import re
import shlex
import unicodedata
import uuid

from ._file_io import read_json
from .places import aircraft_label, distinct_places

STATUS_TEXT = {
    "queued": "Waiting in queue", "running": "Running", "needs_input": "Needs input",
    "succeeded": "Location supported", "inconclusive": "Inconclusive", "failed": "Failed",
    "cancelled": "Cancelled", "unreadable": "Unreadable",
}


def clean_filename(value):
    """Return the display name of an uploaded file, or None if there is none."""
    if not isinstance(value, str):
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    return name[:200] or None


def _read(path):
    try:
        value = read_json(path)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def input_info(directory):
    """Return the saved file name, submission time and note of one job, where known."""
    path = Path(directory) / "input.json"
    saved = _read(path)
    known = {key: saved[key] for key in ("filename", "submitted_at", "note") if isinstance(saved.get(key), str)}
    if saved and "submitted_at" not in known:
        # Older jobs did not save this, but the file is written once, on submission.
        known["submitted_at"] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    return known


def describe_job(directory):
    """Describe one job without its events, candidates or artifacts."""
    directory = Path(directory)
    summary = {"job_id": directory.name, **input_info(directory)}
    result, request = _read(directory / "result.json"), _read(directory / "request.json")
    if "status" not in result:
        return dict(summary, status="unreadable", message="The saved result of this job cannot be read.")
    for key in ("status", "stage", "progress", "reason_code", "message"):
        if key in result:
            summary[key] = result[key]
    for key in ("time_window", "search"):
        if request.get(key):
            summary[key] = request[key]
    for key in ("audio_source_job_id", "review_source_job_id"):
        if request.get(key):
            summary["source_job_id"] = request[key]
    duration = (result.get("recording") or {}).get("duration_s")
    if duration is not None:
        summary["duration_s"] = duration
    return summary


def _submitted(directory):
    try:
        return datetime.fromisoformat(input_info(directory)["submitted_at"]).timestamp()
    except (KeyError, ValueError):
        return directory.stat().st_mtime


def list_jobs(root, limit=20):
    """Describe the newest saved jobs, newest first."""
    directories = []
    for path in Path(root).glob("*/result.json"):
        try:
            if uuid.UUID(path.parent.name).hex == path.parent.name:
                directories.append((_submitted(path.parent), path.parent.name, path.parent))
        except (OSError, ValueError):
            continue
    return [describe_job(directory) for _, _, directory in sorted(directories, reverse=True)[:limit]]


def duration_text(seconds):
    seconds = int(max(0, seconds))
    hours, minutes, rest = seconds // 3600, seconds % 3600 // 60, seconds % 60
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def time_window_text(window):
    if not window:
        return "recording time not given"
    start, end = (re.sub(r"\.?0*$", "", text) if "." in text else text for text in
                  (str(window[key]).replace("T", " ").replace("Z", "") for key in ("start_utc", "end_utc")))
    return f"started {start} UTC" if start == end else f"started between {start} and {end} UTC"


def job_table(jobs):
    """Return one block of lines per job for a terminal."""
    lines = []
    for job in jobs:
        submitted = job.get("submitted_at")
        try:
            when = datetime.fromisoformat(submitted).astimezone().strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            when = "unknown time"
        status = STATUS_TEXT.get(job["status"], job["status"])
        if job["status"] == "running" and isinstance(job.get("progress"), (int, float)):
            status += f" {job['progress']:.0%}"
        details = [when, status]
        if "duration_s" in job:
            details.append(duration_text(job["duration_s"]))
        details.append(time_window_text(job.get("time_window")))
        lines += [f"{job['job_id']}  {job.get('filename', '(name not saved)')}", f"    {', '.join(details)}"]
    return lines


def result_lines(result, *, filename=None, jobs="jobs"):
    """Summarize a finished job for a person reading a terminal."""
    job_id, status = result["job_id"], result["status"]
    lines = [f"{STATUS_TEXT.get(status, status)}: {result.get('message') or result.get('reason_code') or status}"]
    recording, events = result.get("recording") or {}, result.get("events") or []
    if recording:
        name = f"{filename}, " if filename else ""
        lines.append(f"Recording: {name}{duration_text(recording['duration_s'])}, "
                     f"{time_window_text(recording.get('time_window'))}")
    if "events" in result:
        groups = {}
        for event in events:
            groups.setdefault(event.get("harmonic_group_id") or event["event_id"], []).append(event)
        lines.append(f"Curves: {len(events)} in {len(groups)} group{'' if len(groups) == 1 else 's'}")
        for members in sorted(groups.values(), key=len, reverse=True)[:3]:
            low, high = min(e["band_hz"][0] for e in members), max(e["band_hz"][1] for e in members)
            lines.append(f"    {len(members)} curve{'' if len(members) == 1 else 's'}, {min(e['start_s'] for e in members):.0f}-"
                         f"{max(e['end_s'] for e in members):.0f} s, {low:.0f}-{high:.0f} Hz")
        if len(groups) > 3:
            lines.append(f"    and {len(groups) - 3} smaller groups")
    candidates = result.get("candidates") or []
    if candidates:
        harmonic_group = {event["event_id"]: event.get("harmonic_group_id") or event["event_id"] for event in events}
        places = distinct_places(candidates, 1 if status == "succeeded" else 6, events)
        lines.append("Supported location:" if status == "succeeded" else "Best place. It is not confirmed:" if len(places) == 1
                     else "Best places for different aircraft or areas. None of them is confirmed:")
        for number, place in enumerate(places, 1):
            candidate = candidates[place["rank"] - 1]
            quality = f"score {candidate['score']:.3f}"
            if "fit" in place:
                flyovers = len({harmonic_group[event_id] for event_id in candidate["event_ids"]})
                quality = f"fit {place['fit']:.2f}" + (f" in {flyovers} flyovers" if flyovers > 1 else "")
            aircraft = ", ".join(dict.fromkeys(map(aircraft_label, candidate["flight_ids"])))
            away = f", {place['distance_m'] / 1000:.1f} km from the first" if number > 1 else ""
            lines.append(f"    {number}. {candidate['lat']:.5f}, {candidate['lon']:.5f}  {quality}  aircraft {aircraft}{away}")
        lines.append("    A fit of 1.00 is perfect. It is not a probability." if "fit" in places[0]
                     else "    A score ranks places. It is not a probability.")
    coverage = result.get("coverage") or {}
    limitations = coverage.get("limitations") or []
    if "technical_details" not in coverage:
        limitations = limitations[:3]  # Older results list the technical details here.
    lines += [f"Limit: {limitation}" for limitation in limitations]
    directory = Path(jobs) / job_id
    option = "" if str(jobs) == "jobs" else f" --jobs {shlex.quote(str(jobs))}"
    config = _read(directory / "operator.json")
    online = "" if config.get("flight_indexes") or config.get("cache_root") else " --online"
    if status in {"queued", "running"}:
        return lines + [f"Watch: dopplergeist job {job_id}{option} --watch"]
    if "time_window" in result.get("required_fields", []) and events:
        lines.append(f"Next: dopplergeist search {job_id}{option} --start-utc YYYY-MM-DDTHH:MM:SSZ --end-utc YYYY-MM-DDTHH:MM:SSZ{online}")
    elif result.get("reason_code") == "data_unavailable" and online:
        lines.append(f"Next: dopplergeist search {job_id}{option}{online}")
    elif ((status == "cancelled" or result.get("reason_code") in {"work_limit", "interrupted"})
          and (directory / "resume.json").is_file()):
        lines.append(f"Next: dopplergeist resume {job_id}{option}")
    elif status in {"succeeded", "inconclusive"} and events:
        lines.append(f"Another time or area: dopplergeist search {job_id}{option} --help")
    if events:
        lines.append(f"Curves and advice: dopplergeist serve{option}, then open http://127.0.0.1:8765/?job={job_id}")
    lines.append(f"All data: {(directory / 'result.json').resolve()}")
    return lines
