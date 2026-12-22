"""Shortlist historical traces with readsb's half-hour position samples.

An overview can miss an aircraft even when every step is present. A shortlist
is only for opt-in partial searches and cannot establish complete coverage.
"""
import gzip
import io
import math
import re
import tarfile
import zlib

import numpy as np

# An index joins positions up to 30 s apart, so an aircraft can cross the edge of
# the area up to 30 s and one overview step before or after a position in it.
MAX_GAP_S = 30.0
MAX_STEP_S = 60.0
MAX_SPEED_M_S = 250.0
MAX_OVERVIEW_BYTES = 64 * 1024 * 1024
# With this share of the day's aircraft, an index of the whole day is the better
# use of the time, because it also serves every later search of the day.
MAX_SHARE = 1 / 3


class _JoinedParts(io.RawIOBase):
    """Random access to the parts of a split archive as one file."""

    def __init__(self, paths):
        self.files = []
        try:
            for path in paths:
                self.files.append(open(path, "rb", buffering=0))
            self.sizes = [file.seek(0, 2) for file in self.files]
        except OSError:
            self.close()
            raise
        self.position = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("Invalid seek mode")
        position = (0, self.position, sum(self.sizes))[whence] + offset
        if position < 0:
            raise ValueError("Negative archive offset")
        self.position = position
        return self.position

    def readinto(self, buffer):
        start = self.position
        for file, size in zip(self.files, self.sizes):
            if start < size:
                file.seek(start)
                count = file.readinto(memoryview(buffer)[:size - start])
                self.position += count
                return count
            start -= size
        return 0

    def close(self):
        for file in self.files:
            file.close()
        super().close()


def read_spans(paths, spans):
    """Yield the bytes at each ``(offset, size)`` of an archive."""
    with io.BufferedReader(_JoinedParts(paths)) as reader:
        for offset, size in spans:
            reader.seek(offset)
            data = reader.read(size)
            if len(data) != size:
                raise EOFError("The archive ends inside a file")
            yield data


def _contents(paths):
    """Return the positions of regular trace and overview files in an uncompressed tar."""
    traces, overviews = {}, {}
    with io.BufferedReader(_JoinedParts(paths), 1024 * 1024) as reader:
        end = reader.seek(0, 2)
        reader.seek(0)
        with tarfile.open(fileobj=reader, mode="r:") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                span = (member.offset_data, member.size)
                if member.sparse is not None or member.size < 0 or sum(span) > end:
                    raise ValueError("Unsupported or incomplete member")
                if match := re.search(r"(?:^|/)trace_full_(~?[0-9a-f]{6})\.json$", member.name):
                    traces.setdefault(match[1], []).append(span)
                elif "trace_full_" in member.name and member.name.endswith(".json"):
                    raise ValueError("Unknown archive trace name")
                elif match := re.search(r"(?:^|/)heatmap/([0-4][0-9])\.bin\.ttf$", member.name):
                    if int(match[1]) in overviews or member.size > MAX_OVERVIEW_BYTES:
                        raise ValueError("Duplicate or oversized overview")
                    overviews[int(match[1])] = span
    return traces, overviews


def _overview_positions(raw):
    """Read a readsb overview: the times of its steps, and the step, address, latitude and longitude of each position.

    Rows have four 32-bit integers. The first block lists the row at which each
    step starts. A row with a callsign has a latitude of 2**30 or more.
    """
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
        data = compressed.read(MAX_OVERVIEW_BYTES + 1)
    if not data or len(data) > MAX_OVERVIEW_BYTES:
        raise ValueError("Empty or oversized overview")
    rows = np.frombuffer(data, dtype="<i4").reshape(-1, 4)
    bits = rows.view("<u4")
    if not 0 < rows[0, 0] < len(rows):
        raise ValueError("Invalid overview directory")
    starts = rows[:rows[0, 0], 0]
    if (np.any(starts < 0) or np.any(starts >= len(rows)) or np.any(np.diff(starts) <= 0)
            or np.any(bits[starts, 0] != 0x0e7f7c9d)):
        raise ValueError("Unknown overview format")
    clock = (bits[starts, 1] * 2.0 ** 32 + bits[starts, 2]) / 1000
    number = np.arange(len(rows))
    use = (number > starts[0]) & (rows[:, 1] < 2 ** 30)
    use[starts] = False
    number = number[use]
    lat, lon = rows[number, 1] / 1e6, rows[number, 2] / 1e6
    if not len(number) or np.any(np.abs(lat) > 90) or np.any(np.abs(lon) > 180):
        raise ValueError("Missing or invalid sampled positions")
    return clock, np.searchsorted(starts, number, side="right") - 1, bits[number, 0], lat, lon


def _addresses_in_reach(paths, overviews, day_start, bounds, times):
    margin_s = MAX_GAP_S + MAX_STEP_S
    first = max(day_start, times[0] - margin_s)
    last = min(day_start + 86400, times[1] + margin_s)
    slots = range(int((first - day_start) // 1800), min(47, int((last - day_start) // 1800)) + 1)
    west, south, east, north = bounds
    margin = MAX_SPEED_M_S * margin_s / 110000
    latitude = max(abs(south), abs(north)) + margin
    if latitude >= 90:
        raise ValueError("Use the daily index near a pole")
    margin_lon = margin / math.cos(math.radians(latitude))
    if west - margin_lon < -180 or east + margin_lon > 180:
        raise ValueError("Use the daily index across the date line")
    found = set()
    previous = first
    for raw in read_spans(paths, [overviews[slot] for slot in slots]):
        clock, step, address, lat, lon = _overview_positions(raw)
        if np.any(np.diff(clock) <= 0):
            raise ValueError("Unordered overview clock")
        samples = clock[(clock >= first) & (clock <= last)]
        if len(samples):
            gaps = np.diff(samples, prepend=previous)
            if np.min(gaps) < 0 or np.max(gaps) > MAX_STEP_S:
                raise ValueError("Gap between overview samples")
            previous = samples[-1]
        near = ((clock[step] >= first) & (clock[step] <= last)
                & (lat >= south - margin) & (lat <= north + margin)
                & (lon >= west - margin_lon) & (lon <= east + margin_lon))
        # Non-ICAO addresses have a mark in the samples and a "~" in the archive.
        found.update(f"{'~' if v & 0x1000000 else ''}{v & 0xffffff:06x}" for v in np.unique(address[near]).tolist())
    if last - previous > MAX_STEP_S:
        raise ValueError("Overview ends too early")
    return found


def traces_in_reach(paths, day_start, bounds, times):
    """Return candidate trace spans or None to build the daily index."""
    try:
        traces, overviews = _contents(paths)
        found = _addresses_in_reach(paths, overviews, day_start, bounds, times)
    except (EOFError, KeyError, IndexError, OSError, ValueError, tarfile.TarError, zlib.error):
        return None
    # Some aircraft of the overviews have no trace in the archive. An index of the whole day lacks them too.
    found &= traces.keys()
    if not found or len(found) > MAX_SHARE * len(traces):
        return None
    return sorted(span for address in found for span in traces[address])
