"""Publish large, ordinary coarse-tile JSON without sending the diagnostics twice.

A worker encodes the same complete checkpoint as before. Only the parent
checks and imports the private ledger, verifies the staged file, and performs
the final atomic replace. A short-lived descriptor lets the ordered merge
reuse a byte range for the identical array in the support JSON. Resume
always validates the original complete checkpoint and ledger from disk.
"""
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path

from .data_access import DataUnavailable, content_hash, write_json

_KEY = "unclassified_candidate_assessments"
_MARKER = b'"unclassified_candidate_assessments":null'
_COMPACT = json.JSONEncoder(separators=(",", ":"), allow_nan=False).encode
_NEWLINE = os.linesep.encode("ascii")


@dataclass(frozen=True)
class _Ready:
    path: Path
    stage: str
    run_hash: str
    offset: int
    size: int
    count: int
    digest: bytes


@dataclass(frozen=True)
class _Array:
    data: memoryview
    count: int

    def __len__(self):
        return self.count


def _split(record):
    # Use the standard encoder throughout. JSON strings always escape quotes,
    # so a quoted object key cannot be supplied by a nested string. If another
    # object has this same null field, fall back to ordinary serialization.
    encoded = _COMPACT(record).encode("ascii")
    if encoded.count(_MARKER) != 1:
        return None
    start = encoded.index(_MARKER) + len(_MARKER) - 4
    return encoded[:start], encoded[start+4:] + _NEWLINE


def prepare(payload, worker_path, run_hash, stage, directory):
    """Encode only large results. Keep the original path for small tasks."""
    counts = payload["counts"]
    details = counts.get(_KEY)
    if type(details) is not list or len(details) < 96 or not isinstance(worker_path, str):
        return payload, worker_path
    small = dict(payload, counts=dict(counts, **{_KEY: None}))
    halves = _split({"run_hash": run_hash, "payload_hash": content_hash(payload), "payload": small})
    if halves is None:
        return payload, worker_path
    head, tail = halves
    encoded = _COMPACT(details).encode("ascii")
    staging = Path(directory) / (Path(worker_path).name + ".checkpoint")
    digest = hashlib.sha256()
    try:
        with staging.open("xb") as out:
            for chunk in (head, encoded, tail):
                digest.update(chunk)
                out.write(chunk)
    except FileExistsError:
        return payload, worker_path
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    packet = _Ready(staging, stage, run_hash, len(head), len(encoded), len(details), digest.digest())
    # Keep original terrain provenance with errors raised during import.
    stub = {key: payload[key] for key in (
        "terrain_files", "terrain_failures", "terrain_ocean_tiles", "retention_checksum")}
    stub["_staged_checkpoint"] = packet
    return stub, worker_path


def discard(payload, worker_path=None):
    """Remove only the unpublished sibling of the worker's private database."""
    prepared = payload.get("_staged_checkpoint") if isinstance(payload, dict) else None
    if not isinstance(prepared, _Ready) or not prepared.path.name.endswith(".sqlite.checkpoint"):
        return
    if worker_path is not None:
        if not isinstance(worker_path, (str, Path)):
            return
        sibling = Path(str(worker_path) + ".checkpoint")
        if os.path.abspath(prepared.path) != os.path.abspath(sibling):
            return
    try:
        prepared.path.unlink(missing_ok=True)
    except OSError:
        pass


def publish(checkpoint, payload, run_hash, stage):
    item = payload.get("_staged_checkpoint")
    if item is None:
        write_json(checkpoint, {"run_hash": run_hash, "payload_hash": content_hash(payload), "payload": payload},
                   compact=True)
        return checkpoint
    if (not isinstance(item, _Ready) or item.stage != stage or item.run_hash != run_hash
            or item.path.parent != checkpoint.parent / ".tile-workers"):
        raise DataUnavailable("Worker checkpoint identity mismatch")
    with item.path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").digest() != item.digest:
            raise DataUnavailable("Staged worker checkpoint changed")
    try:
        item.path.replace(checkpoint)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        # A separately mounted worker directory cannot rename into output.
        # Recheck the bytes before falling back to the regular local writer.
        encoded = item.path.read_bytes()
        if hashlib.sha256(encoded).digest() != item.digest:
            raise DataUnavailable("Staged worker checkpoint changed") from error
        write_json(checkpoint, json.loads(encoded), compact=True)
    return _Ready(checkpoint, stage, run_hash, item.offset, item.size, item.count, item.digest)


def read_checkpoint(checkpoint):
    """Our writer uses ASCII escapes. Keep locale-aware reading for legacy files."""
    encoded = checkpoint.read_bytes()
    if not encoded.isascii():
        return None, json.loads(checkpoint.read_text())
    return encoded, json.loads(encoded.decode("ascii"))


def reuse(checkpoint, encoded, record, stage):
    """After normal full resume validation, skip only the redundant second parse.

    Older pretty-printed files and processors with other line endings take
    the original path. The re-encoded shell has to match byte for byte.
    """
    if encoded is None or set(record) != {"run_hash", "payload_hash", "payload"}:
        return checkpoint
    payload = record["payload"]
    counts = payload.get("counts")
    details = counts.get(_KEY) if type(counts) is dict else None
    if type(details) is not list or len(details) < 96:
        return checkpoint
    small = dict(payload, counts=dict(counts, **{_KEY: None}))
    halves = _split(dict(record, payload=small))
    if halves is None:
        return checkpoint
    head, tail = halves
    # Reject variant number spellings, duplicate keys and other JSON forms
    # that decode to the same Python structure yet differ on re-encoding.
    if not (encoded.startswith(head + b"[") and encoded.endswith(b"]" + tail)):
        return checkpoint
    canonical = _COMPACT(details).encode("ascii")
    if len(encoded) != len(head) + len(canonical) + len(tail) or not encoded.startswith(canonical, len(head)):
        return checkpoint
    return _Ready(checkpoint, stage, record["run_hash"], len(head), len(canonical),
                  len(details), hashlib.sha256(encoded).digest())


def load(item):
    """Normalize merged rows via the same JSON round trip as the reference."""
    if not isinstance(item, _Ready):
        return json.loads(item.read_text())["payload"]
    encoded = item.path.read_bytes()
    if hashlib.sha256(encoded).digest() != item.digest:
        raise DataUnavailable("Published worker checkpoint changed")
    begin, end = item.offset, item.offset + item.size
    if encoded[begin:begin+1] != b"[" or encoded[end-1:end] != b"]":
        raise DataUnavailable("Invalid worker checkpoint diagnostic range")
    payload = json.loads(encoded[:begin] + b"null" + encoded[end:])["payload"]
    if payload["counts"][_KEY] is not None:
        raise DataUnavailable("Invalid worker checkpoint diagnostic field")
    payload["counts"][_KEY] = _Array(memoryview(encoded)[begin:end], item.count)
    return payload


def write_support(path, value, *, compact):
    """Reuse the exact serialized assessments from the verified checkpoint."""
    details = value[_KEY]
    if not isinstance(details, _Array):
        return write_json(path, value, compact=compact)
    halves = _split(dict(value, **{_KEY: None})) if compact else None
    if halves is None:
        return write_json(path, dict(value, **{_KEY: json.loads(details.data.tobytes())}), compact=compact)
    head, tail = halves
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as out:
        out.write(head)
        out.write(details.data)
        out.write(tail)
    temporary.replace(path)
