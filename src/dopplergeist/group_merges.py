"""Persistent user merges of harmonic groups.

A merge turns several discovered harmonic groups into one persistent review and
search unit. The merged ID is deterministic from its sorted member IDs, so the
same selection always names the same unit across reloads and jobs. Merges are
annotations for the local workflow: they never rewrite the source job result.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading

MERGE_FILE = "group-merges.json"
SCHEMA_VERSION = 1
_MERGE_FIELDS = frozenset({"merged_id", "member_ids", "created_utc"})
_MERGE_LOCK = threading.RLock()


class GroupMergeError(ValueError):
    """Invalid or unreadable group merge data."""


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise GroupMergeError(f"{name} must be nonempty text")
    return value


def merged_id_for(member_ids):
    """Return the stable merged ID for a collection of member group IDs."""
    unique = sorted(set(_text(group_id, "member group ID") for group_id in member_ids))
    digest = hashlib.sha256("\n".join(unique).encode("utf-8")).hexdigest()[:16]
    return f"merged-{digest}"


def _validate_member_ids(value):
    if not isinstance(value, list) or len(value) < 2:
        raise GroupMergeError("A merge requires at least two member group IDs")
    members = [_text(group_id, "member group ID") for group_id in value]
    if len(set(members)) != len(members):
        raise GroupMergeError("A merge must not repeat a member group ID")
    if any(group_id.startswith("merged-") for group_id in members):
        raise GroupMergeError("A merged group cannot be a member of another merge")
    return sorted(members)


def _validate_created(value):
    return _text(value, "created_utc")


def _normalized_merge(entry):
    if not isinstance(entry, dict) or set(entry) != _MERGE_FIELDS:
        raise GroupMergeError("Invalid group merge entry")
    members = _validate_member_ids(entry["member_ids"])
    merged_id = _text(entry["merged_id"], "merged_id")
    if merged_id != merged_id_for(members):
        raise GroupMergeError("merged_id does not match its member group IDs")
    return {
        "merged_id": merged_id,
        "member_ids": members,
        "created_utc": _validate_created(entry["created_utc"]),
    }


def _validate_document(merges):
    seen_merges, seen_members = set(), set()
    normalized = []
    for entry in merges:
        value = _normalized_merge(entry)
        if value["merged_id"] in seen_merges:
            raise GroupMergeError("Group merges must not repeat a merged ID")
        if seen_members & set(value["member_ids"]):
            raise GroupMergeError("A harmonic group cannot belong to two merges")
        seen_merges.add(value["merged_id"])
        seen_members.update(value["member_ids"])
        normalized.append(value)
    normalized.sort(key=lambda item: (item["created_utc"], item["merged_id"]))
    return {"schema_version": SCHEMA_VERSION, "merges": normalized}


def read_group_merges(job_dir):
    """Read a job's group merges; an absent file means no merges."""
    path = Path(job_dir) / MERGE_FILE
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "merges": []}
    try:
        value = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GroupMergeError(f"Saved group merges are unreadable: {exc}") from exc
    if (not isinstance(value, dict)
            or set(value) != {"schema_version", "merges"}
            or value.get("schema_version") != SCHEMA_VERSION
            or not isinstance(value.get("merges"), list)):
        raise GroupMergeError("Saved group merges have an unsupported shape")
    return _validate_document(value["merges"])


def write_group_merges(job_dir, merges):
    """Write group merges atomically after validating the whole document."""
    if not isinstance(merges, list):
        raise GroupMergeError("Group merges must be a list")
    value = _validate_document(merges)
    with _MERGE_LOCK:
        _atomic_write(Path(job_dir) / MERGE_FILE, value)
    return value


def merge_map(merges):
    """Map every member group ID to its merged group ID."""
    return {member: entry["merged_id"]
            for entry in merges for member in entry["member_ids"]}


def merge_for(merged_id, merges):
    for entry in merges:
        if entry["merged_id"] == merged_id:
            return entry
    return None


def create_group_merge(job_dir, member_ids, known_group_ids):
    """Merge known raw harmonic groups, returning the updated document."""
    members = _validate_member_ids(member_ids)
    try:
        known = set(known_group_ids)
    except TypeError as exc:
        raise GroupMergeError("Known group IDs must be a collection of IDs") from exc
    unknown = [group_id for group_id in members if group_id not in known]
    if unknown:
        raise GroupMergeError(f"Unknown group ID: {', '.join(unknown)}")
    with _MERGE_LOCK:
        document = read_group_merges(job_dir)
        assigned = merge_map(document["merges"])
        overlap = sorted(set(members) & set(assigned))
        if overlap:
            raise GroupMergeError(f"Group already merged: {', '.join(overlap)}")
        merged_id = merged_id_for(members)
        existing = merge_for(merged_id, document["merges"])
        if existing is not None:
            return document
        document["merges"].append({"merged_id": merged_id, "member_ids": members,
                                   "created_utc": _now()})
        return write_group_merges(job_dir, document["merges"])


def remove_group_merge(job_dir, merged_id):
    """Remove one merge; member groups and their labels are untouched."""
    merged_id = _text(merged_id, "merged_id")
    with _MERGE_LOCK:
        document = read_group_merges(job_dir)
        kept = [entry for entry in document["merges"] if entry["merged_id"] != merged_id]
        if len(kept) == len(document["merges"]):
            raise GroupMergeError(f"Unknown merged group ID: {merged_id}")
        return write_group_merges(job_dir, kept)


def logical_group_ids(known_group_ids, merges):
    """Return raw groups that remain plus every merged group ID."""
    known = set(known_group_ids)
    active = [m for m in merges if m["merged_id"] in known or known.issuperset(m["member_ids"])]
    merged = [m["merged_id"] for m in active]
    return sorted(known - set(merge_map(active)) - set(merged)) + merged


def expand_group_id(group_id, merges):
    """Return the raw member group IDs behind a logical group ID."""
    entry = merge_for(group_id, merges)
    return list(entry["member_ids"]) if entry is not None else [group_id]
