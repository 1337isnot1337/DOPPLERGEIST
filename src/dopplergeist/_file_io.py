"""Atomic publication shared by the lightweight job server and analysis workers."""
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import time
import uuid


def read_snapshot(operation):
    # Opening during a Windows rename can also return CRT EACCES with no
    # WinError. Limit retries to the read itself, never JSON decoding.
    for delay in (0.005, 0.01, 0.02, 0.04, 0.08, 0.16, None):
        try:
            return operation()
        except PermissionError as error:
            if os.name != "nt" or delay is None or getattr(error, "winerror", None) not in (None, 5, 32, 33):
                raise
            time.sleep(delay)


def read_json(path):
    return json.loads(read_snapshot(Path(path).read_text))


def replace_conflict(error):
    # Windows readers can deny FILE_SHARE_DELETE until they close the file.
    return (os.name == "nt" and error.filename2 is not None
            and getattr(error, "winerror", None) in (5, 32, 33))


def replace_file(source, destination):
    """Retry the rename only, never rewrite or remove the destination."""
    for delay in (0.01, 0.02, 0.04, 0.08, 0.16) + (0.25,) * 7 + (None,):
        try:
            return source.replace(destination)
        except OSError as error:
            if delay is None or not replace_conflict(error):
                raise
            time.sleep(delay)


@contextmanager
def atomic_output(path, *, binary=False):
    path = Path(path)
    temporary = path.with_name(f".dg-{uuid.uuid4().hex}.tmp")
    stream = temporary.open("xb" if binary else "x")
    try:
        with stream:
            yield stream
        replace_file(temporary, path)
    except BaseException:
        with suppress(OSError):
            temporary.unlink()
        raise


def write_json(path, value, *, compact=False):
    """Atomically write JSON, with optional compact encoding for checkpoints."""
    text = json.dumps(value, indent=None if compact else 2,
                      separators=(",", ":") if compact else None, allow_nan=False)
    with atomic_output(path) as stream:
        stream.write(text + "\n")
