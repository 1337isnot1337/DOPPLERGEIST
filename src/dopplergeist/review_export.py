"""Read-only review summaries for one saved job.

The export joins persisted review labels with the job's retained acoustic
proposals, group evidence and optional media index. It reads only files inside
the job directory and never changes the job result or its annotations.
"""
import csv
import io
import json
import math
from pathlib import Path

from .event_reviews import read_reviews
from .group_merges import read_group_merges
from .group_reviews import read_group_reviews
from .manual_lines import read_manual_lines

EXPORT_SCHEMA_VERSION = 1

GROUP_QUALITY_FIELDS = (
    "shared_observation_fraction",
    "harmonic_support",
    "time_overlap_fraction",
    "frequency_span_ratio",
    "flagged_ridges",
    "plausibility_score",
)

CSV_COLUMNS = (
    "event_id",
    "start_s",
    "end_s",
    "band_low_hz",
    "band_high_hz",
    "group_id",
    "merged_group_id",
    "group_real_curve",
    "group_target",
    "group_note",
    "manual_line",
    "manual_f0_hz",
    "manual_speed_mps",
    "manual_slant_range_m",
    "manual_cpa_receive_s",
    "review_label",
    "review_note",
    "source_sha256",
    *GROUP_QUALITY_FIELDS,
    "grouping_basis",
    "physical_source_multiplicity",
    "shape_warning",
    "gap_count",
    "max_gap_s",
    "gap_threshold_s",
    "ridge_reversals",
    "image_path",
    "ridge_csv_path",
    "raw_audio_path",
    "band_limited_audio_path",
)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Saved job data is unreadable: {exc}") from exc


def _result(job_dir):
    value = _read_json(Path(job_dir) / "result.json")
    if not isinstance(value, dict):
        raise ValueError("Saved job result is not a JSON object")
    return value


def _source_hash(result, job_dir):
    recording = result.get("recording")
    if isinstance(recording, dict):
        checksum = recording.get("source_sha256")
        if isinstance(checksum, str) and checksum:
            return checksum
    path = Path(job_dir) / "input.json"
    if path.is_file():
        try:
            value = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        if isinstance(value, dict) and isinstance(value.get("sha256"), str):
            return value["sha256"]
    return None


def _media_index(job_dir):
    path = Path(job_dir) / "discovery/event-media.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _media_name(value):
    """Return a bare filename, rejecting paths that could leave the job."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        return None
    return name if Path(name).name == name else None


def _discovery_path(value):
    name = _media_name(value)
    return f"discovery/{name}" if name else None


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _quality_fields(value):
    if not isinstance(value, dict):
        return {}
    return {name: value[name] for name in GROUP_QUALITY_FIELDS
            if name in value and (isinstance(value[name], bool) or isinstance(value[name], str)
                                  or _finite_number(value[name])
                                  or (name == "flagged_ridges" and isinstance(value[name], list)
                                      and all(isinstance(item, str) for item in value[name])))}


def _group_evidence(group):
    if not isinstance(group, dict):
        return {}
    evidence = {}
    quality = _quality_fields(group.get("quality"))
    if quality:
        evidence["quality"] = quality
    for name in ("grouping_basis", "physical_source_multiplicity"):
        if isinstance(group.get(name), str) and group[name].strip():
            evidence[name] = group[name]
    return evidence


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _ridge_shape(event):
    ridge = event.get("ridge")
    result = {"warning": None, "gap_count": 0, "max_gap_s": None,
              "gap_threshold_s": None, "reversals": 0}
    if not isinstance(ridge, list) or len(ridge) < 3:
        return result
    quality = event.get("quality")
    hop = quality.get("hop_s") if isinstance(quality, dict) else None
    threshold = max(0.5, min(1.5, 2 * hop)) if _finite_number(hop) and hop > 0 else 1.0
    gap_count = 0
    maximum = 0.0
    for previous, point in zip(ridge, ridge[1:]):
        gap = point["time_s"] - previous["time_s"]
        if gap > threshold + 1e-9:
            gap_count += 1
            maximum = max(maximum, gap)
    result.update(gap_count=gap_count, max_gap_s=maximum if gap_count else None,
                  gap_threshold_s=threshold)
    if gap_count:
        result["warning"] = "gap"
        return result
    if len(ridge) < 8:
        return result
    frequencies = [point["frequency_hz"] for point in ridge]
    smoothed = [_median(frequencies[max(0, index - 2):min(len(frequencies), index + 3)])
                for index in range(len(frequencies))]
    band = event.get("band_hz")
    minimum_change = max(0.5, (band[1] - band[0]) * 0.01) if (
        isinstance(band, list) and len(band) == 2) else 0.5
    previous_sign = 0
    reversals = 0
    for before, after in zip(smoothed, smoothed[1:]):
        change = after - before
        if abs(change) < minimum_change:
            continue
        sign = 1 if change > 0 else -1
        if previous_sign and sign != previous_sign:
            reversals += 1
        previous_sign = sign
    result["reversals"] = reversals
    if reversals:
        result["warning"] = "non-monotonic"
    return result


def _event_media(entry):
    if not isinstance(entry, dict):
        return {}
    media = {
        "image": _discovery_path(entry.get("image")),
        "ridge_csv": _discovery_path(entry.get("ridge_csv")),
    }
    audio = entry.get("audio")
    if isinstance(audio, dict):
        media["audio"] = {
            "raw": _discovery_path(audio.get("raw")),
            "band_limited": _discovery_path(audio.get("band_limited")),
        }
    return media


def build_review_export(job_dir):
    """Build one job's review summary from persisted local files."""
    directory = Path(job_dir)
    result = _result(directory)
    reviews = read_reviews(directory)
    event_records = result.get("events") if isinstance(result.get("events"), list) else []
    group_reviews = read_group_reviews(directory, event_records)
    merges = read_group_merges(directory)["merges"]
    manual_lines = read_manual_lines(directory)["lines"]
    member_to_merged = {member: entry["merged_id"]
                        for entry in merges for member in entry["member_ids"]}
    media = _media_index(directory)
    media_events = media.get("events") if isinstance(media.get("events"), dict) else {}
    media_groups = media.get("groups") if isinstance(media.get("groups"), dict) else {}
    export = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "job_id": result.get("job_id", directory.name),
        "source_sha256": _source_hash(result, directory),
        "review": result.get("review"),
        "group_reviews": group_reviews["groups"],
        "group_merges": merges,
        "manual_lines": {group_id: {name: entry[name] for name in
                                    ("f0_hz", "speed_mps", "slant_range_m", "cpa_receive_s")}
                         for group_id, entry in manual_lines.items()},
        "events": [],
    }
    for event in event_records:
        if not isinstance(event, dict):
            continue
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            continue
        group_id = event.get("harmonic_group_id") or event_id
        merged_group_id = member_to_merged.get(group_id)
        logical_id = merged_group_id or group_id
        review = reviews["labels"].get(event_id, {})
        group_review = (group_reviews["groups"].get(logical_id)
                        or group_reviews["groups"].get(group_id, {}))
        manual = manual_lines.get(logical_id) or manual_lines.get(group_id)
        group_evidence = _group_evidence(media_groups.get(group_id))
        event_export = {
            "event_id": event_id,
            "start_s": event.get("start_s"),
            "end_s": event.get("end_s"),
            "band_hz": event.get("band_hz"),
            "group_id": group_id,
            "merged_group_id": merged_group_id,
            "harmonic_group_id": event.get("harmonic_group_id"),
            "review": {
                "label": review.get("label", "unreviewed"),
                "note": review.get("note", ""),
            },
            "group_review": {
                "real_curve": group_review.get("real_curve", "unreviewed"),
                "target": bool(group_review.get("target", False)),
                "note": group_review.get("note", ""),
            },
            "manual_line": ({name: manual[name] for name in
                             ("f0_hz", "speed_mps", "slant_range_m", "cpa_receive_s")}
                            if manual else None),
            "quality": event.get("quality") if isinstance(event.get("quality"), dict) else {},
            "group_evidence": group_evidence,
            "shape": _ridge_shape(event),
            "media": _event_media(media_events.get(event_id)),
        }
        export["events"].append(event_export)
    return export


