"""Export saved curve-review labels with review-agreement and coverage counts.

This is development annotation tooling. The labels are local human judgments of
the displayed acoustic curves, not independent ground truth. The summary uses
review-agreement and coverage language; it does not estimate detector precision,
recall or calibrated accuracy, and it says nothing about localization error.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import sys
from typing import Any

from dopplergeist.event_reviews import ReviewError, read_reviews


SCHEMA_VERSION = 1
SCOPE_NOTE = (
    "Development review-annotation coverage only. Labels are local human judgments "
    "of displayed curves, not independent ground truth, aircraft identities or "
    "probabilities. These counts are not detector precision/recall or localization "
    "accuracy evidence."
)

# Quality fields emitted by the current discovery detector. Additional fields are
# retained in CSV output after these columns when a saved job contains them.
QUALITY_FIELDS = (
    "sequence_score",
    "mean_foreground",
    "median_local_snr_db",
    "median_contrast",
    "moving_vs_flat_db",
    "frequency_resolution_hz",
    "window_s",
    "hop_s",
    "fractional_excursion",
    "variation_ratio",
    "moving_fraction",
    "support_fraction",
    "visible_fraction",
    "independent_visible_windows",
    "median_verified_snr_db",
    "median_verified_dominance_db",
    "harmonic_count",
    "time_uncertainty_s",
    "frequency_uncertainty_hz",
    "frequency_sigma_hz",
    "fragment_count",
    "max_observed_gap_s",
    "frequency_drop_hz",
)

CSV_PREFIX_FIELDS = (
    "event_id",
    "harmonic_group_id",
    "start_s",
    "end_s",
    "duration_s",
    "band_low_hz",
    "band_high_hz",
    "ridge_points",
    "present_in_discovery",
)

CSV_SUFFIX_FIELDS = (
    "gap_flag",
    "gap_count",
    "max_gap_s",
    "gap_threshold_s",
    "shape_flag",
    "reversal_count",
    "flagged",
    "flag_reason",
    "review_label",
    "review_note",
    "review_updated_utc",
    "media_record_present",
    "image_path",
    "audio_path",
    "band_audio_path",
    "ridge_csv_path",
    "image_exists",
    "audio_exists",
    "band_audio_exists",
    "ridge_csv_exists",
    "media_errors",
    "group_proposal_present",
    "group_media_present",
    "group_raw_event_count",
    "group_raw_event_ids",
    "group_ridge_count",
    "group_image_path",
    "group_plot_start_s",
    "group_plot_end_s",
    "group_plot_frequency_low_hz",
    "group_plot_frequency_high_hz",
    "group_plot_scale",
    "group_shared_observation_fraction",
    "group_harmonic_support",
    "group_time_overlap_fraction",
    "group_frequency_span_ratio",
    "group_flagged_ridges",
    "group_plausibility_score",
    "group_source_identity",
    "group_physical_source_multiplicity",
    "group_grouping_basis",
    "group_boundary_basis",
)


class EvaluationError(ValueError):
    """Invalid, missing or inconsistent evaluation input."""


def _fraction(numerator: int, denominator: int) -> float | None:
    return None if denominator <= 0 else numerator / denominator


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _load_json(path: Path, label: str, *, required: bool) -> Any | None:
    if not path.exists():
        if required:
            raise EvaluationError(f"Missing {label}: {path}")
        return None
    if not path.is_file():
        raise EvaluationError(f"{label} is not a regular file: {path}")
    try:
        return json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"Unreadable {label} at {path}: {exc}") from exc


def _validate_event(event: Any, label: str) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise EvaluationError(f"{label} is not a JSON object")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise EvaluationError(f"{label} has no nonempty event_id")
    for name in ("start_s", "end_s"):
        if not _is_number(event.get(name)):
            raise EvaluationError(f"{label} ({event_id}) has no finite numeric {name}")
    if event["end_s"] < event["start_s"]:
        raise EvaluationError(f"{label} ({event_id}) ends before it starts")
    band = event.get("band_hz")
    if not isinstance(band, (list, tuple)) or len(band) != 2 or not all(_is_number(value) for value in band):
        raise EvaluationError(f"{label} ({event_id}) has no two-value numeric band_hz")
    if band[1] < band[0]:
        raise EvaluationError(f"{label} ({event_id}) has a reversed band_hz")
    group_id = event.get("harmonic_group_id", event_id)
    if not isinstance(group_id, str) or not group_id.strip():
        raise EvaluationError(f"{label} ({event_id}) has an invalid harmonic_group_id")
    quality = event.get("quality", {})
    if not isinstance(quality, dict):
        raise EvaluationError(f"{label} ({event_id}) has a non-object quality field")
    ridge = event.get("ridge", [])
    if not isinstance(ridge, list):
        raise EvaluationError(f"{label} ({event_id}) has a non-list ridge field")
    for index, point in enumerate(ridge):
        if not isinstance(point, dict) or not _is_number(point.get("time_s")) \
                or not _is_number(point.get("frequency_hz")):
            raise EvaluationError(f"{label} ({event_id}) ridge point {index} is malformed")
    return event


def _event_map(events: Any, label: str) -> dict[str, dict[str, Any]]:
    if events is None:
        return {}
    if not isinstance(events, list):
        raise EvaluationError(f"{label} events must be a JSON list")
    mapping: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(events):
        checked = _validate_event(event, f"{label} event {index}")
        if checked["event_id"] in mapping:
            raise EvaluationError(f"{label} repeats event_id {checked['event_id']}")
        mapping[checked["event_id"]] = checked
    return mapping


def _upper_median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _ridge_gap_info(event: dict[str, Any]) -> dict[str, Any]:
    # Mirrors the browser review flag in src/dopplergeist/web/app.js.
    hop = event.get("quality", {}).get("hop_s")
    threshold = 1.0
    if _is_number(hop) and hop > 0:
        threshold = max(0.5, min(1.5, 2.0 * hop))
    count, maximum = 0, 0.0
    ridge = event["ridge"]
    for previous, current in zip(ridge, ridge[1:]):
        gap = current["time_s"] - previous["time_s"]
        if gap > threshold + 1e-9:
            count += 1
            maximum = max(maximum, gap)
    return {"gap": count > 0, "count": count, "max_s": maximum, "threshold_s": threshold}


def _ridge_shape(event: dict[str, Any], gaps: dict[str, Any]) -> dict[str, Any]:
    # Mirrors the browser's non-monotonic review flag, including ridge-length and
    # median-smoothing rules. This is a review aid, not a detector rejection.
    ridge = event["ridge"]
    reversals = 0
    if len(ridge) >= 8:
        frequencies = [point["frequency_hz"] for point in ridge]
        smoothed = [
            _upper_median(frequencies[max(0, index - 2):min(len(frequencies), index + 3)])
            for index in range(len(frequencies))
        ]
        minimum_change = max(0.5, (event["band_hz"][1] - event["band_hz"][0]) * 0.01)
        previous_sign = 0
        for previous, current in zip(smoothed, smoothed[1:]):
            change = current - previous
            if abs(change) < minimum_change:
                continue
            sign = 1 if change > 0 else -1
            if previous_sign and sign != previous_sign:
                reversals += 1
            previous_sign = sign
    non_monotonic = reversals > 0
    reason = "gap" if gaps["gap"] else ("non_monotonic" if non_monotonic else None)
    return {
        "gap": gaps["gap"],
        "gap_count": gaps["count"],
        "max_gap_s": gaps["max_s"],
        "gap_threshold_s": gaps["threshold_s"],
        "non_monotonic": non_monotonic,
        "reversal_count": reversals,
        "flagged": gaps["gap"] or non_monotonic,
        "reason": reason,
    }


def _relative_path(job_dir: Path, path: Path) -> str:
    try:
        return path.relative_to(job_dir).as_posix()
    except ValueError:
        return str(path)


def _discovery_path(job_dir: Path, name: Any) -> tuple[str | None, bool]:
    if not isinstance(name, str) or not name.strip():
        return None, False
    path = Path(name)
    if not path.is_absolute():
        path = job_dir / "discovery" / path
    return _relative_path(job_dir, path), path.is_file()


def _media_record(job_dir: Path, entry: Any) -> dict[str, Any]:
    result = {
        "record_present": isinstance(entry, dict),
        "image": None,
        "audio": None,
        "band_audio": None,
        "ridge_csv": None,
        "image_exists": False,
        "audio_exists": False,
        "band_audio_exists": False,
        "ridge_csv_exists": False,
        "errors": [],
    }
    if not isinstance(entry, dict):
        return result
    result["image"], result["image_exists"] = _discovery_path(job_dir, entry.get("image"))
    result["ridge_csv"], result["ridge_csv_exists"] = _discovery_path(job_dir, entry.get("ridge_csv"))
    audio = entry.get("audio")
    if isinstance(audio, dict):
        result["audio"], result["audio_exists"] = _discovery_path(job_dir, audio.get("raw"))
        result["band_audio"], result["band_audio_exists"] = _discovery_path(
            job_dir, audio.get("band_limited"))
    errors = entry.get("errors", [])
    if isinstance(errors, list):
        result["errors"] = [str(error) for error in errors]
    return result


def _group_evidence(
    job_dir: Path,
    group_id: str,
    proposals: dict[str, dict[str, Any]],
    group_media: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    proposal = proposals.get(group_id)
    media_entry = group_media.get(group_id)
    if proposal is None and media_entry is None:
        return None
    media = None
    if media_entry is not None:
        image, exists = _discovery_path(job_dir, media_entry.get("image"))
        media = {
            "ridges": media_entry.get("ridges"),
            "image": image,
            "image_exists": exists,
            "plot": media_entry.get("plot"),
            "quality": media_entry.get("quality"),
        }
    return {"proposal": proposal, "media": media}


def _proposal_map(discovery: Any) -> dict[str, dict[str, Any]]:
    if discovery is None:
        return {}
    if not isinstance(discovery, dict):
        raise EvaluationError("discovery.json must contain a JSON object")
    proposals = discovery.get("proposals", [])
    if not isinstance(proposals, list):
        raise EvaluationError("discovery.json proposals must be a JSON list")
    mapping: dict[str, dict[str, Any]] = {}
    for index, proposal in enumerate(proposals):
        if not isinstance(proposal, dict):
            raise EvaluationError(f"discovery.json proposal {index} is not a JSON object")
        group_id = proposal.get("event_id")
        if not isinstance(group_id, str) or not group_id.strip():
            raise EvaluationError(f"discovery.json proposal {index} has no nonempty event_id")
        if group_id in mapping:
            raise EvaluationError(f"discovery.json repeats proposal event_id {group_id}")
        mapping[group_id] = proposal
    return mapping


def _group_media_map(media_index: Any) -> dict[str, dict[str, Any]]:
    if media_index is None:
        return {}
    if not isinstance(media_index, dict):
        raise EvaluationError("event-media.json must contain a JSON object")
    groups = media_index.get("groups", {})
    if not isinstance(groups, dict):
        raise EvaluationError("event-media.json groups must be a JSON object")
    mapping = {}
    for group_id, entry in groups.items():
        if not isinstance(group_id, str) or not group_id.strip() or not isinstance(entry, dict):
            raise EvaluationError("event-media.json has a malformed group entry")
        mapping[group_id] = entry
    return mapping


def _media_entries(media_index: Any) -> dict[str, dict[str, Any]]:
    if media_index is None:
        return {}
    if not isinstance(media_index, dict):
        raise EvaluationError("event-media.json must contain a JSON object")
    events = media_index.get("events", {})
    if not isinstance(events, dict):
        raise EvaluationError("event-media.json events must be a JSON object")
    mapping = {}
    for event_id, entry in events.items():
        if not isinstance(event_id, str) or not event_id.strip() or not isinstance(entry, dict):
            raise EvaluationError("event-media.json has a malformed event entry")
        mapping[event_id] = entry
    return mapping


def _media_file_counts(job_dir: Path, media_entries: dict[str, dict[str, Any]],
                       group_media: dict[str, dict[str, Any]]) -> dict[str, int]:
    names: set[str] = set()
    for entry in media_entries.values():
        for key in ("image", "ridge_csv"):
            if isinstance(entry.get(key), str) and entry[key].strip():
                names.add(entry[key])
        audio = entry.get("audio")
        if isinstance(audio, dict):
            for key in ("raw", "band_limited"):
                if isinstance(audio.get(key), str) and audio[key].strip():
                    names.add(audio[key])
    for entry in group_media.values():
        if isinstance(entry.get("image"), str) and entry["image"].strip():
            names.add(entry["image"])
    available = sum(_discovery_path(job_dir, name)[1] for name in names)
    return {"indexed": len(names), "available_on_disk": available,
            "missing_on_disk": len(names) - available}


def _event_signature(event: dict[str, Any]) -> tuple[Any, ...]:
    return (
        round(float(event["start_s"]), 9),
        round(float(event["end_s"]), 9),
        round(float(event["band_hz"][0]), 9),
        round(float(event["band_hz"][1]), 9),
        event.get("harmonic_group_id", event["event_id"]),
    )


def _review_fields(labels: dict[str, Any], event_id: str) -> dict[str, Any]:
    entry = labels.get(event_id)
    if not isinstance(entry, dict):
        return {"label": "unreviewed", "note": None, "updated_utc": None}
    return {
        "label": entry.get("label", "unreviewed"),
        "note": entry.get("note"),
        "updated_utc": entry.get("updated_utc"),
    }


def _event_row(
    job_dir: Path,
    event: dict[str, Any],
    *,
    discovery_present: bool,
    discovery_ids: set[str],
    labels: dict[str, Any],
    media_entries: dict[str, dict[str, Any]],
    proposals: dict[str, dict[str, Any]],
    group_media: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    event_id = event["event_id"]
    group_id = event.get("harmonic_group_id", event_id)
    gaps = _ridge_gap_info(event)
    shape = _ridge_shape(event, gaps)
    media = _media_record(job_dir, media_entries.get(event_id))
    group_evidence = _group_evidence(job_dir, group_id, proposals, group_media)
    return {
        "event_id": event_id,
        "harmonic_group_id": group_id,
        "present_in_discovery": event_id in discovery_ids if discovery_present else None,
        "start_s": event["start_s"],
        "end_s": event["end_s"],
        "duration_s": event["end_s"] - event["start_s"],
        "band_hz": [event["band_hz"][0], event["band_hz"][1]],
        "ridge_points": len(event["ridge"]),
        "quality": dict(event.get("quality", {})),
        "flags": shape,
        "review": _review_fields(labels, event_id),
        "media": media,
        "group_evidence": group_evidence,
    }


def _group_counts(events: list[dict[str, Any]], media_entries: dict[str, dict[str, Any]],
                  proposals: dict[str, dict[str, Any]],
                  group_media: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        grouped.setdefault(event["harmonic_group_id"], []).append(event)
    rows = []
    for group_id in sorted(grouped):
        members = grouped[group_id]
        reviewed = sum(member["review"]["label"] != "unreviewed" for member in members)
        confirmed = sum(member["review"]["label"] == "confirmed" for member in members)
        false_positive = sum(member["review"]["label"] == "false_positive" for member in members)
        flagged = sum(member["flags"]["flagged"] for member in members)
        gap_flagged = sum(member["flags"]["gap"] for member in members)
        non_monotonic = sum(member["flags"]["non_monotonic"] for member in members)
        rows.append({
            "harmonic_group_id": group_id,
            "total_events": len(members),
            "reviewed": reviewed,
            "confirmed": confirmed,
            "false_positive": false_positive,
            "unreviewed": len(members) - reviewed,
            "flagged": flagged,
            "gap_flagged": gap_flagged,
            "non_monotonic_flagged": non_monotonic,
            "review_fraction": _fraction(reviewed, len(members)),
            "flag_fraction": _fraction(flagged, len(members)),
            "with_media_record": sum(
                member["event_id"] in media_entries for member in members),
            "group_proposal_present": group_id in proposals,
            "group_media_present": group_id in group_media,
        })
    return rows


def _summary(events: list[dict[str, Any]], per_group: list[dict[str, Any]]) -> dict[str, Any]:
    reviewed = [event for event in events if event["review"]["label"] != "unreviewed"]
    confirmed = [event for event in reviewed if event["review"]["label"] == "confirmed"]
    false_positive = [event for event in reviewed if event["review"]["label"] == "false_positive"]
    flagged = [event for event in events if event["flags"]["flagged"]]
    reviewed_flagged = sum(event["flags"]["flagged"] for event in reviewed)
    flagged_reviewed = sum(event["review"]["label"] != "unreviewed" for event in flagged)
    flagged_false_positive = sum(event["review"]["label"] == "false_positive" for event in flagged)
    flagged_confirmed = sum(event["review"]["label"] == "confirmed" for event in flagged)
    unreviewed_flagged = sum(event["flags"]["flagged"] for event in events
                             if event["review"]["label"] == "unreviewed")
    return {
        "total_events": len(events),
        "reviewed": len(reviewed),
        "confirmed": len(confirmed),
        "false_positive": len(false_positive),
        "unreviewed": len(events) - len(reviewed),
        "flagged": len(flagged),
        "review_agreement": {
            "reviewed": len(reviewed),
            "reviewed_flagged": reviewed_flagged,
            "reviewed_flagged_fraction": _fraction(reviewed_flagged, len(reviewed)),
            "reviewed_unflagged": len(reviewed) - reviewed_flagged,
            "reviewed_confirmed": len(confirmed),
            "reviewed_false_positive": len(false_positive),
            "flagged": len(flagged),
            "flagged_reviewed": flagged_reviewed,
            "flagged_reviewed_fraction": _fraction(flagged_reviewed, len(flagged)),
            "flagged_unreviewed": len(flagged) - flagged_reviewed,
            "flagged_confirmed": flagged_confirmed,
            "flagged_false_positive": flagged_false_positive,
            "flagged_false_positive_fraction": _fraction(flagged_false_positive, len(flagged)),
            "flagged_false_positive_fraction_of_reviewed_flagged": _fraction(
                flagged_false_positive, flagged_reviewed),
            "unreviewed_flagged": unreviewed_flagged,
            "unflagged_reviewed": len(reviewed) - reviewed_flagged,
            "unflagged_false_positive": len(false_positive) - flagged_false_positive,
            "unflagged_false_positive_fraction": _fraction(
                len(false_positive) - flagged_false_positive,
                len(reviewed) - reviewed_flagged),
        },
        "groups": {
            "total": len(per_group),
            "with_reviews": sum(row["reviewed"] > 0 for row in per_group),
            "fully_reviewed": sum(row["reviewed"] == row["total_events"] for row in per_group),
            "with_confirmed": sum(row["confirmed"] > 0 for row in per_group),
            "with_false_positive": sum(row["false_positive"] > 0 for row in per_group),
            "with_flags": sum(row["flagged"] > 0 for row in per_group),
            "with_group_proposal": sum(row["group_proposal_present"] for row in per_group),
            "with_group_media": sum(row["group_media_present"] for row in per_group),
        },
    }


def _coverage(events: list[dict[str, Any]], per_group: list[dict[str, Any]],
              media_entries: dict[str, dict[str, Any]],
              files: dict[str, bool], discovery_count: int | None,
              media_file_counts: dict[str, int]) -> dict[str, Any]:
    reviewed = sum(event["review"]["label"] != "unreviewed" for event in events)
    return {
        "files": files,
        "events": {
            "result_events": len(events),
            "discovery_events": discovery_count,
            "exported_events": len(events),
            "reviewed": reviewed,
            "review_fraction": _fraction(reviewed, len(events)),
            "with_media_record": sum(event["media"]["record_present"] for event in events),
            "with_image": sum(event["media"]["image"] is not None for event in events),
            "with_audio": sum(event["media"]["audio"] is not None for event in events),
            "with_band_audio": sum(event["media"]["band_audio"] is not None for event in events),
            "with_group_proposal": sum(
                event["group_evidence"] is not None
                and event["group_evidence"].get("proposal") is not None for event in events),
            "with_group_media": sum(
                event["group_evidence"] is not None
                and event["group_evidence"].get("media") is not None for event in events),
        },
        "groups": {
            "total": len(per_group),
            "with_reviews": sum(row["reviewed"] > 0 for row in per_group),
            "fully_reviewed": sum(row["reviewed"] == row["total_events"] for row in per_group),
            "with_group_proposal": sum(row["group_proposal_present"] for row in per_group),
            "with_group_media": sum(row["group_media_present"] for row in per_group),
        },
        "media_files": media_file_counts,
    }


def _consistency(result_events: dict[str, dict[str, Any]],
                 discovery_events: dict[str, dict[str, Any]],
                 discovery_present: bool,
                 review_ids: set[str]) -> dict[str, Any]:
    result_ids = set(result_events)
    discovery_ids = set(discovery_events)
    conflicts = []
    if discovery_present:
        conflicts = sorted(
            event_id for event_id in result_ids & discovery_ids
            if _event_signature(result_events[event_id])
            != _event_signature(discovery_events[event_id])
        )
    return {
        "result_events": len(result_events),
        "discovery_events": len(discovery_events) if discovery_present else None,
        "event_id_sets_match": None if not discovery_present else result_ids == discovery_ids,
        "result_only_event_ids": sorted(result_ids - discovery_ids) if discovery_present else [],
        "discovery_only_event_ids": sorted(discovery_ids - result_ids) if discovery_present else [],
        "conflicting_event_ids": conflicts,
        "review_labels_without_exported_event": sorted(review_ids - result_ids),
    }


def _warnings(consistency: dict[str, Any], *, discovery_present: bool,
              reviews_present: bool, media_present: bool,
              media_file_counts: dict[str, int], event_count: int) -> list[str]:
    warnings = []
    if not discovery_present:
        warnings.append(
            "Discovery index is absent; group proposals and the result/discovery cross-check are unavailable.")
    if not media_present:
        warnings.append(
            "Event media index is absent; image/audio paths and media coverage are unavailable.")
    if not reviews_present:
        warnings.append("No review-label file is present; every exported event is unreviewed.")
    if event_count == 0:
        warnings.append("result.json contains no events; the exported per-event table is empty.")
    if consistency["result_only_event_ids"]:
        warnings.append(
            f"{len(consistency['result_only_event_ids'])} result event ID(s) are absent from "
            "the discovery index; group evidence may be incomplete.")
    if consistency["discovery_only_event_ids"]:
        warnings.append(
            f"{len(consistency['discovery_only_event_ids'])} discovery event ID(s) are absent "
            "from result.json and are not in the exported table.")
    if consistency["conflicting_event_ids"]:
        warnings.append(
            f"{len(consistency['conflicting_event_ids'])} event record(s) differ between "
            "result.json and discovery.json; the result record is exported.")
    if consistency["review_labels_without_exported_event"]:
        warnings.append(
            f"{len(consistency['review_labels_without_exported_event'])} review label(s) refer "
            "to event IDs absent from result.json; they are excluded from counts.")
    if media_file_counts["missing_on_disk"]:
        warnings.append(
            f"{media_file_counts['missing_on_disk']} indexed media file(s) are not present on "
            "disk; their paths are retained but the review evidence may be unavailable.")
    return warnings


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return value


def _csv_rows(events: list[dict[str, Any]], quality_names: list[str]) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        flags = event["flags"]
        media = event["media"]
        review = event["review"]
        group = event["group_evidence"]
        proposal = group.get("proposal") if group else None
        group_media = group.get("media") if group else None
        group_quality = group_media.get("quality") if group_media else None
        group_quality = group_quality if isinstance(group_quality, dict) else {}
        plot = group_media.get("plot") if group_media else None
        plot = plot if isinstance(plot, dict) else {}
        frequencies = plot.get("frequency_hz")
        if not isinstance(frequencies, list) or len(frequencies) < 2:
            frequencies = [None, None]
        row = {
            "event_id": event["event_id"],
            "harmonic_group_id": event["harmonic_group_id"],
            "start_s": event["start_s"],
            "end_s": event["end_s"],
            "duration_s": event["duration_s"],
            "band_low_hz": event["band_hz"][0],
            "band_high_hz": event["band_hz"][1],
            "ridge_points": event["ridge_points"],
            "present_in_discovery": event["present_in_discovery"],
            "gap_flag": flags["gap"],
            "gap_count": flags["gap_count"],
            "max_gap_s": flags["max_gap_s"],
            "gap_threshold_s": flags["gap_threshold_s"],
            "shape_flag": flags["non_monotonic"],
            "reversal_count": flags["reversal_count"],
            "flagged": flags["flagged"],
            "flag_reason": flags["reason"],
            "review_label": review["label"],
            "review_note": review["note"],
            "review_updated_utc": review["updated_utc"],
            "media_record_present": media["record_present"],
            "image_path": media["image"],
            "audio_path": media["audio"],
            "band_audio_path": media["band_audio"],
            "ridge_csv_path": media["ridge_csv"],
            "image_exists": media["image_exists"],
            "audio_exists": media["audio_exists"],
            "band_audio_exists": media["band_audio_exists"],
            "ridge_csv_exists": media["ridge_csv_exists"],
            "media_errors": "; ".join(media["errors"]),
            "group_proposal_present": proposal is not None,
            "group_media_present": group_media is not None,
            "group_raw_event_count": (
                len(proposal.get("raw_event_ids", []))
                if isinstance(proposal, dict) and isinstance(proposal.get("raw_event_ids"), list)
                else None),
            "group_raw_event_ids": (
                ";".join(str(value) for value in proposal.get("raw_event_ids", []))
                if isinstance(proposal, dict) and isinstance(proposal.get("raw_event_ids"), list)
                else None),
            "group_ridge_count": group_media.get("ridges") if group_media else None,
            "group_image_path": group_media.get("image") if group_media else None,
            "group_plot_start_s": plot.get("start_s"),
            "group_plot_end_s": plot.get("end_s"),
            "group_plot_frequency_low_hz": frequencies[0],
            "group_plot_frequency_high_hz": frequencies[1],
            "group_plot_scale": plot.get("scale"),
            "group_shared_observation_fraction": group_quality.get("shared_observation_fraction"),
            "group_harmonic_support": group_quality.get("harmonic_support"),
            "group_time_overlap_fraction": group_quality.get("time_overlap_fraction"),
            "group_frequency_span_ratio": group_quality.get("frequency_span_ratio"),
            "group_flagged_ridges": group_quality.get("flagged_ridges"),
            "group_plausibility_score": group_quality.get("plausibility_score"),
            "group_source_identity": proposal.get("source_identity") if proposal else None,
            "group_physical_source_multiplicity": (
                proposal.get("physical_source_multiplicity") if proposal else None),
            "group_grouping_basis": proposal.get("grouping_basis") if proposal else None,
            "group_boundary_basis": proposal.get("boundary_basis") if proposal else None,
        }
        for name in quality_names:
            row[f"quality_{name}"] = event["quality"].get(name)
        rows.append({name: _csv_value(value) for name, value in row.items()})
    return rows


def export(job_dir: Path, output_dir: Path, formats: tuple[str, ...] = ("json", "csv")) -> dict[str, Any]:
    """Read a saved job and write the review-evaluation report.

    The per-event table is the ``result.json`` event set. Discovery and media
    artifacts are optional cross-checks; labels are never used to filter events.
    """
    job_dir = Path(job_dir)
    output_dir = Path(output_dir)
    if not job_dir.is_dir():
        raise EvaluationError(f"Job directory is absent: {job_dir}")
    if not formats or set(formats) - {"json", "csv"}:
        raise EvaluationError("--format accepts only json and csv")

    result = _load_json(job_dir / "result.json", "result.json", required=True)
    if not isinstance(result, dict):
        raise EvaluationError("result.json must contain a JSON object")
    result_events = _event_map(result.get("events", []), "result.json")

    discovery = _load_json(job_dir / "discovery/discovery.json", "discovery/discovery.json",
                           required=False)
    discovery_present = discovery is not None
    if discovery is not None and not isinstance(discovery, dict):
        raise EvaluationError("discovery/discovery.json must contain a JSON object")
    discovery_events = _event_map(
        discovery.get("events", []) if isinstance(discovery, dict) else [], "discovery.json")
    proposals = _proposal_map(discovery)

    media_index = _load_json(job_dir / "discovery/event-media.json",
                             "discovery/event-media.json", required=False)
    media_present = media_index is not None
    media_entries = _media_entries(media_index)
    group_media = _group_media_map(media_index)

    review_path = job_dir / "event-reviews.json"
    reviews_present = review_path.is_file()
    if review_path.exists() and not review_path.is_file():
        raise EvaluationError(f"event-reviews.json is not a regular file: {review_path}")
    try:
        reviews = read_reviews(job_dir)
    except ReviewError as exc:
        raise EvaluationError(f"Invalid review labels at {review_path}: {exc}") from exc
    labels = reviews.get("labels", {})
    if not isinstance(labels, dict):
        raise EvaluationError(f"Invalid review labels at {review_path}: labels is not an object")

    events = [
        _event_row(
            job_dir, event,
            discovery_present=discovery_present,
            discovery_ids=set(discovery_events),
            labels=labels,
            media_entries=media_entries,
            proposals=proposals,
            group_media=group_media,
        )
        for event in sorted(result_events.values(),
                            key=lambda item: (item["start_s"], item["event_id"]))
    ]
    per_group = _group_counts(events, media_entries, proposals, group_media)
    summary = _summary(events, per_group)
    media_file_counts = _media_file_counts(job_dir, media_entries, group_media)
    files = {
        "result_json": True,
        "event_reviews_json": reviews_present,
        "discovery_json": discovery_present,
        "event_media_json": media_present,
    }
    coverage = _coverage(events, per_group, media_entries, files,
                         len(discovery_events) if discovery_present else None,
                         media_file_counts)
    consistency = _consistency(result_events, discovery_events, discovery_present,
                               set(labels))
    warnings = _warnings(
        consistency,
        discovery_present=discovery_present,
        reviews_present=reviews_present,
        media_present=media_present,
        media_file_counts=media_file_counts,
        event_count=len(events),
    )
    report = {
        "schema_version": SCHEMA_VERSION,
        "job_id": result.get("job_id"),
        "job_status": result.get("status"),
        "job_reason_code": result.get("reason_code"),
        "job_result_coverage": result.get("coverage"),
        "scope_note": SCOPE_NOTE,
        "inputs": {
            "result": "result.json",
            "reviews": "event-reviews.json" if reviews_present else None,
            "discovery": "discovery/discovery.json" if discovery_present else None,
            "event_media": "discovery/event-media.json" if media_present else None,
        },
        "summary": summary,
        "coverage": coverage,
        "artifact_consistency": consistency,
        "warnings": warnings,
        "events": events,
        "per_group": per_group,
    }

    if output_dir.exists():
        raise EvaluationError(f"Output directory already exists: {output_dir}")
    try:
        output_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise EvaluationError(f"Could not create output directory {output_dir}: {exc}") from exc

    if "json" in formats:
        path = output_dir / "review-evaluation.json"
        path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    if "csv" in formats:
        quality_names = [name for name in QUALITY_FIELDS
                         if any(name in event["quality"] for event in events)]
        for event in events:
            for name in sorted(event["quality"]):
                if name not in quality_names:
                    quality_names.append(name)
        fieldnames = (list(CSV_PREFIX_FIELDS)
                      + [f"quality_{name}" for name in quality_names]
                      + list(CSV_SUFFIX_FIELDS))
        rows = _csv_rows(events, quality_names)
        path = output_dir / "review-events.csv"
        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return report


def _parse_formats(value: str) -> tuple[str, ...]:
    formats = []
    for item in value.split(","):
        name = item.strip().lower()
        if name not in {"json", "csv"}:
            raise EvaluationError("--format accepts only json and csv")
        if name not in formats:
            formats.append(name)
    if not formats:
        raise EvaluationError("--format must select json and/or csv")
    return tuple(formats)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", required=True, type=Path,
                        help="Directory containing saved jobs.")
    parser.add_argument("--job", required=True, help="Saved job ID.")
    parser.add_argument("--output", required=True, type=Path,
                        help="New directory for the report and per-event CSV.")
    parser.add_argument("--format", default="json,csv",
                        help="Comma-separated output formats: json,csv (default: both).")
    args = parser.parse_args(argv)
    try:
        if Path(args.job).name != args.job:
            raise EvaluationError("--job must be a job ID, not a filesystem path")
        formats = _parse_formats(args.format)
        report = export(args.jobs / args.job, args.output, formats)
    except (EvaluationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "job_id": report["job_id"],
        "output": str(args.output),
        "summary": report["summary"],
        "coverage": report["coverage"],
    }, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
