"""Persistent local review labels for harmonic groups.

A harmonic group is the review unit: its labels describe the group's real curve
and whether it should be used as a reanalysis target. Labels are annotations;
they do not change an automatic job's scores, candidates or status. Absence of a
group entry means ``unreviewed``.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading

from .event_reviews import read_reviews

REVIEW_FILE = "group-reviews.json"
REAL_CURVE_LABELS = {"good", "bad"}
REAL_CURVE_STATES = REAL_CURVE_LABELS | {"unreviewed"}
NOTE_LIMIT = 2000
_ENTRY_FIELDS = frozenset({"real_curve", "target", "note", "updated_utc"})
_GROUP_REVIEW_LOCK = threading.RLock()


class GroupReviewError(ValueError):
    """Invalid or unreadable group review data."""


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


def _validate_group_id(group_id):
    if not isinstance(group_id, str) or not group_id.strip():
        raise GroupReviewError("Group reviews must use nonempty group IDs")
    return group_id


def _note_text(group_id, entry):
    if "note" not in entry:
        return ""
    note = entry["note"]
    if not isinstance(note, str):
        raise GroupReviewError(f"note must be text for {group_id}")
    if len(note) > NOTE_LIMIT:
        raise GroupReviewError(f"Review note is too long for {group_id}")
    return note


def _updated_text(group_id, entry):
    if "updated_utc" not in entry:
        return None
    updated = entry["updated_utc"]
    if not isinstance(updated, str):
        raise GroupReviewError(f"updated_utc must be text for {group_id}")
    return updated


def _validate_stored_entry(group_id, entry):
    _validate_group_id(group_id)
    if not isinstance(entry, dict) or set(entry) - _ENTRY_FIELDS:
        raise GroupReviewError(f"Invalid review entry for {group_id}")
    real_curve = entry.get("real_curve")
    if real_curve not in REAL_CURVE_LABELS:
        raise GroupReviewError(f"Unknown real curve label for {group_id}")
    if "target" not in entry:
        raise GroupReviewError(f"Missing target label for {group_id}")
    target = entry["target"]
    if not isinstance(target, bool):
        raise GroupReviewError(f"target must be true or false for {group_id}")
    if target and real_curve != "good":
        raise GroupReviewError(f"target requires a good real curve for {group_id}")
    _note_text(group_id, entry)
    _updated_text(group_id, entry)


def _normalized_entry(group_id, entry, updated_utc):
    _validate_group_id(group_id)
    if not isinstance(entry, dict) or set(entry) - _ENTRY_FIELDS:
        raise GroupReviewError(f"Invalid review entry for {group_id}")
    real_curve = entry.get("real_curve")
    if real_curve not in REAL_CURVE_STATES:
        raise GroupReviewError(f"Unknown real curve label for {group_id}")
    target = entry.get("target", False)
    if not isinstance(target, bool):
        raise GroupReviewError(f"target must be true or false for {group_id}")
    if target and real_curve != "good":
        raise GroupReviewError(f"target requires a good real curve for {group_id}")
    note = _note_text(group_id, entry)
    stored_updated = _updated_text(group_id, entry) or updated_utc
    if real_curve == "unreviewed":
        return None
    normalized = {"real_curve": real_curve, "target": target}
    if note:
        normalized["note"] = note
    normalized["updated_utc"] = stored_updated
    return normalized


def _seed_groups(job_dir, events):
    members = {}
    for event in events:
        if not isinstance(event, dict):
            raise GroupReviewError("Each event must be an object")
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise GroupReviewError("Events must use nonempty event IDs")
        group_id = event.get("harmonic_group_id") or event_id
        _validate_group_id(group_id)
        members.setdefault(group_id, []).append(event_id)
    labels = read_reviews(job_dir)["labels"]
    groups = {}
    for group_id in sorted(members):
        entries = [labels.get(event_id, {}) for event_id in members[group_id]]
        if all(entry.get("label") == "confirmed" for entry in entries):
            groups[group_id] = {"real_curve": "good", "target": False}
        elif all(entry.get("label") == "false_positive" for entry in entries):
            groups[group_id] = {"real_curve": "bad", "target": False}
    return groups


def read_group_reviews(job_dir, events=None):
    """Read group reviews, seeding an absent file in memory from event labels."""
    path = Path(job_dir) / REVIEW_FILE
    if path.is_file():
        try:
            value = json.loads(path.read_text())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GroupReviewError(f"Saved group reviews are unreadable: {exc}") from exc
        if (not isinstance(value, dict)
                or set(value) - {"schema_version", "groups", "updated_utc"}
                or value.get("schema_version") != 1
                or not isinstance(value.get("groups"), dict)):
            raise GroupReviewError("Saved group reviews have an unsupported shape")
        if "updated_utc" in value and not isinstance(value["updated_utc"], str):
            raise GroupReviewError("updated_utc must be text")
        for group_id, entry in value["groups"].items():
            _validate_stored_entry(group_id, entry)
        return value
    value = {"schema_version": 1, "groups": {}}
    if events is not None:
        value["groups"] = _seed_groups(Path(job_dir), events)
    return value


def write_group_reviews(job_dir, groups):
    """Write explicit group reviews atomically, dropping unreviewed entries."""
    if not isinstance(groups, dict):
        raise GroupReviewError("Group reviews must be a mapping")
    for group_id in groups:
        _validate_group_id(group_id)
    with _GROUP_REVIEW_LOCK:
        updated = _now()
        values = {}
        for group_id in sorted(groups):
            entry = _normalized_entry(group_id, groups[group_id], updated)
            if entry is not None:
                values[group_id] = entry
        value = {"schema_version": 1, "groups": values, "updated_utc": updated}
        _atomic_write(Path(job_dir) / REVIEW_FILE, value)
        return value


def apply_group_review(job_dir, known_group_ids, group_id, real_curve, target, note=None, events=None):
    """Apply one group's labels and return the updated review document.

    When ``events`` is supplied and no group-review file exists yet, the
    in-memory seed from event labels is written with this update so earlier
    per-event labels are not lost.
    """
    _validate_group_id(group_id)
    if real_curve not in REAL_CURVE_STATES:
        raise GroupReviewError("real_curve must be good, bad or unreviewed")
    if not isinstance(target, bool):
        raise GroupReviewError("target must be true or false")
    if target and real_curve != "good":
        raise GroupReviewError("target requires a good real curve")
    try:
        known = set(known_group_ids)
    except TypeError as exc:
        raise GroupReviewError("Known group IDs must be a collection of IDs") from exc
    if group_id not in known:
        raise GroupReviewError(f"Unknown group ID: {group_id}")
    if note is not None and not isinstance(note, str):
        raise GroupReviewError("Review note must be text")
    note = (note or "").strip()
    if len(note) > NOTE_LIMIT:
        raise GroupReviewError(f"Review note must be at most {NOTE_LIMIT} characters")
    with _GROUP_REVIEW_LOCK:
        reviews = read_group_reviews(job_dir, events)
        groups = dict(reviews["groups"])
        if real_curve == "unreviewed":
            groups.pop(group_id, None)
        else:
            entry = {"real_curve": real_curve, "target": target, "updated_utc": _now()}
            if note:
                entry["note"] = note
            groups[group_id] = entry
        return write_group_reviews(job_dir, groups)


def group_review_map(job_dir, events=None):
    """Map group IDs to normalized labels, including in-memory seeded values."""
    reviews = read_group_reviews(job_dir, events)
    return {
        group_id: {
            "real_curve": entry["real_curve"],
            "target": bool(entry.get("target", False)),
            "note": entry.get("note", ""),
        }
        for group_id, entry in sorted(reviews["groups"].items())
    }


def group_review_selection(job_dir, events=None):
    """List sorted group IDs selected by real-curve label and target flag."""
    reviews = read_group_reviews(job_dir, events)
    selection = {"good": [], "bad": [], "target": []}
    for group_id, entry in sorted(reviews["groups"].items()):
        if entry["real_curve"] == "good":
            selection["good"].append(group_id)
            if entry.get("target") is True:
                selection["target"].append(group_id)
        elif entry["real_curve"] == "bad":
            selection["bad"].append(group_id)
    return selection


def group_ids_for_curve(job_dir, real_curve, events=None):
    """Return group IDs with the requested good or bad real-curve label."""
    if real_curve not in REAL_CURVE_LABELS:
        raise GroupReviewError("real_curve must be good or bad")
    return group_review_selection(job_dir, events)[real_curve]


def target_group_ids(job_dir, events=None):
    """Return good-curve group IDs explicitly marked as reanalysis targets."""
    return group_review_selection(job_dir, events)["target"]