def _media_fields(event):
    media = event["media"]
    audio = media.get("audio") if isinstance(media.get("audio"), dict) else {}
    return {
        "image_path": media.get("image"),
        "ridge_csv_path": media.get("ridge_csv"),
        "raw_audio_path": audio.get("raw"),
        "band_limited_audio_path": audio.get("band_limited"),
    }


def review_export_csv(job_dir):
    """Build the same summary as CSV text with one row per retained event."""
    export = build_review_export(job_dir)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for event in export["events"]:
        quality = event["group_evidence"].get("quality", {})
        group = event["group_evidence"]
        shape = event["shape"]
        band = event.get("band_hz") if isinstance(event.get("band_hz"), list) else [None, None]
        row = {
            "event_id": event["event_id"],
            "start_s": event.get("start_s"),
            "end_s": event.get("end_s"),
            "band_low_hz": band[0] if len(band) > 0 else None,
            "band_high_hz": band[1] if len(band) > 1 else None,
            "group_id": event["group_id"],
            "merged_group_id": event.get("merged_group_id"),
            "group_real_curve": event["group_review"]["real_curve"],
            "group_target": event["group_review"]["target"],
            "group_note": event["group_review"]["note"],
            "manual_line": "yes" if event.get("manual_line") else "",
            "manual_f0_hz": (event.get("manual_line") or {}).get("f0_hz"),
            "manual_speed_mps": (event.get("manual_line") or {}).get("speed_mps"),
            "manual_slant_range_m": (event.get("manual_line") or {}).get("slant_range_m"),
            "manual_cpa_receive_s": (event.get("manual_line") or {}).get("cpa_receive_s"),
            "review_label": event["review"]["label"],
            "review_note": event["review"]["note"],
            "source_sha256": export["source_sha256"],
            "grouping_basis": group.get("grouping_basis"),
            "physical_source_multiplicity": group.get("physical_source_multiplicity"),
            "shape_warning": shape["warning"],
            "gap_count": shape["gap_count"],
            "max_gap_s": shape["max_gap_s"],
            "gap_threshold_s": shape["gap_threshold_s"],
            "ridge_reversals": shape["reversals"],
        }
        row.update({name: quality.get(name) for name in GROUP_QUALITY_FIELDS})
        if isinstance(row["flagged_ridges"], list):
            row["flagged_ridges"] = json.dumps(row["flagged_ridges"])
        row.update(_media_fields(event))
        writer.writerow(row)
    return output.getvalue()
